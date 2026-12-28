"""Persistent OCCT analyzer for the public dfm.geometry/v2 session contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from contextlib import nullcontext
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

from ..contracts import (
    ArtifactRecord,
    Capability,
    CapabilityStatus,
    GeometricResultRecord,
    PlanFragmentRecord,
    WorkerEvent,
)
from ..errors import DFMError
from ..review_approvals import plan_snapshot_approvals
from ..geometry.artifact_metadata import inspect_geometry_file
from ..geometry.result_identity import ResultCoverage, measurement_instance_id
from ..geometry.wall_field import validate_packed_wall_field
from ..geometry.automatic_results import validate_automatic_results
from ..runtime.process import (
    GeometrySession,
    SESSION_CONTRACT,
    geometry_capability_identity,
    validate_geometry_backend,
)
from ..runtime.geometric_batches import next_geometric_batch, request_key
from ..runtime.result_documents import read_result_document, write_result_document
from .base import AnalyzerContext, CancellationToken


_V2_SCALAR_REQUIRED = {
    "schema_version",
    "contract_version",
    "field_id",
    "snapshot_id",
    "input_sha256",
    "feature_id",
    "geometric_ids",
    "context",
    "unit",
    "scene_ref",
    "topology_map_ref",
    "topology_snapshot_ref",
    "render_mesh_snapshot_ref",
    "interpolation",
    "calculation_context",
    "feature_refs",
    "quality",
}
_EXPANDED_SCALAR = {"samples", "cells"}
_PACKED_SCALAR = {"packed_triangles", "render_samples"}
_LEGACY_ROUTING_FIELDS = {
    "worker_geometric_id",
    "operation_id",
    "calculator_id",
    "metric_id",
    "metric_ids",
    "quantity_id",
    "region_refs",
    "face_indices",
    "task_id",
}
_LEGACY_JSON_KEY = re.compile(
    rb'"(?:' + b"|".join(re.escape(key.encode("ascii")) for key in sorted(_LEGACY_ROUTING_FIELDS)) + rb')"\s*:'
)


def _metric_detail(raw: Mapping, requests: int, elapsed: float, *, step_elapsed: float | None = None,
                   previous_work: int | None = None) -> str:
    """Worker percentages restart per operation. Label only concrete local work."""
    details = raw.get("details")
    details = details if isinstance(details, Mapping) else {}
    parts = [f"本批 {requests} 项"]
    phase = details.get("phase")
    if isinstance(phase, str) and phase:
        parts.append({
            "boundary_exclusion": "边界排除", "local_transition_measurement": "壁厚过渡测量",
            "sphere_field": "壁厚采样", "support": "支撑面分析", "segmentation": "区域分割",
            "mesh": "网格准备", "nominal_regions": "标称壁厚分区",
            "paired_panel_measurement": "配对面板测量", "paired_panel_discovery": "查找配对面板",
            "locate_section_cells": "定位截面单元", "connector_reference": "连接处参考壁厚",
            "terminal_face_identity": "识别端面", "fillet_corner_identity": "识别圆角",
            "fillet_radius_classification": "圆角半径分类", "planar_wall_steps": "平面壁台阶",
            "opposite_gradient_paths": "对向梯度路径", "gradient_paths": "梯度路径",
            "sharp_corner_identity": "识别尖角",
        }.get(phase, phase[:64]))
    for key in ("feature_id", "geometric_id"):
        value = details.get(key)
        if isinstance(value, str) and value:
            parts.append(value[:80])
    work = details.get("completed_work")
    has_work = type(work) is int and work >= 0
    for done, total, label in (
        ("section_count", "level_count", "已生成截面"),
        ("pair_index", "candidate_pairs", "候选面对"),
        ("completed_candidates", "candidate_count", "候选区域"),
        ("boundary_processed_cells", "sampled_cells", "边界单元"),
        ("processed_faces", "total_faces", "已处理面"),
        ("completed_regions", "region_count", "已处理区域"),
    ):
        n, count = details.get(done), details.get(total)
        if type(n) is int and type(count) is int and 0 <= n <= count and count > 0:
            if done == "section_count":
                if raw.get("stage") != "hole_core.width_sections":
                    continue
                # A section is generated before its boundary pairs are checked.
                # This count is per feature, not the completion of the whole step.
                parts.append(f"当前特征{label} {n}/{count}")
                queries = details.get("curve_distance_queries")
                if type(queries) is int and queries > 0:
                    parts.append(f"已检查距离 {queries:,} 次")
                break
            if done == "boundary_processed_cells" and phase != "boundary_exclusion":
                continue
            parts.append(f"{label} {n}/{count}（{100*n//count}%）")
            if done == "pair_index":
                a, b = details.get("side_a_face_index"), details.get("side_b_face_index")
                if type(a) is int and type(b) is int and min(a, b) >= 0:
                    parts.append(f"当前面号 {a} / {b}")
            break
    else:
        percent = raw.get("percent")
        if not has_work and type(percent) is int and 0 < percent <= 100 and raw.get("stage") != "completed":
            parts.append(f"当前步骤 {percent}%")
    # Worker totals can remain constant through a whole step. Show them
    # only after a real increase in the same stage and phase.
    if has_work and previous_work is not None and work > previous_work:
        parts.append(f"累计工作量 {work:,}")
    if step_elapsed is not None and raw.get("stage") not in ("completed", "geometrics.compute.group_done"):
        parts.append(f"本步骤用时 {int(step_elapsed)//60}分{int(step_elapsed)%60:02d}秒")
    parts.append(f"本批用时 {int(elapsed)//60}分{int(elapsed)%60:02d}秒")
    return " · ".join(parts)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _result_binding_key(record: GeometricResultRecord) -> tuple[str, str, str, str, str | None]:
    return (
        record.provenance["plan_fragment_ref"],
        *request_key(record.feature_id, record.geometric_id, record.context),
        record.measurement_instance_id,
    )


def _geometric_record(
    raw: Mapping, fragment: PlanFragmentRecord, snapshot_id: str, input_sha256: str
) -> GeometricResultRecord:
    provenance = dict(raw.get("provenance") or {})
    provenance["plan_fragment_ref"] = fragment.fragment_id
    stable = hashlib.sha256(
        json.dumps(
            {
                "snapshot_id": fragment.snapshot_id,
                "plan_fragment_ref": fragment.fragment_id,
                "feature_id": raw.get("feature_id"),
                "geometric_id": raw.get("geometric_id"),
                "context": raw.get("context") or {},
                "dependency_fingerprint": provenance.get("dependency_fingerprint"),
                **({"measurement_instance_id": measurement_instance_id(raw.get("quality"))}
                   if measurement_instance_id(raw.get("quality")) is not None else {}),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:24]
    record = GeometricResultRecord(
        result_id=f"geometric_result_{stable}",
        snapshot_id=snapshot_id,
        feature_id=str(raw.get("feature_id") or ""),
        geometric_id=str(raw.get("geometric_id") or ""),
        status=str(raw.get("status") or "failed"),
        value=raw.get("value"),
        unit=raw.get("unit"),
        context=dict(raw.get("context") or {}),
        evidence=dict(raw.get("evidence") or {}),
        quality=dict(raw["quality"])
        if isinstance(raw.get("quality"), Mapping)
        else None,
        reason=str(raw["reason"]) if raw.get("reason") is not None else None,
        provenance=provenance,
        input_sha256=input_sha256,
    )
    record.validate()
    return record


def _write_result_json(path: Path, payload: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _reject_legacy_routing(value: Any) -> None:
    if isinstance(value, Mapping):
        forbidden = _LEGACY_ROUTING_FIELDS.intersection(value)
        if forbidden:
            raise DFMError(
                "geometry_protocol_invalid",
                "A dfm.geometry/v2 payload leaked legacy routing fields.",
                {"fields": sorted(forbidden)},
            )
        for nested in value.values():
            _reject_legacy_routing(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_legacy_routing(nested)


def _validate_scalar_field(
    payload: Any,
    *,
    artifact_id: str,
    snapshot_id: str,
    input_sha256: str,
    submitted_keys: set[tuple[str, str, str]],
    packed_allowed: bool = False,
) -> None:
    if isinstance(payload, bytes):
        # Scan the exact UTF-8 document we decode. Escaped names can hide a
        # forbidden key, so those documents still take the structural path.
        encoded = payload
        try:
            payload = json.loads(encoded.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DFMError(
                "geometry_artifact_invalid",
                "A Worker scalar field is not valid UTF-8 JSON.",
                {"artifact_id": artifact_id},
            ) from exc
        if b"\\u" in encoded or _LEGACY_JSON_KEY.search(encoded):
            _reject_legacy_routing(payload)
    else:
        _reject_legacy_routing(payload)
    if not isinstance(payload, Mapping):
        raise DFMError(
            "geometry_artifact_invalid",
            "A Worker scalar field is not a JSON object.",
            {"artifact_id": artifact_id},
        )
    # Even after negotiation a field without a render mesh may be expanded.
    packed = packed_allowed and "packed_triangles" in payload
    required = _V2_SCALAR_REQUIRED | (_PACKED_SCALAR if packed else _EXPANDED_SCALAR)
    missing = required - set(payload)
    unknown = set(payload) - required - {"render_samples"}
    context = payload.get("context")
    geometric_ids = payload.get("geometric_ids")
    if (
        missing
        or unknown
        or payload.get("schema_version") != 2
        or payload.get("contract_version") != SESSION_CONTRACT
        or payload.get("field_id") != artifact_id
        or payload.get("snapshot_id") != snapshot_id
        or payload.get("input_sha256") != input_sha256
        or not isinstance(payload.get("feature_id"), str)
        or not isinstance(context, Mapping)
        or not isinstance(geometric_ids, list)
        or not geometric_ids
        or len(geometric_ids) != len(set(geometric_ids))
    ):
        raise DFMError(
            "geometry_artifact_invalid",
            "A Worker scalar field violates the pinned dfm.geometry/v2 schema.",
            {
                "artifact_id": artifact_id,
                "missing_fields": sorted(missing),
                "unknown_fields": sorted(unknown),
            },
        )
    if packed:
        validate_packed_wall_field(payload)
    context_json = json.dumps(context, sort_keys=True, separators=(",", ":"))
    identity = {
        (str(payload["feature_id"]), str(geometric_id), context_json)
        for geometric_id in geometric_ids
    }
    if not identity.issubset(submitted_keys):
        raise DFMError(
            "geometry_artifact_invalid",
            "A Worker scalar field does not belong to the submitted Feature/G/context set.",
            {"artifact_id": artifact_id},
        )


def discover_geometry_executable(configured: str = "") -> str | None:
    """Resolve explicit config/env, the bundled Worker, then PATH."""

    root = Path(__file__).resolve().parents[3]
    configured = configured or os.environ.get("DFM_GEOMETRY_EXE", "")
    if configured:
        candidate = Path(configured).expanduser()
        candidates = (
            (candidate,) if candidate.is_absolute() else (root / candidate, candidate)
        )
        for item in candidates:
            if item.is_file():
                return str(item.resolve())
        discovered = shutil.which(configured)
        return str(Path(discovered).resolve()) if discovered else None
    names = ("dfm-geometry.exe", "dfm-geometry")
    directories = (
        root / "dfm-geometry-exe" / "windows-x64",
    )
    for directory in directories:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return str(candidate.resolve())
    for name in names:
        discovered = shutil.which(name)
        if discovered:
            return str(Path(discovered).resolve())
    return None


def probe_geometry_executable(executable: str) -> dict[str, Any]:
    """Perform the same v2 handshake used by production sessions."""

    session = GeometrySession(executable, request_timeout_seconds=30)
    try:
        return dict(session.capability)
    finally:
        session.close()


@dataclass(frozen=True)
class GeometryPublication:
    """Shallow snapshot. The measurement thread replaces rows, never mutates them."""
    run_id: str
    input_sha256: str
    rows: tuple[GeometricResultRecord, ...]
    model_scans: dict
    automatic_results: dict
    postprocessing: dict

    def write(self, project_dir: Path) -> ArtifactRecord:
        path = project_dir / "runs" / self.run_id / "artifacts" / "geometric_results.json"
        size, digest = write_result_document(path, "geometric_results", {
            "schema_version": 1, "contract_version": SESSION_CONTRACT,
            "run_id": self.run_id, "input_sha256": self.input_sha256,
            "results": [row._document_row() for row in self.rows],
            "model_scans": self.model_scans, "automatic_results": self.automatic_results,
            "postprocessing": self.postprocessing,
        })
        return ArtifactRecord(artifact_id=f"artifact_{self.run_id}_geometric_results",
            kind="geometric_results", relative_path=path.relative_to(project_dir).as_posix(),
            media_type="application/json", created_at=_utc_now(), run_id=self.run_id,
            size_bytes=size, sha256=digest)


@dataclass
class GeometryRunBuffer:
    """Owned by one execution, including all its transport and publication windows."""
    rows: dict = field(default_factory=dict)
    model_scans: dict = field(default_factory=dict)
    scan_files: dict = field(default_factory=dict)
    automatic_results: dict = field(default_factory=dict)
    postprocessing: dict = field(default_factory=dict)
    rpc_seconds: float = 0.0
    identity: tuple[Path, str, str] | None = None

    def open(self, path: Path, run_id: str, input_sha256: str) -> None:
        key = (path, run_id, input_sha256)
        if self.identity is not None:
            if self.identity != key:
                raise DFMError("geometric_result_invalid", "Cannot reuse another run's geometry buffer.")
            return
        if path.is_file():
            try:
                doc = read_result_document(path, "geometric_results")
                if (doc.get("contract_version") != SESSION_CONTRACT or doc.get("run_id") != run_id
                        or doc.get("input_sha256") != input_sha256 or not isinstance(doc.get("results"), list)):
                    raise ValueError("result identity mismatch")
                self.model_scans.update(doc.get("model_scans", {}))
                self.automatic_results.update(doc.get("automatic_results", {}))
                self.postprocessing.update(doc.get("postprocessing", {}))
                for raw in doc["results"]:
                    row = GeometricResultRecord.from_dict(raw)
                    self.rows[_result_binding_key(row)] = row
            except (OSError, TypeError, KeyError, ValueError, AttributeError) as exc:
                raise DFMError("geometric_result_invalid", "The Run's existing Geometric results cannot be extended safely.",
                               {"run_id": run_id}) from exc
        self.identity = key

    def write_delta(self, path: Path, snapshot_id: str, scan: dict | None, payload: dict) -> None:
        """Only refer to an earlier, successfully written scan in this execution."""
        previous = self.scan_files.get(snapshot_id)
        if previous is not None and previous[0] == scan:
            _write_result_json(path, {**payload, "snapshot_id": snapshot_id, "model_scan_ref": previous[1]})
        else:
            _write_result_json(path, {**payload, "snapshot_id": snapshot_id, "model_scan": scan})
            self.scan_files[snapshot_id] = (scan, path.name)

    def freeze(self) -> GeometryPublication:
        if self.identity is None:
            raise DFMError("geometric_result_invalid", "Geometry buffer was not opened.")
        return GeometryPublication(self.identity[1], self.identity[2], tuple(self.rows.values()),
                                   self.model_scans.copy(), self.automatic_results.copy(), self.postprocessing.copy())


class OcctAnalyzer:
    create_run_buffer = GeometryRunBuffer

    key = "occt_cpp"
    version = SESSION_CONTRACT
    supported_inputs = ("step",)

    def __init__(
        self,
        executable: str | None,
        *,
        capability_probe: Callable[[str], dict[str, Any]] | None = None,
        timeout_seconds: float = 900,
        session_pool=None,
        lease_seconds: int = 900,
        batch_max_requests: int = 64,
    ) -> None:
        self.executable = executable
        self.capability_probe = capability_probe or probe_geometry_executable
        self.timeout_seconds = timeout_seconds
        self.session_pool = session_pool
        self.lease_seconds = lease_seconds
        self.batch_max_requests = batch_max_requests
        self.version = SESSION_CONTRACT

    def _capability_payload(self, project_id: str = "") -> dict[str, Any]:
        if self.executable is None:
            raise DFMError(
                "geometry_dependency_missing",
                "The configured OCCT geometry executable is unavailable.",
            )
        if self.session_pool is not None and project_id:
            return dict(self.session_pool.acquire(project_id).session.capability)
        payload = self.capability_probe(self.executable)
        if payload.get("contract_version") != SESSION_CONTRACT:
            raise DFMError(
                "geometry_protocol_invalid",
                "The OCCT geometry Worker does not provide dfm.geometry/v2.",
            )
        validate_geometry_backend(payload)
        return payload

    def capability(self, context: AnalyzerContext) -> Capability:
        if self.executable is None:
            return Capability(
                self.key,
                CapabilityStatus.DEPENDENCY_MISSING,
                "The OCCT geometry executable is not installed or configured.",
                "geometry_dependency_missing",
            )
        try:
            payload = self._capability_payload(context.project_id)
        except DFMError as exc:
            return Capability(
                self.key,
                CapabilityStatus.UNHEALTHY,
                exc.message,
                exc.code,
                exc.details or {},
            )
        self.version = geometry_capability_identity(payload)
        return Capability(
            self.key,
            CapabilityStatus.AVAILABLE,
            "The persistent dfm.geometry/v2 Worker is available.",
            details={
                "contract_version": payload["contract_version"],
                "schema_bundle_version": payload.get("schema_bundle_version"),
                "engine_version": payload.get("engine_version"),
                "dependency_fingerprint": payload.get("dependency_fingerprint"),
                "backend": payload.get("backend"),
                "transport": payload.get("transport"),
                "methods": dict(payload.get("methods") or {}),
                "limits": dict(payload.get("limits") or {}),
                "occt_version": payload.get("occt_version"),
                "feature_kinds": list(payload.get("feature_kinds", [])),
                "geometric_ids": [
                    item.get("geometric_id")
                    for item in payload.get("geometrics", [])
                    if isinstance(item, Mapping)
                    and item.get("support_status") == "supported"
                ],
            },
        )

    @staticmethod
    def _active_step(context: AnalyzerContext):
        superseded = {
            item.supersedes_input_id
            for item in context.inputs
            if item.supersedes_input_id
        }
        matches = [
            item
            for item in context.inputs
            if item.input_id not in superseded and item.kind == "step"
        ]
        if len(matches) != 1:
            raise DFMError(
                "input_selection_invalid",
                "A v2 geometry run requires exactly one active STEP input.",
                {"count": len(matches)},
            )
        return matches[0]

    def _compute_batch(
        self, context: AnalyzerContext, cancellation: CancellationToken,
        live_snapshot_id: str, items: list[dict], *, include_scan: bool,
        finalize_phase: bool = True,
        packed_wall: bool = False,
        review_approvals: dict | None = None,
        progress_range: tuple[int, int] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        started = time.monotonic()
        limit = cancellation.measurement_timeout_seconds
        if limit is not None and cancellation.measurement_elapsed_seconds >= limit:
            raise DFMError("geometry_operation_timeout", "Measurement budget exhausted.",
                           {"timeout_seconds": limit, "measurement_timeout": True})
        log = logging.getLogger(__name__)
        request_count = sum(len(item["geometric_ids"]) for item in items)
        # A Worker percent is per operation, not per batch. A group_done with
        # one feature gives a lower bound on the distinct requests finished.
        # Deduplicate repeats, including the same G in different contexts.
        submitted_metrics = {(item["feature_id"], gid) for item in items for gid in item["geometric_ids"]}
        finished_metrics: set[tuple[str, str]] = set()
        observed_step = None
        last_work = None
        step_start = 0.0
        log.info("DFM metric batch submitted project=%s features=%s requests=%s model_scan=%s finalize_phase=%s",
                 context.project_id, len(items), request_count, include_scan, finalize_phase)

        def progress(status: dict[str, Any]) -> None:
            nonlocal observed_step, step_start, last_work
            if context.event_sink is None:
                return
            raw = status.get("progress")
            if not isinstance(raw, Mapping):
                return
            elapsed = time.monotonic() - started
            stage = raw.get("stage")
            details = raw.get("details")
            # A long step may visit many features. Only a change in the displayed
            # stage or phase resets its clock. Start at the first observed event.
            step = (stage, details.get("phase") if isinstance(details, Mapping) else None)
            previous_work = last_work if step == observed_step else None
            work = details.get("completed_work") if isinstance(details, Mapping) else None
            last_work = work if type(work) is int and work >= 0 else None
            if step != observed_step:
                observed_step, step_start = step, elapsed
            if stage == "geometrics.compute.group_done" and isinstance(details, Mapping):
                feature, metrics = details.get("feature_id"), details.get("geometric_ids")
                if (details.get("feature_count") == 1 and not details.get("failed")
                        and isinstance(feature, str) and isinstance(metrics, list)):
                    finished_metrics.update((feature, gid) for gid in metrics
                                            if isinstance(gid, str) and (feature, gid) in submitted_metrics)
            if progress_range:
                start, end = progress_range
                # Retain the upper bound for completed, including model-level
                # checks that run after the last group and before the result.
                advance = (end - start) * len(finished_metrics) // max(request_count, 1)
                percent = end if stage == "completed" else max(start, min(end - 1, start + advance))
            else:
                percent = int(raw.get("percent") or 0)
            context.event_sink(
                WorkerEvent(
                    schema_version=1,
                    type="progress",
                    stage="geometrics.batch.completed" if raw.get("stage") == "completed" else str(raw.get("stage") or "geometrics.compute"),
                    percent=percent,
                    elapsed_seconds=elapsed,
                    message=_metric_detail(raw, request_count, elapsed, step_elapsed=elapsed - step_start,
                                           previous_work=previous_work),
                    external_job_id=external_job_id,
                )
            )

        cancellation.raise_if_cancelled()
        batch = getattr(self.session_pool, "measurement_batch", None)
        transport = batch(context.project_id, cancellation) if batch else nullcontext(
            lambda params: self.session_pool.call(context.project_id, "geometrics.compute", params)
        )
        with transport as submit:
            submitted = submit(
                {"snapshot_id": live_snapshot_id, "items": items, "model_scan": include_scan,
                 "finalize_phase": finalize_phase,
                 **({"wall_field_format": "packed-v1"} if packed_wall else {}),
                 **({"review_approvals": review_approvals} if review_approvals else {})},
            )
            external_job_id = str(submitted["job_id"])
            if context.event_sink is not None:
                context.event_sink(
                    WorkerEvent(
                        schema_version=1,
                        type="progress",
                        stage="geometrics.compute.queued",
                        percent=progress_range[0] if progress_range else 0,
                        external_job_id=external_job_id,
                    )
                )
            try:
                completed = self.session_pool.wait_job(
                    context.project_id,
                    external_job_id,
                    cancellation=cancellation,
                    on_progress=progress,
                    **({"measurement_deadline": started + limit - cancellation.measurement_elapsed_seconds}
                       if limit is not None else {}),
                )
            finally:
                # Exclude evaluation, review pauses and report generation.
                if limit is not None:
                    cancellation.measurement_elapsed_seconds += time.monotonic() - started
            cancellation.raise_if_cancelled()
        log.info("DFM metric batch completed project=%s job=%s requests=%s elapsed=%.1fs",
                 context.project_id, external_job_id, request_count, time.monotonic() - started)
        return external_job_id, completed

    def run(
        self,
        context: AnalyzerContext,
        cancellation: CancellationToken,
    ) -> list[ArtifactRecord]:
        if self.session_pool is None:
            raise DFMError(
                "geometry_session_required",
                "OCCT analysis requires the project-owned persistent session pool.",
            )
        if context.plan is None or not context.plan.plan_fragments:
            raise DFMError(
                "plan_fragment_required",
                "OCCT analysis requires immutable Geometric plan fragments.",
            )
        live_capability = dict(
            self.session_pool.acquire(context.project_id).session.capability
        )
        live_capability_version = geometry_capability_identity(live_capability)
        packed_wall = live_capability.get("wall_field_format") == "packed-v1"
        runnable_fragments = context.plan.active_plan_fragments(statuses={"ready"})
        if not live_capability.get("review_approvals"):
            # Whole-model scans send the frozen approvals for the entire snapshot.
            snapshot_ids = {fragment.snapshot_id for fragment in runnable_fragments}
            if any(plan_snapshot_approvals(context.plan, sid) for sid in snapshot_ids):
                raise DFMError("geometry_capability_changed", "Update and restart the OCCT Worker to calculate accepted default proposals without geometry revisions.")
        self.version = live_capability_version
        mismatched_fragments = [
            fragment.fragment_id
            for fragment in runnable_fragments
            if fragment.capability_version != live_capability_version
        ]
        if mismatched_fragments:
            raise DFMError(
                "geometry_capability_changed",
                "The Worker build changed after this Geometric plan was fixed.",
                {
                    "fragment_ids": mismatched_fragments,
                    "live_capability_version": live_capability_version,
                },
            )
        input_record = self._active_step(context)
        output_dir = context.project_dir / "runs" / context.run_id / "artifacts"
        output_dir.mkdir(parents=True, exist_ok=True)
        opened = self.session_pool.open_model(
            context.project_id,
            input_path=(context.project_dir / input_record.relative_path).resolve(),
            input_sha256=input_record.sha256,
            artifact_dir=(
                context.project_dir
                / "artifacts"
                / "geometry_sessions"
                / input_record.sha256[:16]
            ),
            lease_seconds=self.lease_seconds,
        )
        live_snapshot_ids = {
            fragment.fragment_id: self.session_pool.resolve_snapshot_id(
                context.project_id, fragment.snapshot_id
            )
            for fragment in runnable_fragments
            if fragment.fragment_id not in context.completed_plan_fragment_refs
        }
        shared_artifacts: list[ArtifactRecord] = []
        raw_open_artifacts = opened.get("artifacts")
        if not isinstance(raw_open_artifacts, Mapping):
            raise DFMError(
                "geometry_protocol_invalid",
                "The live Worker snapshot has no geometry artifacts.",
            )
        for kind in ("preflight", "topology_map", "render_scene"):
            artifact_path = Path(str(raw_open_artifacts.get(kind) or "")).resolve()
            if not artifact_path.is_file() or not artifact_path.is_relative_to(
                context.project_dir.resolve()
            ):
                raise DFMError(
                    "geometry_artifact_invalid",
                    "A live Worker snapshot artifact is outside the owning project.",
                    {"kind": kind},
                )
            file_info = inspect_geometry_file(artifact_path, kind)
            shared_artifacts.append(
                ArtifactRecord(
                    artifact_id=(
                        f"scene_{raw_open_artifacts['render_mesh_snapshot_id']}"
                        if kind == "render_scene"
                        else f"topology_{raw_open_artifacts['topology_snapshot_id']}"
                        if kind == "topology_map"
                        else f"artifact_{context.run_id}_{kind}"
                    ),
                    kind=kind,
                    relative_path=artifact_path.relative_to(
                        context.project_dir
                    ).as_posix(),
                    media_type="application/json",
                    created_at=_utc_now(),
                    run_id=context.run_id,
                    size_bytes=file_info.size_bytes,
                    sha256=file_info.sha256,
                )
            )
        path = output_dir / "geometric_results.json"
        buffer = context.geometry_buffer or GeometryRunBuffer()
        buffer.open(path, context.run_id, input_record.sha256)
        buffer.rpc_seconds = 0.0
        model_scans = buffer.model_scans
        automatic_results = buffer.automatic_results
        postprocessing = buffer.postprocessing
        scalar_artifacts: dict[str, ArtifactRecord] = {}
        batch_artifacts: list[ArtifactRecord] = []
        results_by_binding = buffer.rows
        processed = set(context.completed_plan_fragment_refs)

        while batch := next_geometric_batch(
            context.plan, processed, selected=context.selected_plan_fragment_refs,
            max_requests=self.batch_max_requests, preserve_feature_groups=True,
        ):
            for fragment in batch.fragments:
                fragment.validate()
            live_snapshot_id = live_snapshot_ids[batch.fragments[0].fragment_id]
            cancellation.raise_if_cancelled()
            items = batch.items()
            owners = batch.owners()
            batch_results: list[GeometricResultRecord] = []
            submitted_keys = {
                request_key(str(item["feature_id"]), str(geometric_id), item["context"])
                for item in items
                for geometric_id in item["geometric_ids"]
            }
            model_scan = model_scans.get(live_snapshot_id)
            finalize_phase = batch.completes_snapshot_phase(context.plan, processed)
            whole_approvals = plan_snapshot_approvals(context.plan, batch.snapshot_id)
            approvals = whole_approvals
            ready_ids = {fragment.fragment_id for fragment in context.plan.active_plan_fragments(statuses={"ready"})}
            total = max(1, len(ready_ids))
            progress_range = (70 * len(processed & ready_ids) // total,
                              70 * len((processed | batch.fragment_refs) & ready_ids) // total)
            rpc_start = time.monotonic()
            try:
                external_job_id, completed = self._compute_batch(
                    context, cancellation, live_snapshot_id, items, include_scan=model_scan is None,
                    packed_wall=packed_wall,
                    finalize_phase=finalize_phase,
                    review_approvals=approvals,
                    progress_range=progress_range,
                )
            except DFMError as exc:
                # The whole-model draft scan requires a fully assigned forming plan.
                # Feature measurements still have individual readiness and evidence.
                if model_scan is not None or exc.code not in {"missing_context", "ambiguous_scope"}:
                    raise
                cancellation.raise_if_cancelled()
                external_job_id, completed = self._compute_batch(
                    context, cancellation, live_snapshot_id, items, include_scan=False,
                    packed_wall=packed_wall,
                    finalize_phase=finalize_phase,
                    review_approvals=whole_approvals,
                    progress_range=progress_range,
                )
                model_scan = {"status": "deferred", "reason": exc.code, "detail": exc.message}
            buffer.rpc_seconds += time.monotonic() - rpc_start
            if completed.get("snapshot_id") != live_snapshot_id:
                raise DFMError(
                    "geometry_snapshot_conflict",
                    "The Worker result does not belong to the fragment snapshot.",
                    {"fragment_ids": sorted(batch.fragment_refs)},
                )
            model_scan = completed.get("diagnostics", {}).get("model_scan", model_scan)
            if model_scan is not None:
                model_scans[live_snapshot_id] = model_scan
            unknown_completed = set(completed) - {
                "contract_version",
                "snapshot_id",
                "status",
                "results",
                "automatic_results",
                "artifacts",
                "diagnostics",
            }
            raw_results = completed.get("results")
            raw_artifacts = completed.get("artifacts")
            if (
                unknown_completed
                or completed.get("contract_version") != SESSION_CONTRACT
                or completed.get("status") != "completed"
                or not isinstance(raw_results, list)
                or not isinstance(raw_artifacts, list)
            ):
                raise DFMError(
                    "geometry_protocol_invalid",
                    "The Worker returned an invalid Geometric batch envelope.",
                    {"fields": sorted(unknown_completed)},
                )
            result_coverage = ResultCoverage(submitted_keys)
            for raw in raw_results:
                if not isinstance(raw, Mapping):
                    raise DFMError(
                        "geometry_protocol_invalid",
                        "The Worker returned a non-object Geometric result.",
                    )
                unknown = set(raw) - {
                    "feature_id",
                    "geometric_id",
                    "status",
                    "value",
                    "unit",
                    "context",
                    "evidence",
                    "quality",
                    "reason",
                    "provenance",
                }
                if unknown:
                    raise DFMError(
                        "geometry_protocol_invalid",
                        "The Worker returned undeclared fields in a v2 result.",
                        {"fields": sorted(unknown)},
                    )
                if not isinstance(raw.get("context"), Mapping):
                    raise DFMError(
                        "geometry_protocol_invalid",
                        "A Worker Geometric result has an invalid context.",
                    )
                result_key = request_key(
                    str(raw.get("feature_id") or ""),
                    str(raw.get("geometric_id") or ""),
                    dict(raw["context"]),
                )
                result_coverage.accept(result_key, raw.get("quality"))
                for owner in owners[result_key]:
                    record = _geometric_record(
                        raw, owner, live_snapshot_id, input_record.sha256
                    )
                    results_by_binding[_result_binding_key(record)] = record
                    batch_results.append(record)
            result_coverage.require_complete()
            automatic = validate_automatic_results(
                completed.get("automatic_results", []), snapshot_id=live_snapshot_id,
                input_sha256=input_record.sha256,
                geometric_bindings={row["geometric_id"]: row for row in live_capability.get("geometrics", [])},
            )
            stage_status = completed.get("diagnostics", {}).get("thin_steel")
            core_status = completed.get("diagnostics", {}).get("hole_core")
            if core_status is not None:
                stage_status = {**(stage_status or {}), "hole_core": core_status}
            if not finalize_phase and automatic:
                raise DFMError("geometry_protocol_invalid", "An intermediate batch returned finalization measurements.")
            if finalize_phase:
                automatic_results[live_snapshot_id] = automatic
                if stage_status is not None:
                    postprocessing[live_snapshot_id] = stage_status
            batch_fields = []
            validation_started = next_update = time.monotonic()
            for index, raw in enumerate(raw_artifacts):
                if context.event_sink is not None and time.monotonic() >= next_update:
                    cancellation.raise_if_cancelled()
                    elapsed = time.monotonic() - validation_started
                    context.event_sink(WorkerEvent(
                        1, "progress", stage="geometrics.evidence_validation", percent=progress_range[1],
                        external_job_id=external_job_id, elapsed_seconds=elapsed,
                        message=f"已校验 {index}/{len(raw_artifacts)} 份几何证据 · 用时 {int(elapsed)} 秒",
                    ))
                    next_update = time.monotonic() + 5
                if (
                    not isinstance(raw, Mapping)
                    or raw.get("kind") != "scalar_field"
                    or set(raw) != {"artifact_id", "kind", "path", "sha256"}
                ):
                    raise DFMError(
                        "geometry_protocol_invalid",
                        "The Worker returned an invalid Geometric evidence artifact.",
                    )
                artifact_id = str(raw.get("artifact_id") or "")
                artifact_path = Path(str(raw.get("path") or "")).resolve()
                if (
                    not artifact_id
                    or not artifact_path.is_file()
                    or not artifact_path.is_relative_to(context.project_dir.resolve())
                ):
                    raise DFMError(
                        "geometry_artifact_invalid",
                        "A Worker evidence artifact is outside the owning project.",
                        {"artifact_id": artifact_id},
                    )
                artifact_bytes = artifact_path.read_bytes()
                artifact_sha256 = hashlib.sha256(artifact_bytes).hexdigest()
                if raw.get("sha256") != artifact_sha256:
                    raise DFMError(
                        "geometry_artifact_invalid",
                        "A Worker scalar field content hash does not match its descriptor.",
                        {"artifact_id": artifact_id},
                    )
                _validate_scalar_field(
                    artifact_bytes,
                    artifact_id=artifact_id,
                    snapshot_id=live_snapshot_id,
                    input_sha256=input_record.sha256,
                    submitted_keys=submitted_keys,
                    packed_allowed=packed_wall,
                )
                scalar_artifacts[artifact_id] = ArtifactRecord(
                    artifact_id=artifact_id,
                    kind="scalar_field",
                    relative_path=artifact_path.relative_to(
                        context.project_dir
                    ).as_posix(),
                    media_type="application/json",
                    created_at=_utc_now(),
                    run_id=context.run_id,
                    logical_id=artifact_id,
                    size_bytes=artifact_path.stat().st_size,
                    sha256=artifact_sha256,
                )
                batch_fields.append(scalar_artifacts[artifact_id].to_dict())

            cancellation.raise_if_cancelled()
            incremental_path = (
                output_dir / f"geometric_batch_{uuid4().hex[:16]}.incremental.json"
            )
            buffer.write_delta(
                incremental_path, live_snapshot_id, model_scan,
                {
                    "schema_version": 1,
                    "contract_version": SESSION_CONTRACT,
                    "run_id": context.run_id,
                    "input_sha256": input_record.sha256,
                    "fragment_refs": sorted(batch.fragment_refs),
                    "scalar_artifacts": batch_fields,
                    "automatic_results": automatic,
                    "postprocessing": stage_status,
                    "results": [item.to_dict() for item in batch_results],
                },
            )
            content = incremental_path.read_bytes()
            batch_artifacts.append(
                ArtifactRecord(
                    artifact_id="artifact_" + incremental_path.stem,
                    kind="geometric_batch",
                    relative_path=incremental_path.relative_to(
                        context.project_dir
                    ).as_posix(),
                    media_type="application/json",
                    created_at=_utc_now(),
                    run_id=context.run_id,
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                )
            )
            processed.update(batch.fragment_refs)
            if context.event_sink is not None:
                context.event_sink(
                    WorkerEvent(
                        schema_version=1,
                        type="artifact",
                        kind="geometric_batch",
                        path=incremental_path.name,
                        external_job_id=external_job_id,
                    )
                )

        # A managed run writes a cumulative view only at publication boundaries.
        # Direct analyzer clients still receive the complete standalone document.
        cumulative = [] if context.geometry_buffer is not None else [buffer.freeze().write(context.project_dir)]
        return [
            *shared_artifacts,
            *cumulative,
            *scalar_artifacts.values(),
            *batch_artifacts,
        ]
