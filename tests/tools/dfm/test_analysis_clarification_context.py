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


def test_context_reads_current_form_repeatedly_without_manifest_or_journal_changes(pending_form, monkeypatch):
    dfm, project_id, manifest, _ = pending_form
    directory = dfm._store(project_id).project_dir
    before = file_hashes(directory)
    original_load = ManifestStore.load
    reads = []

    def load(store):
        reads.append(store.project_dir)
        return original_load(store)

    monkeypatch.setattr(ManifestStore, "load", load)
    first = dfm.analysis_clarification_context(project_id)
    second = dfm.analysis_clarification_context(project_id)
    assert first == second
    assert first["snapshot_id"] == manifest.discovery_snapshots[-1].snapshot_id
    assert first["revision"] == manifest.revision
    assert first["items"][0]["fact_name"] == "material"
    assert len(reads) == 6  # Initial identity, one metadata batch, final review identity per read.
    assert file_hashes(directory) == before
    second["items"].clear()
    assert first["items"]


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
