"""Current Mold publication contract; legacy packages are read by store.py."""

from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker

from ..contracts import (
    _acceptance_criteria_groups,
    _expression_operand_aliases,
    _validate_acceptance_criteria,
    _validate_evaluation_gate,
)
from ..errors import DFMError


PROPERTY_FIELDS = {
    "process": set(),
    "feature_type": {"feature_kind"},
    "geometric": {"dimension", "canonical_unit"},
    "factor": {
        "runtime_key",
        "default_value",
        "question",
        "source_policy",
        "impact_scope",
    },
    "check": {"default_severity", "report_group"},
    "risk_category": set(),
}
REQUIRED_PROPERTY_FIELDS = {
    kind: fields - ({"impact_scope"} if kind == "factor" else set())
    for kind, fields in PROPERTY_FIELDS.items()
}
LEGACY_SCHEMA4_PROPERTY_FIELDS = {
    "feature_type": {"worker_kind"},
    "geometric": {"worker_geometric_id", "quantity_id", "dimension", "canonical_unit"},
}
FACTOR_IMPACT_SCOPES = {
    "整件级",
    "特征实例级",
    "非前置（特征识别）",
    "非前置（系统推导）+用户确认",
}
ENDPOINTS = {
    "HAS_CHECK": ({"process"}, {"check"}),
    "APPLIES_TO_FEATURE": ({"check"}, {"feature_type"}),
    "USES_OPERAND": ({"check"}, {"geometric"}),
    "REQUIRES_FACTOR": ({"process", "check"}, {"factor"}),
    "HAS_RISK_CATEGORY": ({"check"}, {"risk_category"}),
    "AFFECTS": ({"factor", "feature_type"}, {"check"}),
    "RELATED_TO": (set(PROPERTY_FIELDS), set(PROPERTY_FIELDS)),
}
DIMENSIONLESS_UNITS = {None, "", "1", "ratio", "%", "percent"}


def catalog_json_field(
    item: Mapping[str, Any], name: str, version: int, default: Any = None
) -> Any:
    """Read current published names while retaining Schema 2 input compatibility."""
    return item.get(f"{name}_json" if version >= 3 else name, default)


def catalog_feature_kind(properties: Mapping[str, Any]) -> str:
    """Read validated bindings without changing stored publication identities."""
    if set(properties) == {"worker_kind"}:
        kind = str(properties["worker_kind"])
    elif set(properties) == {"feature_kind"}:
        kind = str(properties.get("feature_kind") or "")
    else:
        return ""
    # FEATURE_WALL is published as 主体壁 in both property profiles. Normalize
    # its runtime binding only; never rewrite the immutable publication/hash.
    # The current catalog defines HOLE as circular holes and SLOT as non-round
    # holes/slots. These are recognition classes, independent of drilling usage.
    # Generic boss still must not be narrowed to a solid boss.
    # Published ordinary pillars and Worker solid bosses describe the same
    # solid-column inventory (including prismatic pins), unlike generic boss.
    return {"wall": "main_wall", "hole": "round_hole", "slot": "irregular_hole",
            "pillar": "solid_boss"}.get(kind, kind)


def _legacy_schema4_properties(payload: Mapping[str, Any]) -> bool:
    """Accept only the complete historical profile, never a mixed downgrade."""
    if payload["schema_version"] != 4:
        return False
    routed = [
        item for item in payload["concepts"]
        if item["concept_type"] in LEGACY_SCHEMA4_PROPERTY_FIELDS
    ]
    legacy_keys = {"worker_kind", "worker_geometric_id", "quantity_id"}
    if not any(legacy_keys.intersection(item["properties_json"]) for item in routed):
        return False
    for item in routed:
        if set(item["properties_json"]) != LEGACY_SCHEMA4_PROPERTY_FIELDS[item["concept_type"]]:
            invalid(
                "Current and legacy publication property profiles must not be mixed.",
                concept_id=item["concept_id"],
            )
    return True


def expression_unit(expression: Mapping[str, Any], operand_units: Mapping[str, str | None]) -> str | None:
    """Check published expression units against the evaluation engine's arithmetic."""
    if "operand" in expression:
        return operand_units[expression["operand"]]
    if "constant" in expression:
        return expression.get("unit")
    operation = expression["op"]
    units = [expression_unit(item, operand_units) for item in expression["args"]]
    if operation in {"abs", "negate"}:
        return units[0]
    if operation in {"add", "subtract", "minimum", "maximum"}:
        if len(set(units)) != 1:
            raise ValueError("Arithmetic operands have incompatible units.")
        return units[0]
    if operation == "multiply":
        dimensionful = [unit for unit in units if unit not in DIMENSIONLESS_UNITS]
        if len(dimensionful) > 1:
            raise ValueError("Multiplication of two dimensionful operands is unsupported.")
        return dimensionful[0] if dimensionful else None
    if operation == "divide":
        left, right = units
        if left == right and left not in {None, ""}:
            return "ratio"
        if right in DIMENSIONLESS_UNITS:
            return left
        raise ValueError("Division requires compatible operand units.")
    raise ValueError("Unsupported arithmetic operation.")


def current_catalog(payload: Mapping[str, Any]) -> bool:
    concepts = payload.get("concepts", [])
    if not isinstance(concepts, list) or not isinstance(
        payload.get("relations", []), list
    ):
        return False
    return (
        any(
            item.get("concept_type") == "geometric"
            for item in concepts
            if isinstance(item, Mapping)
        )
        or not any(
            item.get("concept_type") in {"metric", "region_type"}
            for item in concepts
            if isinstance(item, Mapping)
        )
        or any(
            "operand_text" in item.get("qualifiers", {})
            for item in payload.get("relations", [])
            if isinstance(item, Mapping)
            and isinstance(item.get("qualifiers", {}), Mapping)
        )
    )


def finite(value: Any) -> bool:
    try:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    except OverflowError:
        return False


def invalid(message: str, **details: Any) -> None:
    raise DFMError("ontology_snapshot_invalid", message, details)


def validate_catalog(payload: Mapping[str, Any], validate_source_policy) -> None:
    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "schemas/ontology_snapshot.schema.json"
        ).read_text(encoding="utf-8")
    )
    error = next(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(
            payload
        ),
        None,
    )
    if error:
        invalid(
            "The publication does not satisfy the Mold catalog contract.",
            path=list(error.path),
            reason=error.message,
        )
    version = int(payload["schema_version"])
    concepts = {item["concept_id"]: item for item in payload["concepts"]}
    if len(concepts) != len(payload["concepts"]):
        invalid("Concept identities must be unique.")
    process_id = f"process.{payload['rule_set']['process']}"
    if concepts.get(process_id, {}).get("concept_type") != "process":
        invalid("The publication does not declare its process concept.")
    legacy_properties = _legacy_schema4_properties(payload)
    for concept_id, concept in concepts.items():
        kind = concept["concept_type"]
        properties = catalog_json_field(concept, "properties", version, {})
        property_names = set(properties) if isinstance(properties, dict) else set()
        fields = (
            LEGACY_SCHEMA4_PROPERTY_FIELDS[kind]
            if legacy_properties and kind in LEGACY_SCHEMA4_PROPERTY_FIELDS
            else PROPERTY_FIELDS[kind]
        )
        required_fields = (
            fields if legacy_properties and kind in LEGACY_SCHEMA4_PROPERTY_FIELDS
            else REQUIRED_PROPERTY_FIELDS[kind]
        )
        if (
            not isinstance(properties, dict)
            or not required_fields.issubset(property_names)
            or not property_names.issubset(fields)
        ):
            invalid(
                "Concept properties must match the documented whitelist.",
                concept_id=concept_id,
            )
        bindings = {
            "feature_type": ("worker_kind" if legacy_properties else "feature_kind",),
            "factor": ("runtime_key",),
        }
        for name in bindings.get(kind, ()):
            if not isinstance(properties[name], str) or not properties[name].strip():
                invalid(
                    "An executable Concept binding is unresolved.",
                    concept_id=concept_id,
                    field=name,
                )
        if kind == "geometric":
            if not concept_id.startswith("G_"):
                invalid(
                    "A Geometric concept_id must be the authoritative public G ID.",
                    concept_id=concept_id,
                )
            if legacy_properties:
                # Old Mold publications left runtime metadata unresolved. Keep
                # it intact; Worker capabilities and measured units gate execution.
                if any(not isinstance(properties[name], str) for name in fields):
                    invalid("Legacy Geometric metadata must use string values.", concept_id=concept_id)
            elif any(
                not isinstance(properties[name], str) or not properties[name].strip()
                for name in fields
            ):
                invalid(
                    "Geometric dimension and canonical_unit must be non-empty strings.",
                    concept_id=concept_id,
                )
        if kind == "factor":
            impact_scope = properties.get("impact_scope")
            if impact_scope is not None and impact_scope not in FACTOR_IMPACT_SCOPES:
                invalid(
                    "A Factor impact_scope is invalid.",
                    concept_id=concept_id,
                    impact_scope=impact_scope,
                )
            validate_source_policy(concept_id, properties["source_policy"])
            policy = properties["source_policy"]
            if (
                set(policy["auto_accept_sources"])
                | set(policy["confirmation_required_sources"])
            ) & {"DWG", "GEO"} and policy["min_confidence"] is None:
                invalid(
                    "Recognition sources require a confidence threshold.",
                    concept_id=concept_id,
                )
    relations = payload["relations"]
    if len({item["relation_id"] for item in relations}) != len(relations):
        invalid("Relation identities must be unique.")
    operands = defaultdict(dict)
    features = defaultdict(set)
    checks = set()
    for relation in relations:
        subject, target = relation["subject_id"], relation["object_id"]
        kinds = ENDPOINTS[relation["predicate"]]
        if (
            concepts.get(subject, {}).get("concept_type") not in kinds[0]
            or concepts.get(target, {}).get("concept_type") not in kinds[1]
        ):
            invalid(
                "A relation has missing or incompatible endpoints.",
                relation_id=relation["relation_id"],
            )
        if relation["predicate"] == "USES_OPERAND":
            qualifier = catalog_json_field(relation, "qualifiers", version)
            alias = qualifier["alias"]
            if (
                not alias.strip()
                or alias in operands[subject]
                or not qualifier["operand_text"].strip()
            ):
                invalid(
                    "Operand aliases must be unique and comparison text nonempty.",
                    check_id=subject,
                )
            if qualifier["aggregation"] not in {
                "minimum",
                "maximum",
                "mean",
                "median",
                "sum",
                "count",
                "identity",
            }:
                invalid("Unsupported Operand aggregation.", check_id=subject)
            measurement_context = qualifier.get("measurement_context")
            if measurement_context is not None and (
                not isinstance(measurement_context, Mapping)
                or not measurement_context
                or any(not isinstance(k, str) or not k.strip() for k in measurement_context)
            ):
                invalid("Operand measurement_context must be a non-empty object with non-empty string keys.", check_id=subject)
            operands[subject][alias] = concepts[target]
        elif relation["predicate"] == "APPLIES_TO_FEATURE":
            features[subject].add(target)
        elif relation["predicate"] == "HAS_CHECK" and subject == process_id:
            checks.add(target)
    for check in operands:
        if not features[check]:
            invalid("Every executable Check must reference a Feature.", check_id=check)
    versions = set()
    for rule in payload["rules"]:
        check = rule["check_id"]
        if (
            rule["rule_version_id"] in versions
            or check not in checks
            or not operands[check]
        ):
            invalid(
                "Rule identity or Process/Check/Operand reference is invalid.",
                rule_id=rule["rule_id"],
            )
        versions.add(rule["rule_version_id"])
        if payload["schema_version"] >= 3:
            if not rule["severity_rationale"].strip():
                invalid("A released rule requires a severity rationale.", rule_id=rule["rule_id"])
            try:
                aliases = _validate_acceptance_criteria(
                    catalog_json_field(rule, "acceptance_criteria", version),
                    binding_id=rule["rule_id"],
                )
                comparison_alias = rule.get("comparison_operand_alias")
                if comparison_alias is not None and comparison_alias not in aliases:
                    invalid("Comparison operand must occur in acceptance criteria, not only the gate.", rule_id=rule["rule_id"])
                aliases.update(_validate_evaluation_gate(
                    rule.get("evaluation_gate_json"), binding_id=rule["rule_id"]
                ))
            except DFMError as exc:
                invalid("Acceptance criteria are invalid.", rule_id=rule["rule_id"], reason=exc.message)
            operand_units = {}
            for relation in relations:
                if relation["predicate"] != "USES_OPERAND" or relation["subject_id"] != check:
                    continue
                qualifier = catalog_json_field(relation, "qualifiers", version)
                alias = qualifier["alias"]
                operand_units[alias] = (
                    None if qualifier["aggregation"] == "count"
                    else catalog_json_field(concepts[relation["object_id"]], "properties", version)["canonical_unit"]
                )
            groups = _acceptance_criteria_groups(
                catalog_json_field(rule, "acceptance_criteria", version),
                binding_id=rule["rule_id"],
            )
            comparisons = [item for group in groups for item in group]
            if rule.get("evaluation_gate_json") is not None:
                comparisons.append({"criterion_id": "evaluation_gate", **rule["evaluation_gate_json"]})
            for criterion in comparisons:
                try:
                    unit = expression_unit(criterion["expression"], operand_units)
                except (KeyError, ValueError) as exc:
                    invalid("Acceptance expression units are invalid.", rule_id=rule["rule_id"], criterion_id=criterion["criterion_id"], reason=str(exc))
                declared = criterion["result_unit"]
                if unit not in {None, ""} and unit != declared and not ({unit, declared} <= DIMENSIONLESS_UNITS):
                    invalid("Acceptance threshold unit does not match the expression.", rule_id=rule["rule_id"], criterion_id=criterion["criterion_id"])
        else:
            aliases = _expression_operand_aliases(
                rule["expression"], binding_id=rule["rule_id"]
            )
        if not aliases or not aliases.issubset(operands[check]):
            invalid("Expression references undeclared Operand aliases.", rule_id=rule["rule_id"])
        for condition in catalog_json_field(rule, "conditions", version):
            if payload["schema_version"] >= 3 and "geometric_id" in condition:
                invalid("Schema 3+ applicability conditions must reference Factors only.", rule_id=rule["rule_id"])
            if "geometric_id" in condition:
                geometric = operands[check].get(condition["geometric_id"])
                if (
                    geometric is None
                    or condition["unit"] != catalog_json_field(geometric, "properties", version)["canonical_unit"]
                    or not finite(condition["value"])
                ):
                    invalid(
                        "Geometric conditions require a local Operand alias, finite value and canonical unit.",
                        rule_id=rule["rule_id"],
                    )
            elif (
                concepts.get(condition["factor_id"], {}).get("concept_type") != "factor"
            ):
                invalid(
                    "Factor condition references an invalid Factor.",
                    rule_id=rule["rule_id"],
                )
    grouped_checks = {rule["check_id"] for rule in payload["rules"] if rule.get("comparison_operand_alias") is not None}
    for rule in payload["rules"]:
        if rule["check_id"] in grouped_checks and rule.get("comparison_operand_alias") is None:
            invalid("Every effective rule of an explicitly grouped Check must declare a comparison operand.", rule_id=rule["rule_id"])
    for option in payload["factor_options"]:
        if concepts.get(option["factor_id"], {}).get("concept_type") != "factor":
            invalid("Factor option references an invalid Factor.")
