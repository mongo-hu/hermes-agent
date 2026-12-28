"""Read an audited, run-owned HTML candidate. Never publish it as a final report."""

from pathlib import Path
import re

from hermes_constants import get_hermes_home
from tools.dfm.errors import DFMError
from tools.dfm.service import _SERVICES
from tui_gateway.dfm_continuation import bound_project


def report_preview(session, params, *, session_current, retry):
    with session["history_lock"]:
        key = session.get("session_key")
        project = bound_project(session)
        profile = session.get("profile_home")

    def check_session():
        with session["history_lock"]:
            if (not key or not project or params.get("expected_session_key", key) != key
                    or params.get("project_id") != project or not session_current()
                    or session.get("session_key") != key or session.get("profile_home") != profile
                    or bound_project(session) != project):
                raise DFMError("dfm_session_mismatch", "请返回原工程查看报告。")

    check_session()
    service = _SERVICES.get(Path(profile or get_hermes_home()).resolve())
    requested = params.get("run_id")
    if requested is not None and (not isinstance(requested, str) or not requested.strip()):
        raise DFMError("dfm_run_stale", "请指定要打开的分析。")
    generation = params.get("generation")
    if retry and (not requested or not isinstance(generation, str)
                  or not re.fullmatch("[0-9a-f]{32}", generation)):
        raise DFMError("dfm_run_stale", "请刷新报告后重试。")
    if not service:
        if retry:
            raise DFMError("dfm_run_stale", "请重新打开工程后再试。")
        return {"project_id": project, "run_id": requested, "preview": None}

    def current():
        # Never hold the session lock while waiting on a project or file digest.
        def summary(p):
            if not p.runs:
                return None, None, False
            identity = requested if requested is not None else p.runs[-1].run_id
            matches = [item for item in p.runs if item.run_id == identity]
            if len(matches) != 1:
                raise DFMError("dfm_run_stale", "未找到唯一对应的分析，请刷新报告。")
            run = matches[0]
            known = params.get("known_generation")
            registered = False
            if (run.status.value == "succeeded" and isinstance(known, str)
                    and re.fullmatch("[0-9a-f]{32}", known)):
                path = f"runs/{run.run_id}/artifacts/report_candidates/{known}/report.html"
                registered = any(
                    r.kind == "report_html" and r.relative_path == path and r.run_id == run.run_id
                    and r.sha256 and r.sha256 == params.get("known_sha256") for r in run.artifacts
                )
            return run.run_id, run.status.value, registered

        return service._store(project)._read_projection(summary)

    run_id, status, registered = current()
    if (requested and requested != run_id) or (retry and not run_id):
        raise DFMError("dfm_run_stale", "工程已开始另一次分析，请刷新报告。")
    result = {"project_id": project, "run_id": run_id, "preview": None,
              "run_status": status, "registered": registered}
    if status not in ("reporting", "failed"):
        if retry:
            raise DFMError("dfm_run_stale", "本次运行无法重试导出。")
        check_session()
        return result

    check_session()
    if retry:
        # The service atomically checks the generation, source, cancellation
        # and retry budget. Never trust a path in a desktop request.
        service.retry_report_preview(project, run_id, generation)
        check_session()
        _, status, registered = current()
        result.update(run_status=status, registered=registered)

    info = service.report_preview(project, run_id, verify=False)
    if not info:
        check_session()
        return result
    # A status-only response carries no file capability. Verify every first
    # open and explicit reload. Normal polls transfer neither HTML nor paths.
    known = (params.get("known_generation") == info.get("generation")
             and params.get("known_sha256") == info.get("html_sha256"))
    if not known:
        info = service.report_preview(project, run_id)
        if not info:
            check_session()
            return result
    check_session()
    if (info.get("run_id") != run_id or current()[0] != run_id
            or info.get("kind") not in ("fact", "ai")
            or info.get("state") not in ("generating", "failed", "ready")
            or not re.fullmatch("[0-9a-f]{32}", str(info.get("generation") or ""))
            or not re.fullmatch("[0-9a-f]{64}", str(info.get("html_sha256") or ""))):
        raise DFMError("dfm_run_stale", "报告状态已变化，请刷新。")
    row = {k: info[k] for k in ("generation", "kind", "state", "html_sha256")}
    row["retryable"] = info.get("retryable") is True and row["state"] == "failed"
    if not known:
        root = service.workspace.project_dir(project).resolve()
        expected = root / "runs" / run_id / "artifacts" / "report_candidates" / row["generation"] / "report.html"
        supplied = Path(info["html_path"])
        if (not supplied.is_absolute() or not supplied.is_file()
                or supplied.resolve() != expected or not expected.is_relative_to(root)):
            raise DFMError("report_candidate_invalid", "报告文件未通过检查，请重新打开工程。")
        row["html_path"] = str(expected)
    check_session()
    result["preview"] = row
    return result
