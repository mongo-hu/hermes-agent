"""Evaluate persisted measurements against a persisted DFM plan in Hermes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import math
import operator
from pathlib import Path
import statistics
from typing import TYPE_CHECKING, Any

from ..contracts import (
    ArtifactRecord,
    EvaluationRecord,
    GeometricEvaluationRecord,
    GeometricResultRecord,
    GeometricRuleBinding,
    GeometricRuleOperand,
    MeasurementRecord,
    PlanRecord,
    RuleBinding,
    RuleOperand,
    _acceptance_criteria_groups,
    _expression_operand_aliases,
)
from ..errors import DFMError
from ..measurement_evaluability import requires_manual_review
from .cases import evaluation_binding_refs, evaluation_cases, evaluation_scope, geometric_operand_matches, rule_case_key
from ..runtime.result_documents import read_result_document, verify_result_document, write_result_document

if TYPE_CHECKING:
    from ..analyzers.occt import GeometryPublication


EVALUATION_SCHEMA_VERSION = 2
_OPERATORS = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
    "==": operator.eq,
    "!=": operator.ne,
}
_DIMENSIONLESS_UNITS = {None, "", "1", "ratio", "%", "percent"}
_CRITERION_OPERATORS = {
    "GT": ">",
    "GTE": ">=",
    "LT": "<",
    "LTE": "<=",
    "EQ": "==",
    "NE": "!=",
    "BETWEEN": "between",
}
_COMPARISON_TOLERANCE = 1e-12


@dataclass(frozen=True)
class _ExpressionValue:
    value: Any
    unit: str | None


@dataclass(frozen=True)
class _ResolvedOperand:
    alias: str
    value: Any
    unit: str | None
    aggregation: str
    measurements: tuple[Any, ...]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class PartialEvaluations:
    """One run's last published Check groups. Only frozen inputs may be reused."""

    def __init__(self):
        self.plan = None
        self.rows = {}
        self.groups = {}

    def evaluate(self, engine, measurements, plan):
        # Legacy rules and ambiguous row identities use the reference evaluator.
        if (not plan.rule_bindings
                or not all(isinstance(b, GeometricRuleBinding) for b in plan.rule_bindings)
                or not all(isinstance(r, GeometricResultRecord) for r in measurements)):
            return engine.evaluate(measurements, plan)
        rows = {row.result_id: row for row in measurements}
        if len(rows) != len(measurements):
            return engine.evaluate(measurements, plan)

        previous = self.groups if self.plan == plan else {}
        changed = set()
        if previous:
            for identity in self.rows.keys() | rows.keys():
                before, after = self.rows.get(identity), rows.get(identity)
                if before != after:
                    for row in (before, after):
                        if row is not None:
                            changed.add((row.geometric_id, row.feature_id))
                            changed.add((row.geometric_id, None))  # unscoped operand

        # A rule selection, its identity instances and aggregate operands are
        # indivisible. Re-evaluate the entire group with ALL its inputs.
        groups = {}
        for binding in plan.rule_bindings:
            groups.setdefault(rule_case_key(binding), []).append(binding)
        current, results, provenance = {}, [], {}
        with evaluation_scope():
            for key, bindings in groups.items():
                if key not in previous or any(
                    (operand.geometric_id, feature) in changed
                    for binding in bindings for operand in binding.measurement_operands()
                    for feature in (operand.feature_refs or [None])
                ):
                    current[key] = engine._evaluate(measurements, replace(plan, rule_bindings=bindings))
                else:
                    current[key] = previous[key]
                evaluations, sources = current[key]
                results.extend(evaluations)
                provenance.update(sources)
        self.plan, self.rows, self.groups = plan, rows, current
        return results, provenance


class EvaluationEngine:
    """The sole production owner of Measurement → Evaluation comparison."""

    version = "hermes-evaluation-v7"

    def materialize(
        self,
        project_dir: Path,
        run_id: str,
        plan: PlanRecord,
        artifacts: list[ArtifactRecord],
        *,
        partial: PartialEvaluations | None = None,
        _publication: tuple[ArtifactRecord, GeometryPublication] | None = None,
    ) -> ArtifactRecord:
        measurement_artifact = next(
            (
                item
                for item in artifacts
                if item.kind in {"geometric_results", "measurements"}
            ),
            None,
        )
        if measurement_artifact is None:
            raise DFMError(
                "measurements_invalid",
                "A successful geometry run must provide measurements for evaluation.",
            )
        try:
            path = project_dir / measurement_artifact.relative_path
            published, snapshot = _publication or (None, None)
            if (partial is not None and published is measurement_artifact
                    and measurement_artifact.kind == "geometric_results"
                    and snapshot is not None and snapshot.run_id == run_id == measurement_artifact.run_id):
                # Only this just-written window owns these rows. Verify the
                # bytes, but avoid decoding and rebuilding the same records.
                # Recovery and final sealing always use the persisted input.
                verify_result_document(path, published.kind, size_bytes=published.size_bytes, sha256=published.sha256)
                measurements = list(snapshot.rows)
                input_sha256 = snapshot.input_sha256
            elif measurement_artifact.kind == "geometric_results":
                payload = read_result_document(
                    path,
                    measurement_artifact.kind,
                    sha256=measurement_artifact.sha256,
                    size_bytes=measurement_artifact.size_bytes,
                )
                input_sha256 = str(payload.get("input_sha256") or "")
                measurements = [
                    GeometricResultRecord.from_dict(item)
                    for item in payload.get("results", [])
                ]
            else:
                payload = json.loads(path.read_text(encoding="utf-8"))
                input_sha256 = str(payload.get("input_sha256") or "")
                measurements = [
                    MeasurementRecord.from_dict(item)
                    for item in payload.get("measurements", [])
                ]
        except (OSError, TypeError, ValueError) as exc:
            raise DFMError(
                "measurements_invalid",
                "The measurements artifact cannot be evaluated.",
            ) from exc
        evaluations, provenance = (
            partial.evaluate(self, measurements, plan) if partial is not None
            else self.evaluate(measurements, plan)
        )
        output_dir = project_dir / "runs" / run_id / "artifacts"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "evaluations.json"
        result_size, result_sha256 = write_result_document(
            output_path,
            "evaluations",
            {
                "schema_version": EVALUATION_SCHEMA_VERSION,
                "engine_version": self.version,
                "run_id": run_id,
                "input_sha256": input_sha256,
                "process": plan.process,
                "scope_id": plan.scope_id,
                "scope_version": plan.scope_version,
                "measurement_artifact": measurement_artifact.relative_path,
                "evaluations": [
                    item._document_row() if isinstance(item, GeometricEvaluationRecord) else item.to_dict()
                    for item in evaluations
                ],
                "provenance": provenance,
            },
        )
        return ArtifactRecord(
            f"artifact_{run_id}_evaluations",
            "evaluations",
            output_path.relative_to(project_dir).as_posix(),
            "application/json",
            _utc_now(),
            size_bytes=result_size,
            sha256=result_sha256,
        )

    def evaluate(
        self,
        measurements: list[MeasurementRecord | GeometricResultRecord],
        plan: PlanRecord,
    ) -> tuple[
        list[EvaluationRecord | GeometricEvaluationRecord],
        dict[str, dict[str, Any]],
    ]:
        with evaluation_scope():
            return self._evaluate(measurements, plan)

    def _evaluate(
        self,
        measurements: list[MeasurementRecord | GeometricResultRecord],
        plan: PlanRecord,
    ) -> tuple[
        list[EvaluationRecord | GeometricEvaluationRecord],
        dict[str, dict[str, Any]],
    ]:
        results: list[EvaluationRecord | GeometricEvaluationRecord] = []
        provenance: dict[str, dict[str, Any]] = {}
        if plan.rule_bindings:
            for case in evaluation_cases(measurements, plan):
                case_plan = replace(plan, rule_bindings=case.bindings)
                selected, unresolved = self._select_measured_rules(case.measurements, case_plan, instance_id=case.instance_id)
                for binding, selection in unresolved:
                    evaluation, source = self._appearance_selection_evaluation(binding, plan.rules[binding.rule_id], selection, case.instance_id)
                    results.append(evaluation)
                    provenance[evaluation.evaluation_id] = source
                for binding in selected:
                    evaluation, source = self._evaluate_binding(case.measurements, case_plan, binding, instance_id=case.instance_id)
                    if (binding.rule_selection or {}).get("appearance_conditions"):
                        selection = self._instance_appearance(case.measurements, case_plan, [binding], case.instance_id)
                        evaluation = replace(evaluation, rule_selection_result=selection)
                        source["rule_selection_result"] = selection
                    if case.instance_id is not None:
                        source["measurement_instance_id"] = case.instance_id
                    results.append(evaluation)
                    provenance[evaluation.evaluation_id] = source
            return results, provenance

        for measurement in measurements:
            spec = self._legacy_spec(measurement, plan)
            if spec is None:
                continue
            evaluation, source = self._evaluate_legacy_measurement(
                measurement, plan, spec
            )
            results.append(evaluation)
            provenance[evaluation.evaluation_id] = source
        return results, provenance

    def _select_measured_rules(self, measurements, plan, *, instance_id=None):
        """Choose one candidate per Check instance after objective measurement.

        Missing/invalid measurements are errors, never a reason to fall back to
        a less-specific threshold. Selection reads only the pinned Plan.
        """
        active_binding_refs = evaluation_binding_refs(plan)
        direct = []
        unresolved = []
        groups = {}
        for binding in plan.rule_bindings:
            binding.validate()
            if plan.plan_fragments and binding.binding_id not in active_binding_refs:
                continue
            if binding.rule_selection is None:
                direct.append(binding)
                continue
            key = rule_case_key(binding)
            groups.setdefault(key, []).append(binding)
        comparisons = {
            "GT": operator.gt,
            "GTE": operator.ge,
            "LT": operator.lt,
            "LTE": operator.le,
        }
        for candidates in groups.values():
            appearance = self._instance_appearance(measurements, plan, candidates, instance_id)
            if appearance is not None and appearance["outcome"] != "selected":
                applicable = candidates
                if appearance["appearance_class"] is not None:
                    applicable = [binding for binding in candidates if self._matches_appearance(binding, appearance["appearance_class"])]
                if applicable:
                    unresolved.append((sorted(applicable, key=lambda item: item.rule_id)[0], appearance))
                continue
            matched = []
            for binding in candidates:
                appearance_conditions = binding.rule_selection.get("appearance_conditions", [])
                if appearance_conditions:
                    if not self._matches_appearance(binding, appearance["appearance_class"]):
                        continue
                conditions = binding.rule_selection["conditions"]
                operands = {item.alias: item for item in binding.measurement_operands()}
                applicable = True
                for condition in conditions:
                    alias = condition["geometric_id"]
                    resolved = self._resolve_operand(
                        measurements, plan, binding, operands[alias], instance_id=instance_id
                    )
                    if resolved.unit != condition["unit"]:
                        raise DFMError(
                            "evaluation_unit_invalid",
                            "A Geometric condition must use the measured canonical unit.",
                            {"binding_id": binding.binding_id, "operand_alias": alias},
                        )
                    value = self._finite_number(
                        resolved.value,
                        binding_id=binding.binding_id,
                        operand_alias=alias,
                    )
                    applicable = (
                        comparisons[condition["operator"]](value, condition["value"])
                        and applicable
                    )
                if applicable:
                    matched.append(binding)
            preferred = [
                item for item in matched if not item.rule_selection["is_default"]
            ] or matched
            if not preferred:
                if appearance is not None and appearance["outcome"] == "selected":
                    unresolved.append((sorted(candidates, key=lambda item: item.rule_id)[0], {
                        **appearance,
                        "outcome": "indeterminate",
                        "reason_codes": ["factor_combination_uncovered"],
                    }))
                continue
            preferred.sort(
                key=lambda item: (
                    -item.rule_selection["priority"],
                    -item.rule_selection["specificity"],
                    item.rule_id,
                )
            )
            winner = preferred[0]
            rank = lambda item: (
                item.rule_selection["priority"],
                item.rule_selection["specificity"],
            )
            signature = lambda item: (
                plan.rules[item.rule_id].value,
                plan.rules[item.rule_id].unit,
                item.operator,
                item.expression,
                item.acceptance_criteria_json,
                item.evaluation_gate_json,
            )
            if any(
                rank(item) == rank(winner) and signature(item) != signature(winner)
                for item in preferred[1:]
            ):
                raise DFMError(
                    "ontology_rule_conflict",
                    "Measured conditions select conflicting equally specific rules.",
                    {
                        "check_id": winner.check_id,
                        "rule_ids": [
                            item.rule_id
                            for item in preferred
                            if rank(item) == rank(winner)
                        ],
                    },
                )
            direct.append(winner)
        return direct, unresolved

    @staticmethod
    def _matches_appearance(binding, appearance_class):
        value = {"appearance": "外观", "non_appearance": "非外观"}[appearance_class]
        return all(value == row["value"] if row["operator"] == "EQ" else value in row["value"]
                   for row in binding.rule_selection.get("appearance_conditions", []))

    @staticmethod
    def _instance_appearance(measurements, plan, candidates, instance_id):
        if not any(binding.rule_selection.get("appearance_conditions") for binding in candidates):
            return None
        matches = {}
        for binding in candidates:
            aliases = set(binding.rule_selection.get("appearance_operands", []))
            if binding.evaluation_gate_json is not None:
                gate_aliases = _expression_operand_aliases(binding.evaluation_gate_json["expression"], binding_id=binding.binding_id)
                # Routing must not require a downstream criterion that a false
                # gate explicitly says to skip.
                aliases = aliases.intersection(gate_aliases) or aliases
            for operand in binding.measurement_operands():
                if operand.alias not in aliases:
                    continue
                if instance_id is not None:
                    for result in geometric_operand_matches(
                        measurements, plan, binding, operand, instance_id=instance_id
                    ):
                        matches[result.result_id] = result
        # Business policy: whenever an instance involves both appearance and
        # non-appearance faces, judge it by the appearance rule; use the
        # non-appearance rule only when all involved faces are non-appearance.
        reasons: set[str] = set()
        classes: set[str] = set()
        mixed_reasons: set[str] = set()
        for row in matches.values():
            quality = row.quality or {}
            raw_class = quality.get("appearance_class")
            raw_reason = quality.get("appearance_classification_reason")
            threshold_class = quality.get("threshold_class")
            if raw_class == "appearance":
                classes.add("appearance")
            elif raw_class == "non_appearance":
                if threshold_class == "appearance":
                    classes.add("appearance")
                    mixed_reasons.add("mixed_backing_appearance")
                else:
                    classes.add("non_appearance")
            elif raw_reason == "mixed_support_classes":
                classes.add("appearance")
                mixed_reasons.add("mixed_support_classes")
            else:
                reasons.add(str(raw_reason or "appearance_class_missing"))
        if not matches:
            reasons.add("measurement_support_missing")
        resolved_class = None
        if not reasons:
            if "appearance" in classes:
                resolved_class = "appearance"
                if "non_appearance" in classes:
                    mixed_reasons.add("mixed_instance_appearance")
            elif "non_appearance" in classes:
                resolved_class = "non_appearance"
            else:
                reasons.add("appearance_class_missing")
        empty = bool(matches) and not reasons and all(row.status == "not_applicable"
            and row.reason == "measurement_not_applicable: appearance_scope_empty" for row in matches.values())
        selection = {
            "outcome": "indeterminate" if reasons else "not_applicable" if empty else "selected",
            "appearance_class": resolved_class if not reasons else None,
            "reason_codes": ["appearance_scope_empty"] if empty else sorted(reasons), "measurement_ids": sorted(matches),
            "candidate_rule_ids": sorted(binding.rule_id for binding in candidates),
        }
        if mixed_reasons and not reasons:
            selection["policy"] = "mixed_prefers_appearance"
            selection["source_reason_codes"] = sorted(mixed_reasons)
        return selection

    def _appearance_selection_evaluation(self, binding, parameter, selection, instance_id):
        rule_hash = self._rule_hash(binding=binding, rule_version=parameter.version,
                                    expected=parameter.value, expected_unit=parameter.unit)
        identity = {"binding_id": binding.binding_id, "rule_hash": rule_hash,
                    "measurement_instance_id": instance_id, "rule_selection_result": selection}
        stable_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        evaluation = GeometricEvaluationRecord(
            evaluation_id="evaluation-" + stable_id, geometric_id=binding.geometric_id,
            measurement_ids=selection["measurement_ids"], rule_id=binding.rule_id,
            rule_version=parameter.version, rule_hash=rule_hash, operator=binding.operator,
            expected=parameter.value, actual=None, outcome=selection["outcome"],
            feature_refs=binding.feature_refs, check_id=binding.check_id,
            actual_unit=parameter.unit, expression=binding.expression,
            severity=parameter.severity, severity_rationale=parameter.severity_rationale,
            rule_selection_result=selection,
        )
        return evaluation, {"type": "rule_selection", "binding_id": binding.binding_id,
                            "check_id": binding.check_id, "rule_selection_result": selection,
                            "measurement_instance_id": instance_id, "acceptance_skipped": True}

    def _evaluate_binding(
        self,
        measurements: list[MeasurementRecord | GeometricResultRecord],
        plan: PlanRecord,
        binding: RuleBinding | GeometricRuleBinding,
        *, instance_id: str | None = None,
    ) -> tuple[EvaluationRecord | GeometricEvaluationRecord, dict[str, Any]]:
        binding.validate()
        parameter = plan.rules.get(binding.rule_id)
        if parameter is None:
            raise DFMError(
                "evaluation_rule_missing",
                "A bound production rule is absent from the effective rule set.",
                {"binding_id": binding.binding_id, "rule_id": binding.rule_id},
            )
        if parameter.value is None:
            raise DFMError(
                "evaluation_rule_missing",
                "No effective threshold exists for a bound engineering rule.",
                {"binding_id": binding.binding_id, "rule_id": binding.rule_id},
            )
        if binding.acceptance_criteria_json:
            groups = _acceptance_criteria_groups(
                binding.acceptance_criteria_json, binding_id=binding.binding_id
            )
            first = groups[0][0]
            if (
                parameter.value != first["threshold"]
                or parameter.unit != first["result_unit"]
            ):
                raise DFMError(
                    "evaluation_rule_invalid",
                    "The pinned primary rule parameter does not match its first acceptance criterion.",
                    {"binding_id": binding.binding_id, "rule_id": binding.rule_id},
                )

        gate_result = None
        if binding.evaluation_gate_json is not None:
            gate_result, gate_inputs = self._evaluate_gate(
                measurements, plan, binding, instance_id=instance_id
            )
            if gate_result["outcome"] != "true":
                return self._gated_out_evaluation(
                    binding, parameter, gate_result, gate_inputs, instance_id
                )

        resolved = {}
        unavailable: dict[str, dict[str, Any]] = {}
        geometric_binding = isinstance(binding, GeometricRuleBinding)
        for operand in binding.measurement_operands():
            try:
                resolved[operand.alias] = self._resolve_operand(
                    measurements,
                    plan,
                    binding,
                    operand,
                    instance_id=instance_id,
                )
            except DFMError as exc:
                if (
                    not binding.acceptance_criteria_json and not geometric_binding
                ) or exc.code not in {
                    "evaluation_operand_missing",
                    "evaluation_operand_ambiguous",
                    "evaluation_operand_unavailable",
                    "evaluation_value_invalid",
                    "evaluation_unit_invalid",
                }:
                    raise
                unavailable[operand.alias] = {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details or {},
                }
        linked = [
            measurement
            for operand in resolved.values()
            for measurement in operand.measurements
        ]
        input_hashes = {item.input_sha256 for item in linked}
        if len(input_hashes) > 1 or (
            not binding.acceptance_criteria_json
            and not unavailable
            and len(input_hashes) != 1
        ):
            raise DFMError(
                "evaluation_operand_invalid",
                "A rule expression cannot combine Measurements from different inputs.",
                {
                    "binding_id": binding.binding_id,
                    "input_sha256": sorted(input_hashes),
                },
            )

        criterion_results = []
        expression = binding.expression or {"operand": binding.operand_alias}
        if binding.acceptance_criteria_json:
            groups = _acceptance_criteria_groups(
                binding.acceptance_criteria_json, binding_id=binding.binding_id
            )
            grouped_contract = isinstance(binding.acceptance_criteria_json[0], list)
            group_results = []
            for group_index, group in enumerate(groups):
                current_group = []
                for criterion in group:
                    aliases = _expression_operand_aliases(
                        criterion["expression"], binding_id=binding.binding_id
                    )
                    missing = sorted(aliases.intersection(unavailable))
                    criterion_measurements = [
                        measurement
                        for alias in sorted(aliases.intersection(resolved))
                        for measurement in resolved[alias].measurements
                    ]
                    result = {
                        "criterion_id": criterion["criterion_id"],
                        "expression": criterion["expression"],
                        "operator": _CRITERION_OPERATORS[criterion["comparator"]],
                        "expected": criterion["threshold"],
                        "unit": criterion["result_unit"],
                        "actual": None,
                        "outcome": "indeterminate" if missing else "pass",
                        "measurement_ids": list(
                            dict.fromkeys(
                                measurement.measurement_id
                                for measurement in criterion_measurements
                            )
                        ),
                        "feature_refs": sorted({
                            ref
                            for measurement in criterion_measurements
                            for ref in measurement.feature_refs
                        }),
                    }
                    if not geometric_binding:
                        result["region_refs"] = sorted({
                            ref
                            for measurement in criterion_measurements
                            for ref in measurement.region_refs
                        })
                    if grouped_contract:
                        result["group_index"] = group_index
                    if missing:
                        result["unavailable_operands"] = missing
                        result["unavailable_reasons"] = {
                            alias: unavailable[alias] for alias in missing
                        }
                    else:
                        try:
                            value = self._evaluate_expression(
                                criterion["expression"], resolved, binding.binding_id
                            )
                            self._validate_result_unit(
                                value.unit,
                                criterion["result_unit"],
                                binding_id=binding.binding_id,
                            )
                            number = self._finite_number(
                                value.value,
                                binding_id=binding.binding_id,
                                operand_alias=criterion["criterion_id"],
                            )
                            result["actual"] = value.value
                            result["outcome"] = (
                                "pass"
                                if self._compare(
                                    result["operator"],
                                    number,
                                    criterion["threshold"],
                                    binding_id=binding.binding_id,
                                )
                                else "fail"
                            )
                        except DFMError as exc:
                            if exc.code not in {
                                "evaluation_expression_invalid",
                                "evaluation_value_invalid",
                                "evaluation_unit_invalid",
                            }:
                                raise
                            result["outcome"] = "indeterminate"
                            result["error_code"] = exc.code
                    current_group.append(result)
                    criterion_results.append(result)
                group_results.append(current_group)
            group_outcomes = [
                "fail"
                if any(item["outcome"] == "fail" for item in group)
                else "indeterminate"
                if any(item["outcome"] == "indeterminate" for item in group)
                else "pass"
                for group in group_results
            ]
            outcome = (
                "pass"
                if "pass" in group_outcomes
                else "fail"
                if all(item == "fail" for item in group_outcomes)
                else "indeterminate"
            )
            if outcome == "pass":
                passing_group = group_results[group_outcomes.index("pass")]
                representative = passing_group[0]
            elif outcome == "fail":
                representative = next(
                    item for item in criterion_results if item["outcome"] == "fail"
                )
            else:
                representative = next(
                    item
                    for item in criterion_results
                    if item["outcome"] == "indeterminate"
                )
            expression = representative["expression"]
            actual = _ExpressionValue(representative["actual"], representative["unit"])
            expected = representative["expected"]
            operator_name = representative["operator"]
        else:
            missing = sorted(
                _expression_operand_aliases(
                    expression, binding_id=binding.binding_id
                ).intersection(unavailable)
            )
            if missing:
                actual = _ExpressionValue(None, None)
                outcome = "indeterminate"
            else:
                actual = self._evaluate_expression(
                    expression, resolved, binding.binding_id
                )
                self._validate_result_unit(
                    actual.unit, parameter.unit, binding_id=binding.binding_id
                )
                outcome = (
                    "pass"
                    if self._compare(
                        binding.operator,
                        actual.value,
                        parameter.value,
                        binding_id=binding.binding_id,
                    )
                    else "fail"
                )
            expected = parameter.value
            operator_name = binding.operator
        measurement_ids = list(dict.fromkeys(item.measurement_id for item in linked))
        rule_version = parameter.version
        rule_hash = self._rule_hash(
            binding=binding,
            rule_version=rule_version,
            expected=parameter.value,
            expected_unit=parameter.unit,
        )
        if (
            not geometric_binding
            and binding.expression is None
            and not binding.additional_operands
            and linked
        ):
            primary = linked[0]
            stable_id = str(
                primary.diagnostics.get("legacy_issue_id") or primary.measurement_id
            ).lower()
        else:
            stable_id = hashlib.sha256(
                json.dumps(
                    {
                        "binding_id": binding.binding_id,
                        "measurement_ids": measurement_ids,
                        "rule_hash": rule_hash,
                        **({"measurement_instance_id": instance_id} if instance_id is not None else {}),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()[:24]
        operand_values = {
            alias: {
                "value": item.value,
                "unit": item.unit,
                "aggregation": item.aggregation,
                "measurement_ids": [
                    measurement.measurement_id for measurement in item.measurements
                ],
            }
            for alias, item in resolved.items()
            if alias not in unavailable
        }
        operand_values.update({
            alias: {
                "value": None,
                "unit": None,
                "aggregation": next(
                    operand.aggregation
                    for operand in binding.measurement_operands()
                    if operand.alias == alias
                ),
                "measurement_ids": [],
                "status": "unavailable",
                "reason": reason,
            }
            for alias, reason in unavailable.items()
        })
        common_evaluation = {
            "evaluation_id": f"evaluation-{stable_id}",
            "measurement_ids": measurement_ids,
            "rule_id": binding.rule_id,
            "rule_version": rule_version,
            "rule_hash": rule_hash,
            "operator": operator_name,
            "expected": expected,
            "actual": actual.value,
            "outcome": outcome,
            "severity": parameter.severity,
            "severity_rationale": parameter.severity_rationale,
            "criterion_results": criterion_results,
            "feature_refs": sorted(
                set(binding.feature_refs)
                | {
                    ref
                    for operand in binding.additional_operands
                    for ref in operand.feature_refs
                }
                | {ref for item in linked for ref in item.feature_refs}
            ),
            "check_id": binding.check_id,
            "actual_unit": actual.unit,
            "expression": expression,
            "operand_values": operand_values,
            "evaluation_gate_result": gate_result,
        }
        if isinstance(binding, GeometricRuleBinding):
            evaluation = GeometricEvaluationRecord(
                geometric_id=binding.geometric_id,
                **common_evaluation,
            )
        else:
            evaluation = EvaluationRecord(
                operation_id=binding.operation_id,
                metric_id=binding.metric_id,
                region_refs=sorted(
                    set(binding.region_refs)
                    | {
                        ref
                        for operand in binding.additional_operands
                        for ref in operand.region_refs
                    }
                    | {ref for item in linked for ref in item.region_refs}
                ),
                **common_evaluation,
            )
        source = {
            "type": "effective_rule",
            "binding_id": binding.binding_id,
            "check_id": binding.check_id,
            "source": parameter.source,
            "version": parameter.version,
            "unit": parameter.unit,
            "expression": expression,
            "operands": operand_values,
            "rule_selection": binding.rule_selection,
            "criterion_results": criterion_results,
            "unavailable_operands": unavailable,
            "severity_rationale": parameter.severity_rationale,
        }
        if gate_result is not None:
            source["evaluation_gate_result"] = gate_result
        return evaluation, source

    def _evaluate_gate(self, measurements, plan, binding, *, instance_id=None):
        """Resolve only gate operands before touching acceptance criteria."""
        gate = binding.evaluation_gate_json
        aliases = _expression_operand_aliases(gate["expression"], binding_id=binding.binding_id)
        resolved, unavailable = {}, {}
        for operand in binding.measurement_operands():
            if operand.alias not in aliases:
                continue
            try:
                resolved[operand.alias] = self._resolve_operand(
                    measurements, plan, binding, operand, instance_id=instance_id
                )
            except DFMError as exc:
                if exc.code not in {
                    "evaluation_operand_missing", "evaluation_operand_ambiguous",
                    "evaluation_operand_unavailable", "evaluation_value_invalid",
                    "evaluation_unit_invalid",
                }:
                    raise
                unavailable[operand.alias] = {
                    "code": exc.code, "message": exc.message, "details": exc.details or {},
                }
        linked = [row for operand in resolved.values() for row in operand.measurements]
        if len({row.input_sha256 for row in linked}) > 1:
            raise DFMError("evaluation_operand_invalid", "A gate cannot combine different model inputs.")
        result = {
            "expression": gate["expression"],
            "operator": _CRITERION_OPERATORS[gate["comparator"]],
            "expected": gate["threshold"], "unit": gate["result_unit"],
            "actual": None, "outcome": "indeterminate",
            "measurement_ids": list(dict.fromkeys(row.measurement_id for row in linked)),
        }
        if unavailable:
            result["unavailable_operands"] = sorted(unavailable)
            result["unavailable_reasons"] = unavailable
        else:
            try:
                value = self._evaluate_expression(gate["expression"], resolved, binding.binding_id)
                self._validate_result_unit(value.unit, gate["result_unit"], binding_id=binding.binding_id)
                number = self._finite_number(value.value, binding_id=binding.binding_id, operand_alias="evaluation_gate")
                result["actual"] = value.value
                result["outcome"] = "true" if self._compare(
                    result["operator"], number, gate["threshold"], binding_id=binding.binding_id
                ) else "false"
            except DFMError as exc:
                if exc.code not in {"evaluation_expression_invalid", "evaluation_value_invalid", "evaluation_unit_invalid"}:
                    raise
                result["error_code"] = exc.code
        return result, resolved

    def _gated_out_evaluation(self, binding, parameter, gate, resolved, instance_id):
        """A false gate skips the check; an unknown gate cannot certify a pass."""
        rule_hash = self._rule_hash(binding=binding, rule_version=parameter.version,
                                    expected=parameter.value, expected_unit=parameter.unit)
        linked = [row for operand in resolved.values() for row in operand.measurements]
        measurement_ids = gate["measurement_ids"]
        identity = {"binding_id": binding.binding_id, "rule_hash": rule_hash,
                    "measurement_ids": measurement_ids, "measurement_instance_id": instance_id}
        stable_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        operand_values = {alias: {
            "value": operand.value, "unit": operand.unit, "aggregation": operand.aggregation,
            "measurement_ids": [row.measurement_id for row in operand.measurements],
        } for alias, operand in resolved.items()}
        common = {
            "evaluation_id": "evaluation-" + stable_id, "measurement_ids": measurement_ids,
            "rule_id": binding.rule_id, "rule_version": parameter.version, "rule_hash": rule_hash,
            "operator": gate["operator"], "expected": gate["expected"], "actual": gate["actual"],
            "outcome": "not_applicable" if gate["outcome"] == "false" else "indeterminate",
            "feature_refs": sorted(set(binding.feature_refs) | {ref for row in linked for ref in row.feature_refs}),
            "check_id": binding.check_id, "actual_unit": gate["unit"], "expression": gate["expression"],
            "operand_values": operand_values, "severity": parameter.severity,
            "severity_rationale": parameter.severity_rationale, "evaluation_gate_result": gate,
        }
        if isinstance(binding, GeometricRuleBinding):
            evaluation = GeometricEvaluationRecord(geometric_id=binding.geometric_id, **common)
        else:
            evaluation = EvaluationRecord(operation_id=binding.operation_id, metric_id=binding.metric_id,
                region_refs=sorted(set(binding.region_refs) | {ref for row in linked for ref in row.region_refs}), **common)
        return evaluation, {
            "type": "effective_rule", "binding_id": binding.binding_id, "check_id": binding.check_id,
            "source": parameter.source, "version": parameter.version, "unit": parameter.unit,
            "expression": gate["expression"], "operands": operand_values,
            "rule_selection": binding.rule_selection, "criterion_results": [],
            "evaluation_gate_result": gate, "acceptance_skipped": True,
            "unavailable_operands": gate.get("unavailable_reasons", {}),
            "severity_rationale": parameter.severity_rationale,
        }

    def _resolve_operand(
        self,
        measurements: list[Any],
        plan: PlanRecord,
        binding: RuleBinding | GeometricRuleBinding,
        operand: RuleOperand | GeometricRuleOperand,
        *,
        instance_id: str | None = None,
    ) -> _ResolvedOperand:
        allow_unscoped_whole_model = self._allows_unscoped_whole_model(plan, operand)
        if isinstance(operand, GeometricRuleOperand):
            matches = geometric_operand_matches(
                measurements, plan, binding, operand,
                instance_id=instance_id if operand.aggregation == "identity" else None,
                # A truly unscoped series is shared only when routing does not
                # require a named physical instance. Aggregate inputs stay whole.
                share_unscoped=not (binding.evaluation_gate_json is not None or
                                   (binding.rule_selection or {}).get("appearance_conditions")),
            )
        else:
            matches = sorted(
                (
                    measurement
                    for measurement in measurements
                    if isinstance(measurement, MeasurementRecord)
                    and measurement.status == "measured"
                    and measurement.operation_id == operand.operation_id
                    and measurement.metric_id == operand.metric_id
                    and measurement.quantity_id == operand.quantity_id
                    and (
                        (
                            set(operand.feature_refs).issubset(measurement.feature_refs)
                            and set(operand.region_refs).issubset(
                                measurement.region_refs
                            )
                        )
                        or (
                            allow_unscoped_whole_model
                            and not measurement.feature_refs
                            and not measurement.region_refs
                        )
                    )
                ),
                key=lambda item: item.measurement_id,
            )
        if isinstance(operand, GeometricRuleOperand):
            unavailable = [item for item in matches if item.status != "ok" or requires_manual_review(item.quality)]
            if unavailable:
                raise DFMError(
                    "evaluation_operand_unavailable",
                    "A required Geometric operand has no successful measurement.",
                    {
                        "binding_id": binding.binding_id,
                        "operand_alias": operand.alias,
                        "geometric_id": operand.geometric_id,
                        "results": [
                            {"result_id": item.result_id, "status": item.status, "reason": item.reason,
                             "requires_manual_review": requires_manual_review(item.quality),
                             "evaluability": (item.quality or {}).get("evaluability")}
                            for item in unavailable
                        ],
                    },
                )
        if not matches:
            raise DFMError(
                "evaluation_operand_missing",
                "A required Measurement operand is absent from the objective result.",
                {
                    "binding_id": binding.binding_id,
                    "operand_alias": operand.alias,
                    **(
                        {"geometric_id": operand.geometric_id}
                        if isinstance(operand, GeometricRuleOperand)
                        else {
                            "operation_id": operand.operation_id,
                            "metric_id": operand.metric_id,
                            "quantity_id": operand.quantity_id,
                        }
                    ),
                },
            )
        if isinstance(operand, GeometricRuleOperand) and any(
            not isinstance(item.unit, str) or not item.unit.strip() for item in matches
        ):
            raise DFMError(
                "evaluation_unit_invalid",
                "A successful Geometric result requires an explicit measured unit.",
                {"binding_id": binding.binding_id, "operand_alias": operand.alias},
            )
        units = {item.unit for item in matches}
        if len(units) != 1:
            raise DFMError(
                "evaluation_unit_invalid",
                "Measurements aggregated into one operand must use one unit.",
                {"binding_id": binding.binding_id, "operand_alias": operand.alias},
            )
        values = [item.value for item in matches]
        if operand.aggregation == "identity":
            if len(values) != 1:
                raise DFMError(
                    "evaluation_operand_ambiguous",
                    "Identity aggregation requires exactly one matching Measurement.",
                    {
                        "binding_id": binding.binding_id,
                        "operand_alias": operand.alias,
                        "measurement_ids": [item.measurement_id for item in matches],
                    },
                )
            value = values[0]
        elif operand.aggregation == "count":
            value = len(values)
            units = {None}
        else:
            numbers = [
                self._finite_number(
                    value,
                    binding_id=binding.binding_id,
                    operand_alias=operand.alias,
                )
                for value in values
            ]
            reducers = {
                "minimum": min,
                "maximum": max,
                "mean": statistics.fmean,
                "median": statistics.median,
                "sum": sum,
            }
            value = reducers[operand.aggregation](numbers)
        return _ResolvedOperand(
            alias=operand.alias,
            value=value,
            unit=next(iter(units)),
            aggregation=operand.aggregation,
            measurements=tuple(matches),
        )

    @staticmethod
    def _allows_unscoped_whole_model(
        plan: PlanRecord, operand: RuleOperand | GeometricRuleOperand
    ) -> bool:
        """Allow the OCCT v2 bridge only for the explicit whole-model region."""

        if isinstance(operand, GeometricRuleOperand):
            return False
        if not operand.region_refs:
            return False
        regions = {region.region_id: region for region in plan.regions}
        selected = [regions.get(region_id) for region_id in operand.region_refs]
        if any(region is None or region.mode != "whole_model" for region in selected):
            return False
        selected_feature_refs = {
            feature_ref
            for region in selected
            if region is not None
            for feature_ref in region.feature_refs
        }
        return set(operand.feature_refs).issubset(selected_feature_refs)

    def _evaluate_expression(
        self,
        expression: dict[str, Any],
        operands: dict[str, _ResolvedOperand],
        binding_id: str,
    ) -> _ExpressionValue:
        if "operand" in expression:
            alias = str(expression["operand"])
            operand = operands.get(alias)
            if operand is None:
                raise DFMError(
                    "evaluation_expression_invalid",
                    "A rule expression references an unresolved operand.",
                    {"binding_id": binding_id, "operand_alias": alias},
                )
            return _ExpressionValue(operand.value, operand.unit)
        if "constant" in expression:
            return _ExpressionValue(expression["constant"], expression.get("unit"))

        operation = str(expression.get("op") or "")
        arguments = [
            self._evaluate_expression(item, operands, binding_id)
            for item in expression.get("args", [])
        ]
        if operation in {"abs", "negate"}:
            number = self._finite_number(
                arguments[0].value, binding_id=binding_id, operand_alias=operation
            )
            return _ExpressionValue(
                abs(number) if operation == "abs" else -number,
                arguments[0].unit,
            )
        numbers = [
            self._finite_number(
                item.value, binding_id=binding_id, operand_alias=operation
            )
            for item in arguments
        ]
        if operation in {"add", "subtract", "minimum", "maximum"}:
            unit = self._same_expression_unit(arguments, binding_id, operation)
            if operation == "add":
                value = sum(numbers)
            elif operation == "subtract":
                value = numbers[0] - numbers[1]
            elif operation == "minimum":
                value = min(numbers)
            else:
                value = max(numbers)
            return _ExpressionValue(value, unit)
        if operation == "multiply":
            value = math.prod(numbers)
            dimensionful = [
                item.unit for item in arguments if item.unit not in _DIMENSIONLESS_UNITS
            ]
            if len(dimensionful) > 1:
                raise DFMError(
                    "evaluation_unit_invalid",
                    "Multiplication of two dimensionful rule operands is unsupported.",
                    {"binding_id": binding_id},
                )
            return _ExpressionValue(value, dimensionful[0] if dimensionful else None)
        if operation == "divide":
            if numbers[1] == 0:
                raise DFMError(
                    "evaluation_expression_invalid",
                    "A rule expression attempted division by zero.",
                    {"binding_id": binding_id},
                )
            left, right = arguments
            if left.unit == right.unit and left.unit not in {None, ""}:
                unit = "ratio"
            elif right.unit in _DIMENSIONLESS_UNITS:
                unit = left.unit
            elif left.unit in _DIMENSIONLESS_UNITS:
                raise DFMError(
                    "evaluation_unit_invalid",
                    "Division by a dimensionful operand has no supported result unit.",
                    {"binding_id": binding_id},
                )
            else:
                raise DFMError(
                    "evaluation_unit_invalid",
                    "Rule expression division requires compatible operand units.",
                    {"binding_id": binding_id, "units": [left.unit, right.unit]},
                )
            return _ExpressionValue(numbers[0] / numbers[1], unit)
        raise DFMError(
            "evaluation_expression_invalid",
            "A rule expression operation is unsupported.",
            {"binding_id": binding_id, "operation": operation},
        )

    @staticmethod
    def _same_expression_unit(
        values: list[_ExpressionValue], binding_id: str, operation: str
    ) -> str | None:
        units = {item.unit for item in values}
        if len(units) != 1:
            raise DFMError(
                "evaluation_unit_invalid",
                "Rule expression operands use incompatible units.",
                {
                    "binding_id": binding_id,
                    "operation": operation,
                    "units": sorted(str(item) for item in units),
                },
            )
        return next(iter(units))

    @staticmethod
    def _finite_number(value: Any, *, binding_id: str, operand_alias: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DFMError(
                "evaluation_value_invalid",
                "Rule expression arithmetic requires numeric scalar operands.",
                {"binding_id": binding_id, "operand_alias": operand_alias},
            )
        number = float(value)
        if not math.isfinite(number):
            raise DFMError(
                "evaluation_value_invalid",
                "Rule expression operands must be finite.",
                {"binding_id": binding_id, "operand_alias": operand_alias},
            )
        return number

    @staticmethod
    def _validate_result_unit(
        actual_unit: str | None,
        expected_unit: str | None,
        *,
        binding_id: str,
    ) -> None:
        if (
            expected_unit is not None
            and actual_unit != expected_unit
            and not ({actual_unit, expected_unit} <= _DIMENSIONLESS_UNITS)
        ):
            raise DFMError(
                "evaluation_unit_invalid",
                "The rule threshold unit does not match the expression result unit.",
                {
                    "binding_id": binding_id,
                    "actual_unit": actual_unit,
                    "expected_unit": expected_unit,
                },
            )

    @staticmethod
    def _compare(
        operation_name: str,
        actual: Any,
        expected: Any,
        *,
        binding_id: str,
    ) -> bool:
        if operation_name == "between":
            if isinstance(expected, dict):
                lower, upper = expected.get("lower"), expected.get("upper")
            elif isinstance(expected, (list, tuple)) and len(expected) == 2:
                lower, upper = expected
            else:
                raise DFMError(
                    "evaluation_rule_invalid",
                    "Between rules require lower and upper threshold values.",
                    {"binding_id": binding_id},
                )
            values = (lower, actual, upper)
            if (
                any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    for value in values
                )
                or lower > upper
            ):
                raise DFMError(
                    "evaluation_rule_invalid",
                    "Between rules require a finite ordered numeric range.",
                    {"binding_id": binding_id},
                )
            try:
                lower_ok = lower <= actual or math.isclose(
                    lower,
                    actual,
                    rel_tol=_COMPARISON_TOLERANCE,
                    abs_tol=_COMPARISON_TOLERANCE,
                )
                upper_ok = actual <= upper or math.isclose(
                    actual,
                    upper,
                    rel_tol=_COMPARISON_TOLERANCE,
                    abs_tol=_COMPARISON_TOLERANCE,
                )
                return bool(lower_ok and upper_ok)
            except TypeError as exc:
                raise DFMError(
                    "evaluation_value_invalid",
                    "Expression result and threshold range cannot be compared.",
                    {"binding_id": binding_id},
                ) from exc
        comparison = _OPERATORS.get(operation_name)
        if comparison is None:
            raise DFMError(
                "evaluation_rule_invalid",
                "Evaluation operator is not supported.",
                {"binding_id": binding_id, "operator": operation_name},
            )
        try:
            if operation_name in {">=", "<=", "==", "!="} and all(
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
                for value in (actual, expected)
            ):
                # Zero marks a distinct geometric state; a nonzero value must
                # not enter the zero branch through absolute tolerance.
                if operation_name in {"==", "!="} and expected == 0:
                    return bool(comparison(actual, expected))
                close = math.isclose(
                    actual,
                    expected,
                    rel_tol=_COMPARISON_TOLERANCE,
                    abs_tol=_COMPARISON_TOLERANCE,
                )
                if operation_name == "!=":
                    return not close
                if close:
                    return True
            return bool(comparison(actual, expected))
        except (TypeError, ValueError) as exc:
            raise DFMError(
                "evaluation_value_invalid",
                "Expression result and expected value cannot be compared.",
                {"binding_id": binding_id},
            ) from exc

    @staticmethod
    def _rule_hash(
        *,
        binding: RuleBinding | GeometricRuleBinding,
        rule_version: str,
        expected: Any,
        expected_unit: str | None,
    ) -> str:
        return hashlib.sha256(
            json.dumps(
                {
                    "binding": binding.to_dict(),
                    "rule_version": rule_version,
                    "expected": expected,
                    "unit": expected_unit,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def _evaluate_legacy_measurement(
        self,
        measurement: MeasurementRecord,
        plan: PlanRecord,
        spec: dict[str, Any],
    ) -> tuple[EvaluationRecord, dict[str, Any]]:
        rule_id = str(spec["rule_id"])
        operation_name = str(spec["operator"])
        expected = spec.get("fallback_expected")
        if expected is None:
            raise DFMError(
                "evaluation_rule_missing",
                "No effective parameter exists for a measured check.",
                {"rule_id": rule_id, "measurement_id": measurement.measurement_id},
            )
        passed = self._compare(
            operation_name,
            measurement.value,
            expected,
            binding_id=f"legacy:{measurement.measurement_id}",
        )
        rule_version = plan.scope_version or "1"
        rule_hash = hashlib.sha256(
            json.dumps(
                {
                    "rule_id": rule_id,
                    "rule_version": rule_version,
                    "operator": operation_name,
                    "expected": expected,
                    "unit": measurement.unit,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        legacy_id = str(
            measurement.diagnostics.get("legacy_issue_id") or measurement.measurement_id
        )
        return (
            EvaluationRecord(
                evaluation_id=f"evaluation-{legacy_id.lower()}",
                operation_id=measurement.operation_id,
                metric_id=measurement.metric_id,
                measurement_ids=[measurement.measurement_id],
                rule_id=rule_id,
                rule_version=rule_version,
                rule_hash=rule_hash,
                operator=operation_name,
                expected=expected,
                actual=measurement.value,
                outcome="pass" if passed else "fail",
                feature_refs=sorted(measurement.feature_refs),
                region_refs=sorted(measurement.region_refs),
                actual_unit=measurement.unit,
            ),
            {"type": "measurement_rule_snapshot", "source": "step_adapter"},
        )

    @staticmethod
    def _legacy_spec(
        measurement: MeasurementRecord, plan: PlanRecord
    ) -> dict[str, Any] | None:
        if (
            plan.process == "die_casting"
            and measurement.operation_id == "geometry.topology"
            and measurement.quantity_id == "valid_brep"
        ):
            return {
                "rule_id": "valid_brep_required",
                "operator": "==",
                "fallback_expected": True,
            }
        hint = measurement.diagnostics.get("evaluation_hint")
        return dict(hint) if isinstance(hint, dict) else None
