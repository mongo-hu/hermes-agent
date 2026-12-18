"""Materialize a small desktop contract for the interactive OCCT DFM viewer."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from .contracts import (
    ArtifactRecord,
    FeatureRecord,
    PlanRecord,
    ProjectManifest,
    validate_result_manifest_mesh_binding,
)
from .errors import DFMError
from .measurement_evaluability import manual_review_results
from .feature_exclusions import active_features, excluded_feature_ids, without_excluded_relationships
from .geometry.artifact_metadata import inspect_geometry_file
from .issue_types import classify_issue_type, summarize_issue_types
from .geometry.gap_regions import attach_gap_regions, group_gap_issues
from .runtime.result_documents import SMALL_RESULT_KINDS, read_result_document


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read(project_dir: Path, artifact: ArtifactRecord) -> dict[str, Any]:
    path = (project_dir / artifact.relative_path).resolve()
    if not path.is_relative_to(project_dir.resolve()) or not path.is_file():
        raise DFMError(
            "viewer_input_invalid",
            "A DFM viewer artifact is outside the project or missing.",
        )
    try:
        if artifact.kind in {"render_scene", "topology_map"}:
            info = inspect_geometry_file(path, artifact.kind)
            if (artifact.sha256 and artifact.sha256 != info.sha256) or artifact.size_bytes not in {0, info.size_bytes}:
                raise ValueError("Geometry artifact descriptor does not match its file")
            return info.metadata
        payload = (read_result_document(path, artifact.kind, sha256=artifact.sha256, size_bytes=artifact.size_bytes)
                   if artifact.kind in SMALL_RESULT_KINDS else json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, DFMError) as exc:
        raise DFMError(
            "viewer_input_invalid",
            f"The {artifact.kind} artifact cannot be used by the DFM viewer.",
        ) from exc
    if not isinstance(payload, dict):
        raise DFMError(
            "viewer_input_invalid",
            f"The {artifact.kind} artifact must contain an object.",
        )
    return payload


def _asset_path(project_dir: Path, artifact: ArtifactRecord, viewer_dir: Path) -> str:
    root = project_dir.resolve()
    source = (root / artifact.relative_path).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        raise DFMError("viewer_input_invalid", "A Viewer reference must resolve to a file in its owning project.")
    return Path(os.path.relpath(source, viewer_dir.resolve())).as_posix()


def materialize_viewer_manifest(
    project_dir: Path,
    run_id: str,
    plan: PlanRecord,
    artifacts: list[ArtifactRecord],
    features: list[FeatureRecord] | None = None,
    completed_fragment_refs: set[str] | None = None,
) -> ArtifactRecord | None:
    """Link the shared render scene, findings and topology for Desktop."""

    by_kind = {item.kind: item for item in artifacts}
    objective_artifact = by_kind.get("geometric_results") or by_kind.get("measurements")
    required = {"render_scene", "topology_map", "evaluations"}
    if (
        objective_artifact is None
        or not required.issubset(by_kind)
        or ("features" not in by_kind and features is None)
    ):
        return None

    geometric_run = objective_artifact.kind == "geometric_results"
    measurements_payload = _read(project_dir, objective_artifact)
    features_payload = (
        _read(project_dir, by_kind["features"])
        if "features" in by_kind
        else {
            "features": [
                {
                    "feature_id": item.feature_id,
                    "kind": item.kind,
                    "confidence": item.confidence,
                    **dict(item.properties),
                }
                for item in features or []
            ]
        }
    )
    evaluations_payload = _read(project_dir, by_kind["evaluations"])
    selected_path = evaluations_payload.get("measurement_artifact")
    if selected_path:
        selected = next((item for item in artifacts if item.relative_path == selected_path
                         and item.kind in {"geometric_results", "measurements"}), None)
        if selected is None:
            raise DFMError("viewer_input_invalid", "The evaluations reference an unavailable measurement artifact.")
        objective_artifact = selected
        geometric_run = selected.kind == "geometric_results"
        measurements_payload = _read(project_dir, selected)
    scene_payload = _read(project_dir, by_kind["render_scene"])
    topology_payload = _read(project_dir, by_kind["topology_map"])
    result_manifest_payload = (
        _read(project_dir, by_kind["result_manifest"])
        if "result_manifest" in by_kind
        else {}
    )
    mesh_snapshot_id = (
        scene_payload.get("render_mesh_snapshot", {}).get("render_mesh_snapshot_id")
        if isinstance(scene_payload.get("render_mesh_snapshot"), dict)
        else None
    )
    topology_snapshot_id = (
        topology_payload.get("topology_snapshot", {}).get("topology_snapshot_id")
        if isinstance(topology_payload.get("topology_snapshot"), dict)
        else None
    )
    if result_manifest_payload:
        mesh_snapshot_id, topology_snapshot_id = (
            validate_result_manifest_mesh_binding(
                result_manifest_payload,
                scene_payload,
                topology_payload,
                scene_artifact_id=by_kind["render_scene"].artifact_id,
                topology_artifact_id=by_kind["topology_map"].artifact_id,
            )
        )
    patches_by_evaluation: dict[str, list[dict[str, Any]]] = {}
    if "evidence_geometry" in by_kind:
        evidence_payload = _read(project_dir, by_kind["evidence_geometry"])
        for patch in evidence_payload.get("failed_patches", []):
            if not isinstance(patch, dict) or not patch.get("evaluation_id"):
                continue
            patch_snapshot = patch.get("render_mesh_snapshot_ref")
            if (
                mesh_snapshot_id
                and patch_snapshot
                and patch_snapshot != mesh_snapshot_id
            ):
                continue
            patches_by_evaluation.setdefault(str(patch["evaluation_id"]), []).append(
                patch
            )
    objective_rows = (
        [
            {
                **item,
                "measurement_id": item.get("result_id"),
                "feature_refs": [item.get("feature_id")],
                "geometry_refs": list(
                    (item.get("evidence") or {}).get("geometry_refs") or []
                ),
            }
            for item in measurements_payload.get("results", [])
            if isinstance(item, dict) and item.get("result_id")
        ]
        if geometric_run
        else measurements_payload.get("measurements", [])
    )
    measurements = {
        str(item.get("measurement_id")): item
        for item in objective_rows
        if isinstance(item, dict) and item.get("measurement_id")
    }

    review_results = manual_review_results(objective_rows)
    issues: list[dict[str, Any]] = []
    for evaluation in evaluations_payload.get("evaluations", []):
        if not isinstance(evaluation, dict) or evaluation.get("outcome") != "fail":
            continue
        measurement_ids = [str(item) for item in evaluation.get("measurement_ids", [])]
        linked = [
            measurements[item] for item in measurement_ids if item in measurements
        ]
        patches = patches_by_evaluation.get(
            str(evaluation.get("evaluation_id") or ""), []
        )
        refs: list[dict[str, Any]] = []
        seen: set[tuple[str, Any]] = set()
        for source in patches or linked:
            for ref in source.get("geometry_refs", []):
                if not isinstance(ref, dict):
                    continue
                key = (str(ref.get("kind") or ""), ref.get("index"))
                if key in seen:
                    continue
                seen.add(key)
                refs.append(ref)
        triangle_refs: list[dict[str, Any]] = []
        seen_triangles: set[tuple[str, int]] = set()
        for patch in patches:
            for ref in patch.get("triangle_refs", []):
                if not isinstance(ref, dict):
                    continue
                primitive_id = ref.get("primitive_id")
                triangle_id = ref.get("triangle_id")
                ref_snapshot = ref.get("render_mesh_snapshot_id")
                if (
                    not isinstance(primitive_id, str)
                    or not primitive_id
                    or not isinstance(triangle_id, int)
                    or triangle_id < 0
                    or (
                        mesh_snapshot_id
                        and ref_snapshot
                        and ref_snapshot != mesh_snapshot_id
                    )
                ):
                    continue
                key = (primitive_id, triangle_id)
                if key in seen_triangles:
                    continue
                seen_triangles.add(key)
                triangle_refs.append(ref)
        metric_id = str(
            evaluation.get("geometric_id") or evaluation.get("metric_id") or "dfm"
        )
        check_id = str(evaluation.get("check_id") or "")
        issue_type_id, issue_type_label = classify_issue_type(check_id, metric_id)
        issue = {
            "evaluation_id": str(evaluation.get("evaluation_id") or ""),
            "title": str(evaluation.get("rule_id") or "DFM rule")
            .replace("_", " ")
            .title(),
            "check_id": check_id,
            "issue_type_id": issue_type_id,
            "issue_type_label": issue_type_label,
            "actual": evaluation.get("actual"),
            "expected": evaluation.get("expected"),
            "operator": str(evaluation.get("operator") or ""),
            "rule_id": evaluation.get("rule_id"),
            "rule_version": evaluation.get("rule_version"),
            "rule_hash": evaluation.get("rule_hash"),
            "actual_unit": evaluation.get("actual_unit"),
            "feature_refs": list(evaluation.get("feature_refs", [])),
            "measurement_ids": measurement_ids,
            "geometry_refs": refs,
            "triangle_refs": triangle_refs,
            "localization": {
                "status": (
                    "precise"
                    if triangle_refs and any(p.get("coverage_mode") != "geometric_witness" for p in patches)
                    else "preliminary"
                    if refs
                    else "unlocated"
                ),
                "label": (
                    "精确区域已更新"
                    if triangle_refs and any(p.get("coverage_mode") != "geometric_witness" for p in patches)
                    else "初步定位"
                    if refs
                    else "暂无定位证据"
                ),
                "color": (
                    "red"
                    if triangle_refs and any(p.get("coverage_mode") != "geometric_witness" for p in patches)
                    else "yellow"
                    if refs
                    else "neutral"
                ),
                "render_mesh_snapshot_id": mesh_snapshot_id,
            },
        }
        issue["geometric_id" if evaluation.get("geometric_id") else "metric_id"] = (
            metric_id
        )
        issues.append(issue)

    attach_gap_regions(issues, measurements)
    display_issues = group_gap_issues(issues)
    features: list[dict[str, Any]] = []
    for item in features_payload.get("features", []):
        if not isinstance(item, dict) or not item.get("feature_id"):
            continue
        refs = [
            ref
            for ref in item.get("geometry_refs", [])
            if isinstance(ref, dict)
            and ref.get("kind") in {"face", "edge", "solid", "vertex"}
            and isinstance(ref.get("index"), int)
            and ref["index"] > 0
        ]
        features.append({
            "feature_id": str(item["feature_id"]),
            "kind": str(item.get("kind") or "feature"),
            "subtype": str(item.get("subtype") or ""),
            "confidence": item.get("confidence"),
            **({"quality": dict(item["quality"])} if isinstance(item.get("quality"), dict) else {}),
            "geometry_refs": refs,
            "parameters": (
                item["parameters"] if isinstance(item.get("parameters"), dict) else {}
            ),
            "method": str(item.get("method") or ""),
            "diagnostics": (
                item["diagnostics"] if isinstance(item.get("diagnostics"), dict) else {}
            ),
        })

    output_dir = project_dir / "runs" / run_id / "artifacts"
    output_path = output_dir / "dfm_viewer.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    coverage_gaps = result_manifest_payload.get("coverage_gaps", plan.coverage_gaps)
    pending_inputs = result_manifest_payload.get("pending_inputs", plan.pending_inputs)
    incomplete_fragments = result_manifest_payload.get("incomplete_fragments", [
        {"fragment_id": item.fragment_id, "status": item.status, "blocking_reasons": item.blocking_reasons}
        for item in plan.active_plan_fragments() if item.status != "ready" or (
            completed_fragment_refs is not None and item.fragment_id not in completed_fragment_refs)
    ])
    awaiting_dependencies = bool(pending_inputs or incomplete_fragments or review_results)
    payload = {
        "schema_version": 2,
        "contract_version": "hermes.dfm.viewer/v2",
        "status": "partial" if awaiting_dependencies else "completed",
        "project_id": project_dir.name,
        "run_id": run_id,
        "input_sha256": measurements_payload.get("input_sha256"),
        "process": plan.process,
        "scope_id": plan.scope_id,
        "scope_version": plan.scope_version,
        "verification_level": (
            "experimental" if "occt_cpp" in plan.analyzer_keys else "reference"
        ),
        "scene_path": _asset_path(project_dir, by_kind["render_scene"], output_dir),
        "topology_path": _asset_path(project_dir, by_kind["topology_map"], output_dir),
        "render_mesh_snapshot_id": mesh_snapshot_id,
        "topology_snapshot_id": topology_snapshot_id,
        "result_manifest_path": (
            _asset_path(project_dir, by_kind["result_manifest"], output_dir)
            if "result_manifest" in by_kind
            else None
        ),
        "analysis_coverage": {
            "status": (
                "partial"
                if any((review_results, coverage_gaps, pending_inputs, incomplete_fragments,
                        result_manifest_payload.get("incomplete_results")))
                else "complete"
            ),
            "coverage_gaps": coverage_gaps,
            "pending_inputs": pending_inputs,
            "incomplete_results": result_manifest_payload.get(
                "incomplete_results", []
            ),
            "incomplete_fragments": incomplete_fragments,
        },
        **(
            {"geometric_results_path": _asset_path(project_dir, objective_artifact, output_dir)}
            if geometric_run
            else {"measurements_path": _asset_path(project_dir, objective_artifact, output_dir)}
        ),
        "manual_review_count": len(review_results),
        "manual_review_results": review_results,
        "issue_count": len(display_issues),
        "failed_evaluation_count": len(issues),
        "issue_type_counts": summarize_issue_types(display_issues),
        "issues": issues,
        "issue_groups": display_issues,
        "feature_count": len(features),
        "features": features,
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    return ArtifactRecord(
        f"artifact_{run_id}_dfm_viewer",
        "dfm_viewer",
        output_path.relative_to(project_dir).as_posix(),
        "application/vnd.hermes.dfm-viewer+json",
        _utc_now(),
    )


def materialize_preview_manifest(
    project_dir: Path,
    run_id: str,
    input_sha256: str,
    artifacts: list[ArtifactRecord],
) -> ArtifactRecord | None:
    """Create the same viewer contract immediately after STEP registration."""

    by_kind = {item.kind: item for item in artifacts}
    if not {"render_scene", "topology_map"}.issubset(by_kind):
        return None

    output_dir = project_dir / "runs" / run_id / "artifacts"
    output_path = output_dir / "dfm_viewer.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 2,
        "contract_version": "hermes.dfm.viewer/v2",
        "status": "preview",
        "project_id": project_dir.name,
        "run_id": run_id,
        "input_sha256": input_sha256,
        "process": "injection",
        "scope_id": "injection.geometry-core",
        "scope_version": "4.0.0",
        "verification_level": "experimental",
        "scene_path": _asset_path(project_dir, by_kind["render_scene"], output_dir),
        "topology_path": _asset_path(project_dir, by_kind["topology_map"], output_dir),
        "measurements_path": None,
        "issue_count": 0,
        "issue_type_counts": [],
        "issues": [],
        "feature_count": 0,
        "features": [],
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    return ArtifactRecord(
        f"artifact_{run_id}_dfm_viewer",
        "dfm_viewer",
        output_path.relative_to(project_dir).as_posix(),
        "application/vnd.hermes.dfm-viewer+json",
        _utc_now(),
    )


def materialize_discovery_viewer_manifest(
    project_dir: Path,
    manifest: ProjectManifest,
    *,
    review_status: str,
) -> Path | None:
    """Expose editable Discovery regions through the existing viewer contract."""

    discovery_inputs = manifest.capabilities.get("geometry_discovery", {}).get(
        "inputs", {}
    )
    if len(discovery_inputs) != 1:
        return None
    input_sha256, metadata = next(iter(discovery_inputs.items()))
    artifact_ids = set(metadata.get("artifact_refs", []))
    by_kind = {
        item.kind: item
        for item in manifest.artifacts
        if item.artifact_id in artifact_ids
    }
    if not {"render_scene", "topology_map"}.issubset(by_kind):
        return None

    regions = {item.region_id: item for item in manifest.regions}
    features: list[dict[str, Any]] = []
    for feature in active_features(manifest):
        if feature.input_sha256 != input_sha256 or feature.kind == "ordinary_part":
            continue
        refs: dict[tuple[str, int, str], dict[str, Any]] = {}
        for region_id in feature.region_refs:
            region = regions.get(region_id)
            if region is None:
                continue
            for ref in region.geometry_refs:
                refs[(ref.kind, ref.index, ref.input_sha256)] = ref.to_dict()
        properties = feature.properties if isinstance(feature.properties, dict) else {}
        for raw_ref in properties.get("geometry_refs", []):
            if not isinstance(raw_ref, dict):
                continue
            kind = str(raw_ref.get("kind") or "")
            index = raw_ref.get("index")
            if kind and isinstance(index, int) and not isinstance(index, bool):
                normalized = {
                    **raw_ref,
                    "input_sha256": str(
                        raw_ref.get("input_sha256") or feature.input_sha256
                    ),
                }
                refs[(kind, index, normalized["input_sha256"])] = normalized
        features.append({
            "feature_id": feature.feature_id,
            "kind": feature.kind,
            "subtype": str(properties.get("subtype") or ""),
            "confidence": feature.confidence,
            **({"quality": dict(properties["quality"])} if isinstance(properties.get("quality"), dict) else {}),
            "geometry_refs": sorted(
                refs.values(), key=lambda item: (str(item["kind"]), int(item["index"]))
            ),
            "parameters": properties,
            "method": str(properties.get("method") or feature.recognizer or ""),
            "diagnostics": (
                properties.get("diagnostics")
                if isinstance(properties.get("diagnostics"), dict)
                else {}
            ),
        })

    output_dir = project_dir / Path(by_kind["render_scene"].relative_path).parent
    output_path = output_dir / "dfm_discovery_viewer.json"
    topology_attribution = next(
        (
            dict(item.get("diagnostics") or {})
            for item in metadata.get("coverage", [])
            if isinstance(item, dict) and item.get("feature_kind") == "topology_attribution"
        ),
        None,
    )
    payload = {
        "schema_version": 2,
        "contract_version": "hermes.dfm.viewer/v2",
        "status": "discovery",
        "project_id": manifest.project_id,
        "review_status": review_status,
        "project_revision": manifest.revision,
        "review_groups": [item.to_dict() for item in manifest.review_groups if item.status != "stale"],
        "forming_scopes": list(metadata.get("forming_scopes", [])),
        "annotations": list(metadata.get("annotations", [])),
        "relationships": without_excluded_relationships(list(metadata.get("relationships", [])),
            excluded_feature_ids(manifest, input_sha256)),
        "topology_attribution": topology_attribution,
        "input_sha256": input_sha256,
        "process": manifest.process,
        "scope_id": "discovery.feature-regions",
        "verification_level": "experimental",
        "scene_path": _asset_path(project_dir, by_kind["render_scene"], output_dir),
        "topology_path": _asset_path(project_dir, by_kind["topology_map"], output_dir),
        "measurements_path": None,
        "issue_count": 0,
        "issue_type_counts": [],
        "issues": [],
        "feature_count": len(features),
        "features": features,
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    return output_path
