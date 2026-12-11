"""Refreshing a pending form reads current evidence without a status write."""
from dataclasses import replace
import hashlib

import pytest

from tests.tools.dfm.test_service import service
from tools.dfm.contracts import ClarificationRecord
from tools.dfm.errors import DFMError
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
