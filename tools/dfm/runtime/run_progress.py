"""Small replaceable progress documents; business transitions remain journaled."""
from dataclasses import replace
import json
from pathlib import Path

from ..contracts import RunRecord, RunStatus, WorkerEvent
from ..project.manifest import ManifestStore


_FIELDS = ("stage", "progress_percent", "processed_faces", "total_faces",
           "elapsed_seconds", "heartbeat_at", "updated_at", "external_job_id")
_ACTIVE = {RunStatus.QUEUED, RunStatus.RUNNING}


def _path(project_dir: Path, run_id: str) -> Path:
    if not run_id or Path(run_id).name != run_id or run_id in {".", ".."}:
        raise ValueError("Invalid run progress identity")
    return project_dir / "runs" / run_id / "progress.json"


def overlay_progress(project_dir: Path, run: RunRecord) -> RunRecord:
    evidence = run.status is RunStatus.REPORTING and run.stage == "report_evidence"
    if run.status not in _ACTIVE and not evidence:
        return run
    try:
        payload = json.loads(_path(project_dir, run.run_id).read_text(encoding="utf-8"))
        if (payload.get("run_id") != run.run_id or payload.get("runtime_id") != run.runtime_id
            or payload.get("plan_id") != run.plan_id or payload.get("base_updated_at") != run.updated_at):
            return run
        detail = payload.get("progress_detail")
        if evidence:
            timestamp = payload.get("updated_at")
            if (payload.get("stage") != run.stage or payload.get("progress_percent") != run.progress_percent
                    or not isinstance(detail, str) or not isinstance(timestamp, str)):
                return run
            # Only cosmetic counters and their observation time can be overlaid.
            return replace(run, progress_detail=detail, heartbeat_at=timestamp, updated_at=timestamp)
        values = {key: payload[key] for key in _FIELDS}
        values["progress_detail"] = detail if isinstance(detail, str) else None
        if (type(values["progress_percent"]) is not int or not 0 <= values["progress_percent"] <= 100
            or not isinstance(values["stage"], (str, type(None)))
            or not isinstance(values["updated_at"], str)):
            return run
        return replace(run, **values)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # A missing/corrupt cosmetic update cannot change the business lifecycle.
        return run


def record_progress(project_dir: Path, run: RunRecord, event: WorkerEvent, now: str) -> RunRecord:
    if run.status not in _ACTIVE:
        return run
    current = overlay_progress(project_dir, run)
    percent = int(event.percent or 0)
    if run.plan_id and run.analyzer_key == "occt_cpp":
        percent = min(70, percent)  # Reserve rule evaluation/report completion.
    updated = replace(current, stage=event.stage or current.stage,
        progress_detail=event.message if run.analyzer_key == "occt_cpp" else None,
        progress_percent=max(current.progress_percent, percent),
        processed_faces=event.processed_faces, total_faces=event.total_faces,
        elapsed_seconds=event.elapsed_seconds, heartbeat_at=now, updated_at=now,
        external_job_id=event.external_job_id or current.external_job_id)
    payload = {"run_id": run.run_id, "runtime_id": run.runtime_id, "plan_id": run.plan_id,
               "progress_detail": updated.progress_detail,
               "base_updated_at": run.updated_at, **{key: getattr(updated, key) for key in _FIELDS}}
    _write_progress(project_dir, run.run_id, payload)
    return updated


def record_evidence_detail(project_dir: Path, run: RunRecord, detail: str, now: str) -> RunRecord:
    """Keep repeated counts out of the journal. Stage and percentage changes remain durable."""
    if run.status is not RunStatus.REPORTING or run.stage != "report_evidence":
        return run
    _write_progress(project_dir, run.run_id, {
        "run_id": run.run_id, "runtime_id": run.runtime_id, "plan_id": run.plan_id,
        "base_updated_at": run.updated_at, "updated_at": now, "stage": run.stage,
        "progress_percent": run.progress_percent, "progress_detail": detail,
    })
    return replace(run, progress_detail=detail, heartbeat_at=now, updated_at=now)


def _write_progress(project_dir: Path, run_id: str, payload: dict) -> None:
    path = _path(project_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    ManifestStore._write_atomic(path, (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"))
