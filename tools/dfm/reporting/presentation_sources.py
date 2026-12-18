"""Freeze the small report-only semantic projection at Plan creation.

Discovery's existing digest does not cover feature labels or Fact.value. This
separate Plan projection has its own content digest; it does not redefine that
identity or let a renderer read mutable project text. It is an internal source,
not the public HTML whitelist or an instruction to display every string.
"""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import re

from ..contracts import PlanRecord, ProjectManifest
from ..errors import DFMError
from .report_sources import validate_report_discovery_sources


PRESENTATION_VERSION = "dfm.report-presentation-sources/v1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_REPORT_FACT_NAMES = ("material", "mat_family", "process")


def _invalid(message):
    return DFMError("report_presentation_sources_invalid", message)


def _digest(payload):
    try:
        raw = json.dumps({key: value for key, value in payload.items() if key != "content_sha256"},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise _invalid("Report presentation sources must contain finite JSON data.") from exc
    return hashlib.sha256(raw).hexdigest()


def _index(rows, field):
    if not isinstance(rows, list):
        raise _invalid("Report presentation source tables must be explicit lists.")
    result = {}
    for row in rows:
        key = row.get(field) if isinstance(row, dict) else getattr(row, field, None)
        if not isinstance(key, str) or not key or key in result:
            raise _invalid("Report presentation source identities must be unique and nonempty.")
        result[key] = row
    return result


def _text(value, *, required=False):
    if not isinstance(value, str) or (required and not value):
        raise _invalid("Report semantic names and descriptions must be text.")
    return value


def _refs(value):
    if (not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value)
            or len(value) != len(set(value))):
        raise _invalid("Report semantic references must be explicit unique identities.")
    return set(value)


def _fact_refs(plan, snapshot):
    return set(snapshot.get("confirmed_fact_refs", [])) | {
        ref for fragment in plan.active_plan_fragments()
        if fragment.source_discovery_snapshot_id == snapshot["snapshot_id"]
        for ref in fragment.confirmed_fact_refs
    }


def _validate_entry(entry, source, plan):
    snapshot = source["snapshot"]
    if (entry["snapshot_id"] != snapshot["snapshot_id"]
            or entry["discovery_content_sha256"] != snapshot["content_sha256"]):
        raise _invalid("Report semantic sources do not match their fixed Discovery identity.")
    features = _index(entry["features"], "feature_id")
    regions = _index(entry["regions"], "region_id")
    if list(features) != source["references"]["features"] or list(regions) != source["references"]["regions"]:
        raise _invalid("Report semantic sources must contain every fixed feature and region in order.")
    geometry = _index(source["geometry_features"], "feature_id")
    viewer_numbers = []
    for key, row in features.items():
        if row["input_sha256"] != geometry[key]["input_sha256"] or not _refs(row["region_refs"]).issubset(regions):
            raise _invalid("A report feature name belongs to a foreign input or region.")
        _text(row["kind"], required=True)
        _text(row["label"])
        _text(row["description"])
        if "viewer_number" in row:
            number = row["viewer_number"]
            if type(number) is not int or number < 1 or number in viewer_numbers:
                raise _invalid("Fixed Viewer numbers must be positive and unique within a Discovery.")
            viewer_numbers.append(number)
    for row in regions.values():
        if (row["input_sha256"] not in snapshot["input_hashes"].values()
                or not _refs(row["feature_refs"]).issubset(features)
                or row["mode"] not in {"bbox", "topology_refs", "topology_complement", "whole_model"}):
            raise _invalid("A report region name belongs to a foreign input, feature or selection mode.")
        _text(row["semantic_label"])
        _text(row["role"])
    facts = _index(entry["report_facts"], "fact_id")
    if "plan_report_fact_refs" in entry:
        # Report context is fixed at Plan creation even when no rule could be
        # bound for that context. It is not an execution-fragment dependency.
        if _refs(entry["plan_report_fact_refs"]) != set(facts):
            raise _invalid("Plan report fact identities differ from their fixed values.")
    elif not set(facts).issubset(_fact_refs(plan, snapshot)):
        # Older projections retain their original provenance contract. Do not
        # silently refill an inherited Snapshot from current project facts.
        raise _invalid("Report facts are not referenced by their fixed Discovery or active fragments.")
    names = []
    for row in facts.values():
        if row["name"] not in _REPORT_FACT_NAMES or row["name"] in names:
            raise _invalid("Only one explicitly referenced value per report fact name is permitted.")
        names.append(row["name"])
        _text(row["value"], required=True)
        if row["unit"] is not None:
            _text(row["unit"])
        if row["name"] == "process" and row["value"] != plan.process:
            raise _invalid("The report process differs from the fixed Plan.")


def validate_report_presentation_sources(plan: PlanRecord) -> dict:
    """Validate and detach saved report sources without reading live labels."""
    payload = (plan.report_metadata or {}).get("presentation_sources")
    if payload is None:
        raise DFMError("report_presentation_sources_missing",
                       "This report Plan has no fixed presentation sources; create an independent new analysis.")
    try:
        if (not isinstance(payload, dict) or payload.get("schema_version") != PRESENTATION_VERSION
                or not isinstance(payload.get("content_sha256"), str)
                or not _HASH.fullmatch(payload["content_sha256"])
                or _digest(payload) != payload["content_sha256"]):
            raise _invalid("The report presentation source identity or content digest is invalid.")
        sources = validate_report_discovery_sources(plan)
        index = _index(payload["snapshots"], "snapshot_id")
        if list(index) != [entry["snapshot"]["snapshot_id"] for entry in sources["snapshots"]]:
            raise _invalid("The report presentation Snapshot set is incomplete or out of order.")
        for source in sources["snapshots"]:
            _validate_entry(index[source["snapshot"]["snapshot_id"]], source, plan)
        return deepcopy(payload)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _invalid("The report Plan's presentation sources are malformed.") from exc


def freeze_report_presentation_sources(manifest: ProjectManifest, plan: PlanRecord, *,
                                       parent_plan: PlanRecord | None = None) -> dict:
    """Freeze new Snapshot semantics and inherit existing Snapshot projections.

    No historical v2 Plan is silently upgraded from mutable live rows. A
    continuation must supply its parent's valid presentation projection.
    """
    sources = validate_report_discovery_sources(plan)
    previous = validate_report_presentation_sources(parent_plan) if parent_plan is not None else {}
    inherited = _index(previous.get("snapshots", []), "snapshot_id")
    features = _index(manifest.features, "feature_id")
    viewer_numbers = {feature.feature_id: index + 1 for index, feature in enumerate(manifest.features)}
    regions = _index(manifest.regions, "region_id")
    facts = _index(manifest.facts, "fact_id")
    entries = []
    for source in sources["snapshots"]:
        snapshot = source["snapshot"]
        key = snapshot["snapshot_id"]
        if key in inherited:
            entry = deepcopy(inherited[key])
        else:
            wanted_features, wanted_regions = source["references"]["features"], source["references"]["regions"]
            if not set(wanted_features).issubset(features) or not set(wanted_regions).issubset(regions):
                raise _invalid("A new report semantic source row is missing.")
            geometry = _index(source["geometry_features"], "feature_id")
            for ref in wanted_features:
                live, fixed = features[ref], geometry[ref]
                if (live.input_sha256 != fixed["input_sha256"]
                        or live.properties.get("geometry_refs", []) != fixed["geometry_refs"]
                        or live.properties.get("parts", {}) != fixed["parts"]):
                    raise _invalid("A live feature no longer belongs to the new Plan's fixed Discovery geometry.")
            for ref in wanted_regions:
                regions[ref].validate()
                if regions[ref].content_sha256 != source["region_content_hashes"][ref]:
                    raise _invalid("A live region no longer belongs to the new Plan's fixed Discovery identity.")
            fact_refs = _fact_refs(plan, snapshot)
            if not fact_refs.issubset(facts):
                raise _invalid("A fixed report fact reference is missing.")
            # Material can explain an uncovered rule combination precisely
            # when it is absent from every successful binding. Capture the
            # current confirmed global report context here, independently of
            # execution refs. Manifest confirmation is append-only: match the
            # service's last confirmed global value for each whitelisted name.
            selected = {fact.name: fact for fact in manifest.facts
                        if fact.name in _REPORT_FACT_NAMES
                        and fact.status == "confirmed" and fact.check_id is None and fact.feature_id is None}
            entry = {
                "snapshot_id": key, "discovery_content_sha256": snapshot["content_sha256"],
                "features": [{
                    "feature_id": ref, "input_sha256": features[ref].input_sha256, "kind": features[ref].kind,
                    "viewer_number": viewer_numbers[ref],
                    "label": features[ref].properties.get("label", ""),
                    "description": features[ref].properties.get("description", ""),
                    "region_refs": list(features[ref].region_refs),
                } for ref in wanted_features],
                "regions": [{
                    "region_id": ref, "input_sha256": regions[ref].input_sha256,
                    "semantic_label": regions[ref].semantic_label, "role": regions[ref].role,
                    "mode": regions[ref].mode, "feature_refs": list(regions[ref].feature_refs),
                } for ref in wanted_regions],
                "report_facts": [{"fact_id": selected[name].fact_id, "name": name,
                                  "value": deepcopy(selected[name].value), "unit": selected[name].unit}
                                 for name in _REPORT_FACT_NAMES if name in selected],
                "plan_report_fact_refs": [selected[name].fact_id for name in _REPORT_FACT_NAMES if name in selected],
            }
        _validate_entry(entry, source, plan)
        entries.append(entry)
    payload = {**deepcopy(previous), "schema_version": PRESENTATION_VERSION, "snapshots": entries}
    payload["content_sha256"] = _digest(payload)
    # Run the same reader validator before returning a new candidate.
    projected = replace(plan, report_metadata={**deepcopy(plan.report_metadata or {}), "presentation_sources": payload})
    return validate_report_presentation_sources(projected)
