"""Committed session reads use memory without weakening durable revisions."""

import json
from dataclasses import replace
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from tools.dfm.contracts import FeatureRecord, PlanRecord, ProjectManifest, ReviewGroupRecord, RunRecord, RunStatus
from tools.dfm.errors import DFMError, ManifestCommitError
from tools.dfm.project import manifest as module
from tools.dfm.project.manifest import ManifestStore


def project():
    return ProjectManifest("project-memory", "part", "now", "now")


@pytest.mark.parametrize("collision", ["none", "new", "legacy"])
def test_execution_appends_replay_exact_update_journal_without_copying_cad(tmp_path, monkeypatch, collision):
    full, narrow = (ManifestStore(tmp_path / name) for name in ("full", "narrow"))
    plan = PlanRecord("plan", "step", ["a"], "ready", "now", report_metadata={"extra": [0]})
    run = RunRecord("run", "a", "1", RunStatus.RUNNING, "now", "now", plan_snapshot={"extra": [0]})
    count = 2 if collision == "legacy" else 1
    initial = replace(project(), plans=[plan] * count, runs=[run] * count,
                      features=[FeatureRecord("wall", "wall", [], 1, properties={"cad": [1, 2]})])
    full.save(initial)
    narrow.save(initial)
    plan = replace(plan, plan_id="plan" if collision == "new" else "next-plan", report_metadata={"extra": [1]})
    run = replace(run, run_id="run" if collision == "new" else "next-run", plan_snapshot={"extra": [2]})
    full.update(lambda current: replace(current, plans=[*current.plans, plan], updated_at="one"))
    full.update(lambda current: replace(current, runs=[*current.runs, run], updated_at="two"))

    copy = module._copy_record

    def reject_cad(value, memo):
        assert not isinstance(value, (ProjectManifest, FeatureRecord))
        return copy(value, memo)

    with monkeypatch.context() as scoped:
        scoped.setattr(module, "_copy_record", reject_cad)
        narrow.append_execution(plan, updated_at="one", expected_revision=0)
        narrow.append_execution(run, updated_at="two")
        assert narrow.load_report_state().runs[-1].run_id == run.run_id
        narrow.update_report_state(lambda view: replace(view, updated_at="three"), expected_revision=2)
    full.update(lambda current: replace(current, updated_at="three"))
    plan.report_metadata["extra"].clear()
    run.plan_snapshot["extra"].clear()
    assert narrow.journal_path.read_bytes() == full.journal_path.read_bytes()
    assert narrow.load().to_dict() == full.load().to_dict()
    with module._LOCKS_GUARD:
        module._STATES.pop(narrow.path, None)
    assert narrow.load().to_dict() == full.load().to_dict()
    narrow.checkpoint()
    full.checkpoint()
    assert narrow.path.read_bytes() == full.path.read_bytes()


@pytest.mark.parametrize(("status", "parent_id", "expected"), [
    (RunStatus.RUNNING, None, "append"),
    (RunStatus.QUEUED, "", "append"),
    (RunStatus.QUEUED, "active", "append"),
    (RunStatus.SUCCEEDED, "done", "start"),
])
def test_start_preserves_first_active_parent_even_with_a_legacy_id(tmp_path, status, parent_id, expected):
    from tools.dfm.service import DFMService

    store = ManifestStore(tmp_path)
    plan = PlanRecord("child", "step", ["a"], "ready", "now", parent_plan_id="parent")
    row = RunRecord(parent_id, "a", "1", status, "now", "now", plan_id="parent")
    runs = [
        replace(row, run_id="other", plan_id="other", status=RunStatus.RUNNING),
        replace(row, run_id="finished", status=RunStatus.SUCCEEDED),
        row,
    ]
    if expected == "append":
        runs.append(replace(row, run_id="later", status=RunStatus.RUNNING))
    store.save(replace(project(), plans=[plan], runs=runs))
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)

    # Exercise analysis(), including review checks and actual disk decoding.
    # Neither branch should schedule jobs or require a geometry runtime.
    service = DFMService.__new__(DFMService)
    service.workspace = Mock()
    service.workspace.project_dir.return_value = tmp_path
    service.ontology_synchronizer = None
    service.jobs = Mock()
    service.jobs.start.return_value = replace(row, run_id="new", status=RunStatus.QUEUED)
    service.jobs.append_plan.return_value = row
    result = service.analysis("start", project_id=project().project_id, plan_id=plan.plan_id,
                              idempotency_key="once")
    if expected == "append":
        service.jobs.append_plan.assert_called_once_with(project().project_id, parent_id, plan)
        service.jobs.start.assert_not_called()
        assert result["run"]["run_id"] == parent_id
    else:
        service.jobs.start.assert_called_once_with(project().project_id, "a", plan=plan,
                                                   idempotency_key="once", on_update=None)
        service.jobs.append_plan.assert_not_called()
        assert result["run"]["run_id"] == "new"


@pytest.mark.parametrize(("kind", "before", "after", "findings"), [
    pytest.param("report_fact_html", RunStatus.REPORTING, RunStatus.REPORTING, False, id="register"),
    pytest.param("dfm_report_input", RunStatus.RUNNING, RunStatus.REPORTING, True, id="complete"),
    pytest.param("evaluations", RunStatus.RUNNING, RunStatus.RUNNING, True, id="publish"),
    pytest.param("report_html", RunStatus.REPORTING, RunStatus.SUCCEEDED, False, id="attach"),
])
def test_report_update_detaches_guard_and_result_and_replays_outputs(tmp_path, kind, before, after, findings):
    full, narrow = (ManifestStore(tmp_path / name) for name in ("full", "narrow"))
    first = RunRecord("first", "a", "1", RunStatus.RUNNING, "now", "now", plan_snapshot={"extra": [1]})
    last = replace(first, run_id="last", status=before, plan_snapshot={"extra": [2]})
    finding = module.FindingRecord("f", "title", "warning", "open", [], [], [], [], [], [], "recommend")
    initial = replace(project(), runs=[first, last], findings=[finding],
                      capabilities={"future": {"unrelated": [1]}})
    full.save(initial)
    narrow.save(initial)
    sealed = narrow.load_report_state()
    assert [row.run_id for row in sealed.runs] == ["first", "last"]
    sealed.runs[1].plan_snapshot.clear()
    html = kind.endswith("_html")
    artifact = module.ArtifactRecord("doc", kind, "doc.html" if html else "doc.json",
                                     "text/html" if html else "application/json", "later",
                                     run_id="last", logical_id="doc")
    guards = []

    def register(current):
        guards.append(current.runs[1])
        changes = {"findings": [replace(finding, title="new title")]} if findings else {}
        if kind != "evaluations":  # Legacy publish only registers on the Run.
            changes["artifacts"] = [artifact]
        run = replace(current.runs[1], status=after, artifacts=[artifact])
        return replace(current, runs=[current.runs[0], run], updated_at="later", **changes)

    expected = full.update(register)
    result = narrow.update_report_state(register, findings=findings, expected_revision=sealed.revision)
    assert result.revision == expected.revision == 1
    assert result.runs == expected.runs
    guards[-1].plan_snapshot.clear()
    result.runs[1].artifacts.clear()
    result.artifacts.clear()
    result.findings.clear()
    assert narrow.journal_path.read_bytes() == full.journal_path.read_bytes()
    assert narrow.load().to_dict() == expected.to_dict()
    with module._LOCKS_GUARD:
        module._STATES.pop(narrow.path, None)
    assert narrow.load().to_dict() == expected.to_dict()


@pytest.mark.parametrize("findings", [False, True])
@pytest.mark.parametrize("damage", ["project_id", "revision", "input", "failure", "edit", "wrong_type"])
def test_report_update_rejects_edits_outside_the_write_set(tmp_path, findings, damage):
    store = ManifestStore(tmp_path)
    source = module.InputRecord("source", "step", "part.stp", "part.stp", 1, "a" * 64, "now",
                                preflight={"ids": ["original"]})
    original = replace(project(), inputs=[source],
                       capabilities={"review_save_failure": {"identity": ["reason"]}},
                       geometry_edits=[{"edit_id": "edit", "status": "pending"}])
    store.save(original)
    checkpoint = store.path.read_bytes()
    journal = store.journal_path.read_bytes() if store.journal_path.exists() else None

    def change(view):
        if damage == "project_id":
            return replace(view, project_id="other")
        if damage == "revision":
            return replace(view, revision=42)
        if damage == "wrong_type":
            return original
        if damage == "input":
            view.inputs[0].preflight["ids"].clear()
        elif damage == "failure":
            view.capabilities["review_save_failure"]["identity"].clear()
        else:
            view.geometry_edits[0]["status"] = "saved"
        return replace(view, updated_at="must-not-commit")

    with pytest.raises(DFMError) as exc:
        store.update_report_state(change, findings=findings)
    assert exc.value.code == "manifest_invalid"
    assert store.load().to_dict() == original.to_dict()
    assert store.path.read_bytes() == checkpoint
    assert (store.journal_path.read_bytes() if store.journal_path.exists() else None) == journal


def test_report_registration_cannot_publish_findings(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(project())
    injected = module.FindingRecord("f", "title", "warning", "open", [], [], [], [], [], [], "recommend")
    with pytest.raises(DFMError) as exc:
        store.update_report_state(lambda view: replace(view, findings=[injected]))
    assert exc.value.code == "manifest_invalid"
    assert store.load().to_dict() == project().to_dict()


@pytest.mark.parametrize("barrier", ["review_save_pending", "review_save_failed"])
def test_report_view_preserves_save_barrier_and_failed_updates_leave_no_trace(tmp_path, monkeypatch, barrier):
    store = ManifestStore(tmp_path)
    run = RunRecord("run", "a", "1", RunStatus.RUNNING, "now", "now", plan_snapshot={"extra": [1]})
    failure = {"review_save_failure": {"extra": [1]}} if barrier == "review_save_failed" else {}
    initial = replace(project(), runs=[run], capabilities=failure,
                      geometry_edits=[{"edit_id": "edit", "status": "pending", "extra": [1]}])
    store.save(initial)
    before = store.journal_path.read_bytes() if store.journal_path.exists() else None
    with pytest.raises(DFMError) as denied:
        module.require_saved_review(store.load_report_state())
    assert denied.value.code == barrier

    def guard(view):
        view.runs[0].plan_snapshot.clear()
        module.require_saved_review(view)
        pytest.fail("save barrier ignored")

    with pytest.raises(DFMError) as denied:
        store.update_report_state(guard)
    assert denied.value.code == barrier
    with pytest.raises(DFMError) as stale:
        store.append_execution(run, updated_at="later", expected_revision=1)
    assert stale.value.code == "manifest_conflict"
    with pytest.raises(DFMError) as stale:
        store.update_report_state(guard, expected_revision=1)
    assert stale.value.code == "manifest_conflict"

    def fail(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(module.journal, "append", fail)
    with pytest.raises(ManifestCommitError):
        store.append_execution(run, updated_at="later")
    with pytest.raises(ManifestCommitError):
        store.update_report_state(lambda view: replace(view, runs=[], updated_at="later"))
    assert store.load().to_dict() == initial.to_dict()
    after = store.journal_path.read_bytes() if store.journal_path.exists() else None
    assert after == before


def test_review_acceptance_journals_only_status_and_replays_without_losing_geometry(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path)
    group = ReviewGroupRecord("review", "ordinary_structure", ["wall"], "a" * 64, "user", "pending_review", "now")
    feature = FeatureRecord("wall", "main_wall", [], 1, properties={"geometry_refs": [{"kind": "face", "index": 3}]})
    store.save(replace(project(), features=[feature], review_groups=[group], capabilities={"untouched": [1, 2]}))
    def no_full_serialization(*args, **kwargs):
        pytest.fail("Status-only confirmation must not serialize the full manifest")
    monkeypatch.setattr(ProjectManifest, "to_dict", no_full_serialization)
    accepted = store.confirm_review_groups({"review": "a" * 64}, "accepted", "snapshot", expected_revision=0)
    assert accepted.features[0].status == "confirmed"
    assert "geometry_refs" not in store.journal_path.read_text(encoding="utf-8")
    accepted.features[0].properties["geometry_refs"].clear()
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)
    restored = store.load()
    assert restored.features[0].properties == feature.properties
    assert restored.review_groups[0].status == "confirmed"
    assert restored.capabilities["untouched"] == [1, 2]


def test_failed_review_status_commit_preserves_pending_baseline(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path)
    group = ReviewGroupRecord("review", "surface_attribute", ["attribute"], "a" * 64, "user", "pending_review", "now")
    store.save(replace(project(), review_groups=[group]))
    def fail_append(*args, **kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr(module.journal, "append", fail_append)
    with pytest.raises(ManifestCommitError):
        store.confirm_review_groups({"review": "a" * 64}, "accepted", "snapshot", expected_revision=0)
    assert store.load().review_groups == [group]
    assert store.load().revision == 0


def test_repeated_instances_read_committed_memory_without_reading_json(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path / "project")
    store.save(project())
    original = Path.read_text

    def no_manifest_read(path, *args, **kwargs):
        if path == store.path:
            raise AssertionError("a cache hit must not read the full manifest")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", no_manifest_read)
    assert ManifestStore(store.project_dir).load().name == "part"
    changed = store.update(lambda current: replace(current, name="reviewed"))
    assert changed.revision == 1
    assert ManifestStore(store.project_dir).load().name == "reviewed"


def test_reads_and_save_arguments_cannot_mutate_the_committed_state(tmp_path):
    store = ManifestStore(tmp_path)
    source = replace(project(), capabilities={"test": {"value": [1]}})
    store.save(source)
    source.capabilities["test"]["value"].append(2)
    read = store.load()
    read.capabilities["test"]["value"].append(3)
    assert store.load().capabilities == {"test": {"value": [1]}}


def test_detached_revisions_preserve_unknown_data_and_internal_aliases(tmp_path):
    store = ManifestStore(tmp_path)
    values = {"future": [{"list": [None, True, 17, 0.125, "测试"]}]}
    plan = PlanRecord("p", "step", ["a"], "ready", "now", report_metadata=values)
    run = RunRecord("r", "a", "1", RunStatus.RUNNING, "now", "now",
                    plan_snapshot={"report_metadata": values})
    store.save(replace(project(), plans=[plan], runs=[run]))
    values["future"].clear()

    first = store.load()
    metadata = first.plans[0].report_metadata
    assert metadata is first.runs[0].plan_snapshot["report_metadata"]
    assert first.runs[0].status is RunStatus.RUNNING
    metadata["future"].clear()
    committed = store.update(lambda current: replace(
        current, runs=[replace(current.runs[0], heartbeat_at="later")]))
    committed.runs[0].plan_snapshot["report_metadata"]["future"].clear()
    for cached in (True, False):
        if not cached:
            with module._LOCKS_GUARD:
                module._STATES.pop(store.path, None)
        read = store.load()
        assert read.revision == 1 and read.runs[0].heartbeat_at == "later"
        for current in (read.plans[0].report_metadata, read.runs[0].plan_snapshot["report_metadata"]):
            assert current["future"][0]["list"] == [None, True, 17, 0.125, "测试"]
        read.runs[0].plan_snapshot["report_metadata"]["future"].clear()
        assert store.load().runs[0].plan_snapshot["report_metadata"]["future"]


def test_failed_transform_keeps_nested_mutations_private(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(replace(project(), capabilities={"future": {"extra": (["a"],)}}))

    def fail(current):
        current.capabilities["future"]["extra"][0].append("discard")
        raise ValueError("aborted")

    with pytest.raises(ValueError, match="aborted"):
        store.update(fail)
    assert store.load().capabilities["future"]["extra"] == (["a"],)
    assert store.load().revision == 0


def test_small_update_does_not_serialize_unchanged_cad_and_replays_after_cache_loss(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path)
    store.save(replace(project(), capabilities={"cad": {"values": list(range(100))}}))
    original = ProjectManifest.to_dict
    def selected_only(current, *, fields=None):
        assert fields is not None and "capabilities" not in fields
        return original(current, fields=fields)
    monkeypatch.setattr(ProjectManifest, "to_dict", selected_only)
    store.update(lambda current: replace(current, name="accepted"))
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)
    loaded = store.load()
    assert loaded.name == "accepted" and loaded.capabilities["cad"]["values"] == list(range(100))


def test_in_place_transform_is_durable_and_failure_does_not_mutate_baseline(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(replace(project(), capabilities={"nested": [1]}))
    def accepted(current):
        current.capabilities["nested"].append(2)
        return current
    returned = store.update(accepted)
    returned.capabilities["nested"].append(9)
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)
    assert store.load().capabilities == {"nested": [1, 2]}
    def rejected(current):
        current.capabilities["nested"].append(3)
        raise ValueError("reject")
    with pytest.raises(ValueError):
        store.update(rejected)
    assert store.load().capabilities == {"nested": [1, 2]}


def test_read_projection_detaches_all_values_and_uses_current_revision(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(replace(project(), capabilities={"nested": [1]}))
    view = store._read_projection(lambda current: {"revision": current.revision, "data": current.capabilities})
    view["data"]["nested"].append(2)
    assert store.load().capabilities == {"nested": [1]}
    store.update(lambda current: replace(current, name="changed"))
    assert store._read_projection(lambda current: {"revision": current.revision}) == {"revision": 1}


def test_atomic_external_write_invalidates_memory_and_enforces_revision(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(project())
    external = replace(project(), name="external", revision=9)
    replacement = tmp_path / "external.json"
    replacement.write_text(json.dumps(external.to_dict()), encoding="utf-8")
    replacement.replace(store.path)
    assert store.load().name == "external"
    with pytest.raises(DFMError, match="changed") as error:
        store.update(lambda current: current, expected_revision=0)
    assert error.value.code == "manifest_conflict"
    assert store.update(lambda current: current, expected_revision=9).revision == 10


def test_deleted_checkpoint_never_returns_stale_memory(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(project())
    store.path.unlink()
    with pytest.raises(DFMError) as error:
        store.load()
    assert error.value.code == "manifest_invalid"


def test_process_cache_loss_restores_the_committed_project(tmp_path):
    store = ManifestStore(tmp_path)
    store.save(project())
    store.update(lambda current: replace(current, name="confirmed"))
    with module._LOCKS_GUARD:
        module._STATES.pop(store.path, None)
    restored = ManifestStore(tmp_path).load()
    assert (restored.name, restored.revision) == ("confirmed", 1)


def test_failed_disk_commit_does_not_publish_new_memory(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path)
    store.save(project())

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(module.journal, "append", fail)
    with pytest.raises(ManifestCommitError, match="could not be committed"):
        store.update(lambda current: replace(current, name="not committed"))
    assert store.load().name == "part"
    assert store.load().revision == 0
    assert not list(tmp_path.glob(".*.tmp"))


def test_cache_is_bounded_and_evicted_projects_remain_recoverable(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "_MAX_CACHED_PROJECTS", 2)
    stores = [ManifestStore(tmp_path / str(index)) for index in range(3)]
    for index, store in enumerate(stores):
        store.save(replace(project(), name=str(index)))
    with module._LOCKS_GUARD:
        assert len(module._STATES) <= 2
    assert stores[0].load().name == "0"


def test_slow_project_copy_does_not_block_another_project_cache(tmp_path, monkeypatch):
    first, second = ManifestStore(tmp_path / "first"), ManifestStore(tmp_path / "second")
    first.save(replace(project(), project_id="slow-copy"))
    second.save(replace(project(), project_id="other-project"))
    copying, release = Event(), Event()
    original = module.deepcopy

    def slow_copy(value):
        if value.manifest.project_id == "slow-copy":
            copying.set()
            assert release.wait(5)
        return original(value)

    monkeypatch.setattr(module, "deepcopy", slow_copy)
    with ThreadPoolExecutor(max_workers=2) as executor:
        slow = executor.submit(first.load)
        try:
            assert copying.wait(2)
            fast = executor.submit(second.load)
            assert fast.result(timeout=2).project_id == "other-project"
        finally:
            release.set()
        assert slow.result(timeout=2).project_id == "slow-copy"


def test_boundary_flush_skips_snapshot_copy_and_checkpoint_stays_detached(tmp_path, monkeypatch):
    store = ManifestStore(tmp_path)
    store.save(replace(project(), capabilities={"nested": [1, 2]}))
    edited = store.update(lambda current: replace(current, name="revised"))
    edited.capabilities["nested"].append(3)
    with monkeypatch.context() as scoped:
        def unexpected(*args):
            pytest.fail("A flush should never detach the cached CAD tree")
        scoped.setattr(module, "_copy_record", unexpected)
        assert store.flush_checkpoint() is None
    assert not store.journal_path.read_bytes()
    snapshot = store.checkpoint()
    snapshot.capabilities["nested"].append(4)
    assert store.load().capabilities == {"nested": [1, 2]}
    assert store.load().revision == edited.revision
    module._STATES.pop(store.path, None)
    assert store.load().name == "revised" and store.load().capabilities == {"nested": [1, 2]}
