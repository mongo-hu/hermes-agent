"""Offline checks of the actual CLI, profile guard and staged publication install."""

import argparse
import json

import pytest

from hermes_cli import dfm
from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tests.tools.dfm.test_report_catalog import _package, _rehash
from tools.dfm import rule_upgrade as upgrade
from tools.dfm.contracts import InputRecord, RunRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.ontology import LocalOntologyStore
from tools.dfm.ontology.sync import OntologySynchronizer
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace


SERIES = "RS_INJECTION_MOLDING_BASE"


def _release(number, *, classified=True):
    value = _package(classified=classified)
    version = f"V1.0.{number}"
    value["snapshot_id"] = f"{SERIES}@{version}"
    value["ontology_version"] = version
    value["rule_set"].update(rule_set_code=SERIES, version=version)
    return _rehash(value)


def _configure(home, *, pin=None, current=None, flag=None, endpoint=upgrade._TEAM):
    text = f"\ufeff# 原有配置\r\ndfm:\r\n  ontology:\r\n    endpoint: '{endpoint}'\r\n"
    if pin is not None:
        text += f"    pinned_snapshot_id: '{pin}' # 保留说明\r\n"
    if flag is not None:
        text += f"  report:\r\n    enabled: {str(flag).lower()}\r\n"
    text += "other: 'do not rewrite'\r\n"
    raw = text.encode()
    (home / "config.yaml").write_bytes(raw)
    if current is not None:
        cache = DFMWorkspace().ontology_dir
        LocalOntologyStore(cache / upgrade._DB).install_package(current)
        (cache / "packages").mkdir()
        (cache / "packages" / f"{current['snapshot_id']}.json").write_text(
            json.dumps(current), encoding="utf-8")
    return raw


def _tree(path):
    return {file.relative_to(path): file.read_bytes() for file in path.rglob("*") if file.is_file()}


def _publish(monkeypatch, payload):
    target = payload["snapshot_id"]
    meta = {
        **payload["rule_set"], "snapshot_id": target,
        "rule_set_version": payload["rule_set"]["version"],
        "ontology_version": payload["ontology_version"], "schema_version": payload["schema_version"],
        "content_sha256": payload["content_sha256"], "status": "released",
        "artifact_url": f"{upgrade._TEAM}/v1/dfm/publications/{target}/artifact",
        "revoked_snapshot_ids": [],
    }
    monkeypatch.setattr(OntologySynchronizer, "_get_latest", lambda self: meta)
    monkeypatch.setattr(OntologySynchronizer, "_download", lambda self, url: (payload, {}))
    return meta


def _cli(*args):
    parser = argparse.ArgumentParser()
    dfm.build_parser(parser.add_subparsers())
    return dfm.dfm_command(parser.parse_args(["dfm", "upgrade-rules", *args]))


@pytest.fixture
def home(tmp_path, monkeypatch):
    token = set_hermes_home_override(tmp_path)
    monkeypatch.setattr(upgrade, "_backend_busy", lambda home: False)
    monkeypatch.setattr(dfm, "_html_report_diagnostics", lambda: {
        "ready": True, "playwright_installed": True, "chromium_usable": True})
    monkeypatch.setattr(upgrade, "_render_probe", lambda *args: None)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Unexpected confirmation"))
    _publish(monkeypatch, _release(16))
    try:
        yield tmp_path
    finally:
        reset_hermes_home_override(token)


@pytest.mark.parametrize("flag,origin", [(None, "默认值"), (True, "显式设置"), (False, "无法区分写入原因")])
def test_read_only_report_status_and_legacy_false(home, capsys, flag, origin):
    old = _release(15, classified=False)
    _configure(home, current=old, flag=flag, pin=old["snapshot_id"])
    before = _tree(home)
    assert _cli("--check") == 0
    out = capsys.readouterr().out
    for item in (str(home), "固定", upgrade._TEAM, old["content_sha256"],
                 "V1.0.16", "不兼容", "候选兼容", origin, "未完成分析或活动编辑"):
        assert item in out
    assert f"enabled={str(flag is not False).lower()}" in out
    assert before == _tree(home)


@pytest.mark.parametrize("initial,latest", [(14, 16), (15, 16), (15, 17), (17, 18)])
def test_pinned_upgrade_preserves_other_bytes_and_register_only_project(home, monkeypatch, initial, latest):
    old = _release(initial, classified=False)
    new = _release(latest)
    _publish(monkeypatch, new)
    raw = _configure(home, current=old, pin=old["snapshot_id"], flag=False)
    workspace = DFMWorkspace()
    project = workspace.create_project("waiting")
    project.inputs.append(InputRecord("in", "step", "part.step", "inputs/part.step", 1, "d" * 64, "now"))
    ManifestStore(workspace.project_dir(project.project_id)).save(project)
    before = _tree(workspace.projects_dir)
    calls = []
    monkeypatch.setattr("builtins.input", lambda message: calls.append(message) or "y")
    assert _cli() == 0
    assert len(calls) == 1 and old["snapshot_id"] in calls[0] and new["snapshot_id"] in calls[0]
    assert (home / "config.yaml").read_bytes() == raw.replace(
        old["snapshot_id"].encode(), new["snapshot_id"].encode())
    assert _tree(workspace.projects_dir) == before
    backup, = (home / "backups").iterdir()
    assert (backup / "config.yaml").read_bytes() == raw
    assert LocalOntologyStore(backup / "ontology" / upgrade._DB).identity().snapshot_id == old["snapshot_id"]
    installed = LocalOntologyStore(workspace.ontology_dir / upgrade._DB)
    assert installed.identity().content_sha256 == new["content_sha256"]
    assert upgrade.read_report_catalog(installed)
    assert _cli("--check") == 0


@pytest.mark.parametrize("pin,current", [(None, None), ("", 15), (None, 14)])
def test_follow_does_not_pin_or_rewrite_config(home, pin, current):
    raw = _configure(home, pin=pin, current=_release(current) if current else None)
    assert _cli() == 0
    assert (home / "config.yaml").read_bytes() == raw
    assert LocalOntologyStore(DFMWorkspace().ontology_dir / upgrade._DB).identity().snapshot_id.endswith("V1.0.16")


@pytest.mark.parametrize("reason", [
    "revoked", "previously-revoked", "offline", "hash", "draft", "series", "scope", "schema",
    "wrong-url", "legacy", "downgrade", "missing-playwright", "missing-chromium", "render-failed",
])
def test_unsafe_candidates_leave_profile_untouched(home, monkeypatch, reason):
    _configure(home, current=_release(17 if reason == "downgrade" else 15))
    payload = _release(16, classified=reason != "legacy")
    meta = _publish(monkeypatch, payload)
    if reason == "revoked":
        meta["revoked_snapshot_ids"] = [meta["snapshot_id"]]
    elif reason == "previously-revoked":
        (DFMWorkspace().ontology_dir / "revocations.json").write_text(json.dumps([meta["snapshot_id"]]))
    elif reason == "offline":
        def offline(self):
            raise DFMError("ontology_sync_failed", "offline")
        monkeypatch.setattr(OntologySynchronizer, "_get_latest", offline)
    elif reason == "hash":
        meta["content_sha256"] = "0" * 64
    elif reason == "draft":
        meta["status"] = "draft"
    elif reason == "series":
        meta["rule_set_code"] = "other"
    elif reason == "scope":
        meta["scope_key"] = "other"
    elif reason == "schema":
        meta["schema_version"] = 99
    elif reason == "wrong-url":
        meta["artifact_url"] = "http://example.invalid/artifact"
    elif reason.startswith("missing-"):
        monkeypatch.setattr(dfm, "_html_report_diagnostics", lambda: {
            "ready": False, "playwright_installed": reason != "missing-playwright", "chromium_usable": False})
    elif reason == "render-failed":
        def fail(*args):
            raise DFMError("report_generation_failed", "missing fonts")
        monkeypatch.setattr(upgrade, "_render_probe", fail)
    before = _tree(home)
    assert _cli() == 1
    assert _tree(home) == before


@pytest.mark.parametrize("endpoint", ["", "https://example.invalid/rules"])
def test_never_download_or_modify_custom_source(home, monkeypatch, endpoint):
    _configure(home, endpoint=endpoint)
    monkeypatch.setattr(OntologySynchronizer, "_get_latest", lambda self: pytest.fail("unexpected HTTP"))
    before = _tree(home)
    assert _cli() == 1
    assert before == _tree(home)


@pytest.mark.parametrize("stage", ["queued", "waiting_input", "reporting", "pending_edit"])
def test_parked_run_or_edit_blocks_without_reconciliation(home, stage):
    _configure(home)
    ws = DFMWorkspace()
    project = ws.create_project("blocked")
    if stage == "pending_edit":
        project.geometry_edits.append({"status": "pending"})
    else:
        status = RunStatus.RUNNING if stage == "waiting_input" else RunStatus(stage)
        project.runs.append(RunRecord("run", "step", "1", status, "now", "now", stage=stage))
    ManifestStore(ws.project_dir(project.project_id)).save(project)
    before = _tree(home)
    assert _cli() == 1
    assert before == _tree(home)


def test_open_service_or_updater_excludes_writes_but_not_read_only_check(home):
    from tools.dfm.config import DFMConfig
    from tools.dfm.service import DFMService

    _configure(home)
    service = DFMService(config=DFMConfig(), reconcile_jobs=False)
    try:
        before = _tree(home)
        assert _cli() == 1
        assert _cli("--check") == 0
        assert before == _tree(home)
    finally:
        service.close()
    with upgrade.profile_guard(DFMWorkspace().root, exclusive=True):
        with pytest.raises(DFMError, match="正在使用"):
            DFMService(config=DFMConfig(), reconcile_jobs=False)
    assert _cli() == 0


def test_existing_backend_rechecked_after_confirmation(home, monkeypatch):
    _configure(home, pin=_release(15)["snapshot_id"])
    monkeypatch.setattr("builtins.input", lambda _: "y")
    busy = iter([False, True])
    monkeypatch.setattr(upgrade, "_backend_busy", lambda home: next(busy))
    assert _cli() == 1
    assert not DFMWorkspace().ontology_dir.exists()


def test_revocation_during_confirmation_stops_before_backup(home, monkeypatch):
    _configure(home, pin=_release(15)["snapshot_id"])
    monkeypatch.setattr("builtins.input", lambda _: "y")
    meta = _publish(monkeypatch, _release(16))
    updates = iter([meta, {**meta, "revoked_snapshot_ids": [meta["snapshot_id"]]}])
    monkeypatch.setattr(OntologySynchronizer, "_get_latest", lambda self: next(updates))
    before = _tree(home)
    assert _cli() == 1
    assert _tree(home) == before


def test_pinned_decline_and_changed_profile_leave_user_bytes_alone(home, monkeypatch):
    _configure(home, pin=_release(14)["snapshot_id"])
    before = _tree(home)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert _cli() == 1 and _tree(home) == before

    def edit(_):
        (home / "config.yaml").write_bytes(b"# edited\n")
        return "yes"

    monkeypatch.setattr("builtins.input", edit)
    assert _cli() == 1
    assert (home / "config.yaml").read_bytes() == b"# edited\n"
    assert not (home / "backups").exists()


@pytest.mark.parametrize("failure", ["config", "verification"])
def test_install_restores_exact_cache_and_yaml_after_failure(home, monkeypatch, failure):
    current = _release(15)
    raw = _configure(home, current=current, pin=current["snapshot_id"])
    cache = DFMWorkspace().ontology_dir
    before = _tree(cache)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    write = upgrade._atomic_write
    check = upgrade._check_rules

    def broken_write(path, content):
        if failure == "config" and path.name == "config.yaml":
            raise OSError("cannot replace")
        write(path, content)

    def broken_check(store):
        if (failure == "verification" and store.path == cache / upgrade._DB
                and store.identity().snapshot_id != current["snapshot_id"]):
            raise DFMError("test", "post-install failure")
        check(store)

    monkeypatch.setattr(upgrade, "_atomic_write", broken_write)
    monkeypatch.setattr(upgrade, "_check_rules", broken_check)
    assert _cli() == 1
    assert (home / "config.yaml").read_bytes() == raw
    assert _tree(cache) == before
