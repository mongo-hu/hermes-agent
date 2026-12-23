"""Immutable report-only projection of a validated ontology publication.

This module never selects rules or changes evaluation/worker contracts.  A
catalog describes the published scope, including categories without checks.
"""

from __future__ import annotations

from copy import deepcopy
import json
import re
import sqlite3
from typing import Any, Mapping, TYPE_CHECKING

from .errors import DFMError

if TYPE_CHECKING:
    from .contracts import PlanRecord


REPORT_CATALOG_VERSION = "dfm.report-catalog/v1"
REPORT_METADATA_VERSION = "dfm.report-metadata/v1"
REPORT_FORMAT_VERSION = "dfm-html-runtime/v2"
CATEGORY_ORDER_VERSION = "dfm.risk-category-order/v1"
DISPLAY_TERMS_VERSION = "dfm.report-display-terms/v1"
CATEGORY_ORDER = (
    "RISK_THK", "RISK_DRAFT", "RISK_FILLET", "RISK_STEEL",
    "RISK_INJECT", "RISK_ASM", "RISK_UNDERCUT", "RISK_EJECT",
)


def _invalid(message: str) -> DFMError:
    return DFMError("report_catalog_invalid", message)


def _json(row: sqlite3.Row, key: str, default: Any) -> Any:
    return json.loads(row[key]) if key in row.keys() and row[key] else default


def _concept(row: sqlite3.Row, identifier: str) -> dict[str, Any]:
    return {
        identifier: row["concept_id"],
        "name": str(row["name_zh"] or row["name_en"] or "").strip(),
        "definition": row["definition"] or "",
    }


def _display_terms(connection, active, relations, check_ids, process_id):
    """Project names only from this publication's process/check closure."""
    wanted = set()
    operands = []
    for relation in relations:
        if relation["subject_id"] not in {*check_ids, process_id}:
            continue
        if relation["predicate"] not in {"USES_OPERAND", "REQUIRES_FACTOR"}:
            continue
        concept = active.get(relation["object_id"])
        if concept is None:
            raise _invalid("A display term points outside the active publication closure.")
        wanted.add(concept["concept_id"])
        if relation["predicate"] == "USES_OPERAND":
            alias = _json(relation, "qualifiers_json", {}).get("alias")
            if not isinstance(alias, str) or not alias:
                raise _invalid("A published report operand has no stable alias.")
            operands.append({"check_id": relation["subject_id"], "alias": alias,
                             "concept_id": concept["concept_id"]})
    concepts = []
    for key in sorted(wanted):
        row = active[key]
        properties = _json(row, "properties_json", {})
        concepts.append({**_concept(row, "concept_id"), "kind": row["concept_type"],
                         "runtime_key": properties.get("runtime_key", ""),
                         "unit": _json(row, "data_schema_json", {}).get("unit", "")})
    options = [{"factor_id": row["factor_id"], "name": row["name_zh"],
                "value": _json(row, "value_json", None)}
               for row in connection.execute("SELECT * FROM factor_option WHERE status='active' ORDER BY factor_id, sort_order, option_code")
               if row["factor_id"] in wanted]
    return {"contract_version": DISPLAY_TERMS_VERSION, "concepts": concepts,
            "operands": operands, "factor_options": options}


def compile_report_catalog(
    connection: sqlite3.Connection, identity: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Read report data through the same SQLite connection as rule compilation.

    No risk concepts/relations means a legitimate legacy publication.  Broken
    endpoints or an empty active catalog are errors, never a legacy fallback.
    """
    source = dict(identity)
    installed = connection.execute("SELECT * FROM snapshot_metadata").fetchone()
    if installed is None or any(installed[key] != value for key, value in source.items()):
        raise DFMError("report_snapshot_mismatch", "The report catalog and compiled rules must use one publication.")
    concepts = connection.execute("SELECT * FROM ontology_concept ORDER BY concept_id").fetchall()
    relations = connection.execute(
        "SELECT * FROM ontology_relation ORDER BY sort_order, relation_id"
    ).fetchall()
    risk_rows = [row for row in concepts if row["concept_type"] == "risk_category"]
    risk_relations = [row for row in relations if row["predicate"] == "HAS_RISK_CATEGORY"]
    if not risk_rows and not risk_relations:
        return None

    active = {row["concept_id"]: row for row in concepts if row["status"] == "active"}
    categories = {
        row["concept_id"]: _concept(row, "category_id")
        for row in risk_rows if row["status"] == "active"
    }
    rank = {identifier: index for index, identifier in enumerate(CATEGORY_ORDER)}
    category_order = sorted(categories, key=lambda key: (rank.get(key, len(rank)), key))
    process_id = f"process.{source['process']}"
    check_ids = list(dict.fromkeys(
        row["object_id"] for row in relations
        if row["subject_id"] == process_id and row["predicate"] == "HAS_CHECK"
        and row["object_id"] in active
        and active[row["object_id"]]["concept_type"] == "check"
    ))
    checks = {
        key: {**_concept(active[key], "check_id"), "risk_category_ids": [],
              "feature_type_ids": [], "rule_version_ids": []}
        for key in check_ids
    }
    for row in risk_relations:
        if row["subject_id"] not in checks or row["object_id"] not in categories:
            raise _invalid("A published risk assignment must resolve to an active check and category in scope.")
        values = checks[row["subject_id"]]["risk_category_ids"]
        if row["object_id"] not in values:
            values.append(row["object_id"])
    features: dict[str, dict[str, Any]] = {}
    for row in relations:
        if row["predicate"] != "APPLIES_TO_FEATURE" or row["subject_id"] not in checks:
            continue
        feature = active.get(row["object_id"])
        if feature is None or feature["concept_type"] != "feature_type":
            raise _invalid("A published check references an unavailable feature type.")
        features[row["object_id"]] = {
            **_concept(feature, "feature_type_id"),
            "feature_kind": _json(feature, "properties_json", {}).get("feature_kind", ""),
        }
        values = checks[row["subject_id"]]["feature_type_ids"]
        if row["object_id"] not in values:
            values.append(row["object_id"])
    rules = []
    for row in connection.execute("SELECT * FROM rule_version WHERE status = 'released' ORDER BY rule_version_id"):
        if row["check_id"] not in checks:
            raise _invalid("A published report rule must resolve to a check in scope.")
        rules.append({
            **{key: row[key] for key in (
                "rule_version_id", "rule_id", "check_id", "version", "name",
                "explanation_text", "recommendation_template", "content_sha256",
            )},
            "conditions": _json(row, "conditions_json", []),
            "acceptance_criteria": _json(row, "acceptance_criteria_json", []),
            "evaluation_gate": _json(row, "evaluation_gate_json", None),
            "comparison_operand_alias": row["comparison_operand_alias"] if "comparison_operand_alias" in row.keys() else "",
            "citation_refs": _json(row, "citation_refs_json", []),
        })
        checks[row["check_id"]]["rule_version_ids"].append(row["rule_version_id"])
    category_rank = {key: index for index, key in enumerate(category_order)}
    for check in checks.values():
        check["risk_category_ids"].sort(key=category_rank.__getitem__)
    catalog = {
        "contract_version": REPORT_CATALOG_VERSION,
        "source": source,
        "order_version": CATEGORY_ORDER_VERSION,
        "category_order": category_order,
        "categories": [categories[key] for key in category_order],
        "checks": list(checks.values()),
        "feature_types": [features[key] for key in sorted(features)],
        "rules": rules,
        "display_terms": _display_terms(connection, active, relations, check_ids, process_id),
    }
    validate_report_catalog(catalog, snapshot_id=source["snapshot_id"], snapshot_sha256=source["content_sha256"])
    return catalog


def validate_report_catalog(
    catalog: Mapping[str, Any], *, snapshot_id: str, snapshot_sha256: str
) -> None:
    """Validate identity and projection references without changing frozen data."""
    if not isinstance(catalog, dict) or catalog.get("contract_version") != REPORT_CATALOG_VERSION:
        raise _invalid("Unsupported report catalog contract.")
    source = catalog.get("source")
    if not isinstance(source, dict) or (
        not snapshot_id or not re.fullmatch(r"[0-9a-f]{64}", snapshot_sha256)
        or source.get("snapshot_id") != snapshot_id
        or source.get("content_sha256") != snapshot_sha256
    ):
        raise DFMError("report_snapshot_mismatch", "The report catalog does not match the plan publication.")
    tables: dict[str, dict[str, Any]] = {}
    for name, identifier in (
        ("categories", "category_id"), ("checks", "check_id"),
        ("feature_types", "feature_type_id"), ("rules", "rule_version_id"),
    ):
        rows = catalog.get(name)
        if not isinstance(rows, list):
            raise _invalid(f"Report catalog {name} must be a list.")
        values = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get(identifier), str) or not row[identifier]:
                raise _invalid(f"Report catalog {name} requires stable identities.")
            if row[identifier] in values or not isinstance(row.get("name"), str) or not row["name"].strip():
                raise _invalid(f"Report catalog {name} requires unique identities and nonempty names.")
            values[row[identifier]] = row
        tables[name] = values
    order = catalog.get("category_order")
    if (not tables["categories"] or not isinstance(order, list)
            or any(not isinstance(key, str) for key in order)
            or len(order) != len(set(order)) or set(order) != set(tables["categories"])
            or not isinstance(catalog.get("order_version"), str) or not catalog["order_version"]):
        raise _invalid("Report category order must contain every published category exactly once.")
    for check in tables["checks"].values():
        for field, target in (("risk_category_ids", "categories"), ("feature_type_ids", "feature_types"), ("rule_version_ids", "rules")):
            refs = check.get(field)
            if (not isinstance(refs, list) or any(not isinstance(key, str) for key in refs)
                    or len(refs) != len(set(refs)) or not set(refs).issubset(tables[target])):
                raise _invalid(f"Report check contains unresolved {field}.")
        for rule_id in check["rule_version_ids"]:
            if tables["rules"][rule_id].get("check_id") != check["check_id"]:
                raise _invalid("Report rule ownership differs from the check projection.")
    for rule in tables["rules"].values():
        check = tables["checks"].get(rule.get("check_id"))
        if check is None or rule["rule_version_id"] not in check["rule_version_ids"]:
            raise _invalid("A report rule has no matching check projection.")
    terms = catalog.get("display_terms")
    if terms is not None:
        if not isinstance(terms, dict) or terms.get("contract_version") != DISPLAY_TERMS_VERSION:
            raise _invalid("Unsupported report display terms.")
        if any(not isinstance(terms.get(key), list) for key in ("concepts", "operands", "factor_options")):
            raise _invalid("Report display term collections must be explicit arrays.")
        concepts = {}
        for row in terms["concepts"]:
            if (not isinstance(row, dict) or not isinstance(row.get("concept_id"), str) or not row["concept_id"]
                    or row["concept_id"] in concepts or not isinstance(row.get("name"), str) or not row["name"].strip()
                    or not isinstance(row.get("runtime_key"), str) or not isinstance(row.get("unit"), (str, type(None)))):
                raise _invalid("Invalid report display concept.")
            concepts[row["concept_id"]] = row
        aliases = set()
        for row in terms["operands"]:
            if (not isinstance(row, dict) or row.get("check_id") not in tables["checks"]
                    or row.get("concept_id") not in concepts or not isinstance(row.get("alias"), str) or not row["alias"]):
                raise _invalid("Invalid report operand display name.")
            key = (row["check_id"], row["alias"])
            if key in aliases:
                raise _invalid("Duplicate report operand alias.")
            aliases.add(key)
        for row in terms["factor_options"]:
            if (not isinstance(row, dict) or row.get("factor_id") not in concepts
                    or not isinstance(row.get("name"), str) or not row["name"] or "value" not in row):
                raise _invalid("Invalid report factor option display name.")


def freeze_report_metadata(
    catalog: dict[str, Any] | None, *, snapshot_id: str, snapshot_sha256: str
) -> dict[str, Any]:
    if catalog is None:
        raise DFMError(
            "report_catalog_missing",
            "当前规则包缺少新报告所需的风险分类目录。请检查规则源和固定版本，"
            "同步包含风险分类的已批准规则包后重新创建分析。",
        )
    validate_report_catalog(catalog, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256)
    return {
        "contract_version": REPORT_METADATA_VERSION,
        "report_format_version": REPORT_FORMAT_VERSION,
        "source": deepcopy(catalog["source"]),
        "report_catalog": deepcopy(catalog),
    }


def require_report_support(
    plan: PlanRecord, *, supported_formats: tuple[str, ...] = (REPORT_FORMAT_VERSION,)
) -> None:
    """Guard execution, resume and regeneration; unknown versions remain readable.

    A compatibility-only client passes ``supported_formats=()``.  Merely
    reading or serializing a plan must not invoke this execution guard.
    """
    require_report_header(plan.report_metadata, plan.ontology_snapshot_id, plan.ontology_snapshot_sha256,
                          supported_formats=supported_formats)


def require_report_header(metadata, snapshot_id, snapshot_sha256, *, supported_formats):
    if metadata is None:
        return
    if (metadata.get("contract_version") != REPORT_METADATA_VERSION
            or metadata.get("report_format_version") not in supported_formats):
        raise DFMError("report_version_unsupported", "This client cannot continue or regenerate the report format pinned by this plan.")
    catalog = metadata.get("report_catalog")
    validate_report_catalog(catalog, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256)
    if metadata.get("source") != catalog["source"]:
        raise DFMError("report_snapshot_mismatch", "Report metadata and catalog sources differ.")


def select_report_metadata(
    catalog: dict[str, Any] | None, *, snapshot_id: str, snapshot_sha256: str,
    enabled: bool = False, parent_plan: PlanRecord | None = None,
) -> dict[str, Any] | None:
    """Pin new reports explicitly; continuation inherits its original format."""
    if parent_plan is not None:
        require_report_support(parent_plan)
        if parent_plan.report_metadata is None:
            return None
        if (snapshot_id, snapshot_sha256) != (
            parent_plan.ontology_snapshot_id, parent_plan.ontology_snapshot_sha256,
        ):
            raise DFMError("report_snapshot_mismatch", "A report continuation must keep its original publication.")
        return deepcopy(parent_plan.report_metadata)
    if not enabled:
        return None
    return freeze_report_metadata(catalog, snapshot_id=snapshot_id, snapshot_sha256=snapshot_sha256)
