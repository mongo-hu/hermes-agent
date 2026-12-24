"""Matching caches live for one frozen evaluation, never across result updates."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace

import pytest

from tests.tools.dfm.test_comparison_operand_groups import compile_publication, measured, publication
from tests.tools.dfm.test_catalog_alignment import plan
from tools.dfm.analyzers.occt import GeometryPublication
from tools.dfm.contracts import PlanRecord
from tools.dfm.errors import DFMError
from tools.dfm.evaluation import EvaluationEngine
from tools.dfm.evaluation import cases, engine


@pytest.mark.parametrize('deferred', [False, True])
@pytest.mark.parametrize('unavailable', [False, True])
def test_cached_evaluation_equals_uncached_with_instances_and_coverage(monkeypatch, deferred, unavailable):
    _, compiled = compile_publication(publication(deferred=deferred))
    pinned = plan(compiled)
    if unavailable:
        pinned = replace(pinned, plan_fragments=[replace(f, status='unavailable') for f in pinned.plan_fragments])
    rows = [replace(row, result_id=f'{row.result_id}.{instance}',
                    quality={**row.quality, 'measurement_instance_id': instance})
            for instance in ('a', 'b') for row in measured(classified=deferred)]
    expected = EvaluationEngine().evaluate(rows, pinned)
    monkeypatch.setattr(engine, 'evaluation_scope', nullcontext)
    assert EvaluationEngine().evaluate(rows, pinned) == expected


def test_new_evaluation_observes_updated_values_and_coverage():
    _, compiled = compile_publication(publication())
    pinned = plan(compiled)
    first, _ = EvaluationEngine().evaluate(measured(2, .1), pinned)
    second, _ = EvaluationEngine().evaluate(measured(.1, 2), pinned)
    assert [row.outcome for row in first] != [row.outcome for row in second]
    unavailable = replace(pinned, plan_fragments=[replace(f, status='unavailable') for f in pinned.plan_fragments])
    assert {row.outcome for row in EvaluationEngine().evaluate(measured(), unavailable)[0]} == {'indeterminate'}
    assert cases._EVALUATION_CACHE.get() is None


def test_nested_failed_and_parallel_scopes_do_not_share_cache():
    with cases.evaluation_scope():
        outer = cases._EVALUATION_CACHE.get()
        outer['marker'] = 'outer'
        with pytest.raises(ValueError), cases.evaluation_scope():
            cases._EVALUATION_CACHE.get()['marker'] = 'inner'
            raise ValueError('failed evaluation')
        assert cases._EVALUATION_CACHE.get() is outer
        def worker(marker):
            with cases.evaluation_scope():
                cache = cases._EVALUATION_CACHE.get()
                cache['marker'] = marker
                return cache is not outer, cache['marker']
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(worker, ['a', 'b'])) == [(True, 'a'), (True, 'b')]
        assert outer['marker'] == 'outer'
    assert cases._EVALUATION_CACHE.get() is None


def test_repeated_instance_matching_scans_fragments_once(monkeypatch):
    _, compiled = compile_publication(publication())
    pinned = plan(compiled)
    rows = [replace(row, result_id=f'{row.result_id}.{instance}',
                    quality={'measurement_instance_id': str(instance)})
            for instance in range(10) for row in measured()]
    original = PlanRecord.active_plan_fragments
    calls = []
    def track(self, *args, **kwargs):
        calls.append(self.plan_id)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(PlanRecord, 'active_plan_fragments', track)
    result, _ = EvaluationEngine().evaluate(rows, pinned)
    assert len(result) == 20
    assert calls == [pinned.plan_id]


@pytest.mark.parametrize("deferred", [False, True])
def test_partial_evaluation_keeps_group_selection_and_invalidates_changes(monkeypatch, deferred):
    _, compiled = compile_publication(publication(deferred=deferred))
    pinned = plan(compiled)
    evaluator = EvaluationEngine()
    cache = engine.PartialEvaluations()
    rows = [replace(row, result_id=f"{row.result_id}.{instance}",
                    quality={**row.quality, "measurement_instance_id": instance})
            for instance in ("a", "b") for row in measured(classified=deferred)]
    calls = []
    original = evaluator._evaluate
    def track(inputs, group):
        calls.append(group.rule_bindings[0].binding_id)
        return original(inputs, group)
    monkeypatch.setattr(evaluator, "_evaluate", track)
    def check(inputs, current=pinned):
        calls.clear()
        assert cache.evaluate(evaluator, inputs, current) == EvaluationEngine().evaluate(inputs, current)
    check(rows)
    assert calls
    check(rows + [replace(rows[0], result_id="unrelated", geometric_id="G_UNRELATED")])
    assert not calls
    check([replace(rows[0], value=9.5), *rows[1:]])
    assert calls
    check(rows[:len(rows)//2])
    assert calls
    check(rows)
    assert calls
    check(rows, replace(pinned, plan_fragments=[replace(f, status="unavailable") for f in pinned.plan_fragments]))
    assert calls


def test_feature_lookup_keeps_context_provenance_and_unscoped_series():
    _, compiled = compile_publication(publication())
    pinned = plan(compiled)
    binding = pinned.rule_bindings[0]
    operand = binding.measurement_operands()[0]
    source = next(r for r in measured() if r.geometric_id == operand.geometric_id)
    feature = source.feature_id
    first = pinned.plan_fragments[0]
    second = replace(first, fragment_id="second", items=[replace(first.items[0], feature_id="other")])
    context = {"draw_direction": [0, 0, 2]}
    cross = replace(first, fragment_id="cross", items=[replace(first.items[0], context=context)])
    pinned = replace(pinned, plan_fragments=[first, second, cross])
    rows = [
        replace(source, result_id="own"),
        replace(source, result_id="other", feature_id="other", provenance={"plan_fragment_ref": "second"}),
        replace(source, result_id="different", context=context, provenance={"plan_fragment_ref": "cross"}),
        replace(source, result_id="stale", provenance={"plan_fragment_ref": "removed"}),
    ]

    def matching(features, target=None):
        request = replace(operand, feature_refs=features, context=target or {})
        return [r.result_id for r in cases.geometric_operand_matches(rows, pinned, binding, request)]

    with cases.evaluation_scope():
        assert matching([feature]) == ["own"]
        assert matching(["other"]) == ["other"]
        assert matching([]) == ["other", "own"]
        assert matching([feature, "other"]) == []
        assert matching([feature], {"draw_direction": [0, 0, 1]}) == ["different"]


def test_frozen_publication_matches_cold_evaluation_and_rejects_modified_table(tmp_path, monkeypatch):
    _, compiled = compile_publication(publication(deferred=True))
    pinned = plan(compiled)
    rows = tuple(measured(classified=True))
    run_id = "run_eval"
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    snapshot = GeometryPublication(run_id, rows[0].input_sha256, rows, {}, {}, {})
    artifact = snapshot.write(tmp_path)
    evaluator = EvaluationEngine()
    reads = []
    original = engine.read_result_document

    def track(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "read_result_document", track)
    published = (artifact, snapshot)
    fast = evaluator.materialize(tmp_path, run_id, pinned, [artifact],
                                 partial=engine.PartialEvaluations(), _publication=published)
    assert not reads
    # An identical descriptor from another read is not the live window.
    resumed = evaluator.materialize(tmp_path, run_id, pinned, [replace(artifact)],
                                    partial=engine.PartialEvaluations(), _publication=published)
    sealed = evaluator.materialize(tmp_path, run_id, pinned, [artifact], _publication=published)
    assert fast.sha256 == resumed.sha256 == sealed.sha256
    assert len(reads) == 2
    table = tmp_path / artifact.relative_path
    raw = table.read_bytes()
    table.write_bytes(raw[:-1] + b" ")
    with pytest.raises(DFMError) as failure:
        evaluator.materialize(tmp_path, run_id, pinned, [artifact],
                              partial=engine.PartialEvaluations(), _publication=published)
    assert failure.value.code == "measurements_invalid"


def test_public_records_remain_detached_after_document_projection():
    _, compiled = compile_publication(publication())
    rows = measured()
    evaluations, _ = EvaluationEngine().evaluate(rows, plan(compiled))
    for record in [*rows, *evaluations]:
        assert record._document_row() == record.to_dict()
    rows[0].to_dict()["quality"].clear()
    evaluations[0].to_dict()["measurement_ids"].clear()
    assert rows[0].quality and evaluations[0].measurement_ids
