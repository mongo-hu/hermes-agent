"""Run-only commits retain full recovery semantics without visiting CAD state."""
from copy import deepcopy
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from tools.dfm.contracts import FeatureRecord, RunRecord, RunStatus
from tools.dfm.errors import DFMError, ManifestCommitError
from tools.dfm.project import journal
from tools.dfm.project import manifest as storage
from tools.dfm.project.manifest import ManifestStore
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.project.review_barrier import require_saved_review


@pytest.fixture
def run_store(tmp_path):
    workspace = DFMWorkspace(tmp_path / 'dfm')
    project = workspace.create_project('run transactions')
    store = ManifestStore(workspace.project_dir(project.project_id))
    runs = [RunRecord(key, 'occt_cpp', 'v2', RunStatus.RUNNING, 'before', 'before',
                     plan_snapshot={'payload': {'values': [1, 2]}}) for key in ('first', 'second')]
    store.update(lambda current: replace(current, runs=runs,
        features=[FeatureRecord('wall', 'main_wall', [], 1., properties={'nested': {'faces': [1, 2, 3]}})]))
    return store


def cold_load(store):
    with storage._LOCKS_GUARD:
        storage._STATES.pop(store.path, None)
    return ManifestStore(store.project_dir).load()


def test_run_commit_does_not_copy_or_serialize_cad_and_replays_with_other_runs(run_store, monkeypatch):
    store = run_store
    before = store.load()
    def forbidden(*args):
        raise AssertionError('CAD state visited for a Run commit')
    with monkeypatch.context() as patch:
        patch.setattr(FeatureRecord, '__deepcopy__', forbidden, raising=False)
        patch.setattr(FeatureRecord, 'to_dict', forbidden)
        selected = store.update_run('second', lambda run: replace(run, stage='computing',
            completed_fragment_refs=['fragment'], updated_at='after'), expected_revision=before.revision)
    restored = cold_load(store)
    assert restored.revision == before.revision + 1
    assert restored.features == before.features
    assert restored.runs == [before.runs[0], selected]
    assert restored.inputs == before.inputs and restored.plans == before.plans
    event = json.loads(store.journal_path.read_bytes().splitlines()[-1])
    assert set(event['changes']['changes']) <= {'revision', 'updated_at', 'runs'}
    changes = event['changes']['changes']['runs']
    assert changes['remove'] == [] and 'order' not in changes


def test_run_transform_and_returned_values_cannot_mutate_committed_cache(run_store):
    store = run_store
    def transform(run):
        run.plan_snapshot['payload']['values'].append(3)
        return replace(run, stage='updated')
    selected = store.update_run('second', transform)
    selected.plan_snapshot['payload']['values'].append('outside mutation')
    saved = store.load_run('second')
    assert saved.plan_snapshot['payload']['values'] == [1, 2, 3]
    assert store.load_run('first').plan_snapshot['payload']['values'] == [1, 2]
    assert cold_load(store).runs[1] == saved


@pytest.mark.parametrize('failure', ['revision', 'identity', 'missing'])
def test_invalid_run_commit_keeps_revision_and_data(run_store, failure):
    store = run_store
    before = store.load()
    with pytest.raises(DFMError):
        store.update_run('absent' if failure == 'missing' else 'second',
            lambda run: replace(run, run_id='other') if failure == 'identity' else run,
            expected_revision=before.revision - 1 if failure == 'revision' else None)
    assert store.load() == before


def test_failed_append_never_publishes_mutated_run(run_store, monkeypatch):
    store = run_store
    before = store.load()
    def fail(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr(journal, 'append', fail)
    def transform(run):
        run.plan_snapshot['payload']['values'].append(99)
        return replace(run, stage='not committed')
    with pytest.raises(ManifestCommitError):
        store.update_run('second', transform)
    assert store.load() == before
    assert cold_load(store) == before


def test_missing_project_is_a_structured_manifest_error(tmp_path):
    with pytest.raises(DFMError) as error:
        ManifestStore(tmp_path / 'missing').update_run('second', lambda run: run)
    assert error.value.code == 'manifest_invalid'


def test_external_delta_is_observed_before_run_commit(run_store):
    store = run_store
    before = store.load().to_dict()
    external = deepcopy(before)
    external.update(name='external edit', revision=before['revision'] + 1)
    journal.append(store.journal_path, journal.encode(before, external), store.journal_path.stat().st_size)
    store.update_run('second', lambda run: replace(run, stage='next'))
    restored = cold_load(store)
    assert restored.name == 'external edit'
    assert restored.revision == before['revision'] + 2
    assert restored.runs[1].stage == 'next'
    assert restored.features == storage.ProjectManifest.from_dict(before).features


def test_checkpoint_failure_after_durable_run_commit_still_recovers(run_store, monkeypatch):
    store = run_store
    before = store.load()
    monkeypatch.setattr(storage, '_CHECKPOINT_COMMITS', 1)
    def fail(*args):
        raise OSError('checkpoint unavailable')
    monkeypatch.setattr(store, '_checkpoint_unlocked', fail)
    selected = store.update_run('second', lambda run: replace(run, stage='durable'))
    restored = cold_load(store)
    assert restored.revision == before.revision + 1
    assert restored.runs[1] == selected
    assert restored.features == before.features


def test_regular_and_run_updates_serialize_without_lost_collections(run_store):
    store = run_store
    before = store.load()
    def regular():
        for i in range(8):
            store.update(lambda current: replace(current, name=f'edit {i}'))
    def runs():
        for i in range(8):
            ManifestStore(store.project_dir).update_run('second', lambda run: replace(run, stage=f'batch {i}'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(regular), pool.submit(runs)]
        for future in futures: future.result()
    restored = cold_load(store)
    assert restored.revision == before.revision + 16
    assert restored.name == 'edit 7' and restored.runs[1].stage == 'batch 7'
    assert restored.features == before.features and restored.runs[0] == before.runs[0]


def test_execution_view_is_detached_and_omits_historical_geometry(run_store, monkeypatch):
    store = run_store
    before = store.load()
    with monkeypatch.context() as patch:
        patch.setattr(storage, '_cached', lambda *args: pytest.fail('copied the full committed state'))
        patch.setattr(store, 'load', lambda: pytest.fail('loaded the full project'))
        view = store.load_execution_context('second')
    assert view.features == before.features and view.inputs == before.inputs
    assert view.runs == [before.runs[1]]
    assert not hasattr(view, 'discovery_snapshots') and not hasattr(view, 'to_dict')
    view.features[0].properties['nested']['faces'].append(999)
    view.runs[0].plan_snapshot['payload']['values'].append(999)
    assert store.load() == before
    cold_load(store)
    assert store.load_execution_context('second').features == before.features


@pytest.mark.parametrize('mode', ['ready', 'failed', 'pending'])
def test_execution_view_preserves_the_review_save_barrier(run_store, mode):
    store = run_store
    failure = {'message': 'save failed', 'reason': 'geometry_session_lost'}
    store.update(lambda current: replace(current,
        capabilities={'large_geometry_diagnostics': {'not_needed': [1, 2, 3]},
                      **({'review_save_failure': failure} if mode == 'failed' else {})},
        geometry_edits=[{'edit_id': 'edit', 'status': 'pending' if mode == 'pending' else 'applied',
                         'geometry_payload': {'not_needed': [1, 2, 3]}}]))
    full = store.load()
    view = store.load_execution_context('second')
    assert 'large_geometry_diagnostics' not in view.capabilities
    assert 'geometry_payload' not in view.geometry_edits[0]
    def barrier(value):
        try:
            require_saved_review(value)
        except DFMError as error:
            return error.code, error.details
        return None
    assert barrier(view) == barrier(full)
