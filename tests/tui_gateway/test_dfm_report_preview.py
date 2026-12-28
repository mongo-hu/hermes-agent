"""Preview capabilities stay in the owning desktop, profile and current run."""

from types import SimpleNamespace
from threading import Lock

import pytest


@pytest.fixture
def preview(tmp_path, monkeypatch):
    from tools import dfm_tool
    from tools.dfm import service
    from tui_gateway import server

    generation = "a" * 32
    path = tmp_path / "runs" / "r" / "artifacts" / "report_candidates" / generation / "report.html"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"ready")
    session = dict(source="desktop", session_key="A", history_lock=Lock(), profile_home=tmp_path)
    monkeypatch.setattr(server, "_sessions", {"live": session})
    monkeypatch.setattr(dfm_tool, "_session_projects", {"A": "P"})
    run = SimpleNamespace(run_id="r", status=SimpleNamespace(value="reporting"), artifacts=[])
    record = dict(run_id="r", state="generating", kind="fact", generation=generation, html_sha256="e"*64,
                  html_path=str(path), retryable=False, message="private failure")
    reads, retries = [], []

    def observe(project_id, run_id, *, verify=True):
        assert (project_id, run_id) == ("P", "r")
        assert not session["history_lock"].locked()
        reads.append(verify)
        return dict(record)

    def retry(project_id, run_id, generation):
        assert not session["history_lock"].locked()
        retries.append((project_id, run_id, generation))
        record.update(state="generating", retryable=False)

    service_instance = SimpleNamespace(
        workspace=SimpleNamespace(project_dir=lambda p: tmp_path),
        _store=lambda p: SimpleNamespace(_read_projection=lambda fn: fn(SimpleNamespace(runs=[run]))),
        report_preview=observe, retry_report_preview=retry,
    )
    monkeypatch.setitem(service._SERVICES, tmp_path.resolve(), service_instance)

    def request(method="preview", **changes):
        params = dict(session_id="live", expected_session_key="A", project_id="P", run_id="r")
        return server._methods["dfm.report." + method](1, {**params, **changes})

    return SimpleNamespace(session=session, record=record, request=request, run=run, path=path, service=service_instance,
                           reads=reads, retries=retries, known=dict(known_generation=generation, known_sha256="e"*64))


def test_preview_verifies_new_html_off_the_reader_and_returns_no_path_on_unchanged_poll(preview):
    from tui_gateway import server

    assert {"dfm.report.preview", "dfm.report.retry"} <= set(server._LONG_HANDLERS)
    result = preview.request()["result"]["preview"]
    assert result["html_path"] == str(preview.path) and "message" not in result
    assert preview.reads == [False, True]
    cached = preview.request(**preview.known)["result"]["preview"]
    assert "html_path" not in cached and preview.reads == [False, True, False]
    preview.record["html_sha256"] = "f" * 64
    assert preview.request(**preview.known)["result"]["preview"]["html_path"] == str(preview.path)
    assert preview.reads[-2:] == [False, True]


@pytest.mark.parametrize("damage", [{"run_id": "old"}, {"project_id": "other"}, {"expected_session_key": "B"},
                                    {"generation": "../old"}, {"generation": None}])
def test_retry_rejects_old_or_unbound_requests(preview, damage):
    params = {"generation": preview.record["generation"], **damage}
    assert "error" in preview.request("retry", **params)
    assert not preview.retries


def test_retry_requires_desktop_and_uses_the_owning_profile(preview):
    preview.run.status.value = "failed"
    preview.record.update(state="failed", retryable=True)
    assert preview.request()["result"]["preview"]["retryable"]
    result = preview.request("retry", generation="a" * 32)
    assert preview.retries == [("P", "r", "a" * 32)]
    assert result["result"]["preview"]["state"] == "generating"
    preview.session["source"] = "tui"
    assert "error" in preview.request("retry", generation="a" * 32)
    assert len(preview.retries) == 1


def test_preview_rechecks_owner_and_path_after_slow_verification(preview, tmp_path):
    other = tmp_path / "other.html"
    other.write_bytes(b"not this run")
    preview.record["html_path"] = str(other)
    assert "error" in preview.request()
    preview.record["html_path"] = str(preview.path)
    original = preview.service.report_preview

    def switch(*args, **kwargs):
        row = original(*args, **kwargs)
        if kwargs.get("verify", True):
            preview.session["session_key"] = "B"
        return row

    preview.service.report_preview = switch
    assert "error" in preview.request()


def test_only_matching_final_registration_unlocks_the_open_preview(preview):
    preview.run.status.value = "succeeded"
    row = SimpleNamespace(run_id="r", relative_path="runs/r/artifacts/report_candidates/" + "a"*32 + "/report.html",
                          kind="report_html", sha256="f"*64)
    preview.run.artifacts = [row]
    assert not preview.request(**preview.known)["result"]["registered"]
    row.sha256 = "e"*64
    assert preview.request(**preview.known)["result"]["registered"]
    assert not preview.reads
    assert "error" in preview.request("retry", generation="a"*32)
    assert not preview.retries


@pytest.mark.parametrize("next_status", ["running", "blocked", "reporting"])
def test_explicit_run_survives_next_measurement_or_rejection(preview, next_status):
    later = SimpleNamespace(run_id="next", status=SimpleNamespace(value=next_status), artifacts=[])
    rows = [preview.run, later]
    preview.service._store = lambda p: SimpleNamespace(
        _read_projection=lambda fn: fn(SimpleNamespace(runs=rows)))
    result = preview.request()["result"]
    assert result["run_id"] == "r" and result["preview"]["generation"] == preview.record["generation"]
    preview.run.status.value = "failed"
    preview.record.update(state="failed", retryable=True)
    assert "result" in preview.request("retry", generation="a"*32)
    assert preview.retries == [("P", "r", "a"*32)]
    rows.append(preview.run)
    assert "error" in preview.request()
    assert "error" in preview.request("retry", generation="a"*32)
    assert len(preview.retries) == 1
