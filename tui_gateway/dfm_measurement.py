"""Desktop-only measurement controls. Never start or recover a job to inspect it."""

from pathlib import Path

from hermes_constants import get_hermes_home
from tools.dfm.errors import DFMError
from tools.dfm.service import _SERVICES
from tools.dfm_tool import active_dfm_project_id
from tui_gateway.dfm_continuation import bound_project


def _home(session):
    return Path(session.get("profile_home") or get_hermes_home()).resolve()


def _blocker(service, home, sessions):
    active = service.jobs.active_run_ids()
    if len(active) != 1:
        return None
    project_id, run_id = active[0]
    name = service._store(project_id)._read_projection(lambda project: project.name, blocking=False) or project_id
    owner = next((s["session_key"] for s in sessions.values()
                  if s.get("source") == "desktop" and s.get("session_key")
                  and _home(s) == home and active_dfm_project_id(s["session_key"]) == project_id), None)
    return {"project_id": project_id, "name": name, "run_id": run_id,
            "session_key": owner, "measuring": service.jobs.measurement_status(project_id, run_id) == "measuring"}


def measurement(session, sessions, params, *, cancel):
    key = session.get("session_key")
    project_id = bound_project(session)
    if (not key or params.get("expected_session_key", key) != key
            or params.get("project_id", project_id) != project_id):
        raise DFMError("dfm_session_mismatch", "会话或工程已变更，请刷新后重试。")
    home = _home(session)
    service = _SERVICES.get(home)
    result = {"status": "inactive", "project_id": project_id, "run_id": None}
    if not service or not project_id:
        if cancel:
            raise DFMError("dfm_run_stale", "当前工程没有可取消的测量。")
        return result

    def current(project):
        if not project.runs:
            return None, False, False
        run = project.runs[-1]
        blocked = run.status.value == "blocked" and (run.error or {}).get("code") == "concurrency_limit"
        starting = run.status.value == "queued" or (run.status.value == "running" and run.stage == "starting")
        return run.run_id, blocked, starting

    # Never queue status polls behind a project write. A user cancellation
    # still waits for the committed identity and checks it before acting.
    latest = service._store(project_id)._read_projection(current, blocking=cancel)
    if latest is None:
        return {**result, "status": "unconfirmed"}
    run_id, blocked, starting = latest
    if cancel:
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
        if status == "inactive" and starting and (project_id, run_id) in service.jobs.active_run_ids():
            status = "unconfirmed"
        if blocked and status != "unconfirmed":
            status = 'blocked'
            blocker = _blocker(service, home, sessions)
            if blocker:
                result["blocker"] = blocker
    return {**result, "run_id": run_id, "status": status}
