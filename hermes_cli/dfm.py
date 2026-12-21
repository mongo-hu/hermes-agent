"""Operator-facing diagnostics for the built-in DFM capability."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from tools.dfm.analyzers.base import AnalyzerContext
from tools.dfm.analyzers.registry import build_default_registry
from tools.dfm.analyzers.step import dependency_statuses
from tools.dfm.config import DFMConfig, load_dfm_config
from tools.dfm.contracts import (
    DISCOVERY_SCHEMA_VERSION,
    OBJECTIVE_SCHEMA_VERSION,
)
from tools.dfm.errors import DFMError
from tools.dfm.project.workspace import DFMWorkspace
from tools.dfm.processes.registry import build_default_process_registry
from tools.dfm.workers import step_worker


def _html_report_diagnostics() -> dict:
    """Check the Agent Python used by the HTML editor's layout subprocess."""

    python_executable = sys.executable
    result = {
        "python_executable": python_executable,
        "playwright_installed": importlib.util.find_spec("playwright") is not None,
        "chromium_usable": False,
        "ready": False,
        "reason": "",
    }
    if not result["playwright_installed"]:
        result["reason"] = "Playwright is not installed in the Agent Python environment."
        return result

    # The renderer launches Playwright in a child process with sys.executable.
    # Probe that same boundary so this also works when doctor is invoked from
    # an asyncio-hosted Agent, where Playwright's sync API cannot run inline.
    script = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as playwright:\n"
        "    browser = playwright.chromium.launch(headless=True)\n"
        "    browser.close()\n"
    )
    try:
        completed = subprocess.run(
            [python_executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=(
                subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            ),
        )
    except subprocess.TimeoutExpired:
        result["reason"] = "Playwright Chromium launch timed out."
        return result
    except OSError as exc:
        result["reason"] = f"Could not launch the Agent Python: {exc}"
        return result

    if completed.returncode != 0:
        result["reason"] = (
            "Playwright could not launch Chromium. Run "
            "python -m playwright install chromium in the Agent Python environment."
        )
        result["error"] = completed.stderr.strip()[-1500:]
        return result

    result["chromium_usable"] = True
    result["ready"] = True
    return result


def build_parser(subparsers):
    parser = subparsers.add_parser("dfm", help="DFM capability diagnostics")
    actions = parser.add_subparsers(dest="dfm_action", required=True)
    doctor = actions.add_parser("doctor", help="Check DFM config, workspace, and analyzers")
    doctor.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    upgrade = actions.add_parser("upgrade-rules", help="检查或升级当前档案的 DFM 规则包")
    upgrade.add_argument("--check", action="store_true", help="只读核对版本和新报告运行条件")
    return parser


def collect_diagnostics() -> dict:
    try:
        config = load_dfm_config()
        config_report = {"valid": True, "values": {
            "runtime_python": config.runtime_python,
            "geometry_backend": config.geometry_backend,
            "geometry_analyzer_key": config.geometry_analyzer_key,
            "geometry_executable": config.geometry_executable,
            "geometry_timeout_seconds": config.geometry_timeout_seconds,
            "geometry_job_poll_interval_ms": config.geometry_job_poll_interval_ms,
            "geometry_session_lease_seconds": config.geometry_session_lease_seconds,
            "geometry_session_idle_timeout_seconds": (
                config.geometry_session_idle_timeout_seconds
            ),
            "geometry_session_max_processes": config.geometry_session_max_processes,
            "geometry_session_memory_budget_mb": (
                config.geometry_session_memory_budget_mb
            ),
            "max_concurrent_runs": config.max_concurrent_runs,
            "timeout_seconds": config.timeout_seconds,
            "max_file_size_mb": config.max_file_size_mb,
            "max_pages": config.max_pages,
        }}
    except DFMError as exc:
        config_report = {"valid": False, "error": exc.to_dict()["error"]}

    workspace = DFMWorkspace()
    writable = False
    write_error = None
    probe: Path | None = None
    try:
        workspace.root.mkdir(parents=True, exist_ok=True)
        probe = workspace.root / f".doctor-{uuid4().hex}.tmp"
        probe.write_text("ok", encoding="utf-8")
        writable = probe.read_text(encoding="utf-8") == "ok"
    except OSError as exc:
        write_error = type(exc).__name__
    finally:
        if probe is not None:
            probe.unlink(missing_ok=True)

    context = AnalyzerContext("doctor", workspace.root, None, [])
    effective_config = config if config_report["valid"] else DFMConfig()
    registry = build_default_registry(effective_config)
    capabilities = {key: registry.get(key).capability(context).to_dict() for key in registry.keys()}
    process_registry = build_default_process_registry()
    processes = {"supported": list(process_registry.keys())}
    for key in process_registry.keys():
        process_plan = process_registry.get(key).compile(context, {})
        processes[key] = {
            "adapter_version": process_plan.adapter_version,
            "scope_id": process_plan.scope_id,
            "scope_version": process_plan.scope_version,
        }
    step = registry.get("step")
    occt_cpp = registry.get("occt_cpp")
    dependencies = dependency_statuses(step.python_executable)
    html_report = _html_report_diagnostics()
    # Inventory probes can use defaults; configured readiness must be derived
    # only from a successfully validated runtime configuration.
    geometry_analyzer_key = config.geometry_analyzer_key if config_report["valid"] else None
    geometry_capability = capabilities[geometry_analyzer_key] if geometry_analyzer_key else {"status": "config_invalid"}
    geometry_details = (
        geometry_capability.get("details")
        if isinstance(geometry_capability.get("details"), dict)
        else {}
    )
    session_methods = geometry_details.get("methods")
    if not isinstance(session_methods, dict):
        session_methods = {}
    geometry_session = {
        "applicable": geometry_analyzer_key == "occt_cpp",
        "ready": (
            geometry_analyzer_key == "occt_cpp"
            and geometry_capability["status"] == "available"
        ),
        "contract_version": geometry_details.get("contract_version"),
        "schema_bundle_version": geometry_details.get("schema_bundle_version"),
        "transport": geometry_details.get("transport"),
        "methods": session_methods,
        "required_methods_available": all(
            session_methods.get(name) == "available"
            for name in (
                "snapshots.open",
                "snapshots.renew",
                "snapshots.close",
                "features.discover",
                "features.revise",
                "forming_scopes.analyze",
                "forming_scopes.revise",
                "snapshots.merge",
                "geometrics.compute",
                "jobs.status",
                "jobs.cancel",
            )
        ),
        "limits": geometry_details.get("limits", {}),
        "config": {
            "request_timeout_seconds": effective_config.geometry_timeout_seconds,
            "job_poll_interval_ms": effective_config.geometry_job_poll_interval_ms,
            "lease_seconds": effective_config.geometry_session_lease_seconds,
            "idle_timeout_seconds": (
                effective_config.geometry_session_idle_timeout_seconds
            ),
            "max_processes": effective_config.geometry_session_max_processes,
            "memory_budget_mb": effective_config.geometry_session_memory_budget_mb,
        },
        "recovery_policy": "reopen_replay_validate",
    }
    geometry_backend = {
        "backend_id": (config.geometry_backend if config_report["valid"] else
                       config_report["error"].get("details", {}).get("value")),
        "analyzer_key": geometry_analyzer_key,
        "status": geometry_capability["status"],
        "connected": geometry_capability["status"] == "available",
        "discovery_contract_version": DISCOVERY_SCHEMA_VERSION,
        "objective_contract_version": OBJECTIVE_SCHEMA_VERSION,
        "note": (
            config_report["error"]["message"] if not config_report["valid"] else
            "The external OCCT C++ CLI is experimental."
            if geometry_analyzer_key == "occt_cpp"
            else "The Agent-owned PythonOCC worker is a reference backend and is not production-certified."
        ),
    }
    return {
        "ok": bool(config_report["valid"] and writable),
        "config": config_report,
        "workspace": {"path": str(workspace.root), "writable": writable, "error": write_error},
        "capabilities": capabilities,
        "html_report": html_report,
        "runtime": {
            "worker_import_path": step_worker.__name__,
            "worker_version": step_worker.WORKER_VERSION,
            "python_executable": step.python_executable,
            "dependencies": dependencies,
            "step_available": capabilities["step"]["status"] == "available",
            "occt_executable": occt_cpp.executable,
            "occt_engine_version": geometry_details.get("engine_version"),
            "occt_available": capabilities["occt_cpp"]["status"] == "available",
        },
        "geometry_backend": geometry_backend,
        "geometry_session": geometry_session,
        # Kept for consumers of the previous doctor JSON contract.
        "production_backend": geometry_backend,
        "processes": processes,
        "note": "Diagnostics never install CAD, OCR, or system dependencies.",
    }


def dfm_command(args) -> int:
    if getattr(args, "dfm_action", None) == "upgrade-rules":
        from tools.dfm.rule_upgrade import upgrade_rules

        return upgrade_rules(check=args.check, diagnostics=_html_report_diagnostics)
    if getattr(args, "dfm_action", None) != "doctor":
        return 2
    report = collect_diagnostics()
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"DFM workspace: {report['workspace']['path']}")
        print(f"Workspace writable: {report['workspace']['writable']}")
        print(f"Config valid: {report['config']['valid']}")
        if not report["config"]["valid"]:
            error = report["config"]["error"]
            print(f"Config error: {error['message']} {json.dumps(error.get('details', {}), ensure_ascii=False)}")
        print(
            f"Internal PythonOCC worker: {report['runtime']['worker_import_path']} "
            f"({report['runtime']['worker_version']})"
        )
        for dependency, available in report["runtime"]["dependencies"].items():
            print(f"{dependency} available: {available}")
        print(
            "Internal PythonOCC capability available: "
            f"{report['runtime']['step_available']}"
        )
        print(
            "External OCCT C++ executable: "
            f"{report['runtime']['occt_executable'] or 'not found'} "
            f"({report['runtime']['occt_engine_version']}, experimental)"
        )
        print(
            "External OCCT C++ capability available: "
            f"{report['runtime']['occt_available']}"
        )
        print(f"HTML report Agent Python: {report['html_report']['python_executable']}")
        print(
            "HTML report Playwright installed: "
            f"{report['html_report']['playwright_installed']}"
        )
        print(
            "HTML report Chromium usable: "
            f"{report['html_report']['chromium_usable']}"
        )
        if not report["html_report"]["ready"]:
            print(f"HTML report reason: {report['html_report']['reason']}")
        print(
            "Configured geometry backend: "
            f"{report['geometry_backend']['backend_id']} "
            f"[{report['geometry_backend']['analyzer_key']}] "
            f"({report['geometry_backend']['status']})"
        )
        print(
            "Persistent geometry session ready: "
            f"{report['geometry_session']['ready']} "
            f"({report['geometry_session']['contract_version'] or 'not applicable'})"
        )
        print(f"Supported processes: {', '.join(report['processes']['supported'])}")
        for key in report["processes"]["supported"]:
            process = report["processes"][key]
            print(
                f"{key}: adapter={process['adapter_version']} "
                f"scope={process['scope_id']}@{process['scope_version']}"
            )
        for key, capability in report["capabilities"].items():
            print(f"{key}: {capability['status']} - {capability['reason']}")
    return 0 if report["ok"] else 1
