"""Assemble backend-neutral evaluations and evidence into final reports."""

from __future__ import annotations

from ..measurement_evaluability import manual_review_results

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from ..contracts import ArtifactRecord, PlanRecord
from ..errors import DFMError
from ..issue_types import classify_issue_type, summarize_issue_types
from ..geometry.gap_regions import attach_gap_regions, group_gap_issues
from ..runtime.result_documents import SMALL_RESULT_KINDS, read_result_document


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def materialize_result_reports(
    project_dir: Path,
    run_id: str,
    plan: PlanRecord,
    artifacts: list[ArtifactRecord],
) -> list[ArtifactRecord]:
    """Create one final result shape for every compliant objective backend."""

    by_kind = {item.kind: item for item in artifacts}
    objective_artifact = by_kind.get("geometric_results") or by_kind.get("measurements")
    if objective_artifact is None or "evaluations" not in by_kind:
        return []
    geometric_run = objective_artifact.kind == "geometric_results"
    measurements_payload = _read(project_dir, objective_artifact)
    evaluations_payload = _read(project_dir, by_kind["evaluations"])
    evidence_payload = (
        _read(project_dir, by_kind["evidence_records"])
        if "evidence_records" in by_kind
        else {"records": []}
    )
    result_manifest_payload = (
        _read(project_dir, by_kind["result_manifest"])
        if "result_manifest" in by_kind
        else {}
    )
    evidence_geometry_payload = (
        _read(project_dir, by_kind["evidence_geometry"])
        if "evidence_geometry" in by_kind
        else {"failed_patches": []}
    )
    evidence_coverage = evidence_payload.get("coverage")
    if not isinstance(evidence_coverage, dict):
        evidence_coverage = {
            "required_patch_count": 0,
            "covered_patch_count": 0,
            "coverage_ratio": 1.0,
            "covered_patch_ids": [],
            "uncovered_patch_ids": [],
            "required_sample_count": 0,
            "covered_sample_count": 0,
            "uncovered_sample_refs": [],
        }
    objective_rows = (
        [
            {
                **item,
                "measurement_id": item.get("result_id"),
                "feature_refs": [item.get("feature_id")],
                "geometry_refs": list((item.get("evidence") or {}).get("geometry_refs") or []),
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
    artifact_by_id = {item.artifact_id: item for item in artifacts}
    evidence_by_evaluation: dict[str, list[dict[str, Any]]] = {}
    for record in evidence_payload.get("records", []):
        if not isinstance(record, dict):
            continue
        image = artifact_by_id.get(str(record.get("artifact_ref") or ""))
        if image is None or image.kind != "evidence_image":
            continue
        for evaluation_id in record.get("evaluation_ids", []):
            evidence_by_evaluation.setdefault(str(evaluation_id), []).append({
                **record,
                "image": Path(image.relative_path).name,
            })
    patches_by_evaluation: dict[str, list[dict[str, Any]]] = {}
    for patch in evidence_geometry_payload.get("failed_patches", []):
        if not isinstance(patch, dict) or not patch.get("evaluation_id"):
            continue
        patches_by_evaluation.setdefault(str(patch["evaluation_id"]), []).append(
            patch
        )

    review_results = manual_review_results(objective_rows)
    issues: list[dict[str, Any]] = []
    indeterminate_checks = [
        {
            "evaluation_id": item.get("evaluation_id"),
            "check_id": item.get("check_id"),
            "rule_id": item.get("rule_id"),
            "criterion_results": item.get("criterion_results", []),
            **({"evaluation_gate_result": item["evaluation_gate_result"]}
               if item.get("evaluation_gate_result") is not None else {}),
            **({"rule_selection_result": item["rule_selection_result"]}
               if item.get("rule_selection_result") is not None else {}),
        }
        for item in evaluations_payload.get("evaluations", [])
        if isinstance(item, dict) and item.get("outcome") == "indeterminate"
    ]
    for evaluation in evaluations_payload.get("evaluations", []):
        if not isinstance(evaluation, dict) or evaluation.get("outcome") != "fail":
            continue
        evaluation_id = str(evaluation.get("evaluation_id") or "")
        linked = [
            measurements[item]
            for item in evaluation.get("measurement_ids", [])
            if item in measurements
        ]
        images = [
            item["image"] for item in evidence_by_evaluation.get(evaluation_id, [])
        ]
        patches = patches_by_evaluation.get(evaluation_id, [])
        geometry_refs = [
            ref
            for source in patches or linked
            for ref in source.get("geometry_refs", [])
            if isinstance(ref, dict)
        ]
        triangle_refs = [
            ref
            for patch in patches
            for ref in patch.get("triangle_refs", [])
            if isinstance(ref, dict)
        ]
        localization_status = (
            "precise"
            if triangle_refs and any(p.get("coverage_mode") != "geometric_witness" for p in patches)
            else "preliminary"
            if geometry_refs
            else "unlocated"
        )
        quality = linked[0].get("quality", {}) if linked else {}
        feature_refs = sorted(
            {str(ref) for item in linked for ref in item.get("feature_refs", [])}
            | {str(ref) for ref in evaluation.get("feature_refs", [])}
        )
        region_refs = sorted(
            {str(ref) for item in linked for ref in item.get("region_refs", [])}
            | {str(ref) for ref in evaluation.get("region_refs", [])}
        )
        metric_id = str(
            evaluation.get("geometric_id") or evaluation.get("metric_id") or "dfm"
        )
        check_id = str(evaluation.get("check_id") or "")
        rule = plan.rules.get(str(evaluation.get("rule_id") or ""))
        issue_type_id, issue_type_label = classify_issue_type(check_id, metric_id)
        issue = {
            "id": evaluation_id,
            "code": metric_id,
            "check_id": check_id,
            "issue_type_id": issue_type_id,
            "issue_type_label": issue_type_label,
            "title": (
                rule.name
                if rule and rule.name
                else str(evaluation.get("rule_id") or "DFM rule")
                .replace("_", " ")
                .title()
            ),
            "severity": str(evaluation.get("severity") or "unclassified"),
            "severity_rationale": evaluation.get("severity_rationale"),
            "message": (
                f"Actual {evaluation.get('actual')} does not satisfy "
                f"{evaluation.get('operator')} {evaluation.get('expected')}."
            ),
            "metric": {
                "actual": evaluation.get("actual"),
                "actual_unit": evaluation.get("actual_unit"),
                "expected": evaluation.get("expected"),
                "operator": evaluation.get("operator"),
                "rule_id": evaluation.get("rule_id"),
                "rule_version": evaluation.get("rule_version"),
                "rule_hash": evaluation.get("rule_hash"),
                "measurement_ids": evaluation.get("measurement_ids", []),
                "criterion_results": evaluation.get("criterion_results", []),
                "backend": quality.get("backend"),
                "certified": quality.get("certified"),
                "algorithm_version": linked[0].get("algorithm_version")
                if linked
                else None,
                **(
                    {"geometric_id": metric_id}
                    if evaluation.get("geometric_id")
                    else {}
                ),
            },
            "images": images,
            "image": images[0] if images else None,
            "feature_refs": feature_refs,
            "localization": {
                "status": localization_status,
                "label": {
                    "precise": "精确区域已更新",
                    "preliminary": "初步定位",
                    "unlocated": "暂无定位证据",
                }[localization_status],
                "color": {
                    "precise": "red",
                    "preliminary": "yellow",
                    "unlocated": "neutral",
                }[localization_status],
                "geometry_refs": geometry_refs,
                "triangle_refs": triangle_refs,
            },
            "recommendation": (rule.recommendation_template if rule else None),
        }
        if not geometric_run:
            issue["region_refs"] = region_refs
        issues.append(issue)

    attach_gap_regions(issues, measurements)
    display_issues = group_gap_issues(issues)

    output_dir = project_dir / "runs" / run_id / "artifacts"
    coverage_gaps = result_manifest_payload.get("coverage_gaps", [])
    incomplete_results = result_manifest_payload.get("incomplete_results", [])
    incomplete_fragments = result_manifest_payload.get("incomplete_fragments", [])
    pending_inputs = result_manifest_payload.get("pending_inputs", plan.pending_inputs)
    model_scans = measurements_payload.get("model_scans", {})
    scan_incomplete = any(
        field.get("status") not in {"ready", "partial"}
        for scan in model_scans.values()
        for field in scan.get("fields", [])
    )
    forming_assignment_gaps = [
        {"snapshot_id": snapshot_id, **row}
        for snapshot_id, scan in model_scans.items()
        for row in scan.get("forming_assignments", [])
        if row.get("assignment", {}).get("status") != "confirmed"
    ]
    deferred_scans = {key: scan for key, scan in model_scans.items() if scan.get("status") == "deferred"}
    forming_assignment_gaps.extend(
        {"snapshot_id": key, "assignment": {"status": scan["reason"], "detail": scan["detail"]}}
        for key, scan in deferred_scans.items()
    )
    unassigned_face_indices = sorted({
        face_index
        for scan in model_scans.values()
        for face_index in scan.get("unassigned_face_indices", [])
        if isinstance(face_index, int)
    })
    coverage_complete = not any((
        review_results,
        coverage_gaps,
        incomplete_results,
        incomplete_fragments,
        pending_inputs,
        indeterminate_checks,
        scan_incomplete,
        forming_assignment_gaps,
    ))
    result = {
        "schema_version": 1,
        "run_id": run_id,
        "input_sha256": measurements_payload.get("input_sha256"),
        "process": plan.process,
        "scope_id": plan.scope_id,
        "scope_version": plan.scope_version,
        "producer": "hermes-result-assembler-v1",
        "producer_contract": (
            "evaluated_geometric_result"
            if geometric_run
            else "evaluated_objective_result"
        ),
        "stats": {
            "measurement_count": len(measurements),
            **(
                {"geometric_result_count": len(measurements)}
                if geometric_run
                else {}
            ),
            "evaluation_count": len(evaluations_payload.get("evaluations", [])),
            "failed_count": len(issues),
            "issue_count": len(display_issues),
            "thin_steel_region_count": sum(bool(i.get("physical_region_id")) for i in display_issues),
            "issue_type_counts": summarize_issue_types(display_issues),
            "indeterminate_count": len(indeterminate_checks),
            "manual_review_measurement_count": len(review_results),
        },
        "evidence_coverage": evidence_coverage,
        "model_scans": model_scans,
        "analysis_coverage": {
            "scope": "planned_checks",
            "feature_inventory_status": "not_proven",
            "forming_assignment_gaps": forming_assignment_gaps,
            "status": "complete" if coverage_complete else "partial",
            "coverage_gaps": coverage_gaps,
            "incomplete_results": incomplete_results,
            "incomplete_fragments": incomplete_fragments,
            "pending_inputs": pending_inputs,
            "review_coverage": {
                "status": (
                    "complete"
                    if not (
                        pending_inputs
                        or incomplete_fragments
                        or forming_assignment_gaps
                    )
                    else "partial"
                ),
                "pending_inputs": pending_inputs,
                "incomplete_fragments": incomplete_fragments,
                "forming_assignment_gaps": forming_assignment_gaps,
            },
            "topology_attribution": {
                "status": (
                    "complete"
                    if model_scans and not deferred_scans and not unassigned_face_indices
                    else "partial"
                    if unassigned_face_indices
                    else "not_proven"
                ),
                "unassigned_face_count": len(unassigned_face_indices),
                "unassigned_face_indices": unassigned_face_indices,
            },
            "measurement_coverage_summary": {
                "status": (
                    "complete"
                    if not (
                        scan_incomplete
                        or incomplete_results
                    )
                    else "partial"
                ),
                "scan_incomplete": scan_incomplete,
                "incomplete_results": incomplete_results,
            },
            "evaluation_coverage": {
                "status": (
                    "complete"
                    if not (coverage_gaps or indeterminate_checks)
                    else "partial"
                ),
                "coverage_gaps": coverage_gaps,
                "indeterminate_count": len(indeterminate_checks),
            },
            "message": (
                "全部已计划范围均已取得可判定结果。"
                if coverage_complete
                else "这是阶段结果；仍有待确认、未覆盖或无法判定的检查项。"
            ),
        },
        "result_manifest": (
            {
                "artifact_id": by_kind["result_manifest"].artifact_id,
                "path": by_kind["result_manifest"].relative_path,
                "created_at": result_manifest_payload.get("created_at"),
                "plan_id": result_manifest_payload.get("plan_id"),
                "plan_fragments": result_manifest_payload.get("plan_fragments", []),
                "result_refs": result_manifest_payload.get("result_refs", []),
                "rule_refs": result_manifest_payload.get("rule_refs", []),
                "final_confirmation_refs": result_manifest_payload.get(
                    "final_confirmation_refs", []
                ),
                "mesh_refs": result_manifest_payload.get("mesh_refs", []),
                "render_mesh_snapshot_id": result_manifest_payload.get(
                    "render_mesh_snapshot_id"
                ),
                "topology_snapshot_id": result_manifest_payload.get(
                    "topology_snapshot_id"
                ),
                "evidence_refs": result_manifest_payload.get("evidence_refs", []),
            }
            if "result_manifest" in by_kind
            else None
        ),
        "issues": issues,
        "display_issues": display_issues,
        "manual_review_results": review_results,
        "indeterminate_checks": indeterminate_checks,
    }
    json_path = output_dir / "dfm_report.json"
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    markdown_path = output_dir / "dfm_report.md"
    lines = [
        "# DFM Report",
        "",
        f"- Process: {plan.process}",
        f"- Scope: {plan.scope_id}@{plan.scope_version}",
        f"- Failed checks: {len(issues)}",
        f"- Displayed issues: {len(display_issues)}",
        f"- Indeterminate checks: {len(indeterminate_checks)}",
        f"- Analysis coverage: {'complete' if coverage_complete else 'partial'}",
        f"- Coverage gaps: {len(coverage_gaps)}",
        f"- Incomplete fragments: {len(incomplete_fragments)}",
        f"- Incomplete results: {len(incomplete_results)}",
        (
            "- Evidence coverage: "
            f"{evidence_coverage.get('covered_patch_count', 0)}/"
            f"{evidence_coverage.get('required_patch_count', 0)} patches"
        ),
        "",
    ]
    for issue in display_issues:
        if issue.get("physical_region_id"):
            pair = issue.get("gap_measurements", {})
            lines.extend([
                f"## {issue['title']}", "",
                f"- {'Minimum core diameter/width' if issue.get('thin_steel_kind') else 'Minimum gap'}: {pair.get('width', {}).get('value', 'unknown')} mm",
                f"- {'Core depth' if issue.get('thin_steel_kind') else 'Height at minimum gap'}: {pair.get('height', {}).get('value', 'unknown')} mm",
                f"- Source evaluations: {', '.join(issue['source_evaluation_ids'])}",
                f"- Evidence: {', '.join(issue['images']) or 'none'}", "",
            ])
            for check in issue["related_checks"]:
                lines.append(f"- {check['label']}: {len(check['rules'])} rule(s), {len(check['evaluation_ids'])} source(s)")
                for rule in check["rules"]:
                    verdict = rule["verdict"]
                    lines.append(f"  - {verdict['rule_id']}@{verdict['rule_version']}: "
                                 f"{verdict['actual']} {verdict['operator']} {verdict['expected']} "
                                 f"{verdict['actual_unit'] or ''}")
            lines.append("")
            continue
        lines.extend([
            f"## {issue['title']}",
            "",
            issue["message"],
            "",
            f"- Rule: {issue['metric']['rule_id']}@{issue['metric']['rule_version']}",
            f"- Evidence: {', '.join(issue['images']) or 'none'}",
            "",
        ])
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    generated = [
        ArtifactRecord(
            f"artifact_{run_id}_report_json",
            "report_json",
            json_path.relative_to(project_dir).as_posix(),
            "application/json",
            _utc_now(),
        ),
        ArtifactRecord(
            f"artifact_{run_id}_report_markdown",
            "report_markdown",
            markdown_path.relative_to(project_dir).as_posix(),
            "text/markdown",
            _utc_now(),
        ),
    ]
    return generated


def _read(project_dir: Path, artifact: ArtifactRecord) -> dict[str, Any]:
    try:
        path = project_dir / artifact.relative_path
        payload = (
            read_result_document(
                path,
                artifact.kind,
                sha256=artifact.sha256,
                size_bytes=artifact.size_bytes,
            )
            if artifact.kind in SMALL_RESULT_KINDS
            else json.loads(path.read_text(encoding="utf-8"))
        )
    except (OSError, ValueError) as exc:
        raise DFMError(
            "report_input_invalid", f"The {artifact.kind} artifact cannot be read."
        ) from exc
    if not isinstance(payload, dict):
        raise DFMError(
            "report_input_invalid", f"The {artifact.kind} artifact must be an object."
        )
    return payload
