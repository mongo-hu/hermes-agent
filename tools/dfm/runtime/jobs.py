"""Non-blocking, manifest-backed DFM run lifecycle."""

from __future__ import annotations

from ..project.review_barrier import require_saved_review

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
from pathlib import Path
import os
import re
import time
from threading import Condition, Event, RLock, Thread
from typing import Any, Callable
from uuid import uuid4

import psutil

from ..analyzers.base import AnalyzerContext, CancellationToken
from ..analyzers.registry import AnalyzerRegistry
from ..config import DFMConfig
from ..contracts import (
    ArtifactRecord,
    PlanRecord,
    ProjectManifest,
    RunRecord,
    RunStatus,
    STAGE_COMPLETE,
    STAGE_EVIDENCE_RENDER,
    STAGE_OBJECTIVE_READY,
    STAGE_REPORT_EDITING,
    STAGE_REPORT_QUEUED,
    STAGE_REPORT_RENDERING,
    STAGE_REPORT_MATERIALIZE,
    STAGE_RULE_EVALUATION,
    WorkerEvent,
    ensure_run_transition,
)
from ..errors import DFMError
from ..geometry.artifact_metadata import SHARED_GEOMETRY_KINDS, inspect_geometry_file
from ..evidence import FieldEvidenceEngine
from ..evaluation import EvaluationEngine
from ..evaluation.engine import PartialEvaluations
from ..findings import materialize_evaluated_findings
from ..project.manifest import ManifestStore, ExecutionInputs, ExecutionProjectView, ProgressLinks, ReportState
from ..project.workspace import DFMWorkspace
from ..report_catalog import REPORT_FORMAT_VERSION, require_report_header, require_report_support
from ..reporting.fact_runtime import CANDIDATE_KINDS, FACT_KINDS, FALLBACK_KINDS, SOURCE_FAILURE_CODES, choose_fact_fallback, generate_fact_candidate, input_identity
from ..reporting.fact_interpretation import interpretation_context, validate_interpretation
from ..reporting.html import materialize_html_runtime
from ..reporting.report_preview import (
    Preview, claim_with_receipt, clear_receipt, prior_preview, unique_run,
)
from ..reporting.result_assembler import materialize_result_reports
from ..reporting.report_input import REPORT_INPUT_KIND, ValidatedReportInput, materialize_report_input, read_report_input
from ..viewer import materialize_viewer_manifest
from .objective_cache import ObjectiveOperationCache
from .geometric_batches import PublicationWindow
from .plan_wait import plan_wait_details
from .result_documents import read_result_document
from .run_progress import overlay_progress, record_evidence_detail, record_progress


logger = logging.getLogger(__name__)


_REPORT_JOB_SUFFIX = ":report"
# Only reap a cancelled preparation after closing the AI window. A stuck
# optional thread must not keep the held report slot or reopen that window.
_PREPARE_REAP_SECONDS = 0.5
# Local peaks: 4.77 GiB for a geometry worker plus about 1.2 GiB
# of headroom when starting a measurement alongside a report.
_MEASUREMENT_RESERVE = 6 * 1024**3
_PREPARATION_RESERVE = 1536 * 1024**2


def _below_reserve(limit: int) -> bool:
    try:
        return psutil.virtual_memory().available < limit
    except (OSError, psutil.Error, NotImplementedError):
        # An unavailable system counter must not block a run indefinitely.
        return False



def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ToolProgressListener:
    """Keep ordinary callbacks intact while allowing compact Worker heartbeats."""

    def __init__(self, emit: Callable[[RunRecord, ProgressLinks], None]):
        self.emit = emit

    def __call__(self, run: RunRecord) -> None:
        self.emit(run, ProgressLinks.from_run(run))


class JobManager:
    # C0 uses the empty tuple; format support is independent of the creation
    # switch, so disabling new v2 Plans never downgrades existing ones.
    SUPPORTED_REPORT_FORMATS = (REPORT_FORMAT_VERSION,)

    def __init__(
        self,
        workspace: DFMWorkspace,
        registry: AnalyzerRegistry,
        config: DFMConfig,
        *,
        executor: Any | None = None,
        reconcile: bool = True,
    ) -> None:
        self.workspace = workspace
        self.registry = registry
        self.config = config
        self._executor = executor or ThreadPoolExecutor(
            max_workers=config.max_concurrent_runs,
            thread_name_prefix="dfm",
        )
        # Report jobs retain ownership and cancellation tracking, but never occupy
        # a measurement slot. Serialize the memory-heavy Chromium exports.
        self._report_executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="dfm-report")
        self._futures: dict[str, Future] = {}
        self._owners: dict[str, tuple[str, str]] = {}
        self._tokens: dict[str, CancellationToken] = {}
        self._listeners: dict[str, Callable[[RunRecord], None]] = {}
        self._report_ai_windows: dict[tuple[str, str], dict] = {}
        self._report_previews: dict[tuple[str, str], tuple[Preview, str]] = {}
        self._retry_receipts: set[tuple[str, str]] = set()
        self._lock = RLock()
        self._report_finished = Condition(self._lock)
        self._waiting_for_report: set[str] = set()
        self._closed = False
        self.runtime_id = f"runtime_{uuid4().hex[:16]}"
        self.evaluation_engine = EvaluationEngine()
        self.field_evidence_engine = FieldEvidenceEngine()
        self.objective_cache = ObjectiveOperationCache()
        if reconcile:
            self.reconcile_incomplete_runs()

    def _store(self, project_id: str) -> ManifestStore:
        return ManifestStore(self.workspace.project_dir(project_id))

    def _checkpoint_project(self, project_id: str) -> None:
        try:
            self._store(project_id).flush_checkpoint()
        except OSError:
            # The business update is already committed in the recovery log.
            # Retrying housekeeping must not rerun valid geometry or fail HTML.
            logger.warning("DFM stage checkpoint deferred: project_id=%s", project_id, exc_info=True)

    @staticmethod
    def _find_run(manifest: ProjectManifest | ExecutionProjectView | ReportState, run_id: str) -> RunRecord:
        for run in manifest.runs:
            if run.run_id == run_id:
                return run
        raise DFMError("run_not_found", "DFM run was not found.", {"run_id": run_id})

    def status(self, project_id: str, run_id: str) -> RunRecord:
        return overlay_progress(self.workspace.project_dir(project_id), self._store(project_id).load_run(run_id))

    def check_report_version(self, project_id: str, run_id: str) -> None:
        """Validate only the pinned catalog at entry, not meshes or report sources."""
        store = self._store(project_id)

        def header(current):
            run = self._find_run(current, run_id)
            if run.status is RunStatus.SUCCEEDED and any(a.kind == "report_html" for a in run.artifacts):
                return None
            plan = run.plan_snapshot or {}
            metadata = plan.get("report_metadata")
            if metadata is None:
                return None
            if not isinstance(metadata, dict):
                raise DFMError("plan_report_metadata_invalid", "Report metadata must be an object.")
            keys = ("contract_version", "report_format_version", "report_catalog", "source")
            return ({key: metadata.get(key) for key in keys},
                    plan.get("ontology_snapshot_id", ""), plan.get("ontology_snapshot_sha256", ""))

        selected = store._read_projection(header)
        if selected is not None:
            require_report_header(*selected, supported_formats=self.SUPPORTED_REPORT_FORMATS)

    def progress(self, project_id: str, run_id: str) -> RunRecord:
        return overlay_progress(self.workspace.project_dir(project_id),
                                self._store(project_id).progress_run(run_id))

    @classmethod
    def require_plan_report_support(cls, plan: PlanRecord) -> None:
        require_report_support(plan, supported_formats=cls.SUPPORTED_REPORT_FORMATS)

    @classmethod
    def require_report_support(cls, run: RunRecord) -> None:
        """Keep unsupported frozen plans readable without running v1 code on them."""
        if run.plan_snapshot and run.plan_snapshot.get("report_metadata") is not None:
            cls.require_plan_report_support(PlanRecord.from_dict(run.plan_snapshot))

    @staticmethod
    def _is_fact_report(run: RunRecord) -> bool:
        return (run.plan_snapshot or {}).get("report_metadata") is not None

    def start(
        self,
        project_id: str,
        analyzer_key: str,
        *,
        plan: PlanRecord | None = None,
        idempotency_key: str | None = None,
        on_update: Callable[[RunRecord], None] | None = None,
    ) -> RunRecord:
        store = self._store(project_id)

        def select_start(current):
            existing = next((row for row in current.runs if row.idempotency_key == idempotency_key),
                            None) if idempotency_key else None
            return existing, current.input_mode, current.inputs if existing is None else []

        existing, input_mode, inputs = store._read_projection(select_start)
        if existing is not None:
            if existing.status is not RunStatus.SUCCEEDED:
                self.require_report_support(existing)
            return existing
        if plan is not None:
            self.require_plan_report_support(plan)
        analyzer = self.registry.get(analyzer_key)
        context = AnalyzerContext(
            project_id,
            self.workspace.project_dir(project_id),
            input_mode,
            inputs,
            plan=plan,
        )
        capability = analyzer.capability(context)
        if capability.status.value != "available":
            raise DFMError(
                capability.error_code or capability.status.value,
                capability.reason,
                capability.details,
            )

        with self._lock:
            active = len(self.active_measurement_ids())
            run_id = f"run_{uuid4().hex[:16]}"
            now = _utc_now()
            status = RunStatus.QUEUED if active < self.config.max_concurrent_runs else RunStatus.BLOCKED
            error = None
            if status is RunStatus.BLOCKED:
                error = {"code": "concurrency_limit", "message": "DFM concurrency limit reached."}
            run = RunRecord(
                run_id,
                analyzer.key,
                analyzer.version,
                status,
                now,
                now,
                error=error,
                idempotency_key=idempotency_key,
                owner_pid=os.getpid(),
                runtime_id=self.runtime_id,
                plan_id=plan.plan_id if plan else None,
                plan_snapshot=plan.to_dict() if plan else None,
                stage="queued",
                progress_percent=0,
                heartbeat_at=now,
                event_log_path=f"runs/{run_id}/events.jsonl",
                worker_stdout_path=f"runs/{run_id}/worker.stdout.log",
                worker_stderr_path=f"runs/{run_id}/worker.stderr.log",
            )
            store.append_execution(run, updated_at=now)
            if status is RunStatus.BLOCKED:
                return run
            token = CancellationToken(measurement_timeout_seconds=self.config.geometry_measurement_timeout_seconds)
            self._tokens[run_id] = token
            if on_update is not None:
                self._listeners[run_id] = on_update
            try:
                self._submit_execution(project_id, run_id, analyzer, token)
            except Exception:
                self._tokens.pop(run_id, None)
                self._mark_failure(
                    project_id,
                    run_id,
                    RunStatus.FAILED,
                    "runtime_submit_failed",
                    "The DFM runtime could not submit the run.",
                )
                self._listeners.pop(run_id, None)
                return self.status(project_id, run_id)
            return run

    def _submit_execution(self, project_id, run_id, analyzer, token) -> None:
        """Called under the scheduling lock; exactly one executor owns a Run."""
        self.require_report_support(self.status(project_id, run_id))
        if self._closed:
            raise RuntimeError("DFM runtime is shutting down")
        future = self._executor.submit(self._execute, project_id, run_id, analyzer, token)
        self._futures[run_id] = future
        self._owners[run_id] = (project_id, run_id)
        future.add_done_callback(
            lambda done: self._execution_finished(project_id, run_id, analyzer, token, done)
        )

    @staticmethod
    def _has_ready_work(run: RunRecord) -> bool:
        if not run.plan_snapshot:
            return False
        plan = PlanRecord.from_dict(run.plan_snapshot)
        ready = any(item.fragment_id not in run.completed_fragment_refs
                    for item in plan.active_plan_fragments(statuses={"ready"}))
        resolved_wait = run.stage in {"waiting_review", "waiting_input", "needs_attention"} and not (
            plan.pending_inputs or plan.active_plan_fragments(statuses={"pending_review", "waiting_input", "needs_attention"})
        )
        return ready or resolved_wait

    def _execution_finished(self, project_id, run_id, analyzer, token, future) -> None:
        with self._lock:
            if self._futures.get(run_id) is not future:
                return
            self._futures.pop(run_id, None)
            self._owners.pop(run_id, None)
            waiting = run_id in self._waiting_for_report
            self._waiting_for_report.discard(run_id)
            # A deferred preparation is reconsidered on completion, never on
            # every timeout tick. The waiter rechecks under the same lock, so a
            # resumed or newly queued measurement still takes precedence.
            for window in self._report_ai_windows.values():
                if window.pop("wait_for_measurement", False):
                    window["wake"].set()
            run = self.status(project_id, run_id)
            if token.is_cancelled and (
                (waiting and run.status in {RunStatus.QUEUED, RunStatus.RUNNING})
                or (run.status is RunStatus.RUNNING and (
                    token.measurement_cancelled or not (self._closed and self._is_fact_report(run))
                ))
            ):
                self._mark_failure(project_id, run_id, RunStatus.CANCELLED, "run_cancelled", "The DFM run was cancelled.")
                run = self.status(project_id, run_id)
            try:
                self.require_report_support(run)
            except DFMError:
                self._tokens.pop(run_id, None)
                self._listeners.pop(run_id, None)
                return
            if not self._closed and not token.is_cancelled and run.status is RunStatus.RUNNING and self._has_ready_work(run):
                try:
                    self._submit_execution(project_id, run_id, analyzer, token)
                    return
                except Exception:
                    self._mark_failure(project_id, run_id, RunStatus.FAILED,
                                       "runtime_submit_failed", "The DFM runtime could not resume the run.")
            if not self._closed and run.status is RunStatus.REPORTING and self._is_fact_report(run):
                self.start_report(project_id, run_id, on_update=self._listeners.get(run_id))
            if run.status is not RunStatus.RUNNING or self._closed:
                self._tokens.pop(run_id, None)
                self._listeners.pop(run_id, None)

    def _forget_future(self, key: str, future: Future) -> None:
        with self._lock:
            self._report_finished.notify_all()
            if self._futures.get(key) is future:
                self._futures.pop(key, None)
                owner = self._owners.pop(key, None)
                if self._closed and future.cancelled() and owner is not None:
                    # Queue shutdown can cancel a report before _execute_report
                    # runs. Drop only local references. The next runtime still
                    # needs the durable receipt to recover an interrupted retry.
                    self._tokens.pop(key, None)
                    self._listeners.pop(key, None)
                    self._report_previews.pop(owner, None)
                    self._retry_receipts.discard(owner)

    def active_run_ids(self) -> list[tuple[str, str]]:
        """All live executions, including queued and rendering reports."""
        with self._lock:
            return [self._owners[key] for key, future in self._futures.items() if not future.done()]

    def active_measurement_ids(self) -> list[tuple[str, str]]:
        """Include cancelling executions until their future has actually exited."""
        with self._lock:
            return [self._owners[key] for key, future in self._futures.items()
                    if not key.endswith(_REPORT_JOB_SUFFIX) and not future.done()]

    def measurement_status(self, project_id: str, run_id: str) -> str:
        return self._measurement_status(project_id, run_id, cancel=False)

    def cancel_measurement(self, project_id: str, run_id: str) -> str:
        """Cancel a local queued measurement or a running one in its measuring phase."""
        return self._measurement_status(project_id, run_id, cancel=True)

    def _measurement_status(self, project_id: str, run_id: str, *, cancel: bool) -> str:
        # A large launch/checkpoint can own the scheduler for seconds. Only
        # explicit cancellation should wait in line, never a periodic poll.
        if not self._lock.acquire(blocking=cancel):
            return "unconfirmed"
        try:
            if self._owners.get(run_id) == (project_id, run_id):
                token = self._tokens.get(run_id)
                if token is not None:
                    if run_id in self._waiting_for_report:
                        if cancel:
                            token.cancel()
                            self._report_finished.notify_all()
                        return "cancelling" if token.is_cancelled else "waiting_for_report"
                    return token.measurement_status(cancel=cancel)
            if run_id in self._tokens or self._report_job_key(run_id) in self._futures:
                return "inactive"
            try:
                def state(current):
                    run = self._find_run(current, run_id)
                    return run.status, run.owner_pid, run.runtime_id

                owner = self._store(project_id)._read_projection(state, blocking=cancel)
            except DFMError:
                return "inactive"
            if owner is None:
                return "unconfirmed"
            if owner == (RunStatus.CANCELLED, os.getpid(), self.runtime_id):
                return "cancelled"
            return "inactive"
        finally:
            self._lock.release()

    def append_plan(
        self,
        project_id: str,
        run_id: str,
        plan: PlanRecord,
    ) -> RunRecord:
        """Append immutable fragments to an executing Run without changing old input."""

        plan.validate()
        self.require_plan_report_support(plan)
        with self._lock:
            run = self.status(project_id, run_id)
            self.require_report_support(run)
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING} or (
                run.stage == "sealing" or (run_id in self._tokens and self._tokens[run_id].measurement_cancelled)
            ):
                raise DFMError(
                    "run_sealed",
                    "The DFM run no longer accepts plan fragments.",
                    {"run_id": run_id, "status": run.status.value},
                )
            if run.plan_snapshot is None:
                raise DFMError(
                    "plan_fragment_invalid",
                    "Only a planned DFM run can accept plan fragments.",
                    {"run_id": run_id},
                )
            current = PlanRecord.from_dict(run.plan_snapshot)
            if plan.parent_plan_id != run.plan_id:
                raise DFMError(
                    "plan_fragment_invalid",
                    "The appended plan does not continue the Run's current plan.",
                    {
                        "run_id": run_id,
                        "current_plan_id": run.plan_id,
                        "parent_plan_id": plan.parent_plan_id,
                    },
                )
            immutable_identity = (
                "input_mode",
                "process",
                "ontology_snapshot_id",
                "ontology_snapshot_sha256",
                "input_ids",
                "input_hashes",
            )
            changed = [
                name
                for name in immutable_identity
                if getattr(current, name) != getattr(plan, name)
            ]
            if (
                changed
                or current.analyzer_keys != plan.analyzer_keys
                or run.analyzer_key not in plan.analyzer_keys
            ):
                raise DFMError(
                    "plan_fragment_invalid",
                    "A Run cannot change its model, ontology release, process, or analyzer.",
                    {"run_id": run_id, "changed_fields": changed},
                )
            current_fragments = {
                item.fragment_id: item.to_dict() for item in current.plan_fragments
            }
            appended_fragments = {
                item.fragment_id: item.to_dict() for item in plan.plan_fragments
            }
            altered = sorted(
                fragment_id
                for fragment_id, payload in current_fragments.items()
                if appended_fragments.get(fragment_id) != payload
            )
            if altered or not set(current_fragments).issubset(appended_fragments):
                raise DFMError(
                    "plan_fragment_invalid",
                    "Appending a plan must preserve every existing fragment byte-for-byte.",
                    {"run_id": run_id, "fragment_ids": altered},
                )
            if set(current_fragments) == set(appended_fragments) and current.pending_inputs == plan.pending_inputs:
                raise DFMError(
                    "plan_fragment_invalid",
                    "The replacement plan contains no new immutable fragment.",
                    {"run_id": run_id},
                )
            now = _utc_now()
            appended = self._replace_run(
                project_id,
                run_id,
                lambda item: replace(
                    item,
                    plan_id=plan.plan_id,
                    plan_snapshot=plan.to_dict(),
                    updated_at=now,
                    heartbeat_at=now,
                ),
            )
            future = self._futures.get(run_id)
            if future is None or future.done():
                token = self._tokens.setdefault(run_id, CancellationToken(
                    measurement_timeout_seconds=self.config.geometry_measurement_timeout_seconds,
                ))
                try:
                    self._submit_execution(project_id, run_id, self.registry.get(run.analyzer_key), token)
                except Exception:
                    self._mark_failure(project_id, run_id, RunStatus.FAILED,
                                       "runtime_submit_failed", "The DFM runtime could not resume the run.")
                    return self.status(project_id, run_id)
        self._notify(run_id, appended)
        return appended

    def needs_report_interpretation(self, project_id: str, run_id: str) -> bool:
        """Wake an idle Agent only for a live, unclaimed fact-report window."""
        with self._lock:
            window = self._report_ai_windows.get((project_id, run_id))
            token = self._tokens.get(self._report_job_key(run_id))
            return (
                not self._closed and window is not None and token is not None
                and not token.is_cancelled and not window["closed"] and not window["failed"]
                and window.get("fatal") is None and window.get("context") is None
                and window.get("submission") is None and time.monotonic() < window["deadline"]
            )

    @staticmethod
    def _report_job_key(run_id: str) -> str:
        return f"{run_id}{_REPORT_JOB_SUFFIX}"

    def _show_preview(self, project_id, original, source, deadline, token, preview, *, window=None):
        """A preview has no authority to commit the Run or extend the AI window."""
        key = (project_id, original.run_id)

        def owned(manifest):
            # The full original was validated before starting the renderer.
            # Compare the complete current plan and sealed input with it under
            # the project lock. Only the decision leaves this read projection.
            current = unique_run(manifest, original.run_id)
            self._check_fact_identity(current, original, source, deadline, token)
            plan = current.plan_snapshot or {}
            metadata = plan.get("report_metadata")
            if not isinstance(metadata, dict):
                return False
            require_report_header(metadata, plan.get("ontology_snapshot_id", ""),
                                  plan.get("ontology_snapshot_sha256", ""),
                                  supported_formats=self.SUPPORTED_REPORT_FORMATS)
            return (manifest.project_id == project_id and current.runtime_id == self.runtime_id
                    and current.runtime_id == original.runtime_id and current.owner_pid == original.owner_pid
                    and current.owner_pid == os.getpid())

        if (preview.run_id != original.run_id or preview.input_sha256 != source.sha256
                or preview.kind != ("fact" if window is None else "ai")
                or not self._store(project_id)._read_projection(owned)):
            return False
        with self._lock:
            if self._closed or token.is_cancelled or time.monotonic() >= deadline:
                return False
            if window is not None:
                if self._report_ai_windows.get(key) is not window or window["closed"]:
                    return False
            elif key in self._report_ai_windows:
                return False
            self._report_previews[key] = (preview, "generating")
        return True

    def report_preview(self, project_id, run_id, *, verify=True):
        key = (project_id, run_id)
        with self._lock:
            if self._closed:
                return None
            active = self._report_previews.get(key)
        store = self._store(project_id)

        def select(current):
            run = unique_run(current, run_id)
            if current.project_id != project_id or run.status not in (RunStatus.REPORTING, RunStatus.FAILED):
                return None
            source = self._fixed_report_input(run)
            restored = active is None or run.status is RunStatus.FAILED
            if run.status is RunStatus.FAILED:
                preview, state = prior_preview(current, run, source), "failed"
            elif run.runtime_id == self.runtime_id and run.owner_pid == os.getpid():
                preview, state = active or (prior_preview(current, run, source), "generating")
            else:
                return None
            if preview is None:
                return None
            if preview.kind == "fact" and any(
                item.kind == "report_fact_html" and item.sha256 == preview.html_sha256
                and item.logical_id == input_identity(source) and item.run_id == run_id
                and item.relative_path == f"runs/{run_id}/artifacts/report_candidates/{preview.generation}/report.html"
                for item in run.artifacts
            ):
                state = "ready"
            return preview, state, source, run.status, run.runtime_id, run.plan_id, restored

        try:
            selection = store._read_projection(select)
            if not selection:
                return None
            preview, state, source, status, _, _, restored = selection
            directory = self.workspace.project_dir(project_id)
            if verify:
                # Opening is separate from cheap status polls. Check the
                # immutable input before handing out a verified document.
                if restored:
                    run = store.load_run(run_id)
                    self.require_report_support(run)
                    if not self._is_fact_report(run) or self._fixed_report_input(run) != source:
                        return None
                    if read_report_input(directory, source, run=run).get("project_id") != project_id:
                        return None
                else:
                    self._validate_artifact(directory, source)
            result = preview.response(directory, source, state, verify=verify)
            if verify and store._read_projection(select) != selection:
                return None
            if status is RunStatus.REPORTING:
                with self._lock:
                    if self._closed or self._report_previews.get(key) != active:
                        return None
                    if preview.kind == "ai":
                        window = self._report_ai_windows.get(key)
                        if not window or window["closed"] or time.monotonic() >= window["deadline"]:
                            return None
            return result
        except (DFMError, OSError, TypeError, AttributeError, ValueError):
            return None

    def retry_report_preview(self, project_id, run_id, generation):
        key = (project_id, run_id)
        response = self.report_preview(project_id, run_id)
        if not response or not response["retryable"] or generation != response["generation"]:
            raise DFMError("report_preview_stale", "该次导出已结束或正在重试，请刷新报告状态。")
        if response["kind"] == "ai":
            with self._lock:
                window = self._report_ai_windows.get(key)
                value = self._report_previews.get(key)
                if (self._closed or not window or window["closed"] or time.monotonic() >= window["deadline"]
                        or not value or value[0].generation != generation or value[1] != "failed"):
                    raise DFMError("report_preview_stale", "本次 AI 解读已结束或正在重试。")
                self._report_previews[key] = (value[0], "generating")
                window["retry"] = True
                window["wake"].set()
        else:
            store = self._store(project_id)
            run = store.load_run(run_id)
            source = self._fixed_report_input(run)
            previous = store._read_projection(
                lambda current: prior_preview(current, unique_run(current, run_id), source))
            if previous is None or previous.generation != generation:
                raise DFMError("report_preview_stale", "报告代次已变，请刷新报告状态。")
            # Rebuild only the report from the sealed input. A recovered
            # process cannot open a new model window.
            self.start_report(project_id, run_id, recovering=run.runtime_id != self.runtime_id,
                              _retry_preview=previous)
        return self.report_preview(project_id, run_id, verify=False)

    def _finish_retry_receipt(self, project_id, run_id):
        # A stale receipt can never be used on a terminal run. Cleanup is
        # opportunistic and cannot turn a committed success into a failure.
        with self._lock:
            key = (project_id, run_id)
            if key not in self._retry_receipts:
                return
            self._retry_receipts.discard(key)
        try:
            store = self._store(project_id)
            status = store._read_projection(lambda current: unique_run(current, run_id).status)
            if status in (RunStatus.SUCCEEDED, RunStatus.CANCELLED):
                store.update(lambda current: clear_receipt(current, run_id))
        except (DFMError, OSError, TypeError, ValueError):
            logger.warning("Could not clear obsolete preview recovery receipt.")

    def start_report(
        self,
        project_id: str,
        run_id: str,
        render: Callable[
            [Callable[[str, int], None], CancellationToken], list[ArtifactRecord]
        ] | None = None,
        *,
        on_update: Callable[[RunRecord], None] | None = None,
        recovering: bool = False,
        _retry_preview: Preview | None = None,
    ) -> RunRecord:
        """Queue final report rendering without blocking the caller."""

        job_key = self._report_job_key(run_id)
        with self._lock:
            run = self.status(project_id, run_id)
            if run.status is RunStatus.SUCCEEDED and any(
                item.kind == "report_html" for item in run.artifacts
            ):
                return run
            self.require_report_support(run)
            if self._closed:
                return run
            if self._is_fact_report(run) and render is not None:
                raise DFMError("report_pipeline_managed", "新版报告由固定输入自动生成，不能使用旧版渲染回调。")
            if not self._is_fact_report(run) and render is None:
                raise DFMError("report_content_invalid", "Legacy reports require their existing render callback.")
            if _retry_preview is not None and (
                run.status is not RunStatus.FAILED or not self._is_fact_report(run)
                or self._fixed_report_input(run).sha256 != _retry_preview.input_sha256
            ):
                raise DFMError("report_preview_stale", "本次报告已不能重试。")
            retryable_report = _retry_preview is not None or (
                run.status is RunStatus.FAILED
                and any(
                    item.kind == "report_html_runtime" for item in run.artifacts
                )
                and any(item.kind == "result_manifest" for item in run.artifacts)
            )
            if run.status is not RunStatus.REPORTING and not retryable_report:
                raise DFMError(
                    "result_not_ready",
                    "HTML reports require a report-ready DFM run.",
                    {"run_id": run_id, "status": run.status.value},
                )

            listener = on_update or self._listeners.get(run_id)
            existing = self._futures.get(job_key)
            if existing is not None and not existing.done():
                if listener is not None and job_key not in self._listeners:
                    self._listeners[job_key] = listener
                return run
            if existing is not None:
                self._futures.pop(job_key, None)
                self._owners.pop(job_key, None)

            claimed = False

            def claim(item):
                nonlocal claimed
                self.require_report_support(item)
                if self._is_fact_report(run):
                    # Each manager has a private scheduling lock. Ownership
                    # must also be checked under the shared manifest lock.
                    if _retry_preview is not None:
                        if (item.status is not RunStatus.FAILED
                                or self._fixed_report_input(item) != self._fixed_report_input(run)
                                or item.plan_id != run.plan_id or item.plan_snapshot != run.plan_snapshot):
                            raise DFMError("report_preview_stale", "本次报告已不能重试。")
                    elif item.status is not RunStatus.REPORTING:
                        return item
                    if (_retry_preview is None and item.runtime_id != self.runtime_id
                            and self._pid_is_alive(item.owner_pid)):
                        return item
                    if item.plan_snapshot != run.plan_snapshot:
                        raise DFMError("report_input_invalid", "报告认领时固定Plan已改变。")
                claimed = True
                return replace(item, status=RunStatus.REPORTING, updated_at=_utc_now(),
                               heartbeat_at=_utc_now(), stage=STAGE_REPORT_QUEUED,
                               error=None, owner_pid=os.getpid(), runtime_id=self.runtime_id)

            if _retry_preview is not None:
                store = self._store(project_id)
                source = self._fixed_report_input(run)
                saved = store.update(lambda current: claim_with_receipt(
                    current, project_id, run_id, source, _retry_preview, claim))
                queued = unique_run(saved, run_id)
                self._retry_receipts.add((project_id, run_id))
            else:
                queued = self._replace_run(project_id, run_id, claim)
                if claimed and recovering and self._is_fact_report(queued):
                    if self._store(project_id)._read_projection(
                        lambda current: run_id in (current.capabilities.get("report_preview_recovery_v1") or {})):
                        self._retry_receipts.add((project_id, run_id))
            if not claimed:
                return queued
            token = CancellationToken()
            self._tokens[job_key] = token
            if listener is not None:
                self._listeners[job_key] = listener
            try:
                future = self._report_executor.submit(
                    self._execute_report,
                    project_id,
                    run_id,
                    render,
                    token,
                    recovering,
                )
            except Exception:
                self._tokens.pop(job_key, None)
                self._report_previews.pop((project_id, run_id), None)
                self._retry_receipts.discard((project_id, run_id))
                self._mark_failure(
                    project_id,
                    run_id,
                    RunStatus.FAILED,
                    "runtime_submit_failed",
                    "The DFM runtime could not submit HTML report rendering.",
                    listener_key=job_key,
                )
                self._listeners.pop(job_key, None)
                return self.status(project_id, run_id)
            self._futures[job_key] = future
            self._owners[job_key] = (project_id, run_id)
            future.add_done_callback(
                lambda done, key=job_key: self._forget_future(key, done)
            )
            return queued

    def _execute_report(
        self,
        project_id: str,
        run_id: str,
        render: Callable[
            [Callable[[str, int], None], CancellationToken], list[ArtifactRecord]
        ] | None,
        token: CancellationToken,
        recovering: bool = False,
    ) -> None:
        job_key = self._report_job_key(run_id)
        fact_budget = None
        try:
            initial = self.status(project_id, run_id)
            self.require_report_support(initial)
            if self._is_fact_report(initial):
                fact_budget = self.config.timeout_seconds
                self._execute_fact_report(project_id, run_id, token, recovering=recovering)
                return
            token.raise_if_cancelled()
            self._advance_stage(
                project_id,
                run_id,
                STAGE_REPORT_RENDERING,
                99,
                listener_key=job_key,
            )

            def update_progress(stage: str, percent: int) -> None:
                token.raise_if_cancelled()
                self._advance_stage(
                    project_id,
                    run_id,
                    stage,
                    percent,
                    listener_key=job_key,
                )

            assert render is not None
            artifacts = render(
                update_progress,
                token,
            )
            token.raise_if_cancelled()
            completed = self.attach_artifacts(project_id, run_id, artifacts)
            self._notify(job_key, completed)
        except DFMError as exc:
            if exc.code == "report_version_unsupported":
                raise
            if self._closed and self._is_fact_report(self.status(project_id, run_id)):
                return
            status = (
                RunStatus.CANCELLED
                if exc.code == "run_cancelled"
                else RunStatus.FAILED
            )
            self._mark_failure(
                project_id,
                run_id,
                status,
                exc.code,
                exc.message,
                listener_key=job_key,
                timeout_seconds=fact_budget if exc.code == "report_fact_timeout" else None,
                details=exc.details,
            )
        except Exception:
            if self._closed and self._is_fact_report(self.status(project_id, run_id)):
                return
            logger.exception(
                "Unexpected DFM report failure: project_id=%s run_id=%s",
                project_id,
                run_id,
            )
            self._mark_failure(
                project_id,
                run_id,
                RunStatus.FAILED,
                "report_generation_failed",
                "The DFM HTML report could not be generated.",
                listener_key=job_key,
            )
        finally:
            with self._lock:
                self._tokens.pop(job_key, None)
                self._listeners.pop(job_key, None)
                self._report_previews.pop((project_id, run_id), None)
            self._finish_retry_receipt(project_id, run_id)

    @staticmethod
    def _fixed_report_input(run: RunRecord) -> ArtifactRecord:
        inputs = [item for item in run.artifacts if item.kind == REPORT_INPUT_KIND]
        if len(inputs) != 1:
            raise DFMError("report_input_missing", "新版报告必须有且只有一个固定输入。")
        return inputs[0]

    def _check_fact_commit(self, run, original, input_artifact, deadline, token) -> None:
        self.require_report_support(run)
        self._check_fact_identity(run, original, input_artifact, deadline, token)

    def _check_fact_identity(self, run, original, input_artifact, deadline, token) -> None:
        if self._closed:
            raise DFMError("report_runtime_stopped", "报告运行进程已停止，保留数据供恢复。")
        token.raise_if_cancelled()
        if run.status is not RunStatus.REPORTING:
            raise DFMError("report_terminal", "报告已完成或取消，不能覆盖终态。")
        if (run.plan_snapshot != original.plan_snapshot or run.plan_id != original.plan_id
                or self._fixed_report_input(run) != input_artifact):
            raise DFMError("report_input_invalid", "报告提交时固定输入或Plan已改变。")
        if time.monotonic() >= deadline:
            raise DFMError("report_fact_timeout", "事实报告构建超出运行时限。")

    def _validate_fact_candidates(self, project_dir, run_id, input_artifact, candidates):
        # Unlike legacy analyzer outputs, registered report candidates are
        # already sealed. Never infer a missing digest from replacement bytes.
        candidate_root = (project_dir / "runs" / run_id / "artifacts" / "report_candidates").resolve()
        identities, paths = set(), set()
        if any(sum(item.kind == kind for item in candidates) != 1 for kind in FACT_KINDS.values()):
            raise DFMError("report_candidate_invalid", "事实报告候选不完整或重复。")
        for item in candidates:
            relative = Path(item.relative_path)
            resolved = (project_dir / relative).resolve()
            if (item.kind not in CANDIDATE_KINDS or item.run_id != run_id
                    or item.logical_id != input_identity(input_artifact)
                    or type(item.size_bytes) is not int or item.size_bytes <= 0
                    or not isinstance(item.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)
                    or not item.artifact_id or item.artifact_id in identities
                    or relative.is_absolute() or not resolved.is_relative_to(candidate_root)
                    or resolved in paths):
                raise DFMError("report_candidate_invalid", "事实报告候选未封存、来源不符或路径重复。")
            identities.add(item.artifact_id)
            paths.add(resolved)
        return [self._validate_artifact(project_dir, item) for item in candidates]

    def _resolve_fact_fallback(self, project_id, run_id, original, input_artifact, facts, status: str, token, validated):
        """Reuse pre-rendered fallback triple if present; otherwise render lazily from sealed facts."""
        kinds = FALLBACK_KINDS.get(status)
        if kinds and all(any(row.kind == kind for row in facts) for kind in kinds.values()):
            return choose_fact_fallback(facts, status)
        documents = [row for row in facts if row.kind == "report_fact_document"]
        if len(documents) == 1 and status in FALLBACK_KINDS:
            try:
                fallback_deadline = time.monotonic() + min(self.config.timeout_seconds, 120.0)
                rows = generate_fact_candidate(
                    self.workspace.project_dir(project_id), original, input_artifact,
                    deadline=fallback_deadline, cancellation=token, validated=validated,
                    fallback_status=status, base_document=documents[0],
                )
                return self._validate_fact_candidates(self.workspace.project_dir(project_id), run_id, input_artifact, rows)
            except DFMError as exc:
                if exc.code in SOURCE_FAILURE_CODES or exc.code == "run_cancelled":
                    raise
                logger.warning("Lazy fallback render (%s) failed, committing sealed fact candidate: %s", status, exc.code)
            except Exception:
                logger.exception("Lazy fallback render (%s) failed unexpectedly, committing sealed fact candidate", status)
        return [row for row in facts if row.kind in FACT_KINDS.values()]

    def _execute_fact_report(self, project_id, run_id, token, *, recovering=False) -> None:
        # One budget starts with this build. Recovery with a registered fact
        # candidate does not restart an AI wait or invoke geometry again.
        deadline = time.monotonic() + self.config.timeout_seconds
        original = self.status(project_id, run_id)
        ai_enabled = self.config.report_ai_enabled and not recovering
        input_artifact = self._fixed_report_input(original)
        project_dir = self.workspace.project_dir(project_id)
        validated = ValidatedReportInput.validate(project_dir, input_artifact, original)
        self._check_fact_commit(original, original, input_artifact, deadline, token)
        job_key = self._report_job_key(run_id)
        existing = [item for item in original.artifacts if item.kind in CANDIDATE_KINDS]
        if existing:
            candidates = self._validate_fact_candidates(project_dir, run_id, input_artifact, existing)
        else:
            self._advance_stage(project_id, run_id, "report_projecting", 91,
                                listener_key=job_key)

            def on_fact_progress(stage: str, percent: int, detail: str | None = None) -> None:
                if not token.is_cancelled and not self._closed:
                    try:
                        if detail and stage == "report_evidence":
                            listener = self._listeners.get(job_key)
                            store = self._store(project_id)
                            links = None
                            if isinstance(listener, ToolProgressListener):
                                current, links = store.tool_progress(run_id)
                            else:
                                current = store.progress_run(run_id, notify=listener is not None)
                            if current.status is not RunStatus.REPORTING:
                                return
                            # Recovery can restart evidence at 92% after layout reached
                            # 96%. Match the monotonic floor used by _advance_stage.
                            if current.stage == stage and current.progress_percent >= percent:
                                try:
                                    updated = record_evidence_detail(project_dir, current, detail, _utc_now())
                                except OSError:
                                    # A transient failure to display a counter cannot invalidate the report.
                                    return
                                self._notify(job_key, updated, links)
                                return
                        self._advance_stage(project_id, run_id, stage, percent, listener_key=job_key, detail=detail)
                    except DFMError:
                        pass

            candidates = generate_fact_candidate(project_dir, original, input_artifact,
                                                  deadline=deadline, cancellation=token,
                                                  geometry_executable=self.config.geometry_executable,
                                                  validated=validated,
                                                  ai_enabled=ai_enabled,
                                                  on_progress=on_fact_progress,
                                                  on_evidence_detail=on_fact_progress,
                                                  on_preview=lambda row: self._show_preview(
                                                      project_id, original, input_artifact, deadline, token, row))
            candidates = self._validate_fact_candidates(project_dir, run_id, input_artifact, candidates)

            def register(current):
                selected = self._find_run(current, run_id)
                self._check_fact_commit(selected, original, input_artifact, deadline, token)
                if any(item.kind in CANDIDATE_KINDS for item in selected.artifacts):
                    raise DFMError("report_candidate_conflict", "另一个事实候选已登记，不能覆盖。")
                combined = {item.relative_path: item for item in current.artifacts}
                combined.update({item.relative_path: item for item in candidates})
                now = _utc_now()
                return replace(current, runs=[replace(item, artifacts=[*item.artifacts, *candidates],
                    updated_at=now, heartbeat_at=now) if item.run_id == run_id else item for item in current.runs],
                    artifacts=list(combined.values()), updated_at=now)

            self._store(project_id).update_report_state(register)
            # Emit report_fact_ready immediately so UI can open the immutable fact HTML
            # without waiting for optional AI interpretation to finish.
            self._advance_stage(project_id, run_id, "report_fact_ready", 97,
                                listener_key=job_key)
        # The optional model exchange starts only after durable facts exist.
        # Recovery never opens a fresh AI wait or extends a prior deadline.
        final_deadline = deadline
        if not existing and ai_enabled:
            candidates, final_deadline = self._await_report_interpretation(
                project_id, run_id, original, input_artifact, candidates, token, validated)
        elif existing and any(row.kind == FALLBACK_KINDS["failed"]["html"] for row in candidates):
            candidates = choose_fact_fallback(candidates, "failed")
        final = [replace(item, kind={"report_fact_html": "report_html", "report_fact_pdf": "report_pdf"}.get(item.kind, item.kind))
                 for item in candidates]
        try:
            completed = self.attach_artifacts(project_id, run_id, final,
                factual_guard=lambda run: self._check_fact_commit(run, original, input_artifact, final_deadline, token))
        except DFMError as exc:
            # Rendering before the deadline is insufficient: the final manifest
            # transaction must win before it too. A late AI never changes facts.
            if exc.code != "report_fact_timeout" or final_deadline == deadline:
                raise
            persisted = self.status(project_id, run_id)
            facts = [row for row in persisted.artifacts if row.kind in CANDIDATE_KINDS]
            fallback_rows = self._resolve_fact_fallback(
                project_id, run_id, original, input_artifact, facts, "timeout", token, validated
            )
            final = [replace(row, kind={"report_fact_html":"report_html", "report_fact_pdf":"report_pdf"}.get(row.kind, row.kind))
                     for row in fallback_rows]
            completed = self.attach_artifacts(project_id, run_id, final,
                factual_guard=lambda run: self._check_fact_commit(run, original, input_artifact, float("inf"), token))
        self._notify(job_key, completed)

    def follow_fact_report(self, project_id, run_id, on_update=None):
        """Follow an already claimed AI window without reclaiming it on each page."""
        key = self._report_job_key(run_id)
        with self._lock:
            future = self._futures.get(key)
            if (future is None or future.done() or self._owners.get(key) != (project_id, run_id)
                    or (project_id, run_id) not in self._report_ai_windows):
                return False
            if on_update is not None:
                self._listeners.setdefault(key, on_update)
            return True

    def _accepts_interpretation(self, key, window) -> bool:
        """Check the same live window under the scheduler lock, including after I/O."""
        return (
            not self._closed and window is not None and self._report_ai_windows.get(key) is window
            and not window["closed"] and not window["token"].is_cancelled
            and not window["failed"] and window.get("fatal") is None
            and window["submission"] is None and time.monotonic() < window["deadline"]
        )

    def report_interpretation_context(self, project_id, run_id) -> dict | None:
        """Read a live bounded window, using only its already sealed document."""
        key = (project_id, run_id)
        with self._lock:
            window = self._report_ai_windows.get(key)
            if not self._accepts_interpretation(key, window):
                return None
            source = window["document"]
            cached = window.get("context")
        project_dir = self.workspace.project_dir(project_id)
        try:
            self._validate_artifact(project_dir, source)
            # Keep checking the sealed source, but decode the embedded images only once.
            context = cached if cached is not None else interpretation_context(
                json.loads((project_dir / source.relative_path).read_bytes()))
        except (DFMError, OSError, ValueError, KeyError) as exc:
            error = DFMError("report_candidate_invalid", "已登记事实文档损坏，不能按AI失败降级。")
            with self._lock:
                window["fatal"] = error
                window["wake"].set()
            raise error from exc
        with self._lock:
            if not self._accepts_interpretation(key, window):
                return None
            window["context"] = context
            return {"context": deepcopy(context), "remaining_seconds": max(0, window["deadline"] - time.monotonic())}

    def submit_report_interpretation(
        self,
        project_id,
        run_id,
        content,
        *,
        on_update: Callable[[RunRecord], None] | None = None,
    ) -> bool:
        """Receive the existing Agent's response; never wait on a browser here."""
        key = (project_id, run_id)
        with self._lock:
            window = self._report_ai_windows.get(key)
            if not self._accepts_interpretation(key, window):
                return False
            if window.get("context") is None:
                raise DFMError("report_context_required", "请先读取本次固定报告的report_context。")
            try:
                validated = validate_interpretation(content, window["context"])
            except DFMError:
                window["failed"] = True
                window["wake"].set()
                raise
            # Validation can cross the deadline. Do not attach a late listener
            # after the worker that would have removed it has already exited.
            if not self._accepts_interpretation(key, window):
                return False
            if on_update is not None:
                self._listeners.setdefault(self._report_job_key(run_id), on_update)
            window["submission"] = validated
            window["failed"] = validated["status"] == "failed"
            window["wake"].set()
            return True

    def _await_report_interpretation(self, project_id, run_id, original, source, facts, token, validated):
        # Every operation after the fact registration (including context building,
        # model response, rendering, validation and commit) shares this deadline.
        deadline = time.monotonic() + self.config.report_ai_budget_seconds
        documents = [row for row in facts if row.kind == "report_fact_document"]
        if len(documents) != 1:
            raise DFMError("report_candidate_invalid", "已登记事实候选缺少唯一事实文档。")
        window = {"deadline": deadline, "document": documents[0], "wake": Event(), "token": token,
                  "closed": False, "failed": False, "submission": None, "context": None}
        child_token = CancellationToken()
        key = (project_id, run_id)
        job_key = self._report_job_key(run_id)
        started = False
        prepared_once = False
        preparation: Thread | None = None

        def on_ai_preview(row):
            token.raise_if_cancelled()
            return self._show_preview(project_id, original, source, deadline, child_token, row, window=window)

        def pending_ai(ready, commit):
            nonlocal prepared_once
            with self._lock:
                if (window["closed"] or window["failed"] or self._closed or token.is_cancelled
                        or child_token.is_cancelled or self._report_ai_windows.get(key) is not window
                        or time.monotonic() >= deadline):
                    raise DFMError("run_cancelled", "AI 准备已结束。")
                if self.active_measurement_ids():
                    # Retry only a preparation yielded to measurement. Other
                    # failures stay cold. No new attempt while started is true.
                    prepared_once = False
                    window["wait_for_measurement"] = True
                    raise DFMError("run_cancelled", "正在测量，释放报告准备资源。")
                if window["submission"] is None and _below_reserve(_PREPARATION_RESERVE):
                    # Only preempt speculative work, never a delivered response.
                    raise DFMError("run_cancelled", "可用内存不足，释放报告准备资源。")
                if ready and window.get("deliver"):
                    if commit is not None:
                        commit()
                        window["delivered"] = True
                    return window["submission"]
                return None

        def render(preparing=False):
            nonlocal started
            try:
                options = {"pending_ai": pending_ai} if preparing else {"interpretation": window["submission"]}
                rows = generate_fact_candidate(self.workspace.project_dir(project_id), original, source,
                    deadline=deadline, cancellation=child_token, validated=validated,
                    base_document=window["document"], on_preview=on_ai_preview, **options)
                if preparing and not window.get("delivered"):
                    raise RuntimeError("Renderer completed without interpretation")
                rows = self._validate_fact_candidates(self.workspace.project_dir(project_id), run_id, source, rows)
                with self._lock:
                    if not window["closed"] and time.monotonic() < deadline:
                        window["result"] = rows
            except DFMError as exc:
                with self._lock:
                    if not window["closed"]:
                        active = self._report_previews.get(key)
                        if exc.code in SOURCE_FAILURE_CODES:
                            window["fatal"] = exc
                        elif preparing and not window.get("delivered"):
                            # A failed or preempted preparation does not spend the
                            # one actual render. Leave the original deadline alone.
                            started = False
                        elif (exc.code == "report_export_failed" and active and active[0].kind == "ai"
                              and active[1] == "generating" and vars(active[0]) == exc.details.get("preview")):
                            # Only a PDF failure after a checked AI document can
                            # retry the same submission, inside this deadline.
                            self._report_previews[key] = (active[0], "failed")
                        else:
                            window["failed"] = True
            except Exception:
                logger.exception("Optional report interpretation failed")
                with self._lock:
                    if preparing and not window.get("delivered"):
                        started = False
                    else:
                        window["failed"] = True
            finally:
                window["wake"].set()
        fallback_needed: str | None = None
        with self._lock:
            self._report_ai_windows[key] = window
        try:
            self._advance_stage(project_id, run_id, STAGE_REPORT_EDITING, 98,
                                listener_key=job_key)
            while True:
                token.raise_if_cancelled()
                if self._closed:
                    raise DFMError("report_runtime_stopped", "报告进程退出，保留已登记事实供恢复。")
                with self._lock:
                    if window.get("fatal") is not None:
                        raise window["fatal"]
                    if time.monotonic() >= deadline:
                        fallback_needed = "timeout"
                        break
                    if window["failed"]:
                        fallback_needed = "failed"
                        break
                    if window.get("result") is not None:
                        return window["result"], deadline
                    if window.pop("retry", False):
                        started = False
                    if (window["submission"] is None and window["context"] is not None
                            and not started and not prepared_once and validated is not None
                            and not window.get("wait_for_measurement")):
                        if self.active_measurement_ids():
                            window["wait_for_measurement"] = True
                        elif _below_reserve(_PREPARATION_RESERVE):
                            prepared_once = True
                        else:
                            prepared_once = True
                            try:
                                started = True
                                thread = Thread(target=render, args=(True,), daemon=True, name="dfm-report-prepare")
                                thread.start()
                                preparation = thread
                            except RuntimeError:
                                started = False
                    if window["submission"] is not None and not window.get("deliver"):
                        try:
                            self._advance_stage(project_id, run_id, "report_finalizing", 99,
                                                listener_key=job_key)
                        except DFMError:
                            pass
                        window["deliver"] = True
                    if window["submission"] is not None and not started:
                        started = True
                        try:
                            Thread(target=render, daemon=True, name="dfm-report-ai").start()
                        except RuntimeError:
                            window["failed"] = True
                            continue
                    window["wake"].clear()
                window["wake"].wait(min(0.1, max(0, deadline - time.monotonic())))
        finally:
            with self._lock:
                window["closed"] = True
                self._report_ai_windows.pop(key, None)
            child_token.cancel()
            # The renderer may still need self._lock to finish the transfer or
            # report an error. Wait only outside the lock, after the deadline
            # gate was irrevocably closed. Do not join the cold renderer.
            if preparation is not None and "result" not in window and preparation.is_alive():
                preparation.join(timeout=_PREPARE_REAP_SECONDS)
                if preparation.is_alive():
                    logger.warning("DFM AI preparation still exiting after bounded cancellation")
        assert fallback_needed is not None
        token.raise_if_cancelled()
        return self._resolve_fact_fallback(
            project_id, run_id, original, source, facts, fallback_needed, token, validated
        ), float("inf")

    @staticmethod
    def _plan_input_sha256(manifest: ProjectManifest | ExecutionProjectView | ExecutionInputs, plan: PlanRecord | None) -> str:
        if plan is None:
            return ""
        by_id = {item.input_id: item.sha256 for item in manifest.inputs}
        hashes = {
            plan.input_hashes.get(input_id) or by_id.get(input_id, "")
            for input_id in plan.input_ids
        }
        hashes.discard("")
        return next(iter(hashes)) if len(hashes) == 1 else ""

    def _replace_run(self, project_id: str, run_id: str, transform, *, progress_only=False) -> RunRecord:
        def update(run: RunRecord) -> RunRecord:
            current = overlay_progress(self.workspace.project_dir(project_id), run)
            selected = transform(current)
            if selected.status != current.status or (
                selected.stage != current.stage and selected.progress_detail == current.progress_detail
            ):
                selected = replace(selected, progress_detail=None)
            if selected.status is not run.status:
                ensure_run_transition(run.status, selected.status)
            return selected

        return self._store(project_id).update_run(run_id, update, progress_only=progress_only)

    def _measure(self, project_id, run_id, analyzer, token, current):
        store = self._store(project_id)
        read_inputs = store.execution_reader(run_id, self.require_plan_report_support)
        buffer_factory = getattr(analyzer, "create_run_buffer", None)
        buffer = buffer_factory() if buffer_factory and current.plan_snapshot else None
        pending = None
        # Only one publication may own the working documents at a time. The
        # next window measures against memory while the previous one publishes.
        # Drain before sealing, waiting for review, or propagating an error.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="dfm-publish") as publisher:
            completed_fragment_refs = set(current.completed_fragment_refs)
            checked_by_path = {item.relative_path: item for item in current.artifacts}
            published_plan_id = None
            partial = PartialEvaluations()
            window = PublicationWindow(self.config.geometry_batch_max_requests)
            published_finding_ids = None
            while True:
                token.raise_if_cancelled()
                if pending is not None and pending.done():
                    published_plan_id, published_finding_ids, checked_by_path = pending.result()
                    pending = None
                manifest = read_inputs()
                plan = manifest.plan
                context = AnalyzerContext(
                    project_id,
                    self.workspace.project_dir(project_id),
                    manifest.input_mode,
                    manifest.inputs,
                    run_id,
                    plan,
                    lambda event, pinned=manifest.plan_id: self._record_event(
                        project_id, run_id, event, validated_plan_id=pinned),
                    frozenset(completed_fragment_refs),
                    geometry_buffer=buffer,
                )
                input_sha256 = self._plan_input_sha256(manifest, plan)
                ready_fragment_refs = (
                    {
                        item.fragment_id
                        for item in plan.active_plan_fragments(statuses={"ready"})
                    }
                    if plan is not None and plan.plan_fragments
                    else set()
                )
                pending_fragment_refs = ready_fragment_refs - completed_fragment_refs
                if plan is not None and (plan.plan_fragments or plan.pending_inputs) and not pending_fragment_refs:
                    if pending is not None:
                        published_plan_id, published_finding_ids, checked_by_path = pending.result()
                        pending = None
                    with self._lock:
                        manifest = read_inputs()
                        latest_plan = manifest.plan
                        latest_ready = {
                            item.fragment_id
                            for item in latest_plan.active_plan_fragments(
                                statuses={"ready"}
                            )
                        }
                        if latest_ready - completed_fragment_refs:
                            continue
                        if token.finish_measurement():
                            return
                        plan = latest_plan
                        waiting = latest_plan.active_plan_fragments(statuses={"pending_review", "waiting_input", "needs_attention"})
                        if waiting or latest_plan.pending_inputs:
                            if published_plan_id != latest_plan.plan_id:
                                retired_findings = self._refresh_partial_outputs(
                                    project_id, run_id, latest_plan, checked_by_path, manifest.features,
                                    token=token, completed_refs=completed_fragment_refs,
                                )
                                published_plan_id = latest_plan.plan_id
                                self._publish_batch(project_id, run_id, list(checked_by_path.values()),
                                                    completed_fragment_refs, retired_findings,
                                                    plan_id=plan.plan_id, token=token)
                            waiting_stage = plan_wait_details(latest_plan)["stage"]
                            parked = self._replace_run(
                                project_id, run_id,
                                lambda item: replace(item, stage=waiting_stage, updated_at=_utc_now(), heartbeat_at=_utc_now()),
                            )
                            self._checkpoint_project(project_id)
                            self._notify(run_id, parked)
                            return
                        self._replace_run(
                            project_id,
                            run_id,
                            lambda item: replace(
                                item,
                                stage="sealing",
                                updated_at=_utc_now(),
                                heartbeat_at=_utc_now(),
                            ),
                        )
                    break

                selected_fragment_refs = pending_fragment_refs
                batch = None
                if plan is not None and plan.plan_fragments and analyzer.key == "occt_cpp":
                    batch = window.next(plan, completed_fragment_refs)
                    if batch is None:
                        raise DFMError("plan_fragment_invalid", "Ready fragments could not form a calculation batch.")
                    selected_fragment_refs = set(batch.fragment_refs)
                    context = replace(context, selected_plan_fragment_refs=batch.fragment_refs)
                artifacts = (
                    self.objective_cache.restore(
                        context.project_dir,
                        run_id,
                        plan,
                        input_sha256=input_sha256,
                        analyzer_key=analyzer.key,
                        analyzer_version=analyzer.version,
                    )
                    if plan is not None and input_sha256 and not plan.plan_fragments
                    else None
                )
                if artifacts is None:
                    started = time.monotonic()
                    artifacts = analyzer.run(context, token)
                    token.raise_if_cancelled()
                    if batch is not None:
                        elapsed = time.monotonic() - started
                        rpc = buffer.rpc_seconds if buffer is not None else elapsed
                        window.record(plan, batch, rpc)
                        logger.info("DFM measurement window run=%s fragments=%s rpc=%.3fs analyzer=%.3fs",
                                    run_id, len(selected_fragment_refs), rpc, elapsed)
                else:
                    self._advance_stage(
                        project_id, run_id, STAGE_OBJECTIVE_READY, 70
                    )
                if pending is not None:
                    published_plan_id, published_finding_ids, checked_by_path = pending.result()
                    pending = None
                for item in artifacts:
                    checked = self._validate_artifact(context.project_dir, item,
                        allow_cached_geometry=bool(plan is not None and plan.plan_fragments and analyzer.key == "occt_cpp"))
                    checked_by_path[checked.relative_path] = checked
                if plan is None or not plan.plan_fragments:
                    if plan is not None and input_sha256:
                        self.objective_cache.publish(
                            context.project_dir,
                            run_id,
                            plan,
                            list(checked_by_path.values()),
                            input_sha256=input_sha256,
                            analyzer_key=analyzer.key,
                            analyzer_version=analyzer.version,
                        )
                    break
                completed_fragment_refs.update(selected_fragment_refs)
                # A review/edit can replace the plan while this batch is running.
                # Publish against the current plan, never revive its retired inputs.
                latest_manifest = read_inputs()
                plan = latest_manifest.plan
                if analyzer.key == "occt_cpp":
                    self._record_event(project_id, run_id, WorkerEvent(
                        1, "progress", stage="geometrics.batch.publish",
                        message=f"已完成 {len(completed_fragment_refs)} 个计划片段，正在更新规则结果和三维高亮",
                    ), validated_plan_id=latest_manifest.plan_id)
                token.raise_if_cancelled()
                args = (project_id, run_id, latest_manifest, checked_by_path, frozenset(completed_fragment_refs),
                        partial, published_finding_ids, token)
                if buffer is not None:
                    pending = publisher.submit(self._publish_window, *args, snapshot=buffer.freeze())
                else:
                    published_plan_id, published_finding_ids, checked_by_path = self._publish_window(*args)
            return replace(context, geometry_buffer=None), plan, checked_by_path

    def _publish_window(self, project_id, run_id, inputs, by_path, refs, partial, previous_ids,
                        token, *, snapshot=None):
        token.raise_if_cancelled()
        plan = inputs.plan
        if snapshot is not None:
            started = time.monotonic()
            result = snapshot.write(self.workspace.project_dir(project_id))
            by_path[result.relative_path] = result
            logger.info("DFM cumulative results run=%s rows=%s bytes=%s elapsed=%.3fs",
                        run_id, len(snapshot.rows), result.size_bytes, time.monotonic() - started)
        retired = self._refresh_partial_outputs(
            project_id, run_id, plan, by_path, inputs.features, completed_refs=refs,
            partial=partial, previous_ids=previous_ids, token=token,
            publication=(result, snapshot) if snapshot is not None else None)
        published = self._publish_batch(project_id, run_id, list(by_path.values()), refs, retired,
                                        plan_id=plan.plan_id, token=token)
        if published is None:
            # A review superseded the pinned plan during evaluation. Keep the
            # immutable measurements, never publish findings for that old plan.
            return None, previous_ids, by_path
        return plan.plan_id, published, by_path

    def _await_report_memory(self, project_id: str, run_id: str, token: CancellationToken) -> bool | None:
        """Wait without charging the measurement clock. None means cancelled."""
        with self._lock:
            reports = tuple(future for key, future in self._futures.items()
                            if key.endswith(_REPORT_JOB_SUFFIX) and not future.done()
                            and (self._executor is not self._report_executor or future.running()))
            if not reports or not _below_reserve(_MEASUREMENT_RESERVE):
                return False
            self._waiting_for_report.add(run_id)
        # Never hold a scheduler lock during I/O or listener callbacks.
        # On cancellation retain the marker until the Future really exits.
        self._advance_stage(project_id, run_id, "waiting_report_memory", 0)
        with self._report_finished:
            self._report_finished.wait_for(
                lambda: token.is_cancelled or self._closed or all(f.done() for f in reports)
            )
            if token.is_cancelled or self._closed:
                return None
            self._waiting_for_report.discard(run_id)
            return True

    def _execute(self, project_id: str, run_id: str, analyzer, token: CancellationToken) -> None:
        current = self.status(project_id, run_id)
        if current.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
            return
        # Outside the failure handler: a compatibility refusal must not rewrite
        # an imported/newer Run as failed, or schedule a v1 replacement report.
        self.require_report_support(current)
        try:
            waited = self._await_report_memory(project_id, run_id, token)
            if waited is None:
                return
            started = self._replace_run(
                project_id,
                run_id,
                lambda run: replace(
                    run,
                    status=RunStatus.RUNNING,
                    updated_at=_utc_now(),
                    heartbeat_at=_utc_now(),
                    stage="starting",
                    progress_percent=max(run.progress_percent, 1),
                ),
            )
            if waited:
                self._notify(run_id, started)
            outcome = self._measure(project_id, run_id, analyzer, token, current)
            if outcome is None or token.finish_measurement():
                return
            context, plan, checked_by_path = outcome
            # Read the same revision as before. Only the legacy HTML runtime
            # uses semantic artifacts and observation provenance.
            def select_output(current):
                legacy = plan is not None and plan.report_metadata is None
                return (
                    current.features if plan is not None else [],
                    current.inputs if legacy else [],
                    current.artifacts if legacy else [],
                    [ref for snapshot in current.discovery_snapshots
                     if snapshot.snapshot_id in plan.discovery_snapshot_refs
                     for ref in snapshot.observation_refs] if legacy else [],
                )

            features, inputs, semantic, observations = self._store(project_id)._read_projection(select_output)
            checked = list(checked_by_path.values())
            # Batch signature hits are not final content proof. Re-hash every
            # shared file before evidence/report sealing, including preflight.
            checked = [self._validate_artifact(context.project_dir, item)
                       if item.kind in SHARED_GEOMETRY_KINDS else item for item in checked]
            if plan is not None and any(
                item.kind in {"measurements", "geometric_results"}
                for item in checked
            ):
                # Incremental publication already stores derived evaluations
                # and Viewer data. They are rebuilt below against the final
                # result manifest; do not append fresh descriptors beside the
                # old identities (or feed a stale result manifest back in).
                rebuilt = {"evaluations", "dfm_viewer", "report_json", "report_markdown"}
                if plan.plan_fragments:
                    rebuilt.add("result_manifest")
                if plan.report_metadata is None:
                    rebuilt.add("report_html_runtime")
                if any(item.kind == "scalar_field" for item in checked):
                    rebuilt.update({"evidence_geometry", "evidence_records", "evidence_image"})
                checked = self._merge_final_artifacts([], [item for item in checked if item.kind not in rebuilt])
                self._advance_stage(project_id, run_id, STAGE_RULE_EVALUATION, 75)
                evaluation_artifact = self.evaluation_engine.materialize(
                    context.project_dir,
                    run_id,
                    plan,
                    checked,
                )
                checked = self._merge_final_artifacts(checked, [
                    self._validate_artifact(context.project_dir, evaluation_artifact)
                ])
                if any(item.kind == "scalar_field" for item in checked):
                    self._advance_stage(project_id, run_id, STAGE_EVIDENCE_RENDER, 82)
                    evidence_artifacts = self.field_evidence_engine.materialize(
                        context.project_dir,
                        run_id,
                        checked,
                        max_markers_per_image=(
                            self.config.max_evidence_markers_per_image
                        ),
                        # v2 reports render their own public evidence directly from sealed
                        # evidence_geometry + render_scene; skip unused 2880x1620 legacy PNGs.
                        render_images=(plan.report_metadata is None),
                    )
                    checked = self._merge_final_artifacts(checked, [
                        self._validate_artifact(context.project_dir, item)
                        for item in evidence_artifacts
                    ])
                if plan.plan_fragments:
                    checked = self._merge_final_artifacts(checked, [
                        self._validate_artifact(
                            context.project_dir,
                            self._materialize_result_manifest(
                                context.project_dir, run_id, plan, checked
                            ),
                        )
                    ])
                self._advance_stage(project_id, run_id, STAGE_REPORT_MATERIALIZE, 88 if plan.report_metadata is not None else 94)
                report_artifacts = materialize_result_reports(
                    context.project_dir,
                    run_id,
                    plan,
                    checked,
                )
                checked = self._merge_final_artifacts(checked, [
                    self._validate_artifact(context.project_dir, item)
                    for item in report_artifacts
                ])
                html_runtime = None if plan.report_metadata is not None else materialize_html_runtime(
                    context.project_dir,
                    run_id,
                    plan,
                    inputs,
                    checked,
                    semantic_artifacts=semantic,
                    observation_refs=set(observations),
                )
                if html_runtime is not None:
                    checked = self._merge_final_artifacts(checked, [
                        self._validate_artifact(context.project_dir, html_runtime)
                    ])
                viewer_artifact = materialize_viewer_manifest(
                    context.project_dir,
                    run_id,
                    plan,
                    checked,
                    features=features,
                )
                if viewer_artifact is not None:
                    checked = self._merge_final_artifacts(checked, [
                        self._validate_artifact(context.project_dir, viewer_artifact)
                    ])
            self._complete_success(project_id, run_id, checked)
        except DFMError as exc:
            # User measurement stops are published by _execution_finished only
            # after the Worker is stopped and this future relinquishes its slot.
            if token.finish_measurement():
                return
            if exc.code == "report_version_unsupported":
                return
            if self._closed and self._is_fact_report(self.status(project_id, run_id)):
                return
            logger.warning(
                "DFM run failed: project_id=%s run_id=%s code=%s",
                project_id,
                run_id,
                exc.code,
                exc_info=True,
            )
            status = RunStatus.CANCELLED if exc.code == "run_cancelled" else RunStatus.FAILED
            self._mark_failure(
                project_id, run_id, status, exc.code, exc.message,
                timeout_seconds=exc.details.get("timeout_seconds") if exc.code == "geometry_operation_timeout" else None,
                details=exc.details,
            )
        except Exception:
            if token.finish_measurement():
                return
            if self._closed and self._is_fact_report(self.status(project_id, run_id)):
                return
            logger.exception(
                "Unexpected DFM analyzer failure: project_id=%s run_id=%s",
                project_id,
                run_id,
            )
            self._mark_failure(
                project_id,
                run_id,
                RunStatus.FAILED,
                "analyzer_failed",
                "The DFM analyzer failed. Run diagnostics for details.",
            )

    @staticmethod
    def _merge_final_artifacts(existing, additions):
        """Collect one final descriptor per path without hiding ID conflicts."""
        by_id, by_path = {}, {}
        fields = ("relative_path", "kind", "media_type", "size_bytes", "sha256", "run_id", "logical_id")
        for item in [*existing, *additions]:
            previous = by_id.get(item.artifact_id) or by_path.get(item.relative_path)
            if previous is not None and any(getattr(previous, field) != getattr(item, field) for field in fields):
                raise DFMError("artifact_identity_conflict", "Final artifacts disagree about a shared identity or path.")
            by_id[item.artifact_id] = item
            by_path[item.relative_path] = item
        return list(by_path.values())

    def _refresh_partial_outputs(self, project_id, run_id, plan, by_path, features, *,
                                 token: CancellationToken, completed_refs=None, partial=None, previous_ids=None,
                                 publication=None):
        """Refresh conclusions even when a revised plan contains no runnable G."""
        started = time.monotonic()
        token.raise_if_cancelled()
        if partial is None or previous_ids is None:
            # A resumed/legacy run can already have published working files.
            for artifact in self._store(project_id).load_run(run_id, include_plan=False).artifacts:
                if artifact.kind != "geometric_batch":
                    by_path.setdefault(artifact.relative_path, artifact)
        artifacts = list(by_path.values())
        if not any(item.kind == "geometric_results" for item in artifacts):
            return set()
        project_dir = self.workspace.project_dir(project_id)
        # A single batch can spend seconds in each step. Stop between complete
        # operations, never partway through writing an artifact.
        token.raise_if_cancelled()
        prior = previous_ids if previous_ids is not None else {
            item.finding_id for item in materialize_evaluated_findings(project_dir, artifacts)}
        logger.info("DFM batch project=%s run=%s stage=prior_findings_ready elapsed=%.2fs", project_id, run_id, time.monotonic() - started)
        token.raise_if_cancelled()
        preferred = sorted(artifacts, key=lambda item: item.relative_path.endswith(".incremental.json"))
        evaluation = self._validate_artifact(project_dir, self.evaluation_engine.materialize(
            project_dir, run_id, plan, preferred, partial=partial, _publication=publication))
        by_path[evaluation.relative_path] = evaluation
        logger.info("DFM batch project=%s run=%s stage=rule_evaluation_ready elapsed=%.2fs", project_id, run_id, time.monotonic() - started)
        token.raise_if_cancelled()
        viewer = materialize_viewer_manifest(project_dir, run_id, plan, list(by_path.values()), features=features,
                                             completed_fragment_refs=completed_refs)
        if viewer is not None:
            viewer = self._validate_artifact(project_dir, viewer)
            by_path[viewer.relative_path] = viewer
        logger.info("DFM batch project=%s run=%s stage=viewer_ready completed_fragments=%s elapsed=%.2fs",
                    project_id, run_id, len(completed_refs or ()), time.monotonic() - started)
        return prior

    def _publish_batch(self, project_id, run_id, artifacts, completed_refs, retired_finding_ids, *,
                       plan_id, token) -> set[str] | None:
        """Publish only the current plan, preserving concurrent reviews and deltas."""
        started = time.monotonic()
        token.raise_if_cancelled()
        store = self._store(project_id)
        local = (self.config.geometry_measurement_timeout_seconds is not None
                 and store.progress_run(run_id).analyzer_key == "occt_cpp")
        findings = None if local else materialize_evaluated_findings(self.workspace.project_dir(project_id), artifacts)
        token.raise_if_cancelled()
        if not store.commit_measurement(run_id, now=_utc_now(), plan_id=plan_id,
                artifacts=artifacts, completed_refs=completed_refs, findings=findings, retired_ids=retired_finding_ids):
            return None
        if run_id in self._listeners:
            self._notify(run_id, overlay_progress(self.workspace.project_dir(project_id),
                                                  store.progress_run(run_id, notify=True)))
        logger.info("DFM batch project=%s run=%s stage=batch_published completed_fragments=%s elapsed=%.2fs",
                    project_id, run_id, len(completed_refs), time.monotonic() - started)
        return {item.finding_id for item in findings or ()}

    @staticmethod
    def _materialize_result_manifest(
        project_dir: Path,
        run_id: str,
        plan: PlanRecord,
        artifacts: list[ArtifactRecord],
    ) -> ArtifactRecord:
        """Freeze the exact fragment/result/evidence set consumed by reporting."""

        incomplete: list[dict[str, Any]] = []
        result_artifact = next(
            item for item in artifacts if item.kind == "geometric_results"
        )
        try:
            result_payload = read_result_document(project_dir / result_artifact.relative_path,
                "geometric_results", sha256=result_artifact.sha256,
                size_bytes=result_artifact.size_bytes, force=True)
        except (OSError, ValueError, TypeError) as exc:
            raise DFMError(
                "geometric_result_invalid",
                "The Geometric result artifact cannot be pinned for reporting.",
            ) from exc
        artifact_by_kind = {item.kind: item for item in artifacts}

        def artifact_payload(kind: str) -> dict[str, Any]:
            artifact = artifact_by_kind.get(kind)
            if artifact is None:
                return {}
            try:
                if kind in {"render_scene", "topology_map"}:
                    checked = JobManager._validate_artifact(project_dir, artifact)
                    return inspect_geometry_file(project_dir / checked.relative_path, kind).metadata
                value = json.loads(
                    (project_dir / artifact.relative_path).read_text(encoding="utf-8")
                )
            except (OSError, ValueError, TypeError) as exc:
                raise DFMError(
                    "result_manifest_input_invalid",
                    f"The {kind} artifact cannot be pinned for reporting.",
                ) from exc
            if not isinstance(value, dict):
                raise DFMError(
                    "result_manifest_input_invalid",
                    f"The {kind} artifact must contain an object.",
                )
            return value

        scene_payload = artifact_payload("render_scene")
        topology_payload = artifact_payload("topology_map")
        render_mesh_snapshot = scene_payload.get("render_mesh_snapshot")
        topology_snapshot = topology_payload.get("topology_snapshot")
        selected_fragments = plan.active_plan_fragments()
        selected_fragment_refs = {item.fragment_id for item in selected_fragments}
        selected_results = [
            item
            for item in result_payload.get("results", [])
            if isinstance(item, dict)
            and item.get("provenance", {}).get("plan_fragment_ref")
            in selected_fragment_refs
        ]
        for item in selected_results:
            if isinstance(item, dict) and item.get("status") != "ok":
                incomplete.append(
                    {
                        key: item.get(key)
                        for key in (
                            "result_id",
                            "snapshot_id",
                            "feature_id",
                            "geometric_id",
                            "status",
                            "reason",
                        )
                    }
                )
        selected_binding_refs = {
            ref for fragment in selected_fragments for ref in fragment.rule_binding_refs
        }
        payload = {
            "contract_version": "hermes.dfm.result-manifest/v1",
            "run_id": run_id,
            "plan_id": plan.plan_id,
            "created_at": _utc_now(),
            "plan_fragments": [
                {
                    "fragment_id": item.fragment_id,
                    "status": item.status,
                    "snapshot_id": item.snapshot_id,
                    "source_discovery_snapshot_id": (
                        item.source_discovery_snapshot_id
                    ),
                    "dependency_fingerprint": item.dependency_fingerprint,
                    "capability_version": item.capability_version,
                    "confirmed_fact_refs": list(item.confirmed_fact_refs),
                    "rule_binding_refs": list(item.rule_binding_refs),
                    "review_group_refs": list(item.review_group_refs),
                    "supersedes": item.supersedes,
                    "blocking_reasons": [
                        dict(value) for value in item.blocking_reasons
                    ],
                }
                for item in selected_fragments
            ],
            "artifact_refs": [item.artifact_id for item in artifacts],
            "result_refs": [
                str(item.get("result_id"))
                for item in selected_results
                if isinstance(item, dict) and item.get("result_id")
            ],
            "rule_refs": sorted({
                binding.rule_id
                for binding in plan.rule_bindings
                if binding.binding_id in selected_binding_refs
            }),
            "final_confirmation_refs": sorted({
                value
                for item in selected_fragments
                if item.status == "ready"
                for value in item.review_group_refs
            }),
            "coverage_gaps": [dict(item) for item in plan.coverage_gaps],
            "pending_inputs": [dict(item) for item in plan.pending_inputs],
            "mesh_refs": [
                item.artifact_id
                for item in artifacts
                if item.kind in {"render_scene", "topology_map"}
            ],
            "render_mesh_snapshot_id": (
                render_mesh_snapshot.get("render_mesh_snapshot_id")
                if isinstance(render_mesh_snapshot, dict)
                else None
            ),
            "topology_snapshot_id": (
                topology_snapshot.get("topology_snapshot_id")
                if isinstance(topology_snapshot, dict)
                else None
            ),
            "evidence_refs": [
                item.artifact_id
                for item in artifacts
                if item.kind
                in {
                    "scalar_field",
                    "evidence",
                    "evidence_geometry",
                    "evidence_records",
                    "evidence_image",
                }
            ],
            "incomplete_results": incomplete,
            "incomplete_fragments": [
                {
                    "fragment_id": item.fragment_id,
                    "status": item.status,
                    "snapshot_id": item.snapshot_id,
                    "rule_binding_refs": list(item.rule_binding_refs),
                    "review_group_refs": list(item.review_group_refs),
                    "blocking_reasons": [
                        dict(value) for value in item.blocking_reasons
                    ],
                }
                for item in selected_fragments
                if item.status != "ready"
            ],
        }
        output_path = project_dir / "runs" / run_id / "artifacts" / "result_manifest.json"
        output_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        size_bytes = output_path.stat().st_size
        return ArtifactRecord(
            artifact_id=f"artifact_{run_id}_result_manifest",
            kind="result_manifest",
            relative_path=output_path.relative_to(project_dir).as_posix(),
            media_type="application/json",
            created_at=_utc_now(),
            run_id=run_id,
            size_bytes=size_bytes,
            sha256=hashlib.sha256(output_path.read_bytes()).hexdigest(),
        )

    def _discard_measurements(self, project_id: str, run_id: str) -> None:
        # Only this run's private drafts. Never remove shared geometry, the
        # discovery snapshot, logs or results belonging to other runs.
        project = self.workspace.project_dir(project_id).resolve()
        folder = project / "runs" / run_id / "artifacts"
        if Path(run_id).name != run_id or folder.resolve() != folder or not folder.is_dir():
            return
        for path in folder.iterdir():
            if (path.name in {"geometric_results.json", "evaluations.json", "dfm_viewer.json"}
                    or re.fullmatch(r"geometric_batch_[0-9a-f]{16}\.incremental\.json", path.name)):
                if path.resolve() == path and path.is_file():
                    path.unlink(missing_ok=True)

    def _mark_failure(
        self,
        project_id: str,
        run_id: str,
        status: RunStatus,
        code: str,
        message: str,
        *,
        listener_key: str | None = None,
        timeout_seconds: int | float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        expired = (code == "geometry_operation_timeout" and self.config.geometry_measurement_timeout_seconds is not None
                   and (details or {}).get("measurement_timeout") is True)
        progress = (details or {}).get("progress")
        last_step = progress.get("stage") if isinstance(progress, dict) else None
        try:
            updated = self._replace_run(
                project_id,
                run_id,
                lambda run: run if run.status not in {
                    RunStatus.QUEUED,
                    RunStatus.RUNNING,
                    RunStatus.REPORTING,
                } else replace(
                    run,
                    status=status,
                    updated_at=_utc_now(),
                    heartbeat_at=_utc_now(),
                    stage="cancelled" if status is RunStatus.CANCELLED else "failed",
                    artifacts=[] if expired else run.artifacts,
                    completed_fragment_refs=[] if expired else run.completed_fragment_refs,
                    error={"code": code, "message": (
                        self._timeout_message(project_id, run, code, timeout_seconds, last_step if expired else None)
                        if status is RunStatus.FAILED and code in {"geometry_operation_timeout", "report_fact_timeout"}
                        else message
                    ), **({"details": details} if details else {})},
                ),
            )
            if expired and updated.status is RunStatus.FAILED:
                try:
                    self._discard_measurements(project_id, run_id)
                except OSError:
                    logger.warning("Could not remove private measurement drafts for %s", run_id, exc_info=True)
            self._notify(listener_key or run_id, updated)
        except DFMError:
            return

    def _timeout_message(
        self, project_id: str, run: RunRecord, code: str, limit: int | float | None,
        last_step: str | None = None,
    ) -> str:
        # The last progress sample identifies the step, not its duration.
        # Never infer an unreported Worker deadline from the current settings.
        if code == "geometry_operation_timeout":
            action = "几何测量等待"
            stage = last_step if isinstance(last_step, str) and last_step else run.stage
            step = {
                "geometrics.compute.queued": "等待几何测量",
                "geometrics.compute": "计算几何量",
                "thin_steel.sections": "薄钢截面测量",
                "measure_rib_wall_faces": "加强筋壁面测量",
                "measure_wall_thickness_faces": "壁厚测量",
                "main_wall_field": "主体壁厚度场计算",
                "measure_hole_edge_spacing": "孔边距与间距测量",
                "hole_core.measure": "孔槽测量",
                "hole_core.width_sections": "孔槽宽度截面测量",
                "hole_core.local_depth": "孔槽局部深度测量",
            }.get(stage, stage if last_step and re.fullmatch(r"[a-z][a-z0-9_.]{0,80}", stage or "") else "几何测量")
        else:
            action = "事实报告构建"
            step = {
                STAGE_REPORT_QUEUED: "报告排队",
                "report_projecting": "整理工程事实",
                "report_evidence": "渲染定位证据图",
                STAGE_REPORT_RENDERING: "分页排版与生成事实版",
                "report_fact_ready": "事实版已就绪",
            }.get(run.stage, "事实报告生成")
        try:
            seconds = float(limit) if type(limit) in (int, float) else 0
        except OverflowError:
            seconds = 0
        budget = f"时限 {seconds:g} 秒" if math.isfinite(seconds) and seconds > 0 else "具体时限未记录"
        log = "未找到本次运行的日志文件"
        try:
            project = self.workspace.project_dir(project_id)
            root = project / "runs" / run.run_id
            if root.parent == project / "runs" and root.resolve() == root:
                for relative in (run.event_log_path, run.worker_stderr_path, run.worker_stdout_path):
                    if not relative or Path(relative).anchor:
                        continue
                    path = (project / relative).resolve()
                    if (path.parent == root and path.name in {"events.jsonl", "worker.stderr.log", "worker.stdout.log"}
                            and path.is_file()):
                        log = f"运行日志：{path}"
                        break
        except (OSError, ValueError, RuntimeError):
            # The failure must still commit if an optional log cannot be resolved.
            pass
        return f"{action}超时（{budget}），本次任务已停止。最后进度：{step}。{log}。"

    def _advance_stage(
        self,
        project_id: str,
        run_id: str,
        stage: str,
        percent: int,
        *,
        listener_key: str | None = None,
        detail: str | None = None,
    ) -> None:
        now = _utc_now()
        updated = self._replace_run(
            project_id,
            run_id,
            lambda run: run if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.REPORTING} else replace(
                run,
                stage=stage,
                progress_detail=detail,
                progress_percent=max(run.progress_percent, percent),
                heartbeat_at=now,
                updated_at=now,
            ),
            progress_only=True,
        )
        self._notify(listener_key or run_id, updated)

    def _complete_success(
        self,
        project_id: str,
        run_id: str,
        artifacts: list[ArtifactRecord],
    ) -> None:
        store = self._store(project_id)
        prepared = store.load_report_state()
        source_run = next((item for item in prepared.runs if item.run_id == run_id), None)
        if source_run is None:
            raise DFMError("run_not_found", "DFM run was not found.", {"run_id": run_id})
        # C0 must still reject unsupported reports before creating any artifact.
        self.require_report_support(source_run)
        is_v2 = bool((source_run.plan_snapshot or {}).get("report_metadata"))
        artifacts = list(artifacts)
        if is_v2:
            require_saved_review(prepared)
            ensure_run_transition(source_run.status, RunStatus.REPORTING)
            # Hashing and sealing happen outside the manifest write lock. The
            # revision check below commits the input registration and REPORTING
            # together, or leaves an immutable candidate for a verified retry.
            artifacts.append(materialize_report_input(
                self.workspace.project_dir(project_id), prepared, source_run, artifacts,
            ))
        now = _utc_now()
        requires_agent_report = any(
            item.kind in {"report_html_runtime", REPORT_INPUT_KIND} for item in artifacts
        )
        target_status = (
            RunStatus.REPORTING if requires_agent_report else RunStatus.SUCCEEDED
        )

        def complete(current: ReportState) -> ReportState:
            runs = []
            found = False
            for run in current.runs:
                if run.run_id != run_id:
                    runs.append(run)
                    continue
                found = True
                self.require_report_support(run)
                ensure_run_transition(run.status, target_status)
                combined = {item.relative_path: item for item in run.artifacts}
                combined.update({item.relative_path: item for item in artifacts})
                runs.append(
                    replace(
                        run,
                        status=target_status,
                        updated_at=now,
                        heartbeat_at=now,
                        stage=(
                            STAGE_REPORT_QUEUED if is_v2 else STAGE_REPORT_EDITING
                            if requires_agent_report
                            else STAGE_COMPLETE
                        ),
                        progress_percent=90 if is_v2 else 98 if requires_agent_report else 100,
                        artifacts=list(combined.values()),
                    )
                )
            if not found:
                raise DFMError("run_not_found", "DFM run was not found.", {"run_id": run_id})
            combined_artifacts = {item.relative_path: item for item in current.artifacts}
            combined_artifacts.update({item.relative_path: item for item in artifacts})
            require_saved_review(current)
            findings = materialize_evaluated_findings(
                self.workspace.project_dir(project_id), artifacts
            )
            finding_ids = {item.finding_id for item in findings}
            return replace(
                current,
                runs=runs,
                artifacts=list(combined_artifacts.values()),
                findings=[item for item in current.findings if item.finding_id not in finding_ids] + findings,
                updated_at=now,
            )

        store.update_report_state(complete, findings=True, expected_revision=prepared.revision if is_v2 else None)
        self._checkpoint_project(project_id)
        self._notify(run_id, self.status(project_id, run_id))

    def _record_event(self, project_id: str, run_id: str, event: WorkerEvent, *, validated_plan_id=None) -> None:
        # _execute checked the pinned plan before entering this batch. A
        # replacement or an independent caller must pass the guard again.
        store = self._store(project_id)
        links = None
        listener = self._listeners.get(run_id)
        if event.type == "progress" and isinstance(listener, ToolProgressListener):
            progress_run, links = store.tool_progress(run_id)
        else:
            progress_run = store.progress_run(run_id, notify=event.type == "progress" and listener is not None)
        if not validated_plan_id or progress_run.plan_id != validated_plan_id:
            self.require_report_support(self.status(project_id, run_id))
        now = _utc_now()
        project_dir = self.workspace.project_dir(project_id)
        event_path = project_dir / "runs" / run_id / "events.jsonl"
        event_path.parent.mkdir(parents=True, exist_ok=True)
        with event_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")

        if event.type == "progress":
            updated = record_progress(project_dir, progress_run, event, now)
            self._notify(run_id, updated, links)
            return

        artifact = self._artifact_from_event(project_dir, run_id, event, now)
        if artifact is not None and artifact.kind == "geometric_batch":
            delta = self._validate_artifact(project_dir, replace(
                artifact, artifact_id="artifact_" + Path(artifact.relative_path).stem))
            store.commit_measurement(run_id, now=now, delta=delta, job_id=event.external_job_id)
            return

        def update(run: RunRecord) -> RunRecord:
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
                return run
            artifacts = list(run.artifacts)
            if artifact is not None and all(
                item.relative_path != artifact.relative_path for item in artifacts
            ):
                artifacts.append(artifact)
            return replace(
                run,
                artifacts=artifacts,
                heartbeat_at=now,
                updated_at=now,
                external_job_id=event.external_job_id or run.external_job_id,
            )

        updated = self._replace_run(project_id, run_id, update)
        if artifact is not None and artifact.kind == "geometric_results":
            run = self._store(project_id)._read_projection(lambda current: self._find_run(current, run_id))
            if run.plan_snapshot:
                require_saved_review(self._store(project_id).load_review_save_state())
                plan = PlanRecord.from_dict(run.plan_snapshot)
                incremental = self._validate_artifact(project_dir, artifact)
                evaluation = self._validate_artifact(
                    project_dir,
                    self.evaluation_engine.materialize(
                        project_dir,
                        run_id,
                        plan,
                        [incremental],
                    ),
                )
                require_saved_review(self._store(project_id).load_review_save_state())
                findings = materialize_evaluated_findings(
                    project_dir, [incremental, evaluation]
                )
                finding_ids = {item.finding_id for item in findings}

                def publish(current: ReportState) -> ReportState:
                    require_saved_review(current)
                    runs = [
                        replace(
                            item,
                            artifacts=[
                                *[
                                    value
                                    for value in item.artifacts
                                    if value.relative_path
                                    != evaluation.relative_path
                                ],
                                evaluation,
                            ],
                        )
                        if item.run_id == run_id
                        else item
                        for item in current.runs
                    ]
                    return replace(
                        current,
                        runs=runs,
                        findings=[
                            item
                            for item in current.findings
                            if item.finding_id not in finding_ids
                        ]
                        + findings,
                        updated_at=now,
                    )

                self._store(project_id).update_report_state(publish, findings=True)
                updated = self.status(project_id, run_id)
        self._notify(run_id, updated)

    def _notify(self, run_id: str, run: RunRecord, links: ProgressLinks | None = None) -> None:
        listener = self._listeners.get(run_id)
        if listener is None:
            return
        try:
            if links is not None and isinstance(listener, ToolProgressListener):
                listener.emit(run, links)
            else:
                listener(run)
        except Exception:
            logger.debug("DFM run update listener failed: run_id=%s", run_id, exc_info=True)

    @staticmethod
    def _artifact_from_event(
        project_dir: Path,
        run_id: str,
        event: WorkerEvent,
        created_at: str,
    ) -> ArtifactRecord | None:
        if event.type != "artifact" or not event.path:
            return None
        relative = Path("runs") / run_id / "artifacts" / Path(event.path)
        resolved = (project_dir / relative).resolve()
        artifact_root = (project_dir / "runs" / run_id / "artifacts").resolve()
        if (
            Path(event.path).is_absolute()
            or not resolved.is_relative_to(artifact_root)
            or not resolved.is_file()
        ):
            logger.warning(
                "Ignoring invalid incremental DFM artifact: run_id=%s path=%s",
                run_id,
                event.path,
            )
            return None
        media_type = {
            ".json": "application/json",
            ".md": "text/markdown",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".png": "image/png",
            ".step": "model/step",
            ".stp": "model/step",
        }.get(resolved.suffix.lower(), "application/octet-stream")
        digest = hashlib.sha256(relative.as_posix().encode("utf-8")).hexdigest()[:16]
        kind = {
            "image": "evidence_image",
            "step": "highlighted_step",
        }.get(event.kind or "", event.kind or "artifact")
        return ArtifactRecord(
            f"artifact_{digest}",
            kind,
            relative.as_posix(),
            media_type,
            created_at,
        )

    @staticmethod
    def _validate_artifact(project_dir: Path, artifact: ArtifactRecord, *, allow_cached_geometry: bool = False) -> ArtifactRecord:
        relative = Path(artifact.relative_path)
        resolved = (project_dir / relative).resolve()
        if relative.is_absolute() or not resolved.is_relative_to(project_dir.resolve()) or not resolved.is_file():
            raise DFMError(
                "artifact_invalid",
                "Analyzer returned an invalid artifact path.",
                {"path": artifact.relative_path},
            )
        if artifact.kind in SHARED_GEOMETRY_KINDS:
            try:
                info = inspect_geometry_file(resolved, artifact.kind, force=not allow_cached_geometry)
            except DFMError as exc:
                raise DFMError("artifact_invalid", "A shared geometry artifact cannot be validated.", {"path": artifact.relative_path}) from exc
            size_bytes, sha256 = info.size_bytes, info.sha256
        elif artifact.kind == "scalar_field" and hasattr(hashlib, "file_digest"):
            # Always reopen the evidence. file_digest streams into a reusable
            # buffer instead of requesting a new 1 MiB bytes object per read.
            size_bytes = resolved.stat().st_size
            with resolved.open("rb") as handle:
                sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
        else:
            size_bytes = resolved.stat().st_size
            digest = hashlib.sha256()
            with resolved.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            sha256 = digest.hexdigest()
        if artifact.size_bytes not in {0, size_bytes} or (
            artifact.sha256 and artifact.sha256 != sha256
        ):
            raise DFMError(
                "artifact_invalid",
                "Analyzer artifact size or content hash does not match its manifest.",
                {"path": artifact.relative_path},
            )
        parts = relative.parts
        run_id = artifact.run_id
        if len(parts) >= 2 and parts[0] == "runs":
            path_run_id = parts[1]
            if run_id and run_id != path_run_id:
                raise DFMError(
                    "artifact_invalid",
                    "Analyzer artifact belongs to a different run.",
                    {"path": artifact.relative_path},
                )
            run_id = path_run_id
        return replace(
            artifact,
            run_id=run_id,
            logical_id=artifact.logical_id or artifact.artifact_id,
            size_bytes=size_bytes,
            sha256=sha256,
        )

    def cancel(self, project_id: str, run_id: str) -> RunRecord:
        run = self.status(project_id, run_id)
        if run.status not in {
            RunStatus.QUEUED,
            RunStatus.RUNNING,
            RunStatus.REPORTING,
        }:
            return run
        with self._lock:
            run = self.status(project_id, run_id)
            if run_id in self._waiting_for_report:
                self.cancel_measurement(project_id, run_id)
                return run
            if self._is_fact_report(run):
                # Explicit user cancellation is durable even if shutdown then
                # cancels the same token or the owning process is elsewhere.
                report_key = self._report_job_key(run_id)
                report_future = self._futures.get(report_key)
                for key in (run_id, report_key):
                    token = self._tokens.get(key)
                    if token:
                        token.cancel()
                    future = self._futures.get(key)
                    if future:
                        future.cancel()
                cancelled = self._replace_run(project_id, run_id, lambda item:
                    replace(item, status=RunStatus.CANCELLED, updated_at=_utc_now(),
                            heartbeat_at=_utc_now(), stage="cancelled")
                    if item.status in {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.REPORTING} else item)
                self._notify(report_key if run.status is RunStatus.REPORTING else run_id, cancelled)
                if report_future and report_future.cancelled():
                    # No _execute_report finally block will run for a queued job.
                    self._tokens.pop(report_key, None)
                    self._listeners.pop(report_key, None)
                self._report_previews.pop((project_id, run_id), None)
                if report_future and report_future.cancelled():
                    self._finish_retry_receipt(project_id, run_id)
                return cancelled
            if run.status is RunStatus.REPORTING:
                job_key = self._report_job_key(run_id)
                token = self._tokens.get(job_key)
                if token:
                    token.cancel()
                future = self._futures.get(job_key)
                cancelled_before_start = bool(future and future.cancel())
                cancelled = self._replace_run(
                    project_id,
                    run_id,
                    lambda item: item if item.status not in {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.REPORTING} else replace(
                        item,
                        status=RunStatus.CANCELLED,
                        updated_at=_utc_now(),
                        heartbeat_at=_utc_now(),
                        stage="cancelled",
                    ),
                )
                self._notify(job_key, cancelled)
                if cancelled_before_start:
                    self._tokens.pop(job_key, None)
                    self._listeners.pop(job_key, None)
                return cancelled
            token = self._tokens.get(run_id)
            if token:
                token.cancel()
            future = self._futures.get(run_id)
            if run.status is RunStatus.RUNNING and (future is None or future.done()):
                self._mark_failure(project_id, run_id, RunStatus.CANCELLED, "run_cancelled", "The DFM run was cancelled.")
                self._tokens.pop(run_id, None)
                self._listeners.pop(run_id, None)
                return self.status(project_id, run_id)
            if run.status is RunStatus.QUEUED and (
                future is None or future.done() or future.cancel()
            ):
                return self._replace_run(
                    project_id,
                    run_id,
                    lambda item: replace(item, status=RunStatus.CANCELLED, updated_at=_utc_now()),
                )
        return self.status(project_id, run_id)

    def result(self, project_id: str, run_id: str) -> RunRecord:
        run = self.status(project_id, run_id)
        if run.status is not RunStatus.SUCCEEDED:
            raise DFMError(
                "result_not_ready",
                "DFM run result is not ready.",
                {"run_id": run_id, "status": run.status.value},
            )
        return run

    def attach_artifacts(
        self,
        project_id: str,
        run_id: str,
        artifacts: list[ArtifactRecord],
        *,
        factual_guard: Callable[[RunRecord], None] | None = None,
    ) -> RunRecord:
        """Attach final HTML artifacts and complete a report-pending run."""

        self.require_report_support(self.status(project_id, run_id))
        project_dir = self.workspace.project_dir(project_id)
        validated = [self._validate_artifact(project_dir, item) for item in artifacts]
        if any(item.run_id != run_id for item in validated):
            raise DFMError(
                "artifact_invalid",
                "A report artifact belongs to a different DFM run.",
                {"run_id": run_id},
            )
        now = _utc_now()

        def attach(current: ReportState) -> ReportState:
            runs: list[RunRecord] = []
            found = False
            for run in current.runs:
                if run.run_id != run_id:
                    runs.append(run)
                    continue
                found = True
                self.require_report_support(run)
                if self._is_fact_report(run):
                    if factual_guard is None:
                        raise DFMError("report_pipeline_managed", "新版报告只能通过固定输入的原子提交完成。")
                    factual_guard(run)
                if run.status not in {RunStatus.REPORTING, RunStatus.SUCCEEDED}:
                    raise DFMError(
                        "result_not_ready",
                        "HTML reports require a report-ready DFM run.",
                        {"run_id": run_id, "status": run.status.value},
                    )
                if run.status is RunStatus.REPORTING and not any(
                    item.kind == "report_html" for item in validated
                ):
                    raise DFMError(
                        "report_artifact_missing",
                        "A report-pending DFM run requires a validated HTML artifact.",
                        {"run_id": run_id},
                    )
                combined = {item.relative_path: item for item in run.artifacts}
                combined.update({item.relative_path: item for item in validated})
                if run.status is RunStatus.REPORTING:
                    ensure_run_transition(run.status, RunStatus.SUCCEEDED)
                runs.append(
                    replace(
                        run,
                        artifacts=list(combined.values()),
                        status=RunStatus.SUCCEEDED,
                        updated_at=now,
                        heartbeat_at=now,
                        stage=STAGE_COMPLETE,
                        progress_percent=100,
                    )
                )
            if not found:
                raise DFMError(
                    "run_not_found", "DFM run was not found.", {"run_id": run_id}
                )
            project_artifacts = {
                item.relative_path: item for item in current.artifacts
            }
            project_artifacts.update(
                {item.relative_path: item for item in validated}
            )
            return replace(
                current,
                runs=runs,
                artifacts=list(project_artifacts.values()),
                updated_at=now,
            )

        updated = self._store(project_id).update_report_state(attach)
        self._checkpoint_project(project_id)
        return self._find_run(updated, run_id)

    def reconcile_incomplete_runs(self) -> None:
        if not self.workspace.projects_dir.exists():
            return

        def interrupted_legacy_run(run: RunRecord) -> bool:
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING} or self._pid_is_alive(run.owner_pid):
                return False
            try:
                self.require_report_support(run)
            except DFMError as exc:
                logger.warning("DFM recovery left unsupported run unchanged: run_id=%s code=%s", run.run_id, exc.code)
                return False
            return True

        for project_dir in self.workspace.projects_dir.glob("dfm_*"):
            store = ManifestStore(project_dir)
            try:
                manifest = store.load()
            except DFMError:
                continue
            for run in manifest.runs:
                if (run.status is RunStatus.REPORTING and self._is_fact_report(run)
                        and not self._pid_is_alive(run.owner_pid)):
                    try:
                        self.require_report_support(run)
                        self.start_report(manifest.project_id, run.run_id, recovering=True)
                    except DFMError as exc:
                        if exc.code != "report_version_unsupported":
                            self._mark_failure(manifest.project_id, run.run_id, RunStatus.FAILED,
                                               exc.code, exc.message)
            recoverable_ids = {run.run_id for run in manifest.runs if interrupted_legacy_run(run)}
            if not recoverable_ids:
                continue
            now = _utc_now()
            store.update(
                lambda current: replace(
                    current,
                    runs=[
                        replace(
                            run,
                            status=RunStatus.BLOCKED,
                            updated_at=now,
                            error={
                                "code": "runtime_restarted",
                                "message": "Run was interrupted by a runtime restart.",
                            },
                        )
                        if run.run_id in recoverable_ids and interrupted_legacy_run(run)
                        else run
                        for run in current.runs
                    ],
                    updated_at=now,
                )
            )

    @staticmethod
    def _pid_is_alive(pid: int | None) -> bool:
        if pid is None:
            return False
        if pid == os.getpid():
            return True
        if os.name == "nt":
            # os.kill(pid, 0) is not a probe on Windows: CPython calls
            # TerminateProcess for signals other than console CTRL events.
            # Query a synchronization handle instead, without terminate rights.
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle.restype = wintypes.BOOL
            if type(pid) is not int or pid <= 0:
                return False
            handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
            if not handle:
                # Access denied/other unknown errors cannot justify takeover.
                return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no PID
            try:
                return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0: exited
            finally:
                kernel.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True
        return True

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            for token in self._tokens.values():
                token.cancel()
            self._report_finished.notify_all()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self._report_executor is not self._executor:
            self._report_executor.shutdown(wait=False, cancel_futures=True)
        # A service can be recreated inside the same Python process. Release
        # only this stopped runtime's reporting claims; a living PID alone
        # must not prevent the replacement runtime from recovering them.
        for project_dir in self.workspace.projects_dir.glob("dfm_*"):
            store = ManifestStore(project_dir)
            try:
                def owned(run):
                    return (run.status is RunStatus.REPORTING and self._is_fact_report(run)
                            and run.runtime_id == self.runtime_id and run.owner_pid == os.getpid())

                if any(owned(run) for run in store.load().runs):
                    store.update(lambda current: replace(current, runs=[
                        replace(run, owner_pid=None, runtime_id=None) if owned(run) else run
                        for run in current.runs
                    ]))
            except DFMError:
                logger.warning("Could not release stopped report ownership: %s", project_dir, exc_info=True)
