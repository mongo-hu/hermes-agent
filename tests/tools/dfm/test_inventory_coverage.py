"""Recognition gaps are unevaluated coverage, not unanswered business questions."""
from dataclasses import replace
import json

import pytest

from tests.tools.dfm.test_comparison_operand_groups import GIDS, capabilities, measured, publication
from tests.tools.dfm.test_service import STEP_PAYLOAD, confirm_step_facts, service
from tools.dfm.contracts import ArtifactRecord, Capability, CapabilityStatus, FeatureRecord, PlanRecord
from tools.dfm.evaluation import EvaluationEngine
from tools.dfm.processes.occt_injection import geometry_binding_index
from tools.dfm.reporting.result_assembler import materialize_result_reports
from tools.dfm.runtime.geometric_batches import next_geometric_batch


def setup_project(service, monkeypatch, status, *, all_unavailable=False):
    dfm, temp = service
    dfm.config = replace(dfm.config, report_enabled=False)  # Legacy publication without a risk catalog.
    dfm.ontology_store.install_package(publication())
    declarations = capabilities()
    for gid, row in declarations.items():
        row['requires_annotations'] = []
        row['requires_complete_inventory'] = ['isolated'] if all_unavailable or gid == GIDS['outer'] else []
    capability = {'contract_version': 'dfm.geometry/v2', 'engine_version': 'fixture',
                  'schema_bundle_version': 'fixture', 'dependency_fingerprint': 'f' * 64,
                  'geometrics': [{'geometric_id': gid, 'support_status': 'supported', **row}
                                 for gid, row in declarations.items()]}

    class AvailableAnalyzer:
        key, version, supported_inputs = 'occt_cpp', 'test', ('step',)

        @staticmethod
        def capability(_context):
            return Capability('occt_cpp', CapabilityStatus.AVAILABLE, 'test')

    dfm.registry.register(AvailableAnalyzer())
    dfm.occt_geometry_capability = capability
    dfm.ontology_store.configure_geometric_bindings(geometry_binding_index(capability))
    monkeypatch.setattr(dfm, '_ensure_occt_geometry_capability', lambda _project: capability)
    project_id = dfm.project('create', name='Partial recognition')['project_id']
    source = temp / 'partial.step'
    source.write_bytes(STEP_PAYLOAD)
    dfm.project('add_input', project_id=project_id, path=str(source))
    confirm_step_facts(dfm, project_id)
    dfm.analysis('discover', project_id=project_id)
    store = dfm._store(project_id)
    manifest = store.load()
    coverage = [] if status is None else [
            {'feature_kind': 'isolated', 'context': {}, 'status': status,
             'unresolved_geometry_ref': None if status == 'complete' else {'kind': 'body', 'index': 1}}]
    feature = FeatureRecord('feature-main-wall-1', 'main_wall', [], 1.0,
                            input_sha256=manifest.inputs[0].sha256, status='confirmed')
    manifest = replace(manifest, features=[feature], review_groups=[], regions=[],
        capabilities={**manifest.capabilities, 'geometry_discovery': {
            'geometry_capability': capability, 'inputs': {manifest.inputs[0].sha256: {
                'worker_snapshot_id': 'snapshot.catalog', 'coverage': coverage,
            }},
        }})
    manifest, snapshot = dfm.discovery._freeze_snapshot(manifest, {})
    manifest = replace(manifest, capabilities={**manifest.capabilities,
        'discovery_review': {'status': 'confirmed', 'snapshot_id': snapshot.snapshot_id}})
    groups = [replace(row, status='confirmed') for row in dfm._structure_review_groups(manifest, snapshot)]
    store.update(lambda _current: replace(manifest, review_groups=groups))
    return dfm, project_id


@pytest.mark.parametrize('status', ['partial', None, 'complete'])
def test_unavailable_inventory_does_not_park_other_metrics_and_never_passes_missing_check(service, monkeypatch, status):
    dfm, project_id = setup_project(service, monkeypatch, status)
    result = dfm.analysis('plan', project_id=project_id, analyzer_key='occt_cpp')
    plan = PlanRecord.from_dict(result['plan'])
    assert plan.status == 'ready'
    assert {fragment.status for fragment in plan.plan_fragments} == ({'ready'} if status == 'complete' else {'ready', 'unavailable'})
    requested = {gid for fragment in plan.plan_fragments if fragment.status == 'ready' for item in fragment.items for gid in item.geometric_ids}
    assert (GIDS['outer'] in requested) == (status == 'complete')
    assert GIDS['inner'] in requested and GIDS['reference'] in requested
    assert not plan.pending_inputs
    assert len(plan.coverage_gaps) == (0 if status == 'complete' else 1)
    rows = measured(2 if status == 'complete' else None, .1, 2)
    rows = [replace(row, provenance={'plan_fragment_ref': next(fragment.fragment_id
             for fragment in plan.plan_fragments if any(row.geometric_id in item.geometric_ids for item in fragment.items))}) for row in rows]
    evaluated, provenance = EvaluationEngine().evaluate(rows, plan)
    assert {row.rule_id: row.outcome for row in evaluated} == {
        'R_outer': 'pass' if status == 'complete' else 'indeterminate', 'R_inner': 'fail',
    }
    project = dfm.workspace.project_dir(project_id)
    run_id = 'coverage-test'
    (project / 'runs' / run_id / 'artifacts').mkdir(parents=True)
    artifacts = []
    for kind, data in {
        'geometric_results': {'input_sha256': 'a' * 64, 'results': [row.to_dict() for row in rows]},
        'evaluations': {'evaluations': [row.to_dict() for row in evaluated], 'provenance': provenance},
    }.items():
        path = project / (kind + '.json')
        path.write_text(json.dumps(data), encoding='utf-8')
        artifacts.append(ArtifactRecord(kind, kind, path.name, 'application/json', 'now'))
    manifest_artifact = dfm.jobs._materialize_result_manifest(project, run_id, plan, artifacts)
    artifacts.append(manifest_artifact)
    pinned = json.loads((project / manifest_artifact.relative_path).read_text(encoding='utf-8'))
    assert set(pinned['rule_refs']) == {'R_outer', 'R_inner'}
    reports = materialize_result_reports(project, run_id, plan, artifacts)
    report = json.loads((project / next(row.relative_path for row in reports if row.kind == 'report_json')).read_text(encoding='utf-8'))
    assert report['stats']['indeterminate_count'] == (0 if status == 'complete' else 1)
    assert {issue['metric']['rule_id'] for issue in report['issues']} == {'R_inner'}
    if status != 'complete':
        gap = report['analysis_coverage']['coverage_gaps'][0]
        assert gap['reason'] == 'incomplete_inventory'
        assert gap['feature_refs'] == ['feature-main-wall-1']
        assert gap['rule_binding_refs'] == [next(row.binding_id for row in plan.rule_bindings if row.rule_id == 'R_outer')]
        assert report['analysis_coverage']['status'] == 'partial'
        assert {row['status'] for row in report['analysis_coverage']['incomplete_fragments']} == {'unavailable'}
        batch = next_geometric_batch(plan, set())
        assert batch and batch.completes_snapshot_phase(plan, set())
        assert all(GIDS['outer'] not in item['geometric_ids'] for item in batch.items())


def test_unavailable_operand_cannot_consume_a_cached_or_forged_measurement(service, monkeypatch):
    dfm, project_id = setup_project(service, monkeypatch, 'partial')
    plan = PlanRecord.from_dict(dfm.analysis('plan', project_id=project_id, analyzer_key='occt_cpp')['plan'])
    rows = measured(20, .1, 2)
    rows = [replace(row, provenance={'plan_fragment_ref': next(fragment.fragment_id
             for fragment in plan.plan_fragments if any(row.geometric_id in item.geometric_ids for item in fragment.items))}) for row in rows]
    evaluated, _ = EvaluationEngine().evaluate(rows, plan)
    assert {row.rule_id: row.outcome for row in evaluated} == {'R_outer': 'indeterminate', 'R_inner': 'fail'}


def test_new_complete_inventory_replaces_unavailable_fragment_without_rewriting_history(service, monkeypatch):
    dfm, project_id = setup_project(service, monkeypatch, 'partial')
    first = PlanRecord.from_dict(dfm.analysis('plan', project_id=project_id, analyzer_key='occt_cpp')['plan'])
    unavailable = next(fragment for fragment in first.plan_fragments if fragment.status == 'unavailable')
    store = dfm._store(project_id)
    manifest = store.load()
    geometry = dict(manifest.capabilities['geometry_discovery'])
    inputs = {key: dict(value) for key, value in geometry['inputs'].items()}
    inputs[manifest.inputs[0].sha256]['coverage'] = [{'feature_kind': 'isolated', 'context': {}, 'status': 'complete', 'unresolved_geometry_ref': None}]
    geometry['inputs'] = inputs
    manifest = replace(manifest, capabilities={**manifest.capabilities, 'geometry_discovery': geometry})
    manifest, snapshot = dfm.discovery._freeze_snapshot(manifest, {})
    store.update(lambda _current: replace(manifest, capabilities={**manifest.capabilities,
        'discovery_review': {'status': 'confirmed', 'snapshot_id': snapshot.snapshot_id}}))
    updated = PlanRecord.from_dict(dfm.analysis('plan', project_id=project_id, analyzer_key='occt_cpp', base_plan_id=first.plan_id)['plan'])
    assert not updated.coverage_gaps
    assert {fragment.status for fragment in updated.active_plan_fragments()} == {'ready'}
    replacement = next(fragment for fragment in updated.plan_fragments if fragment.supersedes == unavailable.fragment_id)
    assert replacement.status == 'ready'
    assert next(fragment for fragment in updated.plan_fragments if fragment.fragment_id == unavailable.fragment_id).status == 'unavailable'


@pytest.mark.parametrize('status', ['partial', None])
def test_no_executable_metric_returns_explicit_unevaluated_coverage(service, monkeypatch, status):
    dfm, project_id = setup_project(service, monkeypatch, status, all_unavailable=True)
    result = dfm.analysis('plan', project_id=project_id, analyzer_key='occt_cpp')
    assert result['status'] == 'unsupported_checks'
    assert result['reason_code'] == 'recognition_coverage_incomplete'
    assert not result['requires_user_response'] and result['next_action'] == 'complete'
    assert 'plan' not in result
    assert all(plan.phase == 'discovery' for plan in dfm._store(project_id).load().plans)
