"""Refreshing a pending form reads current evidence without a status write."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from types import SimpleNamespace

import pytest

from tests.tools.dfm.test_service import service
from tools.dfm.contracts import ClarificationRecord, FactRecord, FeatureRecord, InputRecord
from tools.dfm.errors import DFMError
from tools.dfm.project import manifest as storage
from tools.dfm.project.manifest import ManifestStore


@pytest.fixture
def pending_form(service, monkeypatch):
    dfm, _ = service
    project_id = dfm.project("create", name="Refresh form")['project_id']
    manifest = dfm._store(project_id).update(lambda current: dfm.discovery._freeze_snapshot(
        replace(current, process="injection"), {},
    )[0])
    pending = [ClarificationRecord("clarification_material", "Material?", "pending")]
    monkeypatch.setattr(dfm, "_open_clarifications", lambda _manifest, phase: pending if phase == "analysis" else [])
    monkeypatch.setattr(dfm, "project", lambda *_a, **_k: pytest.fail("Refresh must not call project(status)"))
    return dfm, project_id, manifest, pending


def file_hashes(directory):
    return {str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*") if path.is_file()}


@pytest.fixture
def read_context(pending_form, monkeypatch):
    dfm, project_id, _manifest, _pending = pending_form
    directory = dfm._store(project_id).project_dir
    original_load = ManifestStore.load
    original_metadata = dfm.clarification_metadata_batch
    reads = []
    metadata_batches = []

    def load(store):
        reads.append(store.project_dir)
        return original_load(store)

    def metadata(project, fact_names):
        metadata_batches.append((project, list(fact_names)))
        return original_metadata(project, fact_names)

    monkeypatch.setattr(ManifestStore, "load", load)
    monkeypatch.setattr(dfm, "clarification_metadata_batch", metadata)

    def read():
        before = file_hashes(directory)
        reads_before = len(reads)
        batches_before = len(metadata_batches)
        context = dfm.analysis_clarification_context(project_id)
        assert metadata_batches[batches_before:] == [(project_id, ["material"])]
        # Review-state cache hits may skip a load; never regress to per-item reads.
        assert 1 <= len(reads) - reads_before <= 3
        assert file_hashes(directory) == before
        return context

    return read


def test_context_reads_current_form_repeatedly_without_manifest_or_journal_changes(pending_form, read_context):
    _dfm, _project_id, manifest, _pending = pending_form
    first = read_context()
    second = read_context()
    assert first == second
    assert first is not second
    assert first["snapshot_id"] == manifest.discovery_snapshots[-1].snapshot_id
    assert first["revision"] == manifest.revision
    assert first["items"][0]["fact_name"] == "material"
    second["items"].clear()
    assert first["items"]
    assert read_context() == first


def test_context_observes_new_revision_without_writing_during_refresh(pending_form, read_context):
    dfm, project_id, manifest, _pending = pending_form
    first = read_context()
    updated = dfm._store(project_id).update(
        lambda current: replace(current, name="Refresh form after edit"),
        expected_revision=manifest.revision,
    )

    refreshed = read_context()
    assert updated.revision > manifest.revision
    assert refreshed["revision"] == updated.revision
    assert refreshed["snapshot_id"] == updated.discovery_snapshots[-1].snapshot_id
    assert refreshed["items"] == first["items"]
    assert first["revision"] == manifest.revision


@pytest.mark.parametrize("change", ["revision", "snapshot"])
def test_context_rejects_mixed_revisions(pending_form, monkeypatch, change):
    dfm, project_id, manifest, _ = pending_form
    state = {"revision": manifest.revision, "snapshot_id": manifest.discovery_snapshots[-1].snapshot_id}
    state["revision" if change == "revision" else "snapshot_id"] = manifest.revision + 1 if change == "revision" else "snapshot-other"
    monkeypatch.setattr(dfm, "review_state", lambda _project: state)
    before = file_hashes(dfm._store(project_id).project_dir)
    with pytest.raises(DFMError) as caught:
        dfm.analysis_clarification_context(project_id)
    assert caught.value.code == "manifest_conflict"
    assert file_hashes(dfm._store(project_id).project_dir) == before


@pytest.mark.parametrize("reason", ["startup", "no_snapshot", "no_questions"])
def test_context_does_not_invent_an_analysis_batch(pending_form, monkeypatch, reason):
    dfm, project_id, _manifest, pending = pending_form
    if reason == "startup":
        monkeypatch.setattr(dfm, "_open_clarifications", lambda *_a, **_k: pending)
    elif reason == "no_snapshot":
        monkeypatch.setattr(dfm, "_latest_discovery_snapshot", lambda _manifest: None)
    else:
        pending.clear()
    assert dfm.analysis_clarification_context(project_id) is None


@pytest.fixture
def answered_project(service):
    dfm, _ = service
    pid = dfm.project("create", name="Answered")["project_id"]
    store = dfm._store(pid)
    facts = [FactRecord(name, name, value, "user", "confirmed") for name, value in (
        ("process", "injection"), ("model_units", "mm"), ("pull_dir", "+Z"),
        ("material", {"values": ["ABS"]}),
    )]
    facts.append(FactRecord("fill", "mat_additive_fill", "A", "user", "confirmed", check_id="C"))
    feature = FeatureRecord("f", "rib", [], 1.0, input_sha256="digest", properties={
        "parts": {"faces": [1]}, "geometry_refs": [{"index": 1}], "region_review": "user_confirmed",
        "diagnostics": {"skip_copy": True},
    })
    metadata = {"annotations": [{"id": "annotation"}], "relationships": [{"from_ref": "excluded"}],
                "coverage": [{"kind": "rib"}], "forming_scopes": [{"id": "scope"}]}
    current = replace(store.load(), input_mode="step", process="injection", facts=facts,
                      inputs=[InputRecord("i", "step", "x", "x", 5, "digest", "now")],
                      features=[feature], capabilities={
                          "geometry_discovery": {"inputs": {"digest": metadata}},
                          "feature_exclusions": {"digest": {"excluded": {}}},
                          "history": {"skip_copy": True},
                      })
    current, first = dfm.discovery._freeze_snapshot(current, {"provider": "v1"})
    other = replace(first, snapshot_id="other", content_sha256="stale",
                    annotations=[{"skip_copy": True}])
    store.save(replace(current, discovery_snapshots=[first, other]))
    return dfm, pid, store, first


def test_private_form_input_matches_discovery_and_keeps_cache_isolated(answered_project):
    dfm, _, store, first = answered_project
    full = store.load()
    view = store._load_clarification_input()
    assert dfm.discovery.current_snapshot(full).snapshot_id == first.snapshot_id
    assert dfm.discovery.current_snapshot(view).snapshot_id == first.snapshot_id
    view.discovery_snapshots[0].provider_versions.clear()
    view.features[0].properties["parts"]["faces"].append(2)
    view.capabilities["geometry_discovery"]["inputs"]["digest"]["annotations"].clear()
    view.facts[3].value["values"].clear()
    assert store.load() == full


@pytest.mark.parametrize("field", ["geometry_refs", "parts", "coverage", "forming_scopes", "exclusions"])
def test_form_rejects_stale_discovery_after_identity_edit(answered_project, field):
    dfm, pid, store, _ = answered_project
    full = store.load()
    if field in {"geometry_refs", "parts"}:
        full.features[0].properties[field].clear()
    elif field == "exclusions":
        full.capabilities["feature_exclusions"].clear()
    else:
        full.capabilities["geometry_discovery"]["inputs"]["digest"][field].clear()
    store.save(full)
    assert dfm.discovery.current_snapshot(full) is None
    assert dfm.discovery.current_snapshot(store._load_clarification_input()) is None
    assert dfm.analysis_clarification_context(pid) is None


def test_answered_form_drops_history_and_runs_ontology_outside_lock(answered_project, monkeypatch):
    dfm, pid, store, _ = answered_project
    before = store.load()
    files = file_hashes(store.project_dir)
    copy_record = storage._copy_record
    calls = []

    def guarded_copy(value, memo):
        if isinstance(value, dict) and value.get("skip_copy") is True:
            pytest.fail("Copied unrelated history while refreshing the form")
        return copy_record(value, memo)

    def try_lock():
        if not store._lock.acquire(blocking=False):
            return False
        store._lock.release()
        return True

    def choices(process, name, check, values):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(try_lock).result(timeout=5)
        calls.append((process, name, check))
        values["material"]["values"].clear()
        return ("A", "B")

    requirement = SimpleNamespace(name="mat_additive_fill", phase="analysis",
                                  impact_scope="检查项级", check_ids=["C"])
    adapter = SimpleNamespace(key="injection", fact_requirements=lambda: [requirement])
    ontology = SimpleNamespace(
        geometric_scope_specs=lambda process: [{"feature_kind": "rib", "check_id": "C"}],
        fact_check_choices=choices,
    )
    monkeypatch.setattr(dfm, "process_registry", SimpleNamespace(get=lambda key: adapter))
    monkeypatch.setattr(dfm, "_analysis_ontology", lambda manifest: ontology)
    with monkeypatch.context() as scoped:
        scoped.setattr(storage, "_copy_record", guarded_copy)
        assert dfm.analysis_clarification_context(pid) is None
    assert calls == [("injection", "mat_additive_fill", "C")]
    assert store.load() == before
    assert file_hashes(store.project_dir) == files


def test_form_replays_cold_journal_and_custom_discovery_receives_full_copy(answered_project, monkeypatch):
    dfm, pid, store, _ = answered_project
    saved = store.update(lambda current: replace(current, name="after update"))
    with storage._LOCKS_GUARD:
        storage._STATES.pop(store.path, None)
    cold = store._load_clarification_input()
    assert cold.revision == saved.revision and cold.name == "after update"
    cold.facts[3].value["values"].clear()
    assert store.load() == saved
    seen = []

    def custom_snapshot(current):
        seen.append(current.capabilities.pop("history"))
        return None

    monkeypatch.setattr(dfm, "discovery", SimpleNamespace(current_snapshot=custom_snapshot))
    assert dfm.analysis_clarification_context(pid) is None
    assert seen == [{"skip_copy": True}]
    assert store.load() == saved


def test_context_detects_real_interleaved_commit_during_metadata(pending_form, monkeypatch):
    dfm, pid, original, _ = pending_form
    metadata = dfm.clarification_metadata_batch

    def after_commit(project, names):
        result = metadata(project, names)
        dfm._store(project).update(lambda cur: replace(cur, name="concurrent edit"),
                                    expected_revision=original.revision)
        return result

    monkeypatch.setattr(dfm, "clarification_metadata_batch", after_commit)
    with pytest.raises(DFMError) as caught:
        dfm.analysis_clarification_context(pid)
    assert caught.value.code == "manifest_conflict"


@pytest.mark.parametrize("blocked", ["review_save_pending", "review_save_failed"])
def test_batch_validation_keeps_the_review_barrier(pending_form, blocked):
    dfm, pid, original, _ = pending_form
    store = dfm._store(pid)
    failure = {"review_save_failure": {"message": "retry save"}} if blocked == "review_save_failed" else {}
    saved = store.update(lambda current: replace(
        current, capabilities={**current.capabilities, **failure},
        geometry_edits=[{"edit_id": "unfinished", "status": "pending"}]))
    with pytest.raises(DFMError) as caught:
        dfm.confirm_clarification_batch(
            pid, [{"fact_name": "material", "value": "ABS"}],
            expected_snapshot_id=original.discovery_snapshots[-1].snapshot_id, expected_revision=saved.revision)
    assert caught.value.code == blocked
    assert store.load() == saved


def test_batch_validation_checks_fresh_revision_and_commits_full_state(pending_form, monkeypatch):
    dfm, pid, initial, _ = pending_form
    store = dfm._store(pid)
    saved = store.update(lambda current: replace(
        current, capabilities={**current.capabilities, "history": {"keep": [1, 2]}}))
    monkeypatch.setattr(dfm, "clarification_choices", lambda *_: ("ABS",))

    def submit(rev):
        return dfm.confirm_clarification_batch(
            pid, [{"fact_name": "material", "value": "ABS"}],
            expected_snapshot_id=initial.discovery_snapshots[-1].snapshot_id, expected_revision=rev)

    with pytest.raises(DFMError) as caught:
        submit(initial.revision)
    assert caught.value.code == "manifest_conflict"
    assert store.load() == saved
    assert submit(saved.revision)["revision"] == saved.revision + 1
    updated = store.load()
    assert updated.capabilities == saved.capabilities
    assert updated.discovery_snapshots == saved.discovery_snapshots
    assert updated.facts[-1].value == "ABS"
