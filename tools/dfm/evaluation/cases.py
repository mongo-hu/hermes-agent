"""Build physical evaluation cases before rule selection and comparison."""

from dataclasses import dataclass
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from ..contracts import (
    GeometricResultRecord,
    GeometricRuleBinding,
    GeometricRuleOperand,
    MeasurementRecord,
    PlanRecord,
    RuleBinding,
)
from ..runtime.geometric_batches import request_key


_EVALUATION_CACHE: ContextVar[dict | None] = ContextVar('dfm_evaluation_matches', default=None)


@contextmanager
def evaluation_scope():
    """Memoize lookups only for one evaluation's frozen inputs and Plan."""
    token = _EVALUATION_CACHE.set({})
    try:
        yield
    finally:
        _EVALUATION_CACHE.reset(token)


def evaluation_fragments(plan: PlanRecord, statuses: set[str]):
    cache = _EVALUATION_CACHE.get()
    if cache is None:
        return plan.active_plan_fragments(statuses=statuses)
    key = ('fragments', id(plan.plan_fragments), frozenset(statuses))
    if key not in cache:
        cache[key] = plan.active_plan_fragments(statuses=statuses)
    return cache[key]


def evaluation_binding_refs(plan: PlanRecord) -> frozenset[str]:
    cache = _EVALUATION_CACHE.get()
    key = ('binding_refs', id(plan.plan_fragments))
    if cache is not None and key in cache:
        return cache[key]
    refs = frozenset(
        ref
        for fragment in evaluation_fragments(
            plan, {"ready", "running", "completed", "needs_attention", "unavailable"}
        )
        for ref in fragment.rule_binding_refs
    )
    if cache is not None:
        cache[key] = refs
    return refs


def geometric_operand_matches(
    measurements, plan, binding, operand, *, instance_id=None, share_unscoped=False,
):
    if instance_id is None:
        return _geometric_operand_matches(measurements, plan, binding, operand)
    cache = _EVALUATION_CACHE.get()
    key = ('instance_index', id(measurements), id(plan.plan_fragments), binding.binding_id,
           operand.geometric_id, request_key("", "", operand.context)[2],
           tuple(sorted(operand.feature_refs)))
    if cache is not None and key in cache:
        grouped, named, all_matches = cache[key]
    else:
        all_matches = tuple(_geometric_operand_matches(measurements, plan, binding, operand))
        grouped = {}
        for row in all_matches:
            grouped.setdefault(row.measurement_instance_id, []).append(row)
        named = any(name is not None for name in grouped)
        if cache is not None:
            cache[key] = (grouped, named, all_matches)
    return list(all_matches if share_unscoped and not named else grouped.get(instance_id, ()))


def _geometric_operand_matches(
    measurements: list[MeasurementRecord | GeometricResultRecord],
    plan: PlanRecord,
    binding: GeometricRuleBinding,
    operand: GeometricRuleOperand,
) -> list[GeometricResultRecord]:
    context = request_key("", "", operand.context)[2]
    cache = _EVALUATION_CACHE.get()
    key = ('operand', id(measurements), id(plan.plan_fragments), binding.binding_id,
           operand.geometric_id, context, tuple(sorted(operand.feature_refs)))
    if cache is not None and key in cache:
        # Callers may filter a returned list; cached series remain immutable.
        return list(cache[key])
    # A run can contain thousands of instances of the same G and context.
    # Normalize once per row. Keep an unscoped series for aggregate operands.
    fragment_key = ('fragment_index', id(plan.plan_fragments))
    if cache is not None and fragment_key in cache:
        fragment_index = cache[fragment_key]
    else:
        fragment_index = {}
        for fragment in evaluation_fragments(
            plan, {"ready", "running", "completed", "needs_attention", "unavailable"}
        ):
            for item in fragment.items:
                canonical = request_key("", "", item.context)[2]
                for geometric_id in item.geometric_ids:
                    fragment_index.setdefault((geometric_id, canonical, item.feature_id), []).append(fragment)
                    fragment_index.setdefault((geometric_id, canonical, None), []).append(fragment)
        if cache is not None:
            cache[fragment_key] = fragment_index
    measurement_key = ('measurement_index', id(measurements))
    if cache is not None and measurement_key in cache:
        measurement_index = cache[measurement_key]
    else:
        measurement_index = {}
        for result in measurements:
            if isinstance(result, GeometricResultRecord):
                canonical = request_key("", "", result.context)[2]
                measurement_index.setdefault((result.geometric_id, canonical, result.feature_id), []).append(result)
                measurement_index.setdefault((result.geometric_id, canonical, None), []).append(result)
        if cache is not None:
            cache[measurement_key] = measurement_index
    # A fragment may cover any requested feature. A measurement must cover
    # all of them. Retain this distinction for multi-feature operands.
    features = operand.feature_refs or (None,)
    matching_fragments = [
        fragment
        for feature in features
        for fragment in fragment_index.get((operand.geometric_id, context, feature), ())
        if (
            not fragment.rule_binding_refs
            or binding.binding_id in fragment.rule_binding_refs
        )
    ]
    if matching_fragments and all(fragment.status == "unavailable" for fragment in matching_fragments):
        if cache is not None:
            cache[key] = ()
        return []
    fragments = {fragment.fragment_id for fragment in matching_fragments if fragment.status != "unavailable"}
    required = set(operand.feature_refs)
    matched = sorted(
        (
            result
            for result in measurement_index.get((operand.geometric_id, context, features[0]), ())
            if required.issubset(result.feature_refs)
            and (
                not fragments or result.provenance.get("plan_fragment_ref") in fragments
            )
        ),
        key=lambda item: item.measurement_id,
    )
    if cache is not None:
        cache[key] = tuple(matched)
    return matched


def rule_case_key(binding: RuleBinding | GeometricRuleBinding) -> tuple:
    if binding.rule_selection is None:
        return ("direct", binding.binding_id)
    return (
        "selected",
        binding.check_id,
        binding.comparison_operand_alias,
        tuple(sorted(binding.feature_refs)),
        request_key("", "", binding.context)[2]
        if isinstance(binding, GeometricRuleBinding)
        else tuple(sorted(binding.region_refs)),
    )


@dataclass(frozen=True)
class EvaluationCase:
    bindings: list[RuleBinding | GeometricRuleBinding]
    measurements: list[MeasurementRecord | GeometricResultRecord]
    instance_id: str | None = None


def evaluation_cases(
    measurements: list[MeasurementRecord | GeometricResultRecord],
    plan: PlanRecord,
) -> Iterator[EvaluationCase]:
    groups = {}
    for binding in plan.rule_bindings:
        groups.setdefault(rule_case_key(binding), []).append(binding)
    for bindings in groups.values():
        identity_results = {}
        for binding in bindings:
            if not isinstance(binding, GeometricRuleBinding):
                continue
            for operand in binding.measurement_operands():
                if operand.aggregation != "identity":
                    continue
                for result in geometric_operand_matches(
                    measurements, plan, binding, operand
                ):
                    identity_results[result.result_id] = result
        instances = {
            result.measurement_instance_id
            for result in identity_results.values()
            if result.measurement_instance_id is not None
        }
        if not instances:
            yield EvaluationCase(bindings, measurements)
            continue
        # Keep explicit aggregate inputs as a complete series. When the same
        # quantity is also consumed with identity, resolution applies the case
        # filter only to that operand.
        for instance in sorted(instances):
            yield EvaluationCase(bindings, measurements, instance)
