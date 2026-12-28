"""Seal the complete, immutable input for a v2 report without rendering it.

The caller owns the manifest transaction which registers this artifact and
enters REPORTING.  A completed file left before that transaction can be reused;
an existing file is never replaced.  This is an internal engineering document,
not the whitelist of data allowed into the delivered HTML.
"""

from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
from typing import Any, NamedTuple
from uuid import uuid4

from ..contracts import (
    ArtifactRecord, GeometricResultRecord, PlanRecord, ProjectManifest, RunRecord, RunStatus,
    validate_result_manifest_mesh_binding,
)
from ..errors import DFMError
from ..evaluation.cases import evaluation_cases, geometric_operand_matches, rule_case_key
from ..geometry.artifact_metadata import SHARED_GEOMETRY_KINDS, inspect_geometry_file
from ..report_catalog import REPORT_FORMAT_VERSION, require_report_support
from ..runtime.result_documents import SMALL_RESULT_KINDS, read_result_document
from .display_name import validate_frozen_display_name
from .report_sources import (
    discovery_artifact_record, resolve_registered_discovery_artifact, same_discovery_artifact_source,
    validate_report_discovery_sources,
)
from .presentation_sources import validate_report_presentation_sources


REPORT_INPUT_KIND = "dfm_report_input"
_SOURCE_KINDS = frozenset({
    "evaluations", "geometric_results", "result_manifest", "render_scene",
    "topology_map", "scalar_field", "evidence", "evidence_records",
    "evidence_geometry", "evidence_image", "drawing_observations",
})
_REQUIRED_KINDS = frozenset({"evaluations", "geometric_results", "result_manifest"})
_OBJECT_KINDS = frozenset({"result_manifest", "evidence", "evidence_records", "evidence_geometry", "scalar_field"})
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_PUBLIC_NUMBER = re.compile(r"DFM-[0-9A-F]{24}\Z")
_ENVELOPE_KEYS = frozenset({"report_id", "created_at", "content_sha256"})


def _invalid(message: str) -> DFMError:
    return DFMError("report_input_invalid", message)


def _encoded(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise _invalid("Report input must contain finite JSON data.") from exc


def _decode(raw: bytes) -> dict[str, Any]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON object key")
            result[key] = value
        return result

    def finite(value):
        raise ValueError(f"Non-finite JSON value: {value}")

    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=finite)
    except (ValueError, UnicodeError) as exc:
        raise _invalid("A report source is not valid finite JSON.") from exc
    if not isinstance(value, dict):
        raise _invalid("A report source must contain a JSON object.")
    return value


def _path(project_dir: Path, relative_path: str, *, must_exist: bool = True) -> Path:
    if (not relative_path or "\\" in relative_path
            or PureWindowsPath(relative_path).drive
            or PurePosixPath(relative_path).is_absolute()
            or any(part in {"..", "."} for part in relative_path.split("/"))):
        raise _invalid("A report source has an invalid project-relative path.")
    root = project_dir.resolve()
    path = (root / relative_path).resolve()
    if not path.is_relative_to(root) or (must_exist and not path.is_file()):
        raise _invalid("A report source is missing or outside the project.")
    return path


def _verified_bytes(project_dir: Path, record: Any, *, retain: bool = True) -> bytes:
    path = _path(project_dir, record.relative_path)
    if (type(record.size_bytes) is not int or record.size_bytes <= 0
            or not isinstance(record.sha256, str) or not _HASH.fullmatch(record.sha256)):
        raise _invalid("Report sources require a sealed byte count and SHA-256.")
    try:
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            chunks = []
            file_digest = getattr(hashlib, "file_digest", None)
            if not retain and file_digest is not None:
                # Reopen and hash every byte. No file position is needed afterwards.
                digest = file_digest(stream, "sha256")
            else:
                # Callers that decode the source need the bytes. Older Python
                # versions without file_digest also use this streaming path.
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                    if retain:
                        chunks.append(chunk)
            after = os.fstat(stream.fileno())
        current = path.stat()
    except OSError as exc:
        raise _invalid("A report source could not be read.") from exc
    signature = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if (signature(before) != signature(after) or signature(after) != signature(current)
            or after.st_size != record.size_bytes or digest.hexdigest() != record.sha256):
        raise _invalid("A report source changed or does not match its registered bytes/hash.")
    return b"".join(chunks)


def _artifact_payload(project_dir: Path, artifact: ArtifactRecord) -> dict[str, Any] | None:
    # Reuse the existing bounded result document reader and streaming mesh
    # inspector.  Neither cache is trusted when sealing or reopening a report.
    path = _path(project_dir, artifact.relative_path)
    if (type(artifact.size_bytes) is not int or artifact.size_bytes <= 0
            or not isinstance(artifact.sha256, str) or not _HASH.fullmatch(artifact.sha256)):
        raise _invalid("Report sources require a sealed byte count and SHA-256.")
    try:
        if artifact.kind in SMALL_RESULT_KINDS:
            return read_result_document(path, artifact.kind, sha256=artifact.sha256,
                                        size_bytes=artifact.size_bytes, force=True)
        if artifact.kind in SHARED_GEOMETRY_KINDS:
            info = inspect_geometry_file(path, artifact.kind, force=True)
            if (info.size_bytes, info.sha256) != (artifact.size_bytes, artifact.sha256):
                raise _invalid("A report mesh differs from its registered bytes/hash.")
            return info.metadata
        raw = _verified_bytes(project_dir, artifact, retain=artifact.kind in _OBJECT_KINDS)
        return _decode(raw) if artifact.kind in _OBJECT_KINDS else None
    except (OSError, ValueError, TypeError) as exc:
        raise _invalid("A report source cannot be verified.") from exc


def _index(rows: list[Any], field: str) -> dict[str, Any]:
    values = {}
    for row in rows:
        key = row.get(field) if isinstance(row, dict) else getattr(row, field, None)
        if not isinstance(key, str) or not key or key in values:
            raise _invalid(f"Report {field} identities must be nonempty and unique.")
        values[key] = row
    return values


def _references(value: Any) -> set[str]:
    if (not isinstance(value, list) or any(not isinstance(ref, str) or not ref for ref in value)
            or len(value) != len(set(value))):
        raise _invalid("Report references must be explicit unique string identities.")
    return set(value)


def _fixed_shared_sources(discovery: dict, registered: dict, candidates: list[ArtifactRecord]) -> list[ArtifactRecord]:
    """Resolve immutable shared files across the existing path-based registration.

    Batch publication may replace an artifact ID while retaining the exact
    geometry-session file. Discovery keeps its original descriptor; the Run's
    descriptor is used for result-manifest references without duplicating bytes.
    No removed, unsealed, relocated or changed file becomes an alias.
    """
    selected = {}
    for row in discovery["artifacts"]:
        fixed = discovery_artifact_record(row)
        resolve_registered_discovery_artifact(fixed, registered)
        same_id = [item for item in candidates if item.artifact_id == fixed.artifact_id]
        if any(not same_discovery_artifact_source(fixed, item) for item in same_id):
            raise _invalid("A report candidate replaces a fixed Discovery artifact.")
        equivalents = [item for item in candidates if same_discovery_artifact_source(fixed, item)]
        if len(equivalents) > 1:
            raise _invalid("A shared report source has ambiguous Run identities.")
        candidate = equivalents[0] if equivalents else fixed
        previous = selected.get(candidate.relative_path)
        if previous is not None and not same_discovery_artifact_source(previous, candidate):
            raise _invalid("Fixed Discovery sources disagree about shared file contents.")
        selected[candidate.relative_path] = candidate
    return list(selected.values())


def _frozen_plan(run: RunRecord) -> PlanRecord:
    if not run.plan_snapshot:
        raise _invalid("A new report requires the Run's fixed Plan snapshot.")
    try:
        plan = PlanRecord.from_dict(run.plan_snapshot)
    except (TypeError, ValueError) as exc:
        raise _invalid("The Run's fixed Plan is invalid.") from exc
    if run.plan_id != plan.plan_id or not plan.report_metadata:
        raise _invalid("The report Run and its fixed Plan do not match.")
    require_report_support(plan)
    validate_frozen_display_name(plan.report_metadata.get("display_name"))
    validate_report_presentation_sources(plan)
    return plan


def _check_evaluation_coverage(plan, bindings, results, verdicts, provenance):
    """Verify physical cases and operand ownership without recomparing rules.

    A measured-selection group can legitimately select no rule.  Its complete
    table is protected by the producer artifact hash; reporting must not rerun
    selection or turn a missing group into a synthetic pass/evaluation.
    """
    from collections import defaultdict
    from ..contracts import GeometricRuleBinding
    from ..runtime.geometric_batches import request_key

    active_frags = plan.active_plan_fragments(
        statuses={"ready", "running", "completed", "needs_attention"}
    )
    frag_specs = [
        (
            frag.fragment_id,
            frozenset(frag.rule_binding_refs) if frag.rule_binding_refs else None,
            [(item.feature_id, frozenset(item.geometric_ids), request_key("", "", item.context)[2]) for item in frag.items],
        )
        for frag in active_frags
    ]
    result_by_id = {item.result_id: item for item in results}
    results_by_gid_ctx: dict[tuple[str, str], list[GeometricResultRecord]] = defaultdict(list)
    for item in results:
        if isinstance(item, GeometricResultRecord):
            results_by_gid_ctx[(item.geometric_id, request_key("", "", item.context)[2])].append(item)
    for bucket in results_by_gid_ctx.values():
        bucket.sort(key=lambda r: r.measurement_id)

    matches_cache: dict[tuple[str, str], list[GeometricResultRecord]] = {}

    def _indexed_matches(candidate, operand) -> list[GeometricResultRecord]:
        cache_key = (candidate.binding_id, operand.alias)
        cached = matches_cache.get(cache_key)
        if cached is not None:
            return cached
        ctx = request_key("", "", operand.context)[2]
        op_features = set(operand.feature_refs)
        matching_frags = {
            fid
            for fid, bref_set, items in frag_specs
            if (bref_set is None or candidate.binding_id in bref_set)
            and any(
                (not op_features or feat_id in op_features)
                and operand.geometric_id in gids
                and item_ctx == ctx
                for feat_id, gids, item_ctx in items
            )
        }
        bucket = results_by_gid_ctx.get((operand.geometric_id, ctx), ())
        matched = [
            item
            for item in bucket
            if op_features.issubset(item.feature_refs)
            and (not matching_frags or item.provenance.get("plan_fragment_ref") in matching_frags)
        ]
        matches_cache[cache_key] = matched
        return matched

    groups = {}
    for binding in bindings.values():
        groups.setdefault(rule_case_key(binding), []).append(binding)
    cases = {}
    for group_bindings in groups.values():
        instances = set()
        for binding in group_bindings:
            if not isinstance(binding, GeometricRuleBinding):
                continue
            for operand in binding.measurement_operands():
                if operand.aggregation != "identity":
                    continue
                for item in _indexed_matches(binding, operand):
                    if item.measurement_instance_id is not None:
                        instances.add(item.measurement_instance_id)
        case_key_base = rule_case_key(group_bindings[0])
        if not instances:
            cases[(case_key_base, None)] = group_bindings
        else:
            for inst in sorted(instances):
                cases[(case_key_base, inst)] = group_bindings

    counts = {key: 0 for key in cases}
    for identifier, row in verdicts.items():
        source = provenance[identifier]
        binding = bindings[source["binding_id"]]
        key = (rule_case_key(binding), source.get("measurement_instance_id"))
        if key not in cases:
            raise _invalid("An evaluation references an unknown physical measurement instance.")
        counts[key] += 1
        if counts[key] > 1:
            raise _invalid("One physical rule case has duplicate evaluations.")
        operand_bindings = [binding]
        if source.get("type") == "rule_selection":
            # Unresolved appearance is a result for the whole physical rule
            # group. The engine records the union of candidate supports before
            # choosing the representative binding; it has not compared a rule.
            selection = row.get("rule_selection_result")
            if (binding.rule_selection is None or not isinstance(selection, dict)
                    or source.get("rule_selection_result") != selection
                    or selection.get("outcome") != row["outcome"]
                    or row["outcome"] not in {"indeterminate", "not_applicable"}
                    or _references(selection.get("measurement_ids")) != set(row["measurement_ids"])
                    or _references(selection.get("candidate_rule_ids")) != {item.rule_id for item in cases[key]}):
                raise _invalid("An unresolved selection differs from its fixed candidate group.")
            operand_bindings = cases[key]
        allowed_by_alias = {}
        for candidate in operand_bindings:
            for operand in candidate.measurement_operands():
                matches = _indexed_matches(candidate, operand)
                if key[1] is not None and operand.aggregation == "identity" and (
                        candidate.evaluation_gate_json is not None
                        or (candidate.rule_selection or {}).get("appearance_conditions")
                        or any(item.measurement_instance_id is not None for item in matches)):
                    matches = [item for item in matches if item.measurement_instance_id == key[1]]
                allowed_by_alias.setdefault(operand.alias, set()).update(item.result_id for item in matches)
        allowed = set().union(*allowed_by_alias.values()) if allowed_by_alias else set()
        if not set(row["measurement_ids"]).issubset(allowed):
            raise _invalid("An evaluation references measurements outside its feature/G/context/instance operands.")
        allowed_features = {ref for candidate in operand_bindings for operand in candidate.measurement_operands() for ref in operand.feature_refs}
        allowed_features.update(result_by_id[rid].feature_id for rid in allowed if rid in result_by_id)
        feature_refs = _references(row.get("feature_refs", []))
        if not set(binding.feature_refs).issubset(feature_refs) or not feature_refs.issubset(allowed_features):
            raise _invalid("Evaluation feature references differ from their fixed operands.")
        for operands in (row.get("operand_values", {}), source.get("operands", {})):
            if not isinstance(operands, dict):
                raise _invalid("Evaluation operand provenance must be an object.")
            for alias, operand in operands.items():
                if (alias not in allowed_by_alias or not isinstance(operand, dict)
                        or not _references(operand.get("measurement_ids", [])).issubset(allowed_by_alias[alias])):
                    raise _invalid("Evaluation operand provenance references foreign measurements.")
    for key, group_bindings in cases.items():
        if group_bindings[0].rule_selection is None and counts[key] != 1:
            raise _invalid("The evaluation source omits a fixed direct rule case.")


def _check_documents(plan: PlanRecord, run_id: str, sources: list[ArtifactRecord],
                     documents: dict[str, dict[str, Any]], shared_ids: set[str]) -> None:
    by_kind = {kind: [item for item in sources if item.kind == kind] for kind in _REQUIRED_KINDS}
    if any(len(values) != 1 for values in by_kind.values()):
        raise _invalid("A new report requires exactly one complete evaluation, geometry and result manifest.")
    evaluations = documents[by_kind["evaluations"][0].artifact_id]
    geometry = documents[by_kind["geometric_results"][0].artifact_id]
    result_manifest = documents[by_kind["result_manifest"][0].artifact_id]
    if any(doc.get("run_id") != run_id for doc in (evaluations, geometry, result_manifest)):
        raise _invalid("A report source belongs to a different Run.")
    if (result_manifest.get("contract_version") != "hermes.dfm.result-manifest/v1"
            or result_manifest.get("plan_id") != plan.plan_id):
        raise _invalid("The result manifest belongs to a different Plan.")
    if (result_manifest.get("coverage_gaps", []) != plan.coverage_gaps
            or result_manifest.get("pending_inputs", []) != plan.pending_inputs):
        raise _invalid("The result manifest differs from the fixed Plan's coverage.")
    hashes = set(plan.input_hashes.values())
    if (not hashes or geometry.get("input_sha256") not in hashes
            or evaluations.get("input_sha256") != geometry.get("input_sha256")
            or evaluations.get("measurement_artifact") != by_kind["geometric_results"][0].relative_path
            or any(evaluations.get(key) != getattr(plan, key) for key in ("process", "scope_id", "scope_version"))):
        raise _invalid("Evaluation and geometry sources do not share the fixed input and rule scope.")
    results = _index(geometry["results"], "result_id")
    verdicts = _index(evaluations["evaluations"], "evaluation_id")
    fragments = {item.fragment_id: item for item in plan.plan_fragments}
    active = {item.fragment_id for item in plan.active_plan_fragments()}
    for row in results.values():
        try:
            result = GeometricResultRecord.from_dict(row)
        except (TypeError, ValueError) as exc:
            raise _invalid("A report geometric result has an invalid shape.") from exc
        fragment = fragments.get(result.provenance["plan_fragment_ref"])
        # Worker recovery maps a persisted logical snapshot to a new live
        # handle. The analyzer already validates that mapping; equality of
        # the two handle strings would incorrectly reject a recovered run.
        if (fragment is None or result.input_sha256 not in hashes
                or not any(item.feature_id == result.feature_id
                           and result.geometric_id in item.geometric_ids
                           and result.context == item.context for item in fragment.items)):
            raise _invalid("A geometric result is outside the fixed Plan/Snapshot.")
    selected = {key for key, row in results.items() if row["provenance"]["plan_fragment_ref"] in active}
    if _references(result_manifest.get("result_refs")) != selected:
        raise _invalid("The result manifest does not contain the complete active geometry set.")
    active_binding_ids = {ref for fragment in plan.active_plan_fragments(
        statuses={"ready", "running", "completed", "needs_attention"}) for ref in fragment.rule_binding_refs}
    bindings = {item.binding_id: item for item in plan.rule_bindings if item.binding_id in active_binding_ids}
    provenance = evaluations.get("provenance")
    if not isinstance(provenance, dict) or set(provenance) != set(verdicts):
        raise _invalid("Every evaluation requires its fixed rule provenance.")
    for key, row in verdicts.items():
        source = provenance[key]
        binding = bindings.get(source.get("binding_id")) if isinstance(source, dict) else None
        refs = row.get("measurement_ids")
        if (row.get("outcome") not in {"pass", "fail", "indeterminate", "not_applicable"}
                or binding is None or row.get("rule_id") != binding.rule_id
                or row.get("check_id") != binding.check_id
                or binding.rule_id not in plan.rules
                or row.get("rule_version") != plan.rules[binding.rule_id].version
                or not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)
                or len(refs) != len(set(refs)) or not set(refs).issubset(selected)):
            raise _invalid("An evaluation is outside the fixed rule/result set.")
    _check_evaluation_coverage(plan, bindings,
                               [GeometricResultRecord.from_dict(results[key]) for key in selected],
                               verdicts, provenance)
    source_ids = {item.artifact_id for item in sources}
    source_kinds = {item.artifact_id: item.kind for item in sources}
    for artifact in sources:
        doc = documents[artifact.artifact_id]
        if not isinstance(doc, dict):
            continue
        if doc.get("input_sha256") is not None and doc["input_sha256"] not in hashes:
            raise _invalid("A report resource belongs to a different model input.")
        if artifact.kind in {"evidence", "evidence_records", "evidence_geometry"} and doc.get("run_id") not in {None, run_id}:
            raise _invalid("Report evidence belongs to a different Run.")
        if artifact.kind == "evidence_records":
            records = doc.get("records")
            if not isinstance(records, list):
                raise _invalid("Report evidence records must be an explicit list.")
            for row in records:
                if (not isinstance(row, dict) or row.get("run_id") != run_id
                        or row.get("input_sha256") not in hashes
                        or row.get("artifact_ref") not in source_ids
                        or not isinstance(row.get("evaluation_ids"), list)
                        or any(not isinstance(ref, str) for ref in row["evaluation_ids"])
                        or not set(row["evaluation_ids"]).issubset(verdicts)
                        or not isinstance(row.get("measurement_ids"), list)
                        or any(not isinstance(ref, str) for ref in row["measurement_ids"])
                        or not set(row["measurement_ids"]).issubset(selected)):
                    raise _invalid("Report evidence references a different evaluation/result or missing image.")
                linked = set().union(*(set(verdicts[key]["measurement_ids"]) for key in row["evaluation_ids"]))
                if (source_kinds[row["artifact_ref"]] != "evidence_image"
                        or not row["evaluation_ids"]
                        or not _references(row["measurement_ids"]).issubset(linked)):
                    raise _invalid("An evidence image contains measurements unrelated to its evaluations.")
    pinned = {}
    for field in ("mesh_refs", "evidence_refs"):
        refs = _references(result_manifest.get(field, []))
        if not refs.issubset(source_ids):
            raise _invalid("The result manifest references an unavailable report resource.")
        pinned[field] = refs
    for item in sources:
        if item.artifact_id not in shared_ids and item.relative_path.startswith("artifacts/geometry_sessions/"):
            field = "mesh_refs" if item.kind in {"render_scene", "topology_map"} else "evidence_refs"
            if item.artifact_id not in pinned[field]:
                raise _invalid("A shared report resource is not pinned by this Run's result manifest.")
    mesh_sources = [item for item in sources if item.kind in {"render_scene", "topology_map"}]
    # Discovery may retain other historical meshes.  Only the versions pinned
    # by this result manifest are the report's render pair.
    meshes = {item.kind: item for item in mesh_sources if item.artifact_id in pinned["mesh_refs"]}
    if meshes or pinned["mesh_refs"]:
        if set(meshes) != {"render_scene", "topology_map"}:
            raise _invalid("A report mesh requires its matching topology map.")
        scene, topology = meshes["render_scene"], meshes["topology_map"]
        validate_result_manifest_mesh_binding(result_manifest, documents[scene.artifact_id],
                                             documents[topology.artifact_id],
                                             scene_artifact_id=scene.artifact_id,
                                             topology_artifact_id=topology.artifact_id)


def _basis(project_dir: Path, manifest: ProjectManifest, run: RunRecord,
           artifacts: list[ArtifactRecord]) -> dict[str, Any]:
    plan = _frozen_plan(run)
    stored = _index(manifest.runs, "run_id").get(run.run_id)
    if stored is None or stored.plan_id != run.plan_id or stored.plan_snapshot != run.plan_snapshot:
        raise _invalid("The report Run is not the project's fixed Run/Plan.")
    discovery = validate_report_discovery_sources(plan)
    input_index = _index(manifest.inputs, "input_id")
    if set(plan.input_ids) != set(plan.input_hashes) or not set(plan.input_ids).issubset(input_index):
        raise _invalid("Fixed report inputs are missing from the project.")
    inputs = [input_index[key] for key in plan.input_ids]
    for item in inputs:
        if item.sha256 != plan.input_hashes[item.input_id]:
            raise _invalid("A model input differs from the fixed Plan.")
        _verified_bytes(project_dir, item, retain=False)
    registered = _index(manifest.artifacts, "artifact_id")
    chosen = {item.artifact_id: item for item in artifacts if item.kind in _SOURCE_KINDS}
    _index(artifacts, "artifact_id")
    shared = _fixed_shared_sources(discovery, registered, artifacts)
    shared_ids = {item.artifact_id for item in shared}
    for item in shared:
        chosen[item.artifact_id] = item
    sources = sorted(chosen.values(), key=lambda item: (item.kind, item.artifact_id))
    if len({item.relative_path for item in sources}) != len(sources):
        raise _invalid("Report source paths must have unique identities.")
    documents = {}
    for item in sources:
        allowed_run_path = item.relative_path.startswith(f"runs/{run.run_id}/artifacts/")
        allowed_shared_path = (item.kind in {*SHARED_GEOMETRY_KINDS, "scalar_field"}
                               and item.relative_path.startswith("artifacts/geometry_sessions/"))
        if item.artifact_id not in shared_ids and (
                item.run_id != run.run_id or not (allowed_run_path or allowed_shared_path)):
            raise _invalid("A report source belongs to another Run or has no fixed Discovery reference.")
        document = _artifact_payload(project_dir, item)
        if item.kind == "scalar_field" and isinstance(document, dict):
            # Keep strict decoding and file verification above. Only the model
            # identity is consumed below. The envelope stores the descriptor.
            document = {"input_sha256": document["input_sha256"]} if "input_sha256" in document else {}
        documents[item.artifact_id] = document
    _check_documents(plan, run.run_id, sources, documents, shared_ids)
    by_kind = {item.kind: item for item in sources if item.kind in _REQUIRED_KINDS}
    return {
        "schema_version": REPORT_FORMAT_VERSION, "project_id": manifest.project_id,
        "run_id": run.run_id, "plan_id": plan.plan_id,
        "plan_snapshot": run.plan_snapshot, "inputs": [item.to_dict() for item in inputs],
        "discovery": discovery,
        "coverage_gaps": plan.coverage_gaps,
        "evaluations": documents[by_kind["evaluations"].artifact_id],
        "geometric_results": documents[by_kind["geometric_results"].artifact_id],
        "result_manifest": documents[by_kind["result_manifest"].artifact_id],
        "sources": [item.to_dict() for item in sources],
    }


def read_report_input(project_dir: Path, artifact: ArtifactRecord, *,
                      run: RunRecord | None = None) -> dict[str, Any]:
    """Validate the sealed document and every recorded source before reuse."""
    if artifact.kind != REPORT_INPUT_KIND:
        raise _invalid("This artifact is not a v2 report input.")
    payload = _decode(_verified_bytes(project_dir, artifact))
    digest = payload.get("content_sha256")
    unsigned = {key: value for key, value in payload.items() if key != "content_sha256"}
    if (payload.get("schema_version") != REPORT_FORMAT_VERSION
            or not isinstance(payload.get("report_id"), str)
            or not _PUBLIC_NUMBER.fullmatch(payload["report_id"])
            or digest != hashlib.sha256(_encoded(unsigned)).hexdigest()
            or payload.get("run_id") != artifact.run_id
            or artifact.relative_path != f"runs/{artifact.run_id}/artifacts/report_input.json"):
        raise _invalid("The sealed report input has invalid identity, content or format.")
    try:
        frozen_run = RunRecord(
            artifact.run_id, "report", "2", RunStatus.REPORTING,
            payload["created_at"], payload["created_at"], plan_id=payload["plan_id"],
            plan_snapshot=payload["plan_snapshot"],
        )
        if run is not None and (run.run_id != artifact.run_id or run.plan_id != frozen_run.plan_id
                                or run.plan_snapshot != frozen_run.plan_snapshot):
            raise _invalid("The report input differs from the current Run's fixed Plan.")
        # Reconstruct only the frozen source view, never query the current
        # project or latest ontology.  One validator serves sealing/recovery.
        source_view = ProjectManifest.from_dict({
            "project_id": payload["project_id"], "name": "",
            "created_at": payload["created_at"], "updated_at": payload["created_at"],
            "inputs": payload["inputs"], "runs": [frozen_run.to_dict()],
            "artifacts": payload["sources"],
        })
        expected = _basis(project_dir, source_view, frozen_run, source_view.artifacts)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _invalid("The sealed report input is incomplete or malformed.") from exc
    if _encoded({key: value for key, value in payload.items() if key not in _ENVELOPE_KEYS}) != _encoded(expected):
        raise _invalid("The report input is not the complete fixed source projection.")
    return payload


class _FileSeal(NamedTuple):
    relative_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class ValidatedReportInput:
    """One job's validated projection. Never persisted or shared between runs."""

    project: Path
    artifact: ArtifactRecord
    plan_id: str
    plan_digest: bytes
    files: tuple[_FileSeal, ...]

    @classmethod
    def validate(cls, project_dir: Path, artifact: ArtifactRecord, run: RunRecord) -> ValidatedReportInput:
        payload = read_report_input(project_dir, artifact, run=run)
        files = tuple(_FileSeal(row["relative_path"], row["size_bytes"], row["sha256"])
                      for group in ("inputs", "sources") for row in payload[group])
        return cls(project_dir.resolve(), artifact, payload["plan_id"],
                   hashlib.sha256(_encoded(payload["plan_snapshot"])).digest(), files)

    def recheck(self, project_dir: Path, artifact: ArtifactRecord, run: RunRecord) -> None:
        if (self.project != project_dir.resolve() or self.artifact != artifact
                or run.run_id != artifact.run_id or run.plan_id != self.plan_id
                or hashlib.sha256(_encoded(run.plan_snapshot)).digest() != self.plan_digest):
            raise _invalid("Validated report sources belong to another Run or Plan.")
        _verified_bytes(project_dir, artifact, retain=False)
        for source in self.files:
            _verified_bytes(project_dir, source, retain=False)


def recheck_render_input(project_dir: Path, artifact: ArtifactRecord, *, need_payload: bool):
    """The parent has checked semantics. Reopen every sealed file across the process boundary."""
    # Read the inventory from the verified envelope itself, never a separately
    # supplied list of paths. Equal bytes imply the same validated projection.
    payload = _decode(_verified_bytes(project_dir, artifact))
    for group in ("inputs", "sources"):
        for row in payload[group]:
            source = _FileSeal(row["relative_path"], row["size_bytes"], row["sha256"])
            _verified_bytes(project_dir, source, retain=False)
    return payload if need_payload else None


def materialize_report_input(project_dir: Path, manifest: ProjectManifest, run: RunRecord,
                             artifacts: list[ArtifactRecord] | None = None) -> ArtifactRecord:
    """Return an unregistered immutable candidate; never mutate Run or manifest.

    ``artifacts`` may be the just-validated finalizer output not yet registered
    in the manifest.  The caller must atomically recheck the same Run/Plan and
    cancellation state when registering this descriptor and entering REPORTING.
    """
    basis = _basis(project_dir, manifest, run, list(run.artifacts if artifacts is None else artifacts))
    relative = f"runs/{run.run_id}/artifacts/report_input.json"
    path = _path(project_dir, relative, must_exist=False)
    known = [item for item in [*manifest.artifacts, *run.artifacts] if item.kind == REPORT_INPUT_KIND
             and (item.run_id == run.run_id or item.relative_path == relative)]
    if any(item.relative_path != relative or item.run_id != run.run_id for item in known):
        raise _invalid("A Run may have only one report input artifact.")
    if known and any(item != known[0] for item in known):
        raise _invalid("The project and Run disagree about the registered report input.")
    if known and not path.is_file():
        raise _invalid("The registered report input is missing; it cannot be regenerated silently.")

    def descriptor(raw: bytes, created_at: str) -> ArtifactRecord:
        return ArtifactRecord(f"artifact_{run.run_id}_report_input", REPORT_INPUT_KIND,
                              relative, "application/json", created_at, run_id=run.run_id,
                              size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())

    def reuse() -> ArtifactRecord:
        raw = path.read_bytes()
        record = known[0] if known else descriptor(raw, str(_decode(raw).get("created_at", "")))
        existing = read_report_input(project_dir, record, run=run)
        if _encoded({key: value for key, value in existing.items() if key not in _ENVELOPE_KEYS}) != _encoded(basis):
            raise _invalid("An existing report input cannot be replaced with different sources.")
        return record

    if path.exists():
        return reuse()
    payload = {**basis, "report_id": "DFM-" + secrets.token_hex(12).upper(),
               "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    payload["content_sha256"] = hashlib.sha256(_encoded(payload)).hexdigest()
    raw = _encoded(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Atomic publish-without-replace: a racing retry keeps its own
            # complete winner.  Unlike replace(), this never overwrites it.
            os.link(temporary, path)
        except FileExistsError:
            return reuse()
    finally:
        temporary.unlink(missing_ok=True)
    return descriptor(raw, payload["created_at"])
