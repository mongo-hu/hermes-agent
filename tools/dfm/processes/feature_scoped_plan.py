"""Compile instance Factors without expanding the whole model per instance."""

from __future__ import annotations

from dataclasses import replace
import json
import logging
import time

from ..contracts import GeometricRuleOperand

_LOG = logging.getLogger(__name__)


def compile_feature_scoped_plan(
    manifest, snapshot, scoped_facts, *, compile_template, bind_scope, analysis_scopes,
):
    """Share rule templates only within this call; bind each primary once.

    Additional operands still resolve against the complete discovery inventory.
    A new manifest/review or ontology publication starts a fresh compilation.
    """
    started = time.monotonic()
    facts_by_feature = {}
    for fact in manifest.facts:
        if fact.status == "confirmed" and fact.feature_id is not None:
            facts_by_feature.setdefault(str(fact.feature_id), []).append(fact)
    if not facts_by_feature:
        return bind_scope(compile_template(scoped_facts), manifest, snapshot)

    checks_by_feature = {}
    if any(fact.check_id is None for facts in facts_by_feature.values() for fact in facts):
        for target in analysis_scopes(manifest, snapshot):
            feature_id = str(target["feature"].feature_id)
            checks_by_feature.setdefault(feature_id, set()).add(str(target["check_id"]))

    templates = {}

    def template(check_facts):
        key = json.dumps(check_facts, sort_keys=True, separators=(",", ":"))
        if key not in templates:
            templates[key] = compile_template(check_facts)
        return templates[key]

    base = bind_scope(template(scoped_facts), manifest, snapshot,
                      primary_feature_refs=set(snapshot.feature_refs) - facts_by_feature.keys())
    branches = {}
    for feature_id, facts in facts_by_feature.items():
        feature_scope = {check_id: dict(values) for check_id, values in scoped_facts.items()}
        for fact in facts:
            check_ids = {fact.check_id} if fact.check_id else checks_by_feature.get(feature_id, set())
            for check_id in check_ids:
                feature_scope.setdefault(check_id, {})[fact.name] = fact.value
        key = json.dumps(feature_scope, sort_keys=True, separators=(",", ":"))
        branches.setdefault(key, (feature_scope, set()))[1].add(feature_id)

    plans_by_feature = {}
    for feature_scope, feature_ids in branches.values():
        plan = bind_scope(template(feature_scope), manifest, snapshot,
                          primary_feature_refs=feature_ids)
        bindings_by_feature = {identity: [] for identity in feature_ids}
        skips_by_feature = {identity: [] for identity in feature_ids}
        for binding in plan.rule_bindings:
            for identity in set(binding.feature_refs) & feature_ids:
                bindings_by_feature[identity].append(binding)
        for skipped in plan.skipped_checks:
            for identity in set(skipped.details.get("feature_refs", [])) & feature_ids:
                skips_by_feature[identity].append(replace(skipped, details={
                    **skipped.details, "feature_refs": [identity],
                }))
        for identity in feature_ids:
            plans_by_feature[identity] = replace(plan,
                rule_bindings=bindings_by_feature[identity], skipped_checks=skips_by_feature[identity])

    # Preserve the original fact/feature order, including per-instance coverage.
    plans = [base, *(plans_by_feature[identity] for identity in facts_by_feature)]
    bindings = [binding for plan in plans for binding in plan.rule_bindings]
    operation_ids = {operand.operation_id for binding in bindings
                     for operand in binding.measurement_operands()
                     if not isinstance(operand, GeometricRuleOperand)}
    geometric = any(isinstance(operand, GeometricRuleOperand) for binding in bindings
                    for operand in binding.measurement_operands())
    operations = {} if geometric else {
        operation.operation_id: operation for plan in plans for operation in plan.operations
        if not operation.metric_ids or operation.operation_id in operation_ids
    }
    rule_ids = {binding.rule_id for binding in bindings}
    rules = {identity: rule for plan in plans for identity, rule in plan.rules.items() if identity in rule_ids}
    _LOG.info("DFM feature plan compiled targets=%d factor_profiles=%d templates=%d bindings=%d elapsed=%.2fs",
              len(facts_by_feature), len(branches), len(templates), len(bindings), time.monotonic() - started)
    return replace(base, rule_bindings=bindings, rules=rules, operations=list(operations.values()),
                   skipped_checks=[skipped for plan in plans for skipped in plan.skipped_checks])
