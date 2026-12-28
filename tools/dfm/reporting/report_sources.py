"""Freeze per-Snapshot geometry provenance before live discovery rows change."""

from copy import deepcopy
from dataclasses import fields
import hashlib
import json
import re
from types import SimpleNamespace

from ..contracts import ArtifactRecord, DiscoverySnapshotRecord, PlanRecord, ProjectManifest
from ..errors import DFMError
from ..geometry.artifact_metadata import SHARED_GEOMETRY_KINDS


def discovery_snapshot_content_hash(
    snapshot: DiscoverySnapshotRecord, *, features, regions,
) -> str:
    """Reproduce the frozen Discovery identity from its named rows for report validation."""
    feature_by_id = {item.feature_id: item for item in features}
    region_by_id = {item.region_id: item for item in regions}
    if (not set(snapshot.feature_refs).issubset(feature_by_id)
            or not set(snapshot.region_refs).issubset(region_by_id)):
        raise DFMError("discovery_snapshot_invalid", "A frozen Discovery source row is missing.")
    selected = [feature_by_id[key] for key in snapshot.feature_refs]
    identity = {
        "input_hashes": snapshot.input_hashes,
        "process": snapshot.process,
        "confirmed_fact_refs": snapshot.confirmed_fact_refs,
        "observation_refs": snapshot.observation_refs,
        "feature_refs": snapshot.feature_refs,
        "region_refs": snapshot.region_refs,
        "fusion_link_refs": snapshot.fusion_link_refs,
        "provider_versions": snapshot.provider_versions,
    }
    if any(item.properties.get("region_review") == "user_confirmed" for item in selected):
        identity["region_content_sha256"] = {
            key: region_by_id[key].content_sha256 for key in snapshot.region_refs
        }
    identity.update({
        "worker_snapshot_id": snapshot.worker_snapshot_id,
        "feature_geometry": {item.feature_id: item.properties.get("geometry_refs", []) for item in selected},
        "coverage": snapshot.coverage,
        "annotations": snapshot.annotations,
        "relationships": snapshot.relationships,
        "forming_scopes": snapshot.forming_scopes,
        "feature_parts": {item.feature_id: item.properties.get("parts", {}) for item in selected},
    })
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


SOURCE_VERSION = "dfm.report-discovery-sources/v1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ARTIFACT_FIELDS = ("kind", "relative_path", "sha256", "size_bytes", "media_type")
_DESCRIPTOR_FIELDS = frozenset(field.name for field in fields(ArtifactRecord))
_REFERENCES = (
    ("features", "feature_id", "feature_refs"),
    ("observations", "observation_id", "observation_refs"),
    ("facts", "fact_id", "confirmed_fact_refs"),
    ("fusion_links", "fusion_link_id", "fusion_link_refs"),
    ("regions", "region_id", "region_refs"),
)


def _invalid(message):
    return DFMError("report_input_invalid", message)


def _index(rows, field):
    result = {}
    for row in rows:
        key = row.get(field) if isinstance(row, dict) else getattr(row, field)
        if not isinstance(key, str) or not key or key in result:
            raise _invalid("Frozen report source identities must be unique and nonempty.")
        result[key] = row
    return result


def same_discovery_artifact_source(left: ArtifactRecord, right: ArtifactRecord) -> bool:
    return all(getattr(left, field) == getattr(right, field) for field in _ARTIFACT_FIELDS)


def discovery_artifact_record(payload: dict) -> ArtifactRecord:
    # The metadata retains the full dict, including future nested extensions;
    # validation consumes only today's unchanged ArtifactRecord contract.
    return ArtifactRecord.from_dict({key: value for key, value in payload.items() if key in _DESCRIPTOR_FIELDS})


def resolve_registered_discovery_artifact(fixed: ArtifactRecord, registered: dict) -> ArtifactRecord:
    """Resolve path-based re-registration only from a sealed original descriptor."""
    if (type(fixed.size_bytes) is not int or fixed.size_bytes <= 0
            or not isinstance(fixed.sha256, str) or not _HASH.fullmatch(fixed.sha256)):
        raise _invalid("Fixed Discovery artifacts require a sealed byte count and SHA-256.")
    current = registered.get(fixed.artifact_id)
    if current is not None:
        if not same_discovery_artifact_source(fixed, current):
            raise _invalid("A registered artifact differs from the Plan's fixed Discovery source.")
        return current
    aliases = [item for item in registered.values() if same_discovery_artifact_source(fixed, item)]
    if (fixed.kind not in {*SHARED_GEOMETRY_KINDS, "scalar_field"}
            or not fixed.relative_path.startswith("artifacts/geometry_sessions/")
            or len(aliases) != 1):
        raise _invalid("A fixed Discovery artifact is missing or has no unique verified shared alias.")
    return aliases[0]


def _historical_artifacts(manifest, snapshot):
    """Recover original descriptors, never guess them from old artifact IDs.

    A new independent Plan may reuse a Discovery after a previous Run replaced
    its registrations. Only that exact frozen Snapshot in an existing project
    Plan/Run provides enough information to verify the replacement aliases.
    """
    sources = [*manifest.plans, *(PlanRecord.from_dict(run.plan_snapshot) for run in manifest.runs if run.plan_snapshot)]
    found = {}
    for source in sources:
        payload = (source.report_metadata or {}).get("discovery_sources")
        if not isinstance(payload, dict) or not any(isinstance(entry, dict) and
                isinstance(entry.get("snapshot"), dict) and entry["snapshot"].get("snapshot_id") == snapshot.snapshot_id
                for entry in payload.get("snapshots", [])):
            continue
        validated = validate_report_discovery_sources(source)
        entry = next(row for row in validated["snapshots"] if row["snapshot"]["snapshot_id"] == snapshot.snapshot_id)
        if DiscoverySnapshotRecord.from_dict(entry["snapshot"]).to_dict() != snapshot.to_dict():
            raise _invalid("Existing report Plans disagree about the fixed Discovery identity.")
        records = _index(validated["artifacts"], "artifact_id")
        for ref in snapshot.artifact_refs:
            record = records[ref]
            if ref in found and not same_discovery_artifact_source(
                    discovery_artifact_record(found[ref]), discovery_artifact_record(record)):
                raise _invalid("Existing report Plans disagree about a fixed Discovery artifact.")
            found.setdefault(ref, deepcopy(record))
    return found


def _required(plan):
    # The current Discovery also carries uncovered features with no executable
    # fragment. Superseded fragment history stays in Plan, not current sources.
    return list(dict.fromkeys([
        *plan.discovery_snapshot_refs,
        *(fragment.source_discovery_snapshot_id for fragment in plan.active_plan_fragments()),
    ]))


def _validate_entry(entry, plan):
    snapshot = DiscoverySnapshotRecord.from_dict(entry["snapshot"])
    if (snapshot.status != "frozen" or not _HASH.fullmatch(snapshot.content_sha256)
            or snapshot.process != plan.process or not snapshot.input_hashes
            or any(plan.input_hashes.get(key) != value for key, value in snapshot.input_hashes.items())):
        raise _invalid("Frozen Discovery sources differ from the fixed report inputs.")
    expected_refs = {table: getattr(snapshot, reference) for table, _, reference in _REFERENCES}
    if entry["references"] != expected_refs:
        raise _invalid("Frozen Discovery reference lists differ from their Snapshot.")
    features = _index(entry["geometry_features"], "feature_id")
    if set(features) != set(snapshot.feature_refs) or set(entry["region_content_hashes"]) != set(snapshot.region_refs):
        raise _invalid("Frozen Discovery geometry references are incomplete.")
    geometry = []
    for row in features.values():
        if (row["input_sha256"] not in snapshot.input_hashes.values()
                or not isinstance(row["geometry_refs"], list) or not isinstance(row["parts"], dict)
                or type(row["region_review"]) is not bool):
            raise _invalid("Frozen Discovery geometry has an invalid model or shape.")
        geometry.append(SimpleNamespace(feature_id=row["feature_id"], properties={
            "geometry_refs": row["geometry_refs"], "parts": row["parts"],
            "region_review": "user_confirmed" if row["region_review"] else None,
        }))
    regions = [SimpleNamespace(region_id=key, content_sha256=value)
               for key, value in entry["region_content_hashes"].items()]
    if discovery_snapshot_content_hash(snapshot, features=geometry, regions=regions) != snapshot.content_sha256:
        raise _invalid("Frozen Discovery geometry does not match its original Snapshot identity.")
    return snapshot


def validate_report_discovery_sources(plan: PlanRecord) -> dict:
    """Return a detached validated projection; never read live project rows."""
    try:
        payload = (plan.report_metadata or {}).get("discovery_sources")
        if not isinstance(payload, dict) or payload.get("schema_version") != SOURCE_VERSION:
            raise _invalid("The report Plan has no supported fixed Discovery sources.")
        entries = payload["snapshots"]
        snapshots = [_validate_entry(entry, plan) for entry in entries]
        index = _index(snapshots, "snapshot_id")
        if list(index) != _required(plan):
            raise _invalid("The report Plan's active Discovery sources are incomplete or out of order.")
        for fragment in plan.active_plan_fragments():
            snapshot = index[fragment.source_discovery_snapshot_id]
            if snapshot.worker_snapshot_id and fragment.snapshot_id != snapshot.worker_snapshot_id:
                raise _invalid("The report fragment differs from its fixed Discovery worker identity.")
        artifacts = [discovery_artifact_record(row) for row in payload["artifacts"]]
        expected_artifacts = {ref for item in snapshots for ref in item.artifact_refs}
        if set(_index(artifacts, "artifact_id")) != expected_artifacts:
            raise _invalid("Frozen Discovery artifact references are incomplete.")
        return deepcopy(payload)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _invalid("The report Plan's fixed Discovery sources are malformed.") from exc


def _discovery_support(manifest, snapshot):
    """Pin only the recognized kinds and supported operands for this discovery."""
    from ..discovery import discovery_capability_signature
    from ..ontology.store import supported_operand_ids
    from ..runtime.process import geometry_capability_identity

    discovery = manifest.capabilities.get("geometry_discovery") or {}
    cap = discovery.get("geometry_capability") or {}
    kinds, rows = cap.get("feature_kinds"), cap.get("geometrics")
    if (cap.get("contract_version") != "dfm.geometry/v2" or not snapshot.worker_snapshot_id
            or not isinstance(kinds, list) or not kinds or not isinstance(rows, list)):
        return None
    # The discovery cache pins this exact handshake per input. Never borrow a
    # newer session's declaration when appending to an older plan.
    if len(snapshot.input_hashes) != 1 or not all(isinstance(kind, str) and kind for kind in kinds):
        return None
    source = discovery.get("inputs", {}).get(next(iter(snapshot.input_hashes.values())), {})
    if (source.get("worker_snapshot_id") != snapshot.worker_snapshot_id
            or source.get("capability_signature") != discovery_capability_signature(cap)):
        return None
    try:
        operands = supported_operand_ids({
            row["geometric_id"]: row for row in rows if row["support_status"] == "supported"
        })
        return {"identity": geometry_capability_identity(cap), "feature_kinds": sorted(set(kinds)),
                "measurements": sorted(operands)}
    except (DFMError, KeyError, TypeError, ValueError):
        return None


def freeze_report_discovery_sources(manifest: ProjectManifest, plan: PlanRecord, *,
                                    parent_plan: PlanRecord | None = None) -> dict:
    """Pin new sources; inherit old Snapshot projections during incremental review.

    A Discovery identity covers geometry and references, not mutable Fact.value
    or semantic labels. Those values are intentionally absent. Execution facts
    remain in Plan bindings/Evaluation, and display projections belong to Plan.
    """
    inherited = {}
    inherited_artifacts = {}
    previous = {}
    if parent_plan is not None and (parent_plan.report_metadata or {}).get("discovery_sources") is not None:
        previous = validate_report_discovery_sources(parent_plan)
        inherited = {entry["snapshot"]["snapshot_id"]: entry for entry in previous["snapshots"]}
        inherited_artifacts = _index(previous["artifacts"], "artifact_id")
    live_snapshots = _index(manifest.discovery_snapshots, "snapshot_id")
    live_artifacts = _index(manifest.artifacts, "artifact_id")
    entries = []
    artifacts = {}
    historical = {}
    for key in _required(plan):
        if key in inherited:
            entry = deepcopy(inherited[key])
        else:
            snapshot = live_snapshots.get(key)
            if snapshot is None:
                raise _invalid("A new report Plan's Discovery Snapshot is missing.")
            references = {}
            for table, identity, reference in _REFERENCES:
                wanted = getattr(snapshot, reference)
                values = _index(getattr(manifest, table), identity)
                if not set(wanted).issubset(values):
                    raise _invalid("A new report Plan's Discovery source row is missing.")
                if table == "observations" and any(values[ref].input_id not in plan.input_ids for ref in wanted):
                    raise _invalid("Discovery observations belong to another model input.")
                references[table] = list(wanted)
            feature_index = _index(manifest.features, "feature_id")
            region_index = _index(manifest.regions, "region_id")
            entry = {
                "snapshot": snapshot.to_dict(), "references": references,
                "geometry_features": [{
                    "feature_id": ref, "input_sha256": feature_index[ref].input_sha256,
                    "geometry_refs": deepcopy(feature_index[ref].properties.get("geometry_refs", [])),
                    "parts": deepcopy(feature_index[ref].properties.get("parts", {})),
                    "region_review": feature_index[ref].properties.get("region_review") == "user_confirmed",
                } for ref in snapshot.feature_refs],
                "region_content_hashes": {ref: region_index[ref].content_sha256 for ref in snapshot.region_refs},
            }
            support = _discovery_support(manifest, snapshot)
            if support is not None:
                entry["worker_support"] = support
        snapshot = _validate_entry(entry, plan)
        entries.append(entry)
        for ref in snapshot.artifact_refs:
            candidate = inherited_artifacts.get(ref) if key in inherited else None
            if candidate is None:
                record = live_artifacts.get(ref)
                if record is None:
                    if key not in historical:
                        historical[key] = _historical_artifacts(manifest, snapshot)
                    candidate = historical[key].get(ref)
                    if candidate is None:
                        raise _invalid("A fixed Discovery artifact has no original descriptor in the project.")
                else:
                    candidate = record.to_dict()
            resolve_registered_discovery_artifact(discovery_artifact_record(candidate), live_artifacts)
            if ref in artifacts and artifacts[ref] != candidate:
                raise _invalid("Discovery Snapshots disagree about a shared artifact identity.")
            artifacts[ref] = deepcopy(candidate)
    return {**deepcopy(previous), "schema_version": SOURCE_VERSION, "snapshots": entries,
            "artifacts": [artifacts[key] for key in sorted(artifacts)]}
