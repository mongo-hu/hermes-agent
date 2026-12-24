"""Run-local DFM measurement state, progress polling and publication ordering."""

import json
from dataclasses import replace
from threading import Event

import pytest

from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.analyzers.occt import GeometryRunBuffer
from tools.dfm.config import DFMConfig
from tools.dfm.contracts import (
    ArtifactRecord, GeometricRequest, PlanFragmentRecord, PlanRecord, ReviewGroupRecord, RunRecord, RunStatus,
)
from tools.dfm.errors import DFMError
from tools.dfm.project import manifest as storage
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.runtime import jobs as job_module
from tools.dfm.service import DFMService


@pytest.fixture
def instance(tmp_path):
    workspace = DFMWorkspace(tmp_path / "workspace")
    project = workspace.create_project("pipeline")
    store = ManifestStore(workspace.project_dir(project.project_id))
    fragments = [
        PlanFragmentRecord(f"f{i}", "snapshot", "discovery", "caps", "a" * 64, [], [],
                           [GeometricRequest(f"rib{i}", ["G_RIB_HEIGHT"], {})])
        for i in range(6)
    ]
    plan = PlanRecord("plan", "step", ["occt_cpp"], "ready", "today", plan_fragments=fragments)
    run = RunRecord("run", "occt_cpp", "v2", RunStatus.RUNNING, "today", "today",
                    plan_id=plan.plan_id, plan_snapshot=plan.to_dict())
    store.update(lambda m: replace(m, runs=[run], plans=[plan]))
    service = DFMService(workspace=workspace, reconcile_jobs=False,
                         config=DFMConfig(geometry_batch_max_requests=1))
    try:
        yield service, store, run
    finally:
        service.close()


def artifact(identity, kind="geometric_batch"):
    return ArtifactRecord(identity, kind, identity + ".json", "application/json", "now",
                          run_id="run", logical_id=identity)


def cold(store):
    with storage._LOCKS_GUARD:
        storage._STATES.pop(store.path, None)
    return ManifestStore(store.project_dir).load()


def test_poll_skips_plan_and_evidence_even_at_service_entry(instance, monkeypatch):
    service, store, run = instance
    group = ReviewGroupRecord("g", "ordinary_structure", ["rib0"], "a" * 64,
                              "user", "confirmed", "now", confirmed_at="now")
    store.update(lambda current: replace(current, review_groups=[group]))
    store.commit_measurement(run.run_id, now="now", delta=artifact("d1"))
    def forbidden(*args, **kwargs):
        pytest.fail("progress copied the full project, artifact table or frozen plan")
    monkeypatch.setattr(PlanRecord, "from_dict", forbidden)
    monkeypatch.setattr(ArtifactRecord, "__deepcopy__", forbidden, raising=False)
    monkeypatch.setattr(ReviewGroupRecord, "__deepcopy__", forbidden, raising=False)
    with monkeypatch.context() as m:
        m.setattr(ManifestStore, "load", forbidden)
        for i in range(2):
            result = service.analysis("report_context", project_id=store.project_dir.name,
                                      wait_seconds=0, **({"run_id": run.run_id} if i else {}))
            assert result["run"]["status"] == "running"
            assert result["ready"] is False


def test_tool_heartbeat_keeps_links_and_count_without_rescanning_after_append(instance, monkeypatch):
    service, store, run = instance
    project_id = store.project_dir.name
    sent = []
    listener = service._tool_progress_listener(project_id, {
        "_tool_progress_callback": lambda *args, **kwargs: sent.append(kwargs),
    })
    service.jobs._listeners[run.run_id] = listener
    viewer = artifact("viewer", "dfm_viewer")
    store.commit_measurement("run", now="1", plan_id="plan", artifacts=[viewer])
    event = job_module.WorkerEvent(1, "progress", stage="thin_steel.sections", percent=35)

    def heartbeat():
        service.jobs._record_event(project_id, "run", event, validated_plan_id="plan")

    heartbeat()
    with monkeypatch.context() as patch:
        def forbidden(*args, **kwargs):
            pytest.fail("heartbeat rescanned the artifact table")
        patch.setattr(storage.ProgressLinks, "from_run", forbidden)
        store.commit_measurement("run", now="2", delta=artifact("batch"))
        heartbeat()
        heartbeat()
    assert [e["artifact_count"] for e in sent] == [1, 2, 2]
    assert all(e["viewer_manifest"].endswith("viewer.json") for e in sent)
    assert sent[-1]["latest_artifact_kind"] == "geometric_batch"
    store.commit_measurement("run", now="3", plan_id="plan", artifacts=[artifact("new", "dfm_viewer")])
    heartbeat()
    assert sent[-1]["viewer_manifest"].endswith("new.json")
    assert store.tool_progress("run")[1] == storage.ProgressLinks.from_run(cold(store).runs[0])


def test_pinned_inputs_and_save_barrier_survive_publication_and_plan_replacement(instance):
    service, store, run = instance
    validated = []
    read = store.execution_reader(run.run_id, lambda plan: validated.append(plan.plan_id))
    first = read()
    store.commit_measurement("run", now="1", delta=artifact("d1"))
    assert read() is first
    assert store.commit_measurement("run", now="2", plan_id="plan", artifacts=[artifact("d1")],
                                    completed_refs={"f0"}, findings=[])
    assert read() is first
    replacement = replace(first.plan, plan_id="new-plan", parent_plan_id="plan")
    store.update_run("run", lambda old: replace(old, plan_id="new-plan", plan_snapshot=replacement.to_dict()))
    assert read().plan == replacement
    assert validated == ["plan", "new-plan"]
    assert not store.commit_measurement("run", now="3", plan_id="plan", completed_refs={"f0", "f1"})
    assert store.load_run("run").completed_fragment_refs == ["f0"]
    store.update(lambda current: replace(current, geometry_edits=[{"edit_id": "e", "status": "pending"}]))
    for check in (read, lambda: store.commit_measurement("run", now="4", plan_id="new-plan"),
                  lambda: service.analysis("report_context", project_id=store.project_dir.name, run_id="run", wait_seconds=0)):
        with pytest.raises(DFMError) as exc:
            check()
        assert exc.value.code == "review_save_pending"


def test_transport_delta_and_stage_do_not_serialize_historical_outputs(instance, monkeypatch):
    service, store, run = instance
    previous = [artifact(f"old{i}", "scalar_field") for i in range(200)]
    store.update_run("run", lambda item: replace(item, artifacts=previous, completed_fragment_refs=["f0"]))
    store.checkpoint()
    original = ArtifactRecord.to_dict

    def checked(item):
        assert not item.artifact_id.startswith("old")
        return original(item)

    with monkeypatch.context() as guard:
        guard.setattr(ArtifactRecord, "to_dict", checked)
        store.commit_measurement("run", now="t", delta=artifact("batch"))
        service.jobs._advance_stage(store.project_dir.name, "run", "rule_evaluation", 75)
    assert b"old199" not in store.journal_path.read_bytes()
    persisted = cold(store).runs[0]
    assert persisted.plan_snapshot == run.plan_snapshot
    assert persisted.artifacts == [*previous, artifact("batch")]
    assert persisted.completed_fragment_refs == ["f0"]
    assert persisted.progress_percent == 75


def test_overlapping_deltas_survive_cold_replay_and_failed_commit(instance, monkeypatch):
    _, store, run = instance
    one, two, viewer = artifact("d1"), artifact("d2"), artifact("v", "dfm_viewer")
    store.commit_measurement("run", now="1", delta=one)
    store.commit_measurement("run", now="2", delta=two)
    store.commit_measurement("run", now="2", delta=two)
    assert store.progress_run("run", notify=True).artifacts == [one, two]
    assert store.progress_run("run").artifacts == []
    with pytest.raises(DFMError, match="changed after registration"):
        store.commit_measurement("run", now="2", delta=replace(two, sha256="x"))
    assert store.commit_measurement("run", now="3", plan_id="plan", artifacts=[one, viewer],
                                    completed_refs={"f0"}, findings=[])
    first = store.load()
    assert cold(store) == first
    assert first.runs[0].plan_snapshot == run.plan_snapshot
    assert first.runs[0].artifacts == [one, viewer, two]
    assert first.artifacts == [one, viewer]
    assert first.runs[0].completed_fragment_refs == ["f0"]
    def fail(*args):
        raise OSError("journal unavailable")
    monkeypatch.setattr(storage.journal, "append", fail)
    with pytest.raises(storage.ManifestCommitError):
        store.commit_measurement("run", now="4", delta=artifact("d3"))
    assert cold(store) == first


@pytest.mark.parametrize("failure", [False, True])
def test_publication_overlaps_next_window_but_drains_before_seal(instance, monkeypatch, failure):
    service, store, run = instance
    jobs = service.jobs
    measuring, publishing = Event(), Event()
    windows, published = [], []

    class Analyzer:
        key = "occt_cpp"
        version = "caps"
        create_run_buffer = GeometryRunBuffer

        def run(self, ctx, token):
            buf = ctx.geometry_buffer
            buf.open(store.project_dir / "working.json", run.run_id, "sha")
            buf.rpc_seconds = 1.0
            windows.append(len(ctx.selected_plan_fragment_refs))
            if len(windows) == 2:
                assert publishing.wait(5)
                measuring.set()
            for identity in ctx.selected_plan_fragment_refs:
                buf.rows[identity] = identity
            return []

    def publish(project_id, run_id, inputs, paths, refs, partial, previous, token, *, snapshot):
        if not published:
            publishing.set()
            assert measuring.wait(5)
            if failure:
                raise DFMError("publish_failed", "Injected failure")
        assert set(snapshot.rows) == refs
        published.append(len(refs))
        return inputs.plan_id, set(), paths

    monkeypatch.setattr(jobs, "_publish_window", publish)
    def measure():
        return jobs._measure(store.project_dir.name, run.run_id, Analyzer(), CancellationToken(), run)

    if failure:
        with pytest.raises(DFMError) as exc:
            measure()
        assert exc.value.code == "publish_failed"
        assert store.load_run("run").stage != "sealing"
    else:
        measure()
        assert windows == [1, 4, 1]
        assert published == [1, 5, 6]
        assert store.load_run("run").stage == "sealing"


def test_cancel_during_publication_stops_both_overlapping_windows(instance, monkeypatch):
    service, store, run = instance
    token = CancellationToken()
    publishing, cancelled = Event(), Event()
    windows, stages = [], []
    folder = store.project_dir / "runs" / run.run_id / "artifacts"
    folder.mkdir(parents=True, exist_ok=True)

    class Analyzer:
        key = "occt_cpp"
        version = "caps"
        create_run_buffer = GeometryRunBuffer

        def run(self, ctx, cancellation):
            ctx.geometry_buffer.open(folder / "geometric_results.json", run.run_id, "sha")
            ctx.geometry_buffer.rpc_seconds = 1.0
            windows.append(len(ctx.selected_plan_fragment_refs))
            if len(windows) == 2:
                assert publishing.wait(5)
                cancellation.cancel()
                cancelled.set()
            return []

    def read_findings(*args):
        stages.append("findings")
        publishing.set()
        assert cancelled.wait(5)
        return []

    monkeypatch.setattr(job_module, "materialize_evaluated_findings", read_findings)
    monkeypatch.setattr(service.jobs.evaluation_engine, "materialize",
                        lambda *args, **kwargs: stages.append("evaluation"))
    with pytest.raises(DFMError) as stopped:
        service.jobs._measure(store.project_dir.name, run.run_id, Analyzer(), token, run)
    assert stopped.value.code == "run_cancelled"
    assert windows == [1, 4]
    assert stages == ["findings"]
    saved = store.load_run(run.run_id)
    assert not saved.completed_fragment_refs and saved.stage != "sealing"


def test_buffer_scoped_to_input_run_and_directory(tmp_path):
    buffer = GeometryRunBuffer()
    path = tmp_path / "working.json"
    buffer.open(path, "run", "sha")
    for key in [(path, "other", "sha"), (path, "run", "new-sha"), (tmp_path / "b", "run", "sha")]:
        with pytest.raises(DFMError) as exc:
            buffer.open(*key)
        assert exc.value.code == "geometric_result_invalid"


def test_scan_references_are_scoped_immutable_and_follow_successful_writes(tmp_path):
    buffer = GeometryRunBuffer()
    buffer.open(tmp_path / "working.json", "run", "sha")
    scan = {"status": "ready", "values": [1, 2, 3]}
    first = tmp_path / "first.json"
    with pytest.raises(OSError):
        buffer.write_delta(tmp_path / "absent" / "missing.json", "A", scan, {})
    buffer.write_delta(first, "A", scan, {})
    original = first.read_bytes()
    assert json.loads(original)["model_scan"] == scan
    buffer.write_delta(tmp_path / "second.json", "A", dict(scan), {})
    second = json.loads((tmp_path / "second.json").read_bytes())
    assert second == {"snapshot_id": "A", "model_scan_ref": "first.json"}
    buffer.write_delta(tmp_path / "other.json", "B", scan, {})
    assert json.loads((tmp_path / "other.json").read_bytes())["model_scan"] == scan
    changed = {"status": "deferred"}
    buffer.write_delta(tmp_path / "changed.json", "A", changed, {})
    assert json.loads((tmp_path / "changed.json").read_bytes())["model_scan"] == changed
    assert first.read_bytes() == original
