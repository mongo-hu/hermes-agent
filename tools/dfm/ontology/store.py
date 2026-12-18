"""Read-only runtime projection of a published DFM ontology and rule set.

The management service owns authoring, approval, tenant inheritance, and
publication.  Hermes consumes one immutable, flattened publication through a
small SQLite database.  Runtime code never mutates individual concepts or
rules; replacing the complete publication is the only write operation.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator, Mapping, Sequence
from uuid import uuid4

from jsonschema import Draft202012Validator

from ..contracts import (
    EffectiveRule,
    GeometricRuleBinding,
    GeometricRuleOperand,
    PlanOperation,
    RuleBinding,
    RuleOperand,
    _acceptance_criteria_groups,
    _expression_operand_aliases,
)
from ..errors import DFMError
from ..geometry.capability_scope import geometric_feature_kinds
from ..report_catalog import compile_report_catalog
from .catalog_contract import (
    catalog_feature_kind,
    catalog_json_field,
    current_catalog,
    validate_catalog,
)


ONTOLOGY_SNAPSHOT_SCHEMA_VERSION = 5
SUPPORTED_ONTOLOGY_SNAPSHOT_SCHEMA_VERSIONS = {1, 2, 3, 4, 5}
LOCAL_DATABASE_SCHEMA_VERSION = 5
# Only these Schema 5 Checks adopt the reviewed face/transition appearance
# contract. Other Checks retain their published, human-confirmed Factor policy.
INSTANCE_APPEARANCE_CHECK_IDS = frozenset({"C_WALL_DRAFT", "C_WALL_THK_TRANSITION"})
_CONCEPT_TYPES = {
    "process",
    "feature_type",
    "region_type",
    "metric",
    "check",
    "factor",
}
_PREDICATES = {
    "HAS_CHECK",
    "HAS_REGION",
    "APPLIES_TO_FEATURE",
    "APPLIES_TO_REGION",
    "USES_OPERAND",
    "REQUIRES_FACTOR",
    "AFFECTS",
    "RELATED_TO",
}
_RELATION_ENDPOINT_TYPES = {
    "HAS_CHECK": ({"process"}, {"check"}),
    "HAS_REGION": ({"feature_type"}, {"region_type"}),
    "APPLIES_TO_FEATURE": ({"check"}, {"feature_type"}),
    "APPLIES_TO_REGION": ({"check"}, {"region_type"}),
    "USES_OPERAND": ({"check"}, {"metric"}),
    "REQUIRES_FACTOR": ({"process", "check"}, {"factor"}),
    "AFFECTS": ({"factor", "feature_type"}, {"check"}),
}
_LEGACY_OPERAND_SELECTOR_KEYS = {
    "worker_metric_id",
    "quantity_id",
    "feature_type_id",
    "region_type_id",
    "feature_kind",
    "region_role",
}
_CONDITION_OPERATORS = {"EQ", "IN", "GT", "GTE", "LT", "LTE", "BETWEEN", "EXISTS"}
_FACT_SOURCE_CODES = {
    "USR",
    "DWG",
    "CAD",
    "GEO",
    "DOC",
    "DB",
    "DER",
    "DEF",
}
_COMPARATORS = {
    "GT": ">",
    "GTE": ">=",
    "LT": "<",
    "LTE": "<=",
    "EQ": "==",
    "NE": "!=",
    "BETWEEN": "between",
    ">": ">",
    ">=": ">=",
    "<": "<",
    "<=": "<=",
    "==": "==",
    "!=": "!=",
    "between": "between",
}


# These two wire forms measure the same location. Resolve them at runtime
# without modifying stored publications or their hashes.
_DEDICATED_CONTEXT_GEOMETRIC_IDS = {
    ("G_HOLLOW_BOSS_FILLET_BOTTOM_R", (("fillet_location", "hole_bottom"),)): "G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R",
}
_CONTEXT_BY_DEDICATED_ID = {gid: key for key, gid in _DEDICATED_CONTEXT_GEOMETRIC_IDS.items()}


def supported_operand_ids(bindings: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Include legacy operands only when the Worker accepts their exact context."""
    supported = set(bindings)
    for legacy in _CONTEXT_BY_DEDICATED_ID.keys() - supported:
        if _resolve_operand_capability(legacy, {}, bindings)[0] is not None:
            supported.add(legacy)
    return supported


def _schema_bundle_tuple(version: str | None) -> tuple[int, ...] | None:
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version.strip()):
        return None
    return tuple(int(part) for part in version.strip().split("."))


def _resolve_operand_capability(
    published_geometric_id: str,
    qualifiers: Mapping[str, Any],
    geometric_bindings: Mapping[str, Mapping[str, Any]] | None,
    schema_bundle_version: str | None = None,
) -> tuple[str | None, dict[str, Any], dict[str, Any] | None]:
    """Resolve runtime geometric_id & fixed measurement_context against Worker capabilities."""
    raw_context = qualifiers.get("measurement_context")
    measurement_context = dict(raw_context) if isinstance(raw_context, Mapping) and raw_context else {}
    if geometric_bindings is None:
        return published_geometric_id, measurement_context, None
    resolved_id = published_geometric_id
    capability = geometric_bindings.get(resolved_id)
    # OCCT-only builds expose the hole-bottom radius through fillet_location.
    if capability is None and not measurement_context and resolved_id in _CONTEXT_BY_DEDICATED_ID:
        resolved_id, options = _CONTEXT_BY_DEDICATED_ID[resolved_id]
        capability = geometric_bindings.get(resolved_id)
        measurement_context = dict(options)
    required_bundle = qualifiers.get("minimum_schema_bundle_version")
    if required_bundle is not None:
        actual_bundle = (
            schema_bundle_version
            if schema_bundle_version is not None
            else (capability or {}).get("schema_bundle_version", "")
        )
        actual_tuple = _schema_bundle_tuple(actual_bundle)
        required_tuple = _schema_bundle_tuple(str(required_bundle))
        if actual_tuple is None or required_tuple is None or actual_tuple < required_tuple:
            return None, {}, {
                "reason": "geometric_semantics_unsupported",
                "geometric_id": published_geometric_id,
                "operand_alias": qualifiers.get("alias"),
                "minimum_schema_bundle_version": str(required_bundle),
                "actual_schema_bundle_version": actual_bundle if isinstance(actual_bundle, str) else "",
            }
    if not measurement_context:
        if capability is None:
            return None, {}, {
                "reason": "geometric_id_unsupported",
                "geometric_id": published_geometric_id,
            }
        return published_geometric_id, {}, None
    # 1. Prefer passing measurement_context directly if the Worker's context_schema accepts it.
    if capability is not None and LocalOntologyStore._supported_measurement_context(
        measurement_context,
        capability.get("context_schema", {}),
    ):
        return resolved_id, measurement_context, None
    # 2. Otherwise bridge known published measurement_context qualifiers to dedicated Worker G IDs.
    try:
        context_key = tuple(sorted((str(k), v) for k, v in measurement_context.items()))
        dedicated = _DEDICATED_CONTEXT_GEOMETRIC_IDS.get((published_geometric_id, context_key))
    except TypeError:
        dedicated = None
    if dedicated and dedicated in geometric_bindings:
        return dedicated, {}, None
    if capability is None:
        return None, {}, {
            "reason": "geometric_id_unsupported",
            "geometric_id": published_geometric_id,
        }
    return None, {}, {
        "reason": "geometric_context_unsupported",
        "geometric_id": published_geometric_id,
        "operand_alias": qualifiers.get("alias"),
        "measurement_context": measurement_context,
    }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _content_hash(payload: Mapping[str, Any]) -> str:
    normalized = dict(payload)
    normalized.pop("content_sha256", None)
    return hashlib.sha256(_canonical_json(normalized).encode("utf-8")).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load_json(value: str | None, default: Any) -> Any:
    if value is None:
        return default
    return json.loads(value)


@dataclass(frozen=True)
class OntologySnapshotIdentity:
    snapshot_id: str
    ontology_version: str
    rule_set_code: str
    rule_set_version: str
    process: str
    scope_type: str
    scope_key: str
    content_sha256: str
    published_at: str

    @property
    def scope_id(self) -> str:
        return self.rule_set_code

    @property
    def scope_version(self) -> str:
        return self.rule_set_version

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "ontology_version": self.ontology_version,
            "rule_set_code": self.rule_set_code,
            "rule_set_version": self.rule_set_version,
            "process": self.process,
            "scope_type": self.scope_type,
            "scope_key": self.scope_key,
            "content_sha256": self.content_sha256,
            "published_at": self.published_at,
        }


@dataclass(frozen=True)
class SkippedCheck:
    """A check that was skipped because its required feature/operand is unavailable."""

    check_id: str
    reason: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "reason": self.reason,
            "details": self.details,
        }


@dataclass(frozen=True)
class CompiledOntologyPlan:
    identity: OntologySnapshotIdentity
    rules: dict[str, EffectiveRule]
    rule_bindings: list[RuleBinding | GeometricRuleBinding]
    binding_selectors: dict[str, dict[str, dict[str, Any]]]
    accepted_fact_names: set[str]
    skipped_checks: list[SkippedCheck] = field(default_factory=list)
    report_catalog: dict[str, Any] | None = None


class LocalOntologyStore:
    """Install and query one flattened, immutable ontology publication."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._memory: sqlite3.Connection | None = None
        self._geometric_bindings: dict[str, dict[str, Any]] = {}
        self._geometric_binding_mode_configured = False
        self._schema_bundle_version: str | None = None
        if self.path is None:
            self._memory = sqlite3.connect(":memory:")
            self._memory.row_factory = sqlite3.Row

    def configure_geometric_bindings(
        self,
        bindings: Mapping[str, Mapping[str, Any]],
        *,
        schema_bundle_version: str | None = None,
    ) -> None:
        """Activate the fail-closed worker projection keyed by Geometric ID."""

        self._geometric_bindings = {
            str(concept_id): dict(binding) for concept_id, binding in bindings.items()
        }
        self._geometric_binding_mode_configured = True
        self._schema_bundle_version = schema_bundle_version

    def with_geometric_bindings(
        self,
        bindings: Mapping[str, Mapping[str, Any]],
        *,
        schema_bundle_version: str | None = None,
    ) -> "LocalOntologyStore":
        """A query view with project-owned bindings, without changing other readers."""
        view = copy(self)
        view.configure_geometric_bindings(
            bindings, schema_bundle_version=schema_bundle_version
        )
        return view

    @classmethod
    def from_package(
        cls,
        package_path: Path,
        *,
        database_path: Path | None = None,
    ) -> "LocalOntologyStore":
        store = cls(database_path)
        store.install_package(package_path)
        return store

    def close(self) -> None:
        if self._memory is not None:
            self._memory.close()
            self._memory = None

    def ensure_bootstrap(self, package_path: Path) -> None:
        if self.path is None:
            if not self._has_schema(self._memory):
                self.install_package(package_path)
            return
        if not self.path.is_file():
            self.install_package(package_path)
            return
        try:
            installed = self.identity()
        except DFMError:
            raise
        package = self._read_package(package_path)
        self._validate_package(package)
        rule_set = package["rule_set"]
        packaged_hash = _content_hash(package)
        if (
            installed.scope_type == "system"
            and installed.scope_key == "default"
            and rule_set.get("scope_type") == "system"
            and rule_set.get("scope_key") == "default"
            and installed.content_sha256 != packaged_hash
            and str(package.get("published_at") or "") > installed.published_at
        ):
            self.install_package(package)

    @classmethod
    def _validated_package(
        cls, package: Path | Mapping[str, Any]
    ) -> tuple[dict[str, Any], str]:
        payload = cls._read_package(package)
        cls._validate_package(payload)
        digest = _content_hash(payload)
        declared = str(payload.get("content_sha256") or "")
        if declared and declared != digest:
            raise DFMError(
                "ontology_snapshot_invalid",
                "The DFM ontology publication hash does not match its content.",
                {"declared": declared, "actual": digest},
            )
        return payload, digest

    @classmethod
    def validate_package(cls, package: Path | Mapping[str, Any]) -> str:
        """Validate an immutable publication and return its calculated digest."""

        _, digest = cls._validated_package(package)
        return digest

    def install_package(self, package: Path | Mapping[str, Any]) -> None:
        payload, digest = self._validated_package(package)

        if self.path is None:
            assert self._memory is not None
            self._rebuild(self._memory, payload, digest)
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        connection = sqlite3.connect(temporary)
        connection.row_factory = sqlite3.Row
        try:
            self._rebuild(connection, payload, digest)
            connection.close()
            os.replace(temporary, self.path)
        except Exception:
            connection.close()
            temporary.unlink(missing_ok=True)
            raise

    def identity(self) -> OntologySnapshotIdentity:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM snapshot_metadata WHERE singleton_id = 1"
            ).fetchone()
        if row is None:
            raise DFMError(
                "ontology_snapshot_missing",
                "No published DFM ontology snapshot is installed.",
            )
        return OntologySnapshotIdentity(
            snapshot_id=row["snapshot_id"],
            ontology_version=row["ontology_version"],
            rule_set_code=row["rule_set_code"],
            rule_set_version=row["rule_set_version"],
            process=row["process"],
            scope_type=row["scope_type"],
            scope_key=row["scope_key"],
            content_sha256=row["content_sha256"],
            published_at=row["published_at"],
        )

    def fact_requirements(self, process: str) -> tuple[dict[str, Any], ...]:
        identity = self.identity()
        if identity.process != process:
            return ()
        with self._connect() as connection:
            instance_appearance_checks = self._instance_appearance_checks(connection)
            blocked_checks: set[str] = set()
            if self._geometric_binding_mode_configured:
                supported = supported_operand_ids(self._geometric_bindings)
                blocked_checks = {
                    str(row["subject_id"])
                    for row in connection.execute(
                        "SELECT subject_id, object_id FROM ontology_relation "
                        "WHERE predicate = 'USES_OPERAND'"
                    ).fetchall()
                    if str(row["object_id"]).startswith("G_")
                    and str(row["object_id"]) not in supported
                }
                for check_id in tuple(blocked_checks):
                    rules = connection.execute(
                        "SELECT * FROM rule_version WHERE check_id=? AND status='released'", (check_id,)
                    ).fetchall()
                    if not any("comparison_operand_alias" in row.keys() and row["comparison_operand_alias"] is not None for row in rules):
                        continue
                    operand_ids = {json.loads(row["qualifiers_json"])["alias"]: row["object_id"]
                                   for row in connection.execute(
                                       "SELECT object_id, qualifiers_json FROM ontology_relation WHERE subject_id=? AND predicate='USES_OPERAND'", (check_id,))}
                    for rule in rules:
                        expressions = [criterion["expression"] for group in _acceptance_criteria_groups(
                            _load_json(rule["acceptance_criteria_json"], []), binding_id=rule["rule_id"]
                        ) for criterion in group]
                        gate = _load_json(rule["evaluation_gate_json"], None)
                        if gate is not None:
                            expressions.append(gate["expression"])
                        aliases = set().union(*(_expression_operand_aliases(expression, binding_id=rule["rule_id"]) for expression in expressions))
                        if all(operand_ids[alias] in supported for alias in aliases):
                            blocked_checks.remove(check_id)
                            break
            rows = connection.execute(
                """
                SELECT relation.subject_id,
                       subject.concept_type AS subject_type,
                       factor.concept_id,
                       factor.properties_json,
                       relation.qualifiers_json
                FROM ontology_relation AS relation
                JOIN ontology_concept AS subject ON subject.concept_id = relation.subject_id
                JOIN ontology_concept AS factor ON factor.concept_id = relation.object_id
                WHERE relation.predicate = 'REQUIRES_FACTOR'
                  AND subject.concept_type IN ('process', 'check')
                  AND factor.concept_type = 'factor'
                ORDER BY relation.sort_order, relation.relation_id
                """
            ).fetchall()
        merged: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["concept_id"] == "F_APPR_REGION_REQ" and row["subject_id"] in instance_appearance_checks:
                continue
            if (
                row["subject_type"] == "check"
                and str(row["subject_id"]) in blocked_checks
            ):
                continue
            properties = _load_json(row["properties_json"], {})
            qualifiers = _load_json(row["qualifiers_json"], {})
            if qualifiers.get("required") is False:
                continue
            runtime_key = str(properties.get("runtime_key") or row["concept_id"])
            requirement = {
                "name": runtime_key,
                "question": str(
                    qualifiers.get("question")
                    or properties.get("question")
                    or f"Please provide {runtime_key}."
                ),
                "phase": str(qualifiers.get("phase") or "analysis"),
                "impact_scope": str(properties.get("impact_scope") or ""),
                "required_by": sorted({
                    str(item) for item in qualifiers.get("required_by", []) if str(item)
                }),
                "check_ids": (
                    [str(row["subject_id"])] if row["subject_type"] == "check" else []
                ),
            }
            current = merged.get(runtime_key)
            if current is None:
                merged[runtime_key] = requirement
                continue
            current["required_by"] = sorted(
                set(current["required_by"]) | set(requirement["required_by"])
            )
            current["check_ids"] = sorted(
                set(current["check_ids"]) | set(requirement["check_ids"])
            )
            if current["phase"] != "discovery" and requirement["phase"] == "discovery":
                current["phase"] = "discovery"
                current["question"] = requirement["question"]
        return tuple(merged[key] for key in sorted(merged))

    def _instance_appearance_checks(self, connection) -> set[str]:
        """Schema 5 obtains this published Factor from annotated measurement support."""
        metadata = connection.execute("SELECT * FROM snapshot_metadata WHERE singleton_id=1").fetchone()
        if not metadata or "publication_schema_version" not in metadata.keys() or metadata["publication_schema_version"] < 5:
            return set()
        checks = {row["subject_id"] for row in connection.execute(
            "SELECT subject_id FROM ontology_relation WHERE predicate='REQUIRES_FACTOR' AND object_id='F_APPR_REGION_REQ'"
        )}
        checks.update(row["check_id"] for row in connection.execute(
            "SELECT check_id, conditions_json FROM rule_version WHERE status='released'"
        ) if any(item.get("factor_id") == "F_APPR_REGION_REQ" for item in _load_json(row["conditions_json"], [])))
        return checks.intersection(INSTANCE_APPEARANCE_CHECK_IDS)

    def fact_enum_values(self, process: str, fact_name: str) -> tuple[Any, ...]:
        """Return published choices for a closed, user-confirmed factor."""

        if self.identity().process != process:
            return ()
        with self._connect() as connection:
            factors = connection.execute(
                "SELECT concept_id, properties_json, data_schema_json "
                "FROM ontology_concept WHERE concept_type = 'factor' AND status = 'active'"
            ).fetchall()
            for factor in factors:
                properties = _load_json(factor["properties_json"], {})
                if (
                    str(properties.get("runtime_key") or factor["concept_id"])
                    != fact_name
                ):
                    continue
                schema = _load_json(factor["data_schema_json"], {})
                enum = schema.get("enum") if isinstance(schema, dict) else None
                if not isinstance(enum, list):
                    return ()
                rows = connection.execute(
                    "SELECT value_json FROM factor_option "
                    "WHERE factor_id = ? AND status = 'active' "
                    "ORDER BY sort_order, option_code",
                    (factor["concept_id"],),
                ).fetchall()
                values = [_load_json(row["value_json"], None) for row in rows] or enum
                return tuple(
                    value
                    for index, value in enumerate(values)
                    if value not in values[:index]
                )
        return ()

    def fact_check_choices(
        self,
        process: str,
        fact_name: str,
        check_id: str,
        facts: Mapping[str, Any] | None = None,
    ) -> tuple[Any, ...]:
        """Published answers still viable for one Check's confirmed facts."""

        if self.identity().process != process:
            return ()
        with self._connect() as connection:
            factor_rows = connection.execute(
                "SELECT concept_id, properties_json FROM ontology_concept "
                "WHERE concept_type = 'factor' AND status = 'active'"
            ).fetchall()
            runtime_keys = {
                str(row["concept_id"]): str(
                    _load_json(row["properties_json"], {}).get("runtime_key")
                    or row["concept_id"]
                )
                for row in factor_rows
            }
            factor = next(
                (
                    row
                    for row in factor_rows
                    if runtime_keys[str(row["concept_id"])] == fact_name
                ),
                None,
            )
            if factor is None:
                return ()
            rows = connection.execute(
                "SELECT conditions_json FROM rule_version "
                "WHERE check_id = ? AND status = 'released' ORDER BY priority DESC",
                (check_id,),
            ).fetchall()
        provided = self._normalize_facts(facts or {})
        known_facts = {
            factor_id: provided[runtime_key]
            for factor_id, runtime_key in runtime_keys.items()
            if runtime_key in provided
        }
        known_facts.update({
            factor_id: provided[factor_id]
            for factor_id in runtime_keys
            if factor_id in provided
        })
        target_factor_id = str(factor["concept_id"])
        values: list[Any] = []
        for row in rows:
            conditions = _load_json(row["conditions_json"], [])
            if any(
                str(condition["factor_id"]) != target_factor_id
                and str(condition["factor_id"]) in known_facts
                and not self._condition_matches(condition, known_facts)
                for condition in conditions
                if "factor_id" in condition
            ):
                continue
            for condition in conditions:
                if str(condition.get("factor_id")) != target_factor_id:
                    continue
                operator = condition.get("operator")
                if operator == "EQ":
                    choices = [condition.get("value")]
                elif operator == "IN" and isinstance(condition.get("value"), list):
                    choices = condition["value"]
                else:
                    choices = []
                for value in choices:
                    if value not in values:
                        values.append(value)
        published = self.fact_enum_values(process, fact_name)
        return tuple(
            [value for value in published if value in values]
            + [value for value in values if value not in published]
        )

    def factor_definitions(self, process: str) -> tuple[dict[str, Any], ...]:
        """Return published Factor schemas and source policies for Fact Resolver."""

        if self.identity().process != process:
            return ()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT factor.concept_id,
                       factor.data_schema_json,
                       factor.properties_json
                FROM ontology_relation AS relation
                JOIN ontology_concept AS subject
                  ON subject.concept_id = relation.subject_id
                JOIN ontology_concept AS factor
                  ON factor.concept_id = relation.object_id
                WHERE relation.predicate = 'REQUIRES_FACTOR'
                  AND subject.concept_type IN ('process', 'check')
                  AND factor.concept_type = 'factor'
                  AND factor.status = 'active'
                ORDER BY factor.concept_id
                """
            ).fetchall()
        result = []
        for row in rows:
            properties = _load_json(row["properties_json"], {})
            result.append({
                "concept_id": str(row["concept_id"]),
                "runtime_key": str(properties.get("runtime_key") or row["concept_id"]),
                "question": str(properties.get("question") or ""),
                "impact_scope": str(properties.get("impact_scope") or ""),
                "default_value": properties.get("default_value"),
                "has_default": (
                    "default_value" in properties
                    and properties.get("default_value") is not None
                ),
                "data_schema": _load_json(row["data_schema_json"], None),
                "source_policy": properties.get("source_policy", {}),
            })
        return tuple(result)

    def factor_source_policies(self, process: str) -> dict[str, dict[str, Any]]:
        """Return published source policies keyed by their runtime fact name."""

        identity = self.identity()
        if identity.process != process:
            return {}
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT concept_id, properties_json
                FROM ontology_concept
                WHERE concept_type = 'factor' AND status = 'active'
                ORDER BY concept_id
                """
            ).fetchall()
        policies: dict[str, dict[str, Any]] = {}
        for row in rows:
            properties = _load_json(row["properties_json"], {})
            runtime_key = str(properties.get("runtime_key") or row["concept_id"])
            policy = properties.get("source_policy")
            if isinstance(policy, Mapping):
                policies[runtime_key] = dict(policy)
        return policies

    def check_context(self, check_id: str) -> dict[str, Any]:
        """Return the bounded semantic context supplied to planners or an LLM."""

        identity = self.identity()
        process_id = f"process.{identity.process}"
        with self._connect() as connection:
            metadata = connection.execute(
                "SELECT * FROM snapshot_metadata WHERE singleton_id = 1"
            ).fetchone()
            publication_schema_version = (
                int(metadata["publication_schema_version"])
                if metadata is not None
                and "publication_schema_version" in metadata.keys()
                else 2
            )
            check = connection.execute(
                "SELECT * FROM ontology_concept WHERE concept_id = ? AND concept_type = 'check'",
                (check_id,),
            ).fetchone()
            if check is None:
                raise DFMError(
                    "ontology_check_missing",
                    "The requested DFM Check is absent from the installed ontology.",
                    {"check_id": check_id},
                )
            relation_rows = connection.execute(
                """
                SELECT relation.*,
                       subject.concept_type AS subject_type,
                       subject.name_zh AS subject_name_zh,
                       subject.definition AS subject_definition,
                       subject.data_schema_json AS subject_data_schema_json,
                       subject.properties_json AS subject_properties_json,
                       object.concept_type AS object_type,
                       object.name_zh AS object_name_zh,
                       object.definition AS object_definition,
                       object.data_schema_json AS object_data_schema_json,
                       object.properties_json AS object_properties_json
                FROM ontology_relation AS relation
                JOIN ontology_concept AS subject ON subject.concept_id = relation.subject_id
                JOIN ontology_concept AS object ON object.concept_id = relation.object_id
                WHERE relation.subject_id IN (?, ?)
                   OR (
                        relation.object_id = ?
                        AND relation.predicate IN ('AFFECTS', 'RELATED_TO')
                   )
                ORDER BY relation.sort_order, relation.relation_id
                """,
                (check_id, process_id, check_id),
            ).fetchall()
            relations = []
            for row in relation_rows:
                if row["subject_id"] == check_id:
                    relations.append((row, "object"))
                elif row["object_id"] == check_id and row["predicate"] in {
                    "AFFECTS",
                    "RELATED_TO",
                }:
                    relations.append((row, "subject"))
                elif row["predicate"] == "REQUIRES_FACTOR":
                    relations.append((row, "object"))
            rules = connection.execute(
                "SELECT * FROM rule_version WHERE check_id = ? ORDER BY priority DESC, rule_id",
                (check_id,),
            ).fetchall()
            factor_ids = [
                row["object_id"]
                for row, _ in relations
                if row["predicate"] == "REQUIRES_FACTOR"
            ]
            options: list[sqlite3.Row] = []
            if factor_ids:
                placeholders = ",".join("?" for _ in factor_ids)
                options = connection.execute(
                    f"SELECT * FROM factor_option WHERE factor_id IN ({placeholders}) "
                    "ORDER BY factor_id, sort_order, option_code",
                    factor_ids,
                ).fetchall()
        return {
            "snapshot": identity.to_dict(),
            "check": self._concept_payload(check, publication_schema_version),
            "relations": [
                self._relation_context_payload(
                    row,
                    related_side=related_side,
                    publication_schema_version=publication_schema_version,
                )
                for row, related_side in relations
            ],
            "factor_options": [
                self._factor_option_payload(row, publication_schema_version)
                for row in options
            ],
            "rules": [
                self._rule_payload(row, publication_schema_version) for row in rules
            ],
        }

    def check_ids(self, process: str) -> tuple[str, ...]:
        identity = self.identity()
        if identity.process != process:
            return ()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT check_concept.concept_id
                FROM ontology_relation AS relation
                JOIN ontology_concept AS check_concept
                  ON check_concept.concept_id = relation.object_id
                WHERE relation.subject_id = ?
                  AND relation.predicate = 'HAS_CHECK'
                  AND check_concept.concept_type = 'check'
                  AND check_concept.status = 'active'
                ORDER BY relation.sort_order, check_concept.concept_id
                """,
                (f"process.{process}",),
            ).fetchall()
        return tuple(str(row["concept_id"]) for row in rows)

    def geometric_scope_specs(self, process: str) -> tuple[dict[str, Any], ...]:
        """Project published Check operands onto public Feature + G capabilities."""

        if (
            self.identity().process != process
            or not self._geometric_binding_mode_configured
        ):
            return ()
        check_ids = self.check_ids(process)
        if not check_ids:
            return ()
        placeholders = ",".join("?" for _ in check_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT relation.subject_id, relation.object_id,
                       relation.qualifiers_json
                FROM ontology_relation AS relation
                WHERE relation.predicate = 'USES_OPERAND'
                  AND relation.subject_id IN ({placeholders})
                ORDER BY relation.sort_order, relation.relation_id
                """,
                check_ids,
            ).fetchall()
            features_by_check: dict[str, set[str]] = {}
            feature_rows = connection.execute(
                f"""
                SELECT relation.subject_id, feature.properties_json
                FROM ontology_relation AS relation
                JOIN ontology_concept AS feature
                  ON feature.concept_id = relation.object_id
                WHERE relation.predicate = 'APPLIES_TO_FEATURE'
                  AND relation.subject_id IN ({placeholders})
                  AND feature.concept_type = 'feature_type'
                  AND feature.status = 'active'
                """,
                check_ids,
            ).fetchall()
            for row in feature_rows:
                properties = _load_json(row["properties_json"], {})
                feature_kind = catalog_feature_kind(properties)
                if feature_kind:
                    features_by_check.setdefault(str(row["subject_id"]), set()).add(
                        feature_kind
                    )

        result: list[dict[str, Any]] = []
        for row in rows:
            check_id = str(row["subject_id"])
            published_geometric_id = str(row["object_id"])
            qualifiers = _load_json(row["qualifiers_json"], {})
            geometric_id, measurement_context, unsupported = _resolve_operand_capability(
                published_geometric_id,
                qualifiers,
                self._geometric_bindings,
                self._schema_bundle_version,
            )
            if unsupported is not None or geometric_id is None:
                continue
            capability = self._geometric_bindings.get(geometric_id)
            if capability is None:
                continue
            feature_kind = str(capability["feature_kind"])
            declared_feature_kinds = features_by_check.get(check_id, set())
            applicable_kinds = geometric_feature_kinds(capability)
            if applicable_kinds is not None and not declared_feature_kinds.issubset(applicable_kinds):
                raise DFMError(
                    "ontology_geometric_scope_mismatch",
                    "A published Check and Worker G capability disagree on feature kind.",
                    {
                        "check_id": check_id,
                        "geometric_id": geometric_id,
                        "capability_feature_kind": feature_kind,
                        "published_feature_kinds": sorted(declared_feature_kinds),
                    },
                )
            result.append({
                "check_id": check_id,
                "alias": str(qualifiers.get("alias") or ""),
                "geometric_id": geometric_id,
                "feature_kind": feature_kind,
                "feature_kinds": sorted(declared_feature_kinds),
                "scope_modes": list(capability["scope_modes"]),
                "direction_modes": list(capability["direction_modes"]),
                "requires_complete_inventory": list(
                    capability["requires_complete_inventory"]
                ),
                "context_schema": dict(capability["context_schema"]),
                "measurement_context": measurement_context,
            })
        return tuple(result)

    def compile(
        self,
        process: str,
        facts: Mapping[str, Any],
        operations: Sequence[PlanOperation],
        scoped_facts: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> CompiledOntologyPlan:
        """Compile released ontology rows into the existing generic rule contract."""

        identity = self.identity()
        if identity.process != process:
            raise DFMError(
                "ontology_scope_mismatch",
                "The installed ontology publication belongs to another process.",
                {"expected": process, "actual": identity.process},
            )
        provided_facts = self._normalize_facts(facts)
        requirements = self.fact_requirements(process)
        accepted = {item["name"] for item in requirements}
        with self._connect() as connection:
            report_catalog = compile_report_catalog(connection, identity.to_dict())
            instance_appearance_checks = self._instance_appearance_checks(connection)
            factor_rows = connection.execute(
                "SELECT concept_id, properties_json FROM ontology_concept "
                "WHERE concept_type = 'factor' AND status = 'active'"
            ).fetchall()
            factor_runtime_keys: dict[str, str] = {}
            normalized_facts: dict[str, Any] = {}
            for factor in factor_rows:
                properties = _load_json(factor["properties_json"], {})
                concept_id = str(factor["concept_id"])
                runtime_key = str(properties.get("runtime_key") or concept_id)
                factor_runtime_keys[concept_id] = runtime_key
                if runtime_key in provided_facts:
                    normalized_facts[concept_id] = provided_facts[runtime_key]
                elif "default_value" in properties:
                    normalized_facts[concept_id] = properties["default_value"]
            checks = connection.execute(
                """
                SELECT check_concept.*
                FROM ontology_relation AS relation
                JOIN ontology_concept AS process_concept
                  ON process_concept.concept_id = relation.subject_id
                JOIN ontology_concept AS check_concept
                  ON check_concept.concept_id = relation.object_id
                WHERE process_concept.concept_id = ?
                  AND relation.predicate = 'HAS_CHECK'
                  AND check_concept.concept_type = 'check'
                  AND check_concept.status = 'active'
                ORDER BY relation.sort_order, check_concept.concept_id
                """,
                (f"process.{process}",),
            ).fetchall()
            compiled_rules: dict[str, EffectiveRule] = {}
            bindings: list[RuleBinding | GeometricRuleBinding] = []
            selectors: dict[str, dict[str, dict[str, Any]]] = {}
            skipped: list[SkippedCheck] = []
            for check in checks:
                check_id = str(check["concept_id"])
                check_facts = dict(normalized_facts)
                scoped_for_check = self._normalize_facts(
                    (scoped_facts or {}).get(check_id, {})
                )
                for factor_id, runtime_key in factor_runtime_keys.items():
                    if runtime_key in scoped_for_check:
                        check_facts[factor_id] = scoped_for_check[runtime_key]
                rules = connection.execute(
                    "SELECT * FROM rule_version WHERE check_id = ? AND status = 'released'",
                    (check_id,),
                ).fetchall()
                for comparison_rows in self._comparison_rule_groups(rules):
                    candidates, deferred = self._plan_rule_candidates(
                        comparison_rows, check_facts, check_id, instance_appearance=check_id in instance_appearance_checks
                    )
                    if not candidates:
                        skipped.append(self._unmatched_factor_check(
                            comparison_rows, check_facts, check_id,
                            instance_appearance=check_id in instance_appearance_checks,
                        ))
                        continue
                    operand_rows = connection.execute(
                        """
                        SELECT relation.*, metric.properties_json AS metric_properties_json
                        FROM ontology_relation AS relation
                        JOIN ontology_concept AS metric ON metric.concept_id = relation.object_id
                        WHERE relation.subject_id = ? AND relation.predicate = 'USES_OPERAND'
                        ORDER BY relation.sort_order, relation.relation_id
                        """,
                        (check_id,),
                    ).fetchall()
                    group_skipped = False
                    first_binding = len(bindings)
                    for selected in candidates:
                        result = self._compile_binding(
                            connection,
                            check_id,
                            selected,
                            operand_rows,
                            operations,
                            factor_runtime_keys,
                            geometric_bindings=(
                                self._geometric_bindings
                                if self._geometric_binding_mode_configured
                                else None
                            ),
                            schema_bundle_version=self._schema_bundle_version,
                            deferred=deferred,
                            instance_appearance=check_id in instance_appearance_checks,
                        )
                        if result[0] is None:
                            details = result[1]
                            if "comparison_operand_alias" in selected.keys() and selected["comparison_operand_alias"] is not None:
                                details = {**details, "comparison_operand_alias": selected["comparison_operand_alias"]}
                            skipped.append(
                                SkippedCheck(
                                    check_id=check_id,
                                    reason=str(details.get("reason") or "operand_unresolvable"),
                                    details=details,
                                )
                            )
                            group_skipped = True
                            break
                        binding, binding_selectors = result
                        rule_id = str(selected["rule_id"])
                        if rule_id in compiled_rules:
                            self._invalid(
                                "A flattened publication contains multiple candidates with the same Rule ID.",
                                {"rule_id": rule_id},
                            )
                        compiled_rules[rule_id] = EffectiveRule(
                            value=_load_json(selected["threshold_json"], None),
                            unit=selected["result_unit"],
                            source=(
                                f"ontology:{identity.snapshot_id}/{rule_id}"
                                f"@{selected['version']}#{selected['content_sha256']}"
                            ),
                            version=str(selected["version"]),
                            severity=str(selected["severity"] or "unclassified"),
                            severity_rationale=(
                                selected["severity_rationale"]
                                if "severity_rationale" in selected.keys()
                                else None
                            ),
                            name=selected["name"],
                            recommendation_template=selected["recommendation_template"],
                        )
                        bindings.append(binding)
                        selectors[binding.binding_id] = binding_selectors
                    if group_skipped:
                        for binding in bindings[first_binding:]:
                            compiled_rules.pop(binding.rule_id, None)
                            selectors.pop(binding.binding_id, None)
                        del bindings[first_binding:]
                        continue
        return CompiledOntologyPlan(
            identity=identity,
            rules=compiled_rules,
            rule_bindings=bindings,
            binding_selectors=selectors,
            accepted_fact_names=accepted,
            skipped_checks=skipped,
            report_catalog=report_catalog,
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._memory is not None:
            yield self._memory
            return
        if self.path is None or not self.path.is_file():
            raise DFMError(
                "ontology_snapshot_missing",
                "No published DFM ontology snapshot is installed.",
                {"path": str(self.path) if self.path else None},
            )
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        except sqlite3.DatabaseError as exc:
            raise DFMError(
                "ontology_snapshot_invalid",
                "The local DFM ontology database cannot be queried.",
                {"path": str(self.path)},
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _has_schema(connection: sqlite3.Connection | None) -> bool:
        if connection is None:
            return False
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_metadata'"
        ).fetchone()
        return row is not None

    @staticmethod
    def _read_package(package: Path | Mapping[str, Any]) -> dict[str, Any]:
        if isinstance(package, Mapping):
            return dict(package)
        try:
            payload = json.loads(Path(package).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DFMError(
                "ontology_snapshot_invalid",
                "The DFM ontology publication could not be loaded.",
                {"path": str(package)},
            ) from exc
        if not isinstance(payload, dict):
            raise DFMError(
                "ontology_snapshot_invalid",
                "The DFM ontology publication root must be an object.",
            )
        return payload

    @classmethod
    def _validate_package(cls, payload: Mapping[str, Any]) -> None:
        if payload.get("schema_version") != 5 and any(
            isinstance(rule, Mapping) and rule.get("comparison_operand_alias") is not None
            for rule in payload.get("rules", [])
        ):
            cls._invalid("Explicit comparison operands require publication Schema 5.")
        if payload.get("schema_version") != 5 and any(
            isinstance(rule, Mapping) and "evaluation_gate_json" in rule
            for rule in payload.get("rules", [])
        ):
            cls._invalid("Evaluation gates require publication Schema 5.")
        if current_catalog(payload):
            validate_catalog(payload, cls._validate_source_policy)
            return
        if payload.get("schema_version") == 5:
            cls._invalid("Schema 5 requires the public Geometric catalog contract.")
        required_strings = (
            "snapshot_id",
            "ontology_version",
            "published_at",
            "content_sha256",
        )
        if (
            payload.get("schema_version")
            not in SUPPORTED_ONTOLOGY_SNAPSHOT_SCHEMA_VERSIONS
            or any(
                not isinstance(payload.get(key), str) or not payload[key]
                for key in required_strings
            )
            or not re.fullmatch(
                r"[0-9a-f]{64}", str(payload.get("content_sha256") or "")
            )
        ):
            cls._invalid("The DFM ontology publication identity is invalid.")
        rule_set = payload.get("rule_set")
        if not isinstance(rule_set, Mapping) or any(
            not isinstance(rule_set.get(key), str) or not rule_set[key]
            for key in (
                "rule_set_code",
                "version",
                "process",
                "scope_type",
                "scope_key",
            )
        ):
            cls._invalid("The DFM ontology publication rule-set identity is invalid.")
        for key in ("concepts", "relations", "factor_options", "rules"):
            if not isinstance(payload.get(key), list):
                cls._invalid(f"The DFM ontology publication requires a {key} array.")

        concepts: dict[str, Mapping[str, Any]] = {}
        for item in payload["concepts"]:
            if not isinstance(item, Mapping):
                cls._invalid("Ontology concepts must be objects.")
            concept_id = str(item.get("concept_id") or "")
            concept_type = str(item.get("concept_type") or "")
            if (
                not concept_id
                or concept_id in concepts
                or concept_type not in _CONCEPT_TYPES
                or not str(item.get("name_zh") or "")
                or not str(item.get("definition") or "")
            ):
                cls._invalid(
                    "An ontology concept is invalid or duplicated.",
                    {"concept_id": concept_id},
                )
            concepts[concept_id] = item
            if concept_type == "factor":
                properties = item.get("properties", {})
                if not isinstance(properties, Mapping):
                    cls._invalid(
                        "A factor concept requires object properties.",
                        {"concept_id": concept_id},
                    )
                source_policy = properties.get("source_policy")
                if source_policy is not None:
                    cls._validate_source_policy(concept_id, source_policy)
        process_id = f"process.{rule_set['process']}"
        if concepts.get(process_id, {}).get("concept_type") != "process":
            cls._invalid("The publication does not declare its process concept.")

        relations: set[str] = set()
        relation_items: list[Mapping[str, Any]] = []
        check_ids = {
            concept_id
            for concept_id, item in concepts.items()
            if item["concept_type"] == "check"
        }
        factor_ids = {
            concept_id
            for concept_id, item in concepts.items()
            if item["concept_type"] == "factor"
        }
        for item in payload["relations"]:
            if not isinstance(item, Mapping):
                cls._invalid("Ontology relations must be objects.")
            relation_id = str(item.get("relation_id") or "")
            if (
                not relation_id
                or relation_id in relations
                or item.get("predicate") not in _PREDICATES
                or item.get("subject_id") not in concepts
                or item.get("object_id") not in concepts
                or not isinstance(item.get("qualifiers", {}), Mapping)
            ):
                cls._invalid(
                    "An ontology relation is invalid or duplicated.",
                    {"relation_id": relation_id},
                )
            relations.add(relation_id)
            relation_items.append(item)

        cls._validate_relation_graph(
            concepts,
            relation_items,
            schema_version=int(payload["schema_version"]),
        )

        for item in payload["factor_options"]:
            if (
                not isinstance(item, Mapping)
                or item.get("factor_id") not in factor_ids
                or not str(item.get("option_code") or "")
            ):
                cls._invalid("A factor option is invalid.")

        versions: set[str] = set()
        for item in payload["rules"]:
            if not isinstance(item, Mapping):
                cls._invalid("Rule versions must be objects.")
            version_id = str(item.get("rule_version_id") or "")
            if (
                not version_id
                or version_id in versions
                or item.get("check_id") not in check_ids
                or not str(item.get("rule_id") or "")
                or not str(item.get("version") or "")
                or item.get("comparator") not in _COMPARATORS
                or not isinstance(item.get("conditions", []), list)
                or not isinstance(item.get("expression"), Mapping)
                or item.get("status") != "released"
            ):
                cls._invalid(
                    "A released rule version is invalid.",
                    {"rule_version_id": version_id},
                )
            for condition in item["conditions"]:
                if (
                    not isinstance(condition, Mapping)
                    or condition.get("factor_id") not in factor_ids
                    or condition.get("operator") not in _CONDITION_OPERATORS
                ):
                    cls._invalid(
                        "A rule applicability condition is invalid.",
                        {"rule_version_id": version_id},
                    )
            versions.add(version_id)

    @classmethod
    def _validate_source_policy(cls, concept_id: str, raw_policy: Any) -> None:
        if not isinstance(raw_policy, Mapping):
            cls._invalid(
                "A factor source_policy must be an object.",
                {"concept_id": concept_id},
            )
        allowed = set(raw_policy.get("allowed_sources", []))
        automatic = set(raw_policy.get("auto_accept_sources", []))
        confirmation = set(raw_policy.get("confirmation_required_sources", []))
        minimum = raw_policy.get("min_confidence")
        if (
            not allowed
            or not allowed.issubset(_FACT_SOURCE_CODES)
            or not automatic.issubset(allowed)
            or not confirmation.issubset(allowed)
            or automatic.intersection(confirmation)
            or minimum is not None
            and (
                isinstance(minimum, bool)
                or not isinstance(minimum, (int, float))
                or not 0 <= float(minimum) <= 1
            )
            or not isinstance(raw_policy.get("evidence_required", False), bool)
            or raw_policy.get("conflict_policy") != "ask_user"
            or raw_policy.get("missing_policy") != "ask_user"
        ):
            cls._invalid(
                "A factor source_policy is invalid.",
                {"concept_id": concept_id},
            )

    @classmethod
    def _validate_relation_graph(
        cls,
        concepts: Mapping[str, Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
        *,
        schema_version: int,
    ) -> None:
        """Validate executable relation semantics before installing a snapshot."""

        for relation in relations:
            predicate = str(relation["predicate"])
            endpoint_types = _RELATION_ENDPOINT_TYPES.get(predicate)
            if endpoint_types is not None:
                subject_type = str(
                    concepts[str(relation["subject_id"])]["concept_type"]
                )
                object_type = str(concepts[str(relation["object_id"])]["concept_type"])
                if (
                    subject_type not in endpoint_types[0]
                    or object_type not in endpoint_types[1]
                ):
                    cls._invalid(
                        "An ontology relation connects incompatible concept types.",
                        {
                            "relation_id": relation["relation_id"],
                            "predicate": predicate,
                            "subject_type": subject_type,
                            "object_type": object_type,
                        },
                    )

            qualifiers = relation.get("qualifiers", {})
            if predicate == "USES_OPERAND":
                alias = str(qualifiers.get("alias") or "")
                if not alias or not str(qualifiers.get("aggregation") or ""):
                    cls._invalid(
                        "A USES_OPERAND relation requires alias and aggregation.",
                        {"relation_id": relation["relation_id"]},
                    )
                if "measurement_context" in qualifiers and not isinstance(qualifiers["measurement_context"], dict):
                    cls._invalid(
                        "A measurement context must be an object of declared Worker options.",
                        {"relation_id": relation["relation_id"]},
                    )
                minimum_bundle = qualifiers.get("minimum_schema_bundle_version")
                if minimum_bundle is not None and (not isinstance(minimum_bundle, str)
                    or re.fullmatch(r"\d+\.\d+\.\d+", minimum_bundle) is None):
                    cls._invalid("A minimum Worker schema bundle must be a numeric release version.",
                                 {"relation_id": relation["relation_id"]})
                if schema_version >= 2 and _LEGACY_OPERAND_SELECTOR_KEYS.intersection(
                    qualifiers
                ):
                    cls._invalid(
                        "Schema 2 operands must resolve Metric, Feature, and Region from concepts and relations.",
                        {"relation_id": relation["relation_id"]},
                    )
            elif predicate == "APPLIES_TO_REGION":
                aliases = qualifiers.get("operand_aliases")
                if aliases is not None and (
                    not isinstance(aliases, list)
                    or not aliases
                    or len({str(item) for item in aliases}) != len(aliases)
                    or any(not isinstance(item, str) or not item for item in aliases)
                ):
                    cls._invalid(
                        "APPLIES_TO_REGION.operand_aliases must contain unique non-empty aliases.",
                        {"relation_id": relation["relation_id"]},
                    )

        if schema_version < 2:
            return

        operands_by_check: dict[str, list[Mapping[str, Any]]] = {}
        regions_by_check: dict[str, list[Mapping[str, Any]]] = {}
        features_by_check: dict[str, set[str]] = {}
        parent_features_by_region: dict[str, set[str]] = {}
        for relation in relations:
            predicate = relation["predicate"]
            subject_id = str(relation["subject_id"])
            object_id = str(relation["object_id"])
            if predicate == "USES_OPERAND":
                operands_by_check.setdefault(subject_id, []).append(relation)
            elif predicate == "APPLIES_TO_REGION":
                regions_by_check.setdefault(subject_id, []).append(relation)
            elif predicate == "APPLIES_TO_FEATURE":
                features_by_check.setdefault(subject_id, set()).add(object_id)
            elif predicate == "HAS_REGION":
                parent_features_by_region.setdefault(object_id, set()).add(subject_id)

        for check_id, operands in operands_by_check.items():
            aliases = [str(item["qualifiers"]["alias"]) for item in operands]
            if len(set(aliases)) != len(aliases):
                cls._invalid(
                    "Operand aliases must be unique inside one Check.",
                    {"check_id": check_id},
                )
            for operand in operands:
                alias = str(operand["qualifiers"]["alias"])
                metric = concepts[str(operand["object_id"])]
                metric_properties = metric.get("properties", {})
                if not str(metric_properties.get("worker_metric_id") or "") or not str(
                    metric_properties.get("quantity_id") or ""
                ):
                    cls._invalid(
                        "An operand Metric must declare worker_metric_id and quantity_id.",
                        {"check_id": check_id, "operand_alias": alias},
                    )
                target_region = cls._select_region_relation_payload(
                    check_id,
                    alias,
                    regions_by_check.get(check_id, []),
                )
                region_id = str(target_region["object_id"])
                applicable_parents = parent_features_by_region.get(
                    region_id, set()
                ).intersection(features_by_check.get(check_id, set()))
                if len(applicable_parents) != 1:
                    cls._invalid(
                        "An operand Region must belong to exactly one Feature applicable to its Check.",
                        {
                            "check_id": check_id,
                            "operand_alias": alias,
                            "region_type_id": region_id,
                            "matching_feature_type_ids": sorted(applicable_parents),
                        },
                    )
                feature_id = next(iter(applicable_parents))
                feature_properties = concepts[feature_id].get("properties", {})
                region_properties = concepts[region_id].get("properties", {})
                if not str(feature_properties.get("worker_kind") or "") or not str(
                    region_properties.get("worker_role") or ""
                ):
                    cls._invalid(
                        "Executable Feature and Region concepts require worker_kind and worker_role.",
                        {"check_id": check_id, "operand_alias": alias},
                    )

    @classmethod
    def _select_region_relation_payload(
        cls,
        check_id: str,
        alias: str,
        relations: Sequence[Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        specific = [
            item
            for item in relations
            if alias in item.get("qualifiers", {}).get("operand_aliases", [])
        ]
        general = [
            item
            for item in relations
            if "operand_aliases" not in item.get("qualifiers", {})
        ]
        matches = specific if specific else general
        if len(matches) != 1:
            cls._invalid(
                "Each Check operand must resolve to exactly one APPLIES_TO_REGION relation.",
                {
                    "check_id": check_id,
                    "operand_alias": alias,
                    "matching_relation_ids": [item["relation_id"] for item in matches],
                },
            )
        return matches[0]

    @classmethod
    def _rebuild(
        cls,
        connection: sqlite3.Connection,
        payload: Mapping[str, Any],
        digest: str,
    ) -> None:
        connection.executescript(
            """
            PRAGMA foreign_keys = OFF;
            DROP TABLE IF EXISTS factor_option;
            DROP TABLE IF EXISTS ontology_relation;
            DROP TABLE IF EXISTS rule_version;
            DROP TABLE IF EXISTS ontology_concept;
            DROP TABLE IF EXISTS snapshot_metadata;
            PRAGMA foreign_keys = ON;

            CREATE TABLE snapshot_metadata (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                database_schema_version INTEGER NOT NULL,
                publication_schema_version INTEGER NOT NULL,
                snapshot_id TEXT NOT NULL UNIQUE,
                ontology_version TEXT NOT NULL,
                rule_set_code TEXT NOT NULL,
                rule_set_version TEXT NOT NULL,
                process TEXT NOT NULL,
                scope_type TEXT NOT NULL,
                scope_key TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                published_at TEXT NOT NULL,
                installed_at TEXT NOT NULL
            );

            CREATE TABLE ontology_concept (
                concept_id TEXT PRIMARY KEY,
                concept_type TEXT NOT NULL,
                name_zh TEXT NOT NULL,
                name_en TEXT,
                definition TEXT NOT NULL,
                aliases_json TEXT NOT NULL,
                data_schema_json TEXT,
                properties_json TEXT NOT NULL,
                status TEXT NOT NULL
            );

            CREATE TABLE ontology_relation (
                relation_id TEXT PRIMARY KEY,
                subject_id TEXT NOT NULL REFERENCES ontology_concept(concept_id),
                predicate TEXT NOT NULL,
                object_id TEXT NOT NULL REFERENCES ontology_concept(concept_id),
                qualifiers_json TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(subject_id, predicate, object_id, qualifiers_json)
            );

            CREATE TABLE factor_option (
                factor_id TEXT NOT NULL REFERENCES ontology_concept(concept_id),
                option_code TEXT NOT NULL,
                name_zh TEXT NOT NULL,
                value_json TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                PRIMARY KEY(factor_id, option_code)
            );

            CREATE TABLE rule_version (
                rule_version_id TEXT PRIMARY KEY,
                rule_id TEXT NOT NULL,
                version TEXT NOT NULL,
                check_id TEXT NOT NULL REFERENCES ontology_concept(concept_id),
                name TEXT NOT NULL,
                conditions_json TEXT NOT NULL,
                acceptance_criteria_json TEXT NOT NULL,
                evaluation_gate_json TEXT NOT NULL,
                comparison_operand_alias TEXT,
                expression_json TEXT NOT NULL,
                comparator TEXT NOT NULL,
                threshold_json TEXT NOT NULL,
                result_unit TEXT,
                severity TEXT NOT NULL,
                severity_rationale TEXT,
                recommendation_template TEXT,
                explanation_text TEXT,
                priority INTEGER NOT NULL DEFAULT 0,
                is_default INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                citation_refs_json TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                UNIQUE(rule_id, version)
            );

            CREATE INDEX idx_concept_type ON ontology_concept(concept_type, status);
            CREATE INDEX idx_relation_subject ON ontology_relation(subject_id, predicate, sort_order);
            CREATE INDEX idx_rule_check ON rule_version(check_id, status, priority);
            """
        )
        rule_set = payload["rule_set"]
        publication_schema_version = int(payload["schema_version"])
        connection.execute(
            "INSERT INTO snapshot_metadata VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                LOCAL_DATABASE_SCHEMA_VERSION,
                publication_schema_version,
                payload["snapshot_id"],
                payload["ontology_version"],
                rule_set["rule_set_code"],
                rule_set["version"],
                rule_set["process"],
                rule_set["scope_type"],
                rule_set["scope_key"],
                digest,
                payload["published_at"],
                _utc_now(),
            ),
        )
        connection.executemany(
            "INSERT INTO ontology_concept VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    item["concept_id"],
                    item["concept_type"],
                    item["name_zh"],
                    item.get("name_en"),
                    item["definition"],
                    _json(
                        catalog_json_field(
                            item, "aliases", publication_schema_version, []
                        )
                    ),
                    _json(
                        catalog_json_field(
                            item, "data_schema", publication_schema_version
                        )
                    )
                    if catalog_json_field(
                        item, "data_schema", publication_schema_version
                    )
                    is not None
                    else None,
                    _json(
                        catalog_json_field(
                            item, "properties", publication_schema_version, {}
                        )
                    ),
                    item.get("status", "active"),
                )
                for item in payload["concepts"]
            ],
        )
        connection.executemany(
            "INSERT INTO ontology_relation VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    item["relation_id"],
                    item["subject_id"],
                    item["predicate"],
                    item["object_id"],
                    _json(
                        catalog_json_field(
                            item, "qualifiers", publication_schema_version, {}
                        )
                    ),
                    int(item.get("sort_order", 0)),
                )
                for item in payload["relations"]
            ],
        )
        connection.executemany(
            "INSERT INTO factor_option VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    item["factor_id"],
                    item["option_code"],
                    item["name_zh"],
                    _json(
                        catalog_json_field(item, "value", publication_schema_version)
                    ),
                    int(item.get("sort_order", 0)),
                    item.get("status", "active"),
                )
                for item in payload["factor_options"]
            ],
        )
        rule_rows = []
        for item in payload["rules"]:
            criteria = (
                catalog_json_field(
                    item, "acceptance_criteria", publication_schema_version, []
                )
                or []
            )
            groups = (
                _acceptance_criteria_groups(criteria, binding_id=item["rule_id"])
                if criteria
                else []
            )
            primary = groups[0][0] if groups else item
            rule_rows.append((
                item["rule_version_id"],
                item["rule_id"],
                str(item["version"]),
                item["check_id"],
                item.get("name", item["rule_id"]),
                _json(
                    catalog_json_field(
                        item, "conditions", publication_schema_version, []
                    )
                ),
                _json(criteria),
                _json(item.get("evaluation_gate_json")),
                item.get("comparison_operand_alias"),
                _json(primary["expression"]),
                primary["comparator"],
                _json(primary["threshold"]),
                primary.get("result_unit"),
                item.get("severity", "warning"),
                item.get("severity_rationale"),
                item.get("recommendation_template"),
                item.get("explanation_text"),
                int(item.get("priority", 0)),
                1 if item.get("is_default") else 0,
                item["status"],
                _json(item.get("citation_refs", [])),
                _content_hash({key: value for key, value in item.items()
                               if key != "comparison_operand_alias" or value is not None}),
            ))
        connection.executemany(
            "INSERT INTO rule_version VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rule_rows,
        )
        connection.commit()
        connection.execute("PRAGMA foreign_key_check")

    @staticmethod
    def _concept_payload(
        row: sqlite3.Row, publication_schema_version: int = 2
    ) -> dict[str, Any]:
        suffix = "_json" if publication_schema_version >= 3 else ""
        return {
            "concept_id": row["concept_id"],
            "concept_type": row["concept_type"],
            "name_zh": row["name_zh"],
            "name_en": row["name_en"],
            "definition": row["definition"],
            f"aliases{suffix}": _load_json(row["aliases_json"], []),
            f"data_schema{suffix}": _load_json(row["data_schema_json"], None),
            f"properties{suffix}": _load_json(row["properties_json"], {}),
            "status": row["status"],
        }

    @staticmethod
    def _relation_context_payload(
        row: sqlite3.Row,
        *,
        related_side: str = "object",
        publication_schema_version: int = 2,
    ) -> dict[str, Any]:
        """Orient a stored relation around the Check owning the bounded context."""
        suffix = "_json" if publication_schema_version >= 3 else ""
        return {
            "relation_id": row["relation_id"],
            "predicate": row["predicate"],
            "object": {
                "concept_id": row[f"{related_side}_id"],
                "concept_type": row[f"{related_side}_type"],
                "name_zh": row[f"{related_side}_name_zh"],
                "definition": row[f"{related_side}_definition"],
                f"data_schema{suffix}": _load_json(
                    row[f"{related_side}_data_schema_json"], None
                ),
                f"properties{suffix}": _load_json(
                    row[f"{related_side}_properties_json"], {}
                ),
            },
            f"qualifiers{suffix}": _load_json(row["qualifiers_json"], {}),
        }

    @staticmethod
    def _factor_option_payload(
        row: sqlite3.Row, publication_schema_version: int = 2
    ) -> dict[str, Any]:
        suffix = "_json" if publication_schema_version >= 3 else ""
        return {
            "factor_id": row["factor_id"],
            "option_code": row["option_code"],
            "name_zh": row["name_zh"],
            f"value{suffix}": _load_json(row["value_json"], None),
        }

    @staticmethod
    def _rule_payload(
        row: sqlite3.Row, publication_schema_version: int = 2
    ) -> dict[str, Any]:
        criteria = (
            _load_json(row["acceptance_criteria_json"], [])
            if "acceptance_criteria_json" in row.keys()
            else []
        )
        suffix = "_json" if publication_schema_version >= 3 else ""
        payload = {
            "rule_version_id": row["rule_version_id"],
            "rule_id": row["rule_id"],
            "version": row["version"],
            "check_id": row["check_id"],
            "name": row["name"],
            f"conditions{suffix}": _load_json(row["conditions_json"], []),
            "expression": _load_json(row["expression_json"], None),
            "comparator": row["comparator"],
            "threshold": _load_json(row["threshold_json"], None),
            "result_unit": row["result_unit"],
            "severity": row["severity"],
            "recommendation_template": row["recommendation_template"],
            "explanation_text": row["explanation_text"],
            "priority": row["priority"],
            "is_default": bool(row["is_default"]),
            "citation_refs": _load_json(row["citation_refs_json"], []),
            "content_sha256": row["content_sha256"],
        }
        if criteria:
            payload["acceptance_criteria_json"] = criteria
            payload["severity_rationale"] = row["severity_rationale"]
            for legacy_key in ("expression", "comparator", "threshold", "result_unit"):
                payload.pop(legacy_key)
        if publication_schema_version >= 5:
            payload["evaluation_gate_json"] = _load_json(row["evaluation_gate_json"], None)
            if "comparison_operand_alias" in row.keys() and row["comparison_operand_alias"] is not None:
                payload["comparison_operand_alias"] = row["comparison_operand_alias"]
        return payload

    @staticmethod
    def _normalize_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, raw in facts.items():
            value = raw.get("value") if isinstance(raw, Mapping) else raw
            normalized[str(key)] = value
        return normalized

    @classmethod
    def _comparison_rule_groups(cls, rows):
        groups = {}
        for row in rows:
            alias = row["comparison_operand_alias"] if "comparison_operand_alias" in row.keys() else None
            groups.setdefault(alias, []).append(row)
        return groups.values()

    @classmethod
    def _plan_rule_candidates(cls, rows, facts, check_id, *, instance_appearance=False):
        candidates = [
            row
            for row in rows
            if all(
                cls._condition_matches(item, facts)
                for item in _load_json(row["conditions_json"], [])
                if "factor_id" in item and not (instance_appearance and item["factor_id"] == "F_APPR_REGION_REQ")
            )
        ]
        deferred = any(
            "geometric_id" in item or (instance_appearance and item.get("factor_id") == "F_APPR_REGION_REQ")
            for row in candidates
            for item in _load_json(row["conditions_json"], [])
        )
        if deferred:
            return candidates, True
        selected = cls._select_rule(candidates, facts, check_id)
        return ([selected] if selected is not None else []), False

    @classmethod
    def _unmatched_factor_check(cls, rows, facts, check_id, *, instance_appearance=False):
        """Keep missing inputs distinct from an uncovered, known Factor combination."""
        missing = set()
        for row in rows:
            conditions = [item for item in _load_json(row["conditions_json"], [])
                          if "factor_id" in item and not (
                              instance_appearance and item["factor_id"] == "F_APPR_REGION_REQ")]
            absent = {item["factor_id"] for item in conditions
                      if facts.get(item["factor_id"]) is None}
            if absent and all(cls._condition_matches(item, facts) for item in conditions
                              if item["factor_id"] not in absent):
                missing.update(absent)
        reason = "required_factor_missing" if missing else "factor_combination_uncovered"
        details = {"rule_ids": sorted(row["rule_id"] for row in rows)}
        if missing:
            details["missing_factor_ids"] = sorted(missing)
        if rows and "comparison_operand_alias" in rows[0].keys() and rows[0]["comparison_operand_alias"] is not None:
            details["comparison_operand_alias"] = rows[0]["comparison_operand_alias"]
        return SkippedCheck(check_id=check_id, reason=reason, details=details)

    @classmethod
    def _select_rule(
        cls,
        rows: Sequence[sqlite3.Row],
        facts: Mapping[str, Any],
        check_id: str,
    ) -> sqlite3.Row | None:
        matched = []
        missing_factors: set[str] = set()
        for row in rows:
            conditions = _load_json(row["conditions_json"], [])
            missing_factors.update(
                str(item["factor_id"])
                for item in conditions
                if str(item["factor_id"]) not in facts
            )
            if all(cls._condition_matches(item, facts) for item in conditions):
                matched.append((row, len(conditions)))
        non_default = [item for item in matched if not bool(item[0]["is_default"])]
        candidates = non_default or matched
        if not candidates:
            # Skip checks whose rules don't match current facts/features.
            # This allows plan to generate only applicable checks (e.g., wall/draft
            # basics) when advanced features (hollow_boss, etc.) are not discovered.
            return None
        candidates.sort(
            key=lambda item: (int(item[0]["priority"]), item[1]), reverse=True
        )
        winner, specificity = candidates[0]
        conflicting = [
            row
            for row, item_specificity in candidates[1:]
            if int(row["priority"]) == int(winner["priority"])
            and item_specificity == specificity
            and (
                row["threshold_json"] != winner["threshold_json"]
                or row["expression_json"] != winner["expression_json"]
                or row["comparator"] != winner["comparator"]
                or (
                    "acceptance_criteria_json" in row.keys()
                    and row["acceptance_criteria_json"]
                    != winner["acceptance_criteria_json"]
                )
                or (
                    "evaluation_gate_json" in row.keys()
                    and row["evaluation_gate_json"] != winner["evaluation_gate_json"]
                )
            )
        ]
        if conflicting:
            raise DFMError(
                "ontology_rule_conflict",
                "Multiple equally specific released rules produce different evaluations.",
                {
                    "check_id": check_id,
                    "rule_ids": [
                        winner["rule_id"],
                        *[row["rule_id"] for row in conflicting],
                    ],
                },
            )
        return winner

    @classmethod
    def _condition_matches(
        cls, condition: Mapping[str, Any], facts: Mapping[str, Any]
    ) -> bool:
        factor_id = str(condition["factor_id"])
        if factor_id not in facts:
            return False
        actual = facts[factor_id]
        operator = str(condition["operator"])
        expected = condition.get("value")
        if operator == "EXISTS":
            return actual is not None
        if operator == "EQ":
            return actual == expected
        if operator == "IN":
            return isinstance(expected, list) and actual in expected
        if operator == "BETWEEN":
            return (
                isinstance(actual, (int, float))
                and not isinstance(actual, bool)
                and isinstance(expected, Mapping)
                and cls._finite(expected.get("lower"))
                and cls._finite(expected.get("upper"))
                and float(expected["lower"])
                <= float(actual)
                <= float(expected["upper"])
            )
        if not cls._finite(actual) or not cls._finite(expected):
            return False
        left, right = float(actual), float(expected)
        return {
            "GT": left > right,
            "GTE": left >= right,
            "LT": left < right,
            "LTE": left <= right,
        }.get(operator, False)

    @staticmethod
    def _finite(value: Any) -> bool:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )

    @classmethod
    def _compile_binding(
        cls,
        connection: sqlite3.Connection,
        check_id: str,
        rule: sqlite3.Row,
        operand_rows: Sequence[sqlite3.Row],
        operations: Sequence[PlanOperation],
        factor_runtime_keys: Mapping[str, str],
        *,
        geometric_bindings: Mapping[str, Mapping[str, Any]] | None = None,
        schema_bundle_version: str | None = None,
        deferred: bool = False,
        instance_appearance: bool = False,
    ) -> tuple[RuleBinding | GeometricRuleBinding, dict[str, dict[str, Any]]]:
        if not operand_rows:
            cls._invalid(
                "A released Check rule does not declare any Measurement operand.",
                {"check_id": check_id},
            )
        operands: list[RuleOperand | GeometricRuleOperand] = []
        selectors: dict[str, dict[str, Any]] = {}
        conditions = _load_json(rule["conditions_json"], [])
        criteria = (
            _load_json(rule["acceptance_criteria_json"], [])
            if "acceptance_criteria_json" in rule.keys()
            else []
        )
        gate = (
            _load_json(rule["evaluation_gate_json"], None)
            if "evaluation_gate_json" in rule.keys() else None
        )
        if criteria:
            groups = _acceptance_criteria_groups(
                criteria, binding_id=str(rule["rule_id"])
            )
            expression_aliases = _expression_operand_aliases(
                groups[0][0]["expression"], binding_id=str(rule["rule_id"])
            )
            referenced = set(expression_aliases)
            for criterion in (item for group in groups for item in group):
                referenced.update(
                    _expression_operand_aliases(
                        criterion["expression"], binding_id=str(rule["rule_id"])
                    )
                )
        else:
            referenced = _expression_operand_aliases(
                _load_json(rule["expression_json"], {}), binding_id=str(rule["rule_id"])
            )
            expression_aliases = set(referenced)
        referenced.update(
            item["geometric_id"] for item in conditions if "geometric_id" in item
        )
        if gate is not None:
            referenced.update(_expression_operand_aliases(gate["expression"], binding_id=str(rule["rule_id"])))
        for row in sorted(
            operand_rows,
            key=lambda item: (
                _load_json(item["qualifiers_json"], {}).get("alias")
                not in expression_aliases
            ),
        ):
            qualifiers = _load_json(row["qualifiers_json"], {})
            if qualifiers.get("alias") not in referenced:
                continue
            published_geometric_id = str(row["object_id"])
            resolved_geometric_id = published_geometric_id
            resolved_measurement_context: dict[str, Any] = {}
            if geometric_bindings is not None:
                resolved_geometric_id, resolved_measurement_context, unsupported = (
                    _resolve_operand_capability(
                        published_geometric_id,
                        qualifiers,
                        geometric_bindings,
                        schema_bundle_version,
                    )
                )
                if unsupported is not None or resolved_geometric_id is None:
                    return None, {"check_id": check_id, **unsupported}
            else:
                raw_ctx = qualifiers.get("measurement_context")
                if isinstance(raw_ctx, Mapping) and raw_ctx:
                    resolved_measurement_context = dict(raw_ctx)
            target = cls._resolve_operand_target(
                connection,
                check_id,
                row,
                geometric_bindings,
                resolved_geometric_id=resolved_geometric_id,
                measurement_context=resolved_measurement_context,
            )
            alias = target["alias"]
            geometric_id = str(target.get("geometric_id") or "")
            if geometric_id.startswith("G_"):
                operand = GeometricRuleOperand(
                    alias=alias,
                    geometric_id=geometric_id,
                    aggregation=str(qualifiers.get("aggregation") or "identity"),
                    context=dict(resolved_measurement_context),
                )
            else:
                metric_id = target["metric_id"]
                quantity_id = target["quantity_id"]
                operation = cls._operation_for_operand(
                    operations, metric_id, quantity_id, check_id=check_id, alias=alias
                )
                if operation is None:
                    return None, {
                        "check_id": check_id,
                        "reason": "operand_unresolvable",
                        "operand_alias": alias,
                        "metric_id": metric_id,
                        "quantity_id": quantity_id,
                    }
                operand = RuleOperand(
                    alias=alias,
                    operation_id=operation.operation_id,
                    metric_id=metric_id,
                    quantity_id=quantity_id,
                    aggregation=str(qualifiers.get("aggregation") or "identity"),
                )
            operand.validate()
            operands.append(operand)
            selectors[alias] = {
                name: value
                for name, value in target.items()
                if name not in {"alias", "metric_id", "quantity_id"}
            }
        if instance_appearance and any(item.get("factor_id") == "F_APPR_REGION_REQ" for item in conditions):
            if not any("appearance" in (geometric_bindings or {}).get(getattr(operand, "geometric_id", ""), {}).get("requires_annotations", [])
                       for operand in operands if operand.aggregation == "identity"):
                return None, {"check_id": check_id, "reason": "appearance_classification_unsupported"}
        primary, *additional = operands
        common = {
            "binding_id": f"binding.{check_id}.{rule['rule_id']}",
            "rule_id": str(rule["rule_id"]),
            "operator": _COMPARATORS[str(rule["comparator"])],
            "aggregation": primary.aggregation,
            "required_fact_names": sorted({
                factor_runtime_keys.get(str(item["factor_id"]), str(item["factor_id"]))
                for item in conditions
                if "factor_id" in item and not (instance_appearance and item["factor_id"] == "F_APPR_REGION_REQ")
            }),
            "check_id": check_id,
            "operand_alias": primary.alias,
            "additional_operands": additional,
            "expression": _load_json(rule["expression_json"], None),
            "acceptance_criteria_json": criteria,
            "evaluation_gate_json": gate,
            "comparison_operand_alias": rule["comparison_operand_alias"] if "comparison_operand_alias" in rule.keys() else None,
            "rule_selection": {
                "conditions": [
                    dict(item) for item in conditions if "geometric_id" in item
                ],
                "priority": int(rule["priority"]),
                "specificity": len(conditions),
                "is_default": bool(rule["is_default"]),
                **({"appearance_conditions": [dict(item) for item in conditions
                                               if item.get("factor_id") == "F_APPR_REGION_REQ"],
                    "appearance_operands": [operand.alias for operand in operands if operand.aggregation == "identity"
                                            and "appearance" in (geometric_bindings or {}).get(getattr(operand, "geometric_id", ""), {}).get("requires_annotations", [])]}
                   if instance_appearance and any(item.get("factor_id") == "F_APPR_REGION_REQ" for item in conditions) else {}),
            }
            if deferred
            else None,
        }
        if isinstance(primary, GeometricRuleOperand):
            if any(not isinstance(item, GeometricRuleOperand) for item in additional):
                cls._invalid(
                    "A rule cannot mix public G operands with legacy Worker routes.",
                    {"check_id": check_id},
                )
            binding = GeometricRuleBinding(
                geometric_id=primary.geometric_id,
                context=dict(primary.context),
                **common,
            )
        else:
            if any(not isinstance(item, RuleOperand) for item in additional):
                cls._invalid(
                    "A rule cannot mix legacy Worker routes with public G operands.",
                    {"check_id": check_id},
                )
            binding = RuleBinding(
                operation_id=primary.operation_id,
                metric_id=primary.metric_id,
                quantity_id=primary.quantity_id,
                **common,
            )
        binding.validate()
        return binding, selectors

    @staticmethod
    def _supported_measurement_context(context, schema) -> bool:
        """Only declared measurement options may be frozen by a publication.

        Directions and scope ownership are always supplied from the user's
        reviewed snapshot, never overridden by ontology authoring metadata.
        """
        reserved = {"forming_scope_id", "draw_direction", "coordinate_system", "direction_source", "feature_role"}
        if not isinstance(context, dict) or reserved.intersection(context) or not isinstance(schema, Mapping):
            return False
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping) or set(context) - set(properties):
            return False
        # Required runtime fields may be populated later from reviewed scopes.
        option_schema = {**schema, "required": [], "additionalProperties": False}
        return Draft202012Validator(option_schema).is_valid(context)

    @classmethod
    def _resolve_operand_target(
        cls,
        connection: sqlite3.Connection,
        check_id: str,
        operand_row: sqlite3.Row,
        geometric_bindings: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        resolved_geometric_id: str | None = None,
        measurement_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a public G operand, or a legacy non-v2 Metric/Region target."""

        qualifiers = _load_json(operand_row["qualifiers_json"], {})
        metric_properties = _load_json(operand_row["metric_properties_json"], {})
        alias = str(qualifiers.get("alias") or "")
        geometric_id = str(resolved_geometric_id or operand_row["object_id"])
        fixed_context = dict(measurement_context or {})
        if geometric_id.startswith("G_"):
            feature_rows = connection.execute(
                "SELECT feature.properties_json FROM ontology_relation relation "
                "JOIN ontology_concept feature ON feature.concept_id = relation.object_id "
                "WHERE relation.subject_id = ? AND relation.predicate = 'APPLIES_TO_FEATURE' "
                "AND feature.concept_type = 'feature_type' AND feature.status = 'active' "
                "ORDER BY relation.sort_order, feature.concept_id",
                (check_id,),
            ).fetchall()
            published_feature_kinds = [
                catalog_feature_kind(properties)
                for properties in (
                    _load_json(item["properties_json"], {}) for item in feature_rows
                )
            ]
            published_feature_kinds = [
                value for value in published_feature_kinds if value
            ]
            capability_binding = (geometric_bindings or {}).get(geometric_id)
            if capability_binding is None:
                return {
                    "alias": alias,
                    "geometric_id": geometric_id,
                    "feature_kinds": published_feature_kinds,
                    **({"measurement_context": fixed_context} if fixed_context else {}),
                }
            feature_kind = str(capability_binding["feature_kind"])
            applicable_kinds = geometric_feature_kinds(capability_binding)
            if applicable_kinds is not None and not set(published_feature_kinds).issubset(applicable_kinds):
                cls._invalid(
                    "A published Check and Worker G capability disagree on feature kind.",
                    {
                        "check_id": check_id,
                        "geometric_id": geometric_id,
                        "capability_feature_kind": feature_kind,
                        "published_feature_kinds": published_feature_kinds,
                    },
                )
            return {
                "alias": alias,
                "geometric_id": geometric_id,
                "feature_kind": feature_kind,
                "feature_kinds": published_feature_kinds,
                "feature_role": str(qualifiers.get("feature_role") or "body"),
                "scope_modes": list(capability_binding["scope_modes"]),
                "direction_modes": list(capability_binding["direction_modes"]),
                "requires_complete_inventory": list(
                    capability_binding["requires_complete_inventory"]
                ),
                "context_schema": dict(capability_binding["context_schema"]),
                **({"measurement_context": fixed_context} if fixed_context else {}),
            }
        if "worker_geometric_id" in metric_properties:
            feature_rows = connection.execute(
                "SELECT feature.concept_id, feature.properties_json FROM ontology_relation relation "
                "JOIN ontology_concept feature ON feature.concept_id = relation.object_id "
                "WHERE relation.subject_id = ? AND relation.predicate = 'APPLIES_TO_FEATURE' "
                "AND feature.concept_type = 'feature_type' AND feature.status = 'active' "
                "ORDER BY relation.sort_order, feature.concept_id",
                (check_id,),
            ).fetchall()
            return {
                "alias": alias,
                "metric_id": metric_properties["worker_geometric_id"],
                "quantity_id": metric_properties["quantity_id"],
                "geometric_id": geometric_id,
                "operand_text": qualifiers["operand_text"],
                "feature_type_ids": [str(item["concept_id"]) for item in feature_rows],
                "feature_kinds": [
                    _load_json(item["properties_json"], {})["worker_kind"]
                    for item in feature_rows
                ],
            }
        metric_id = str(
            metric_properties.get("worker_metric_id")
            or qualifiers.get("worker_metric_id")
            or ""
        )
        quantity_id = str(
            metric_properties.get("quantity_id") or qualifiers.get("quantity_id") or ""
        )
        if not alias or not metric_id or not quantity_id:
            cls._invalid(
                "An executable ontology operand lacks its alias or Metric capability mapping.",
                {"check_id": check_id, "operand_alias": alias},
            )

        region_rows = connection.execute(
            """
            SELECT relation.relation_id, relation.object_id, relation.qualifiers_json,
                   region.properties_json AS region_properties_json
            FROM ontology_relation AS relation
            JOIN ontology_concept AS region ON region.concept_id = relation.object_id
            WHERE relation.subject_id = ?
              AND relation.predicate = 'APPLIES_TO_REGION'
              AND region.concept_type = 'region_type'
              AND region.status = 'active'
            ORDER BY relation.sort_order, relation.relation_id
            """,
            (check_id,),
        ).fetchall()
        if not region_rows:
            # Compatibility for already-installed schema-1 publications. New
            # publications are rejected if they duplicate these selectors.
            legacy = {
                "alias": alias,
                "metric_id": metric_id,
                "quantity_id": quantity_id,
                "feature_type_id": str(qualifiers.get("feature_type_id") or ""),
                "region_type_id": str(qualifiers.get("region_type_id") or ""),
                "feature_kind": str(qualifiers.get("feature_kind") or ""),
                "region_role": str(qualifiers.get("region_role") or ""),
            }
            if not legacy["feature_kind"] or not legacy["region_role"]:
                cls._invalid(
                    "An operand has neither an APPLIES_TO_REGION path nor legacy selectors.",
                    {"check_id": check_id, "operand_alias": alias},
                )
            return legacy

        relation_payloads = [
            {
                "relation_id": str(row["relation_id"]),
                "object_id": str(row["object_id"]),
                "qualifiers": _load_json(row["qualifiers_json"], {}),
            }
            for row in region_rows
        ]
        selected = cls._select_region_relation_payload(
            check_id, alias, relation_payloads
        )
        region_id = str(selected["object_id"])
        region_row = next(row for row in region_rows if row["object_id"] == region_id)
        region_properties = _load_json(region_row["region_properties_json"], {})
        feature_rows = connection.execute(
            """
            SELECT feature.concept_id, feature.properties_json
            FROM ontology_relation AS parent
            JOIN ontology_concept AS feature ON feature.concept_id = parent.subject_id
            JOIN ontology_relation AS applies
              ON applies.object_id = feature.concept_id
             AND applies.subject_id = ?
             AND applies.predicate = 'APPLIES_TO_FEATURE'
            WHERE parent.predicate = 'HAS_REGION'
              AND parent.object_id = ?
              AND feature.concept_type = 'feature_type'
              AND feature.status = 'active'
            ORDER BY feature.concept_id
            """,
            (check_id, region_id),
        ).fetchall()
        if len(feature_rows) != 1:
            cls._invalid(
                "An operand Region must resolve to exactly one applicable Feature.",
                {
                    "check_id": check_id,
                    "operand_alias": alias,
                    "region_type_id": region_id,
                    "matching_feature_type_ids": [
                        str(row["concept_id"]) for row in feature_rows
                    ],
                },
            )
        feature = feature_rows[0]
        feature_properties = _load_json(feature["properties_json"], {})
        feature_kind = str(feature_properties.get("worker_kind") or "")
        region_role = str(region_properties.get("worker_role") or "")
        if not feature_kind or not region_role:
            cls._invalid(
                "Resolved Feature and Region concepts lack worker selectors.",
                {"check_id": check_id, "operand_alias": alias},
            )
        return {
            "alias": alias,
            "metric_id": metric_id,
            "quantity_id": quantity_id,
            "feature_type_id": str(feature["concept_id"]),
            "region_type_id": region_id,
            "feature_kind": feature_kind,
            "region_role": region_role,
        }

    @classmethod
    def _operation_for_operand(
        cls,
        operations: Sequence[PlanOperation],
        metric_id: str,
        quantity_id: str,
        *,
        check_id: str,
        alias: str,
    ) -> PlanOperation | None:
        matches = [
            operation
            for operation in operations
            if metric_id in operation.metric_ids
            and quantity_id in operation.required_quantities
        ]
        if len(matches) != 1:
            return None
        return matches[0]

    @staticmethod
    def _invalid(message: str, details: dict[str, Any] | None = None) -> None:
        raise DFMError("ontology_snapshot_invalid", message, details)
