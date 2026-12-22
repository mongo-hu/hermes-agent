"""Matching caches live for one frozen evaluation, never across result updates."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace

import pytest

from tests.tools.dfm.test_comparison_operand_groups import compile_publication, measured, publication
from tests.tools.dfm.test_catalog_alignment import plan
from tools.dfm.contracts import PlanRecord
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
