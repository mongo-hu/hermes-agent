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
    if run.status not in _ACTIVE:
        return run
    try:
        payload = json.loads(_path(project_dir, run.run_id).read_text(encoding="utf-8"))
        if (payload.get("run_id") != run.run_id or payload.get("runtime_id") != run.runtime_id
            or payload.get("plan_id") != run.plan_id or payload.get("base_updated_at") != run.updated_at):
            return run
        values = {key: payload[key] for key in _FIELDS}
        detail = payload.get("progress_detail")
        values["progress_detail"] = detail if isinstance(detail, str) else None
        if (type(values["progress_percent"]) is not int or not 0 <= values["progress_percent"] <= 100
            or not isinstance(values["stage"], (str, type(None)))
            or not isinstance(values["updated_at"], str)):
            return run
        return replace(run, **values)
    except (OSError, ValueError, KeyError, TypeError):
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
    path = _path(project_dir, run.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    ManifestStore._write_atomic(path, (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"))
    return updated
