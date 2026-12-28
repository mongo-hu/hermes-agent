"""Thin Hermes registration adapter for the built-in DFM capability."""

import json
import threading
from collections import Counter

from tools.dfm.errors import DFMError
from tools.dfm.service import get_dfm_service
from tools.registry import registry


_session_projects: dict[str, str] = {}
_session_projects_lock = threading.RLock()
_TOOL_PREVIEW_LIMIT = 50
_ACTIVE_RUN_STATUSES = {"queued", "running", "reporting"}

_FACE_REFERENCE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "kind": {"type": "string", "const": "face"},
        "index": {"type": "integer", "minimum": 1},
        "input_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "topology_snapshot_id": {"type": "string", "minLength": 1},
        "entity_id": {"type": "string", "minLength": 1},
    },
    "required": ["kind", "index", "input_sha256", "topology_snapshot_id", "entity_id"],
}
_FACE_REFERENCES_SCHEMA = {"type": "array", "items": _FACE_REFERENCE_SCHEMA}
_DRAW_DIRECTION_SCHEMA = {
    "type": ["array", "null"], "minItems": 3, "maxItems": 3,
    "items": {"type": "number"},
}
_FORMING_SCOPE_PROPERTIES = {
    "forming_scope_id": {"type": "string", "minLength": 1},
    "kind": {"type": "string", "enum": ["main_forming", "undercut", "local_forming"]},
    "mode": {"type": "string", "enum": ["main", "local"]},
    "mechanism_kind": {"type": "string", "enum": ["none", "slider", "lifter", "undetermined"]},
    "draw_direction": _DRAW_DIRECTION_SCHEMA,
    "coordinate_system": {"type": "string", "const": "model"},
    "direction_source": {"type": ["string", "null"], "enum": ["user_confirmed", "inferred", None]},
    "geometry_refs": {**_FACE_REFERENCES_SCHEMA,
                      "description": "Selected forming surfaces, distinct from main-direction undercut surfaces."},
    "undercut_geometry_refs": {**_FACE_REFERENCES_SCHEMA,
                               "description": "Surfaces identified as undercut along the confirmed main direction."},
    "candidate_solutions": {
        "type": "array",
        "description": "Alternative proposals; only the selected proposal becomes active.",
        "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "mechanism_kind": {"type": "string", "enum": ["slider", "lifter", "undetermined"]},
                "geometry_refs": _FACE_REFERENCES_SCHEMA,
                "draw_direction": _DRAW_DIRECTION_SCHEMA,
                "coordinate_system": {"type": "string", "const": "model"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "evidence": {"type": "object"},
            },
            "required": ["mechanism_kind", "geometry_refs", "draw_direction"],
        },
    },
    "supersedes_scope_ids": {"type": "array", "uniqueItems": True, "items": {"type": "string"}},
}



def _project_status_summary(result: dict) -> dict:
    project = result["project"]
    snapshots = project.get("discovery_snapshots", [])
    inputs = project.get("inputs", [])
    facts = project.get("facts", [])
    plans = project.get("plans", [])
    runs = project.get("runs", [])
    forming_scopes = project.get("forming_scopes", [])
    review_groups = project.get("review_groups", [])
    return {
        "ok": True,
        "project_id": project["project_id"],
        "project": {
            key: project[key]
            for key in ("project_id", "name", "process", "input_mode", "revision")
            if key in project
        } | {
            "inputs": [
                {key: item[key] for key in ("input_id", "kind", "source_name", "sha256") if key in item}
                for item in inputs[-_TOOL_PREVIEW_LIMIT:]
            ],
            "input_count": len(inputs),
            "inputs_omitted": max(0, len(inputs) - _TOOL_PREVIEW_LIMIT),
            "facts": [
                {key: item[key] for key in ("name", "value", "status") if key in item}
                for item in facts[-_TOOL_PREVIEW_LIMIT:]
            ],
            "fact_count": len(facts),
            "facts_omitted": max(0, len(facts) - _TOOL_PREVIEW_LIMIT),
            "open_clarifications": project.get("open_clarifications", []),
            "discovery_snapshot_id": snapshots[-1]["snapshot_id"] if snapshots else None,
            "forming_scopes": [
                {
                    key: item[key]
                    for key in (
                        "forming_scope_id",
                        "kind",
                        "mode",
                        "mechanism_kind",
                        "draw_direction",
                        "direction_source",
                        "status",
                        "snapshot_id",
                    )
                    if key in item
                }
                for item in forming_scopes[-_TOOL_PREVIEW_LIMIT:]
            ],
            "forming_scope_count": len(forming_scopes),
            "review_groups": [
                {
                    key: item[key]
                    for key in (
                        "review_group_id",
                        "kind",
                        "status",
                        "snapshot_id",
                    )
                    if key in item
                }
                for item in review_groups[-_TOOL_PREVIEW_LIMIT:]
            ],
            "review_group_count": len(review_groups),
            "plan_count": len(plans),
            "latest_plan": next(
                (
                    {key: item[key] for key in ("plan_id", "phase", "status") if key in item}
                    for item in reversed(plans)
                ),
                None,
            ),
            "run_count": len(runs),
            "finding_count": len(project.get("findings", [])),
            "artifact_count": len(project.get("artifacts", [])),
            "latest_run": next(
                (
                    {key: item[key] for key in ("run_id", "status", "plan_id") if key in item}
                    for item in reversed(runs)
                ),
                None,
            ),
        },
        "ontology": result.get("ontology"),
        "capabilities": {
            key: {field: item[field] for field in ("status", "reason", "error_code") if field in item}
            for key, item in result.get("capabilities", {}).items()
        },
        "process_capabilities": {
            key: {field: item[field] for field in ("status", "reason", "error_code") if field in item}
            for key, item in result.get("process_capabilities", {}).items()
        },
    }


def _discovery_tool_summary(result: dict) -> dict:
    """Expose discovery coverage without repeating persisted geometry details."""

    hidden_features = {
        item["feature_id"]
        for item in result["features"]
        if item.get("kind") == "ordinary_part" and item.get("feature_id")
    }
    hidden_regions = {
        region_id
        for item in result["features"]
        if item.get("kind") == "ordinary_part"
        for region_id in item.get("region_refs", [])
    }
    features = [
        item for item in result["features"] if item.get("kind") != "ordinary_part"
    ]
    regions = [
        item
        for item in result["regions"]
        if item.get("region_id") not in hidden_regions
        and not hidden_features.intersection(item.get("feature_refs", []))
    ]
    snapshot = result["snapshot"]
    plan = result["plan"]
    capability = result["capability"]
    summary = {
        "ok": True,
        "project_id": result["project_id"],
        "status": result.get("status", "completed"),
        "phase": "discovery",
        "plan": {
            key: plan[key]
            for key in ("plan_id", "status", "phase", "scope_id", "scope_version")
            if key in plan
        },
        "snapshot": {
            key: snapshot[key]
            for key in ("snapshot_id", "status", "content_sha256", "provider_versions")
            if key in snapshot
        },
        "feature_count": len(features),
        "feature_counts": dict(Counter(item["kind"] for item in features)),
        "features": [
            {key: item[key] for key in ("feature_id", "kind", "status") if key in item}
            for item in features[:_TOOL_PREVIEW_LIMIT]
        ],
        "features_omitted": max(0, len(features) - _TOOL_PREVIEW_LIMIT),
        "region_count": len(regions),
        "region_counts": dict(
            Counter(item.get("role") or item.get("semantic_label") or "unknown" for item in regions)
        ),
        "regions": [
            {key: item[key] for key in ("region_id", "role", "semantic_label") if key in item}
            for item in regions[:_TOOL_PREVIEW_LIMIT]
        ],
        "regions_omitted": max(0, len(regions) - _TOOL_PREVIEW_LIMIT),
        "observation_status_counts": dict(
            Counter(item["status"] for item in result["observations"])
        ),
        "fusion_link_status_counts": dict(
            Counter(item["status"] for item in result["fusion_links"])
        ),
        "capability": {
            key: capability[key] for key in ("status", "providers") if key in capability
        },
        "drawing_discovery": {
            "status": result["drawing_discovery"].get("status")
        },
        "open_clarifications": result["open_clarifications"],
        "next_action": result.get("next_action")
        or ("clarify" if result["open_clarifications"] else "plan"),
    }
    if result.get("status") == "discovery_review_required":
        summary.update(
            {
                "requires_user_response": True,
                "revision": result.get("revision"),
                "viewer_manifest": result.get("viewer_manifest"),
            }
        )
    return summary


def _plan_tool_summary(result: dict) -> dict:
    plan = result["plan"]
    bindings = plan["rule_bindings"]
    check_ids = sorted({item["check_id"] for item in bindings})
    rule_ids = sorted({item["rule_id"] for item in bindings})
    capability = result["capability"]
    summary = {
        "ok": True,
        "project_id": result["project_id"],
        "plan": {
            key: plan[key]
            for key in (
                "plan_id", "phase", "status", "process", "scope_id", "scope_version",
                "ontology_snapshot_id", "discovery_snapshot_refs", "analyzer_keys",
                "input_hashes",
            )
            if key in plan
        } | {
            "operation_count": len(plan.get("operations", [])),
            "plan_fragment_count": len(plan.get("plan_fragments", [])),
            "rule_binding_count": len(bindings),
            "check_ids": check_ids[:_TOOL_PREVIEW_LIMIT],
            "check_ids_omitted": max(0, len(check_ids) - _TOOL_PREVIEW_LIMIT),
            "rule_ids": rule_ids[:_TOOL_PREVIEW_LIMIT],
            "rule_ids_omitted": max(0, len(rule_ids) - _TOOL_PREVIEW_LIMIT),
        },
        "capability": {
            key: capability[key]
            for key in ("analyzer_key", "status", "reason", "error_code")
            if key in capability
        },
        "next_action": (
            "start"
            if plan["status"] == "ready" and capability["status"] == "available"
            else "stop"
        ),
    }
    # Retain service control state independently of the compact plan data.
    # waiting_input is resumable, not a terminal "stop" result.
    pending = plan.get("pending_inputs", [])
    if result.get("status") == "needs_attention" and not pending:
        summary.update({
            "status": "needs_attention", "requires_user_response": False,
            "next_action": "review_context", "next_call": None,
            "continuation_required": False,
            "wait_details": result.get("wait_details", {}),
        })
    elif plan["status"] == "waiting_input":
        summary.update({
            "status": result.get("status", "clarification_required" if pending else "discovery_review_required"),
            "phase": "analysis", "requires_user_response": True,
            "open_clarification_count": len(pending),
            "next_action": "clarify" if pending else "review_forming_scopes",
            "next_call": ({"tool": "clarify", "arguments": {
                "dfm_project_id": result["project_id"],
                "dfm_fact_name": pending[0]["clarification_id"].removeprefix("clarification_"),
            }} if pending else None),
            "continuation_required": bool(pending),
        })
    elif summary["next_action"] == "start":
        summary.update({"next_call": {"tool": "dfm_analysis", "arguments": {
            "action": "start", "project_id": result["project_id"], "plan_id": plan["plan_id"],
        }}, "continuation_required": True})
    return summary


def _run_tool_summary(result: dict, action: str) -> dict:
    run = result["run"]
    status = run["status"]
    if status == "succeeded":
        next_action = "complete" if action == "result" else "result"
    elif status in {"failed", "blocked", "cancelled"}:
        next_action = "complete"
    elif run.get("stage") == "needs_attention":
        next_action = "review_context"
    elif run.get("analyzer_key") in {"occt_cpp", "step"} and run.get("stage") != "report_finalizing":
        next_action = "report_context"
    else:
        next_action = "status"
    return {
        "ok": True,
        "project_id": result["project_id"],
        "run": {
            key: run[key]
            for key in (
                "run_id", "plan_id", "analyzer_key", "status", "stage",
                "progress_percent", "error", "wait_details",
            )
            if key in run
        } | {
            "artifacts": [
                {key: item[key] for key in ("artifact_id", "kind", "path") if key in item}
                for item in run.get("artifacts", [])
            ],
            "diagnostics": run.get("diagnostics", {}),
        },
        "next_action": next_action,
        **({"wait_seconds": 180, "report_view": "overview"} if next_action == "report_context" else {}),
    }


def active_dfm_project_id(session_id: str | None) -> str | None:
    """Return the project used by this conversation's DFM tool calls."""
    if not session_id:
        return None
    with _session_projects_lock:
        return _session_projects.get(session_id)


def release_dfm_session_reference(session_id: str | None) -> None:
    """Release live geometry ownership while preserving the chat/project binding."""

    if not session_id:
        return
    with _session_projects_lock:
        project_id = _session_projects.get(session_id)
    if not project_id:
        return
    service = get_dfm_service()
    pool = getattr(service, "geometry_sessions", None)
    if pool is not None:
        pool.release_project(project_id, session_id)


def _bind_dfm_session_project(service, session_id: str, project_id: str) -> None:
    with _session_projects_lock:
        previous_project_id = _session_projects.get(session_id)
        _session_projects[session_id] = project_id
    pool = getattr(service, "geometry_sessions", None)
    if pool is None:
        return
    if previous_project_id and previous_project_id != project_id:
        pool.release_project(previous_project_id, session_id)
    pool.retain_project(project_id, session_id)


def _active_session_run(service, session_id: object) -> tuple[str, dict] | None:
    """Return the current session's unfinished run, if one still exists.

    This is a tool-boundary workflow lock, not project deduplication. A new
    project is valid after the previous run reaches a terminal state, and a
    separate desktop conversation has its own session binding.
    """

    if not isinstance(session_id, str):
        return None
    with _session_projects_lock:
        project_id = _session_projects.get(session_id)
    if not project_id:
        return None
    try:
        status = service.project("status", project_id=project_id)
    except DFMError:
        # The in-memory binding can outlive a deleted test/development
        # workspace. Do not prevent a legitimate replacement project.
        release_dfm_session_reference(session_id)
        with _session_projects_lock:
            _session_projects.pop(session_id, None)
        return None
    project = status.get("project", {}) if isinstance(status, dict) else {}
    runs = project.get("runs", []) if isinstance(project, dict) else []
    return next(
        (
            (project_id, run)
            for run in reversed(runs)
            if isinstance(run, dict) and run.get("status") in _ACTIVE_RUN_STATUSES
        ),
        None,
    )


def _call(kind: str, args: dict, **context) -> str:
    try:
        if kind == "project" and args.get("action") == "confirm_fact":
            raise DFMError(
                "user_action_required",
                "Use the interactive DFM clarification flow; only its user response can confirm a DFM fact.",
            )
        if kind == "analysis" and args.get("action") == "cancel":
            raise DFMError(
                "user_action_required",
                "DFM cancellation is reserved for an explicit user-interface action; the Agent cannot cancel a run.",
            )
        service = get_dfm_service()
        session_id = context.get("session_id")
        if kind == "project" and args.get("action") == "create":
            active = _active_session_run(service, session_id)
            if active is not None:
                project_id, run = active
                analyzer_key = run.get("analyzer_key")
                next_action = (
                    "report_context"
                    if analyzer_key in {"occt_cpp", "step"}
                    else "status"
                )
                raise DFMError(
                    "dfm_run_active",
                    "This conversation already has an unfinished DFM run. "
                    "Continue that exact run; do not create another project, "
                    "add the input again, or restart clarification.",
                    {
                        "project_id": project_id,
                        "run_id": run.get("run_id"),
                        "status": run.get("status"),
                        "next_action": next_action,
                        **({"wait_seconds": 180, "report_view": "overview"} if next_action == "report_context" else {}),
                    },
                )
        params = {key: value for key, value in args.items() if key != "action"}
        if kind == "analysis" and args.get("action") == "report_context":
            params.pop("report_view", None)  # Projection only, never persisted in the Run.
        if kind == "project" and args.get("action") == "add_input":
            from tools.terminal_tool import resolve_task_overrides

            working_dir = resolve_task_overrides(context.get("task_id")).get("cwd")
            if working_dir:
                params["working_dir"] = working_dir
        if kind == "analysis" and args.get("action") == "discover" and session_id:
            params["_interactive_discovery"] = True
        if kind == "analysis" and args.get("action") in {"start", "report_context", "render_html"}:
            params["_tool_progress_callback"] = context.get("tool_progress_callback")
            params["_tool_call_id"] = context.get("tool_call_id")
        if kind == "analysis" and args.get("action") == "review_context":
            result = service.review_state(
                params.get("project_id", ""), cursor=params.get("review_cursor"),
                status=params.get("review_status", "pending_review"), group_ids=params.get("review_group_ids"),
            )
        else:
            result = (
                service.project(args.get("action", ""), **params)
                if kind == "project"
                else service.analysis(args.get("action", ""), **params)
            )
        project_id = (
            result.get("project_id") or args.get("project_id")
            if isinstance(result, dict) and result.get("ok") is True else None
        )
        if isinstance(session_id, str) and isinstance(project_id, str):
            _bind_dfm_session_project(service, session_id, project_id)
        if kind == "project" and args.get("action") == "status" and isinstance(result, dict) and "project" in result:
            result = _project_status_summary(result)
        if kind == "analysis" and isinstance(result, dict):
            from tools.dfm.project.review_barrier import EDIT_ACTIONS

            action = args.get("action")
            if action in EDIT_ACTIONS or action == "prepare_review":
                result = {
                    **service.review_state(project_id),
                    "operation": {"action": action, "status": "succeeded", "unchanged": bool(result.get("unchanged"))},
                    **({"viewer_manifest": result["viewer_manifest"]} if result.get("viewer_manifest") else {}),
                }
            elif action == "discover" and "snapshot" in result:
                result = _discovery_tool_summary(result)
            elif action == "report_context":
                from tools.dfm.reporting.html.editor_context import report_editor_context
                result = report_editor_context(
                    result, cursor=args.get("report_cursor"), overview=args.get("report_view") == "overview",
                )
            elif action == "plan" and "plan" in result:
                result = _plan_tool_summary(result)
            elif action in {"start", "status", "result"} and "run" in result:
                result = _run_tool_summary(result, action)
        return json.dumps(result, ensure_ascii=False)
    except DFMError as exc:
        return json.dumps(exc.to_dict(), ensure_ascii=False)


DFM_PROJECT_SCHEMA = {
    "name": "dfm_project",
    "description": "Manage durable DFM projects and the installed workspace ontology. Use sync_ontology only when the user asks. Create projects without inferring a process. A conversation may have only one unfinished DFM run: create is rejected with dfm_run_active while that run is queued, running, or reporting; continue the exact project_id/run_id and next_action from the error instead of recreating the project, adding the input again, or restarting clarification. Every open DFM clarification must be answered through the interactive DFM clarification flow with dfm_project_id and dfm_fact_name; it fetches all published options and confirms the user's answer atomically. The Agent cannot call confirm_fact directly. Register STEP, Parasolid x_t, or drawing inputs. Status returns a bounded project summary; do not use it to poll an active analysis run. Never infer engineering facts from geometry.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "create",
                    "add_input",
                    "status",
                    "list",
                    "ontology_status",
                    "sync_ontology",
                ],
            },
            "project_id": {"type": "string"},
            "name": {"type": "string"},
            "path": {
                "type": "string",
                "description": "Local path or Desktop @file: reference",
            },
            "idempotency_key": {"type": "string"},
        },
        "required": ["action"],
    },
}

DFM_ANALYSIS_SCHEMA = {
    "name": "dfm_analysis",
    "description": "Run the DFM workflow. The OCCT path uses persistent dfm.geometry/v2 sessions: calculation uses snapshot_id + feature_id + geometric_ids + context, never Region, face_indices, private operation/calculator/metric/quantity routing or per-G task IDs. Confirm the main draw direction before discover; discovery orchestrates supported structures and main-direction scopes together. Use review_context as the authoritative committed state: it returns exact counts, confirmed MAIN status, pageable group rows and next_call. Never read project_manifest.json directly; it is an internal checkpoint that omits newer journal commits. Follow next_call after a user confirmation; do not reconfirm groups already confirmed. Use explicit review_group_ids for local groups; confirmation without IDs confirms ordinary structures only. Discovery is one business phase; local structures keep their existing Feature IDs. Save incomplete local proposals with stage_forming_direction, then confirm each complete proposal as one forming_scope group with confirm_discovery or revise_forming_scopes; confirmation never requires another discovery round. Unknown mechanism or direction remains pending and must not block unrelated ready calculations. Editing geometry requires the current revision; use update_feature_geometry, update_forming_scope_geometry or restructure_forming_scopes. Follow next_action and exact feature_counts. Already-started runs resume automatically when their review/input dependencies change; do not recreate projects or restart analysis while waiting. Use analyze_forming_scope only for an explicit additional direction analysis, not as a mandatory repeat after discover. report_context may remain ready=false until analysis finishes. render_html validates issue IDs and runs asynchronously. Drawing OCR is deterministic; use drawing_context/submit_observations then fusion_context/submit_fusion_links. Unavailable or incomplete results are never passing.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "discover",
                    "drawing_context",
                    "submit_observations",
                    "fusion_context",
                    "submit_fusion_links",
                    "update_feature_geometry",
                    "update_forming_scope_geometry",
                    "restructure_forming_scopes",
                    "revise_annotations",
                    "confirm_discovery",
                    "review_context",
                    "analyze_forming_scope",
                    "stage_forming_direction",
                    "revise_forming_scopes",
                    "plan",
                    "start",
                    "status",
                    "report_context",
                    "result",
                    "render_html",
                    "context",
                ],
            },
            "project_id": {"type": "string"},
            "plan_id": {
                "type": "string",
                "description": "Plan ID returned by action=plan. Required when action=start; always pass that exact ID and never infer a different plan.",
            },
            "report_display_name": {
                "type": "string",
                "description": "For action=plan: human-readable part name for the report cover, distinct from the input filename. The service measures it before creating the plan. If rejected, ask the user to adjust it and retry plan; never truncate or substitute an overlong user name. Omitted names use a neutral report label.",
            },
            "run_id": {
                "type": "string",
                "description": "Run ID returned by start. Always pass it to status or result; if omitted, the service can infer it only when unambiguous.",
            },
            "wait_seconds": {
                "type": "number",
                "minimum": 0,
                "maximum": 180,
                "description": "For action=report_context, wait up to this many seconds for deterministic analysis to reach report editing. If context_records are returned, follow next_call until context_complete; never use terminal/read-file to obtain them.",
            },
            "report_view": {
                "type": "string", "enum": ["overview"],
                "description": "Use overview on the first report_context request. If interpretation_overview is present, write v2 paragraphs directly or use detail_call for complete records. Omit for full pagination.",
            },
            "report_cursor": {
                "type": "string",
                "description": "For report_context only: use the exact report_page.next_cursor through next_call. For paginated responses read all context_records before render_html. Combine required_issue_ids for v1 only. Never read files to bypass pagination.",
            },
            "input_id": {
                "type": "string",
                "description": "Drawing input identity returned by discover/drawing_context.",
            },
            "page": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional drawing page filter for bounded OCR context.",
            },
            "expected_revision": {
                "type": "integer",
                "minimum": 0,
                "description": "Manifest revision returned by drawing_context or fusion_context; required by semantic submissions.",
            },
            "expected_snapshot_id": {
                "type": "string",
                "minLength": 1,
                "description": "Hermes snapshot_id from review_context. Supply with revision for review confirmation or geometry edits so unrelated run progress does not block the write; changed geometry is still rejected.",
            },
            "review_cursor": {
                "type": "string",
                "description": "For review_context only: next_cursor from review_page. A changed revision requires restarting without a cursor.",
            },
            "review_status": {
                "type": "string", "enum": ["pending_review", "confirmed", "all"],
                "description": "For review_context only; defaults to pending_review. Exact counts cover all groups; rows are paged. review_group_ids selects up to eight current groups regardless of status.",
            },
            "review_group_ids": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
                "description": "Optional independently submitted review groups returned by Discovery or forming-scope analysis.",
            },
            "observations": {
                "type": "array",
                "maxItems": 200,
                "description": "Agent-interpreted explicit drawing facts. The service creates IDs and status.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "kind": {
                            "type": "string",
                            "pattern": "^[a-z][a-z0-9_.-]{0,99}$",
                        },
                        "value": {},
                        "unit": {"type": ["string", "null"]},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        "source_fragment_refs": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 20,
                            "uniqueItems": True,
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["kind", "value", "confidence", "source_fragment_refs"],
                },
            },
            "fusion_links": {
                "type": "array",
                "maxItems": 200,
                "description": "Agent semantic target proposals. The service derives IDs/status and validates geometry relationships.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "observation_refs": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 1,
                            "uniqueItems": True,
                            "items": {"type": "string"},
                        },
                        "feature_refs": {
                            "type": "array",
                            "uniqueItems": True,
                            "items": {"type": "string"},
                        },
                        "region_refs": {
                            "type": "array",
                            "uniqueItems": True,
                            "items": {"type": "string"},
                        },
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        "rationale": {"type": "string", "maxLength": 1000},
                    },
                    "required": [
                        "observation_refs",
                        "feature_refs",
                        "region_refs",
                        "confidence",
                    ],
                },
            },
            "check_id": {
                "type": "string",
                "description": "Stable Check identity required when action=context, keeping the ontology/rule response bounded.",
            },
            "feature_id": {
                "type": "string",
                "minLength": 1,
                "description": "Worker feature identity returned by Discovery.",
            },
            "geometry_refs": {
                **_FACE_REFERENCES_SCHEMA,
                "description": "Complete face selection for feature or scope editing; empty is allowed for one scope face collection if the other remains populated.",
            },
            "face_role": {
                "type": "string", "enum": ["forming", "undercut"],
                "description": "For update_forming_scope_geometry: edit forming surfaces or main-direction undercut surfaces.",
            },
            "forming_scope_id": {
                "type": "string",
                "minLength": 1,
                "description": "Snapshot-local direction scope, for example MAIN_POS or SIDE_01.",
            },
            "scope_mode": {
                "type": "string",
                "enum": ["main", "local"],
            },
            "draw_direction": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {"type": "number"},
                "description": "User-confirmed part exit direction in model coordinates.",
            },
            "annotations": {
                "type": "array",
                "description": "Surface attribute patches for revise_annotations. New records require annotation_id, kind, value and complete geometry_refs; existing records may change value or selected geometry. Attribute confirmation is separate.",
                "items": {"type": "object", "properties": {
                    "annotation_id": {"type": "string"},
                    "kind": {"type": "string", "enum": ["appearance", "mold_side", "forming_side", "parting_boundary"]},
                    "value": {"type": "string"}, "geometry_refs": {"type": "array", "items": {"type": "object"}},
                    "properties": {"type": "object"}}, "required": ["annotation_id"], "additionalProperties": False}
            },
            "retire_annotation_ids": {"type": "array", "items": {"type": "string"},
                "description": "Active annotation IDs to retire through revise_annotations."},
            "forming_scope": {
                "type": "object", "additionalProperties": False,
                "description": "Partial local proposal for stage_forming_direction. Existing values are preserved when omitted; null direction explicitly clears it. Saving a draft does not confirm it.",
                "properties": {key: _FORMING_SCOPE_PROPERTIES[key] for key in (
                    "forming_scope_id", "mechanism_kind", "draw_direction", "geometry_refs"
                )},
                "required": ["forming_scope_id"],
            },
            "forming_scopes": {
                "type": "array",
                "description": "Whole proposals for revise_forming_scopes, or candidate ranges for restructure_forming_scopes. Confirmation needs a known mechanism, nonempty forming surfaces and a user-confirmed direction. Drafts may retain only undercut surfaces and unknown direction.",
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": _FORMING_SCOPE_PROPERTIES,
                    "required": ["kind", "mode"],
                },
            },
            "retire_scope_ids": {"type": "array", "uniqueItems": True, "items": {"type": "string"},
                                 "description": "Existing local scopes explicitly retired by restructure_forming_scopes; never MAIN."},
            "base_plan_id": {
                "type": "string",
                "description": "Invalidated plan to rebuild with only affected operations.",
            },
            "analyzer_key": {
                "type": "string",
                "enum": [
                    "occt_cpp_external",
                    "pythonocc_internal",
                    "parasolid",
                    "drawing",
                    "fusion",
                ],
                "description": "Geometry execution path. Use occt_cpp_external for dfm-geometry.exe or pythonocc_internal for the Agent-owned PythonOCC worker.",
            },
            "idempotency_key": {"type": "string"},
            "llm_content": {
                "type": "object",
                "additionalProperties": False,
                "description": "Current-Agent final editorial report for action=render_html. Summarize, organize, and localize persisted drawing observations when present plus deterministic report facts into the user's language; preserve IDs, codes, numbers, operators, units, and versions exactly. Do not reinterpret OCR, invent engineering facts, claim unevaluated checks passed, or mechanically copy raw Runtime prose as the final report.",
                "properties": {
                    "schema_version": {
                        "type": "string",
                        "const": "dfm-html-llm/v1",
                    },
                    "part": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "general_tolerance": {"type": ["string", "null"]},
                            "technical_note": {"type": ["string", "null"]},
                        },
                        "required": [
                            "name",
                            "general_tolerance",
                            "technical_note",
                        ],
                    },
                    "issues": {
                        "type": "array",
                        "maxItems": 200,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "issue_id": {
                                    "type": "string",
                                    "minLength": 1,
                                    "description": "Copy exactly one ID from report_context.required_issue_ids; provide every required ID once and no other IDs.",
                                },
                                "title": {"type": "string", "minLength": 1},
                                "description": {"type": "string", "minLength": 1},
                            },
                            "required": ["issue_id", "title", "description"],
                        },
                    },
                    "conclusion": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "assessment_level": {"type": "string", "minLength": 1},
                            "summary": {"type": "string", "minLength": 1},
                            "risks": {
                                "type": "array",
                                "maxItems": 20,
                                "items": {"$ref": "#/$defs/report_copy_item"},
                            },
                            "actions": {
                                "type": "array",
                                "maxItems": 20,
                                "items": {"$ref": "#/$defs/report_copy_item"},
                            },
                        },
                        "required": [
                            "assessment_level",
                            "summary",
                            "risks",
                            "actions",
                        ],
                    },
                },
                "required": ["schema_version", "part", "issues", "conclusion"],
            },
        },
        "$defs": {
            "report_copy_item": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string", "minLength": 1},
                    "description": {"type": "string", "minLength": 1},
                },
                "required": ["title", "description"],
            }
        },
        "required": ["action", "project_id"],
    },
}

_REPORT_INTERPRETATION_PARAGRAPH = {
    "type": "object", "additionalProperties": False,
    "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 1200},
                   "evidence_issue_numbers": {"type": "array", "items": {"type": "integer", "minimum": 1}}},
    "required": ["text", "evidence_issue_numbers"],
}
_REPORT_INTERPRETATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "schema_version": {"type": "string", "const": "dfm-html-llm/v2"},
        "status": {"type": "string", "enum": ["generated", "failed"]},
        "categories": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"category_number": {"type": "integer", "minimum": 1},
                           "paragraphs": {"type": "array", "maxItems": 3, "items": _REPORT_INTERPRETATION_PARAGRAPH}},
            "required": ["category_number", "paragraphs"]}},
        "summary": {"type": "array", "maxItems": 3, "items": _REPORT_INTERPRETATION_PARAGRAPH},
    },
    "required": ["schema_version", "status", "categories", "summary"],
}
_legacy_report_content = DFM_ANALYSIS_SCHEMA["parameters"]["properties"]["llm_content"]
DFM_ANALYSIS_SCHEMA["parameters"]["properties"]["llm_content"] = {
    "description": "Use the version requested by report_context. v2 only explains frozen facts with plain-text category/overall paragraphs; never supplies facts, decisions, layout or manual notes. status=failed immediately delivers facts.",
    "anyOf": [_legacy_report_content, _REPORT_INTERPRETATION_SCHEMA],
}

registry.register(
    name="dfm_project",
    toolset="dfm",
    schema=DFM_PROJECT_SCHEMA,
    handler=lambda args, **kwargs: _call("project", args, **kwargs),
    emoji="🏭",
)
registry.register(
    name="dfm_analysis",
    toolset="dfm",
    schema=DFM_ANALYSIS_SCHEMA,
    handler=lambda args, **kwargs: _call("analysis", args, **kwargs),
    emoji="📐",
)
