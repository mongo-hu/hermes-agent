"""Desktop-only measurement controls. Never start or recover a job to inspect it."""

from dataclasses import replace
from pathlib import Path

from hermes_constants import get_hermes_home
from tools.dfm.contracts import RunRecord, RunStatus
from tools.dfm.errors import DFMError
from tools.dfm.runtime.run_progress import overlay_progress
from tools.dfm.service import _SERVICES
from tools.dfm_tool import active_dfm_project_id
from tui_gateway.dfm_continuation import bound_project


def _home(session):
    return Path(session.get("profile_home") or get_hermes_home()).resolve()


def _blocker(service, home, sessions):
    active = service.jobs.active_measurement_ids()
    if len(active) != 1:
        return None
    project_id, run_id = active[0]
    name = service._store(project_id)._read_projection(lambda project: project.name, blocking=False) or project_id
    owner = next((s["session_key"] for s in sessions.values()
                  if s.get("source") == "desktop" and s.get("session_key")
                  and _home(s) == home and active_dfm_project_id(s["session_key"]) == project_id), None)
    state = service.jobs.measurement_status(project_id, run_id)
    return {"project_id": project_id, "name": name, "run_id": run_id,
            "session_key": owner, "measuring": state == "measuring",
            **({"waiting_for_report": True} if state == "waiting_for_report" else {})}


def measurement(session, sessions, params, *, cancel, session_current):
    # Never hold the conversation lock while waiting for the project snapshot.
    # A transport can detach while a pooled request is queued or in flight.
    with session["history_lock"]:
        key = session.get("session_key")
        project_id = bound_project(session)
        profile = session.get("profile_home")
    if (not key or params.get("expected_session_key", key) != key
            or params.get("project_id", project_id) != project_id):
        raise DFMError("dfm_session_mismatch", "会话或工程已变更，请刷新后重试。")
    home = Path(profile or get_hermes_home()).resolve()
    service = _SERVICES.get(home)
    result = {"status": "inactive", "project_id": project_id, "run_id": None}
    if not service or not project_id:
        if cancel:
            raise DFMError("dfm_run_stale", "当前工程没有可取消的测量。")
        return result

    def current(project):
        if not project.runs:
            return None, False, False, None
        run = project.runs[-1]
        blocked = run.status.value == "blocked" and (run.error or {}).get("code") == "concurrency_limit"
        starting = run.status.value == "queued" or (run.status.value == "running" and run.stage == "starting")
        # A detached scalar projection is enough to overlay the latest progress
        # after a reconnect, even when the tool event stream has stopped.
        summary = None
        if not cancel and isinstance(run, RunRecord) and (
                run.status in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)
                or run.runtime_id == service.jobs.runtime_id):
            summary = replace(run, artifacts=[], completed_fragment_refs=[], plan_snapshot=None)
        return run.run_id, blocked, starting, summary

    # Never queue status polls behind a project write. A user cancellation
    # still waits for the committed identity and checks it before acting.
    latest = service._store(project_id)._read_projection(current, blocking=cancel)
    if latest is None:
        return {**result, "status": "unconfirmed"}
    run_id, blocked, starting, summary = latest

    def check_binding():
        if (not session_current() or session.get("session_key") != key
                or session.get("profile_home") != profile or bound_project(session) != project_id):
            raise DFMError("dfm_session_mismatch", "会话或工程已变更，请刷新后重试。")

    if cancel:
        with session["history_lock"]:
            check_binding()
            if (not run_id or params.get("run_id") != run_id or params.get("project_id") != project_id
                    or active_dfm_project_id(key) != project_id):
                raise DFMError("dfm_run_stale", "运行已变更，请刷新原工程后重试。")
            status = service.jobs.cancel_measurement(project_id, run_id)
            if status in {"cancelling", "cancelled"}:
                session["_dfm_stopped"] = True
    elif not run_id:
        return result
    else:
        status = service.jobs.measurement_status(project_id, run_id)
        if status == "waiting_for_report":
            result["waiting_for_report"] = True
            status = "inactive"
        elif status == "inactive" and starting and (project_id, run_id) in service.jobs.active_measurement_ids():
            status = "unconfirmed"
        if blocked and status != "unconfirmed":
            status = 'blocked'
            blocker = _blocker(service, home, sessions)
            if blocker:
                result["blocker"] = blocker
        if summary is not None and status in {"measuring", "inactive"}:
            run = overlay_progress(service.workspace.project_dir(project_id), summary)
            result["progress"] = {
                "status": run.status.value, "stage": run.stage, "percent": run.progress_percent,
                "progress_detail": run.progress_detail if run.status in (RunStatus.RUNNING, RunStatus.REPORTING) else None,
                "run_created_at": run.created_at, "run_updated_at": run.updated_at,
            }
        with session["history_lock"]:
            check_binding()
    return {**result, "run_id": run_id, "status": status}
