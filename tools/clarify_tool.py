#!/usr/bin/env python3
"""
Clarify Tool Module - Interactive Clarifying Questions

Allows the agent to present structured multiple-choice questions or open-ended
prompts to the user. In CLI mode, choices are navigable with arrow keys. On
messaging platforms, choices are rendered as a numbered list.

The actual user-interaction logic lives in the platform layer (cli.py for CLI,
gateway/run.py for messaging). This module defines the schema, validation, and
a thin dispatcher that delegates to a platform-provided callback.
"""

import inspect
import json
from typing import List, Optional, Callable


# Maximum number of predefined choices the agent can offer.
# A 5th "Other (type your answer)" option is always appended by the UI.
MAX_CHOICES = 4

_DFM_STARTUP_CLARIFICATIONS = {
    "clarification_process",
    "clarification_model_units",
    "clarification_pull_dir",
}


def _supports_clarify_context(callback: Callable) -> bool:
    """Whether a UI callback accepts the optional structured context value."""

    try:
        inspect.signature(callback).bind("question", None, {})
    except (TypeError, ValueError):
        return False
    return True


def _dfm_analysis_batch_context(service, project_id: str, project: dict) -> dict | None:
    """Build one UI payload from the already-dynamic analysis clarifications."""

    pending = list(project.get("open_clarifications") or [])
    if not pending or any(
        item.get("clarification_id") in _DFM_STARTUP_CLARIFICATIONS
        for item in pending
    ):
        return None
    process = project.get("process") or service.config.default_process
    fact_names = [str(item.get("clarification_id") or "").removeprefix("clarification_")
                  for item in pending if item.get("clarification_id")]
    fact_names = [name for name in fact_names if name]
    batch_metadata = (service.clarification_metadata_batch(project_id, fact_names)
                      if hasattr(service, "clarification_metadata_batch") else None)
    items = []
    for item in pending:
        clarification_id = str(item.get("clarification_id") or "")
        fact_name = clarification_id.removeprefix("clarification_")
        if not fact_name:
            continue
        if batch_metadata is not None:
            metadata = batch_metadata[fact_name]
        elif hasattr(service, "clarification_metadata"):
            metadata = service.clarification_metadata(project_id, fact_name)
        else:
            metadata = {
                "runtime_key": fact_name.partition("@")[0].partition("#")[0],
                "check_id": None,
                "feature_id": None,
                "feature_kind": "",
                "feature_refs": list(
                    service.clarification_feature_refs(project_id, fact_name)
                ),
                "impact_scope": "",
                "has_default": False,
                "default_value": None,
            }
        items.append({
            "clarification_id": clarification_id,
            "fact_name": fact_name,
            "runtime_key": metadata["runtime_key"],
            "question": str(item.get("question") or fact_name),
            "choices": list(service.clarification_choices(process, fact_name)),
            "feature_refs": metadata["feature_refs"],
            "feature_id": metadata["feature_id"],
            "feature_kind": metadata["feature_kind"],
            "check_id": metadata["check_id"],
            "impact_scope": metadata["impact_scope"],
            "has_default": metadata["has_default"],
            "default_value": metadata["default_value"],
        })
    if not items:
        return None
    state = service.review_state(project_id)
    return {
        "mode": "dfm_analysis_batch",
        "project_id": project_id,
        "snapshot_id": state.get("snapshot_id"),
        "revision": state.get("revision"),
        "items": items,
    }


def _dfm_continuation(service, project_id: str, next_action: object) -> dict:
    """Make an unfinished DFM workflow explicit in the tool result.

    ``next_action`` alone proved too easy for models to paraphrase as an
    optional status update.  Returning the exact next tool call makes the
    workflow contract machine-readable and prevents an unnecessary
    "continue?" turn between required engineering questions.
    """

    if next_action == "clarify":
        from tools.dfm.errors import DFMError

        try:
            project = service.project("status", project_id=project_id)["project"]
            pending = project.get("open_clarifications", [])
        except (DFMError, KeyError, TypeError):
            pending = []
        if pending:
            fact_name = str(pending[0].get("clarification_id") or "").removeprefix(
                "clarification_"
            )
            return {
                "continuation_required": True,
                "next_call": {
                    "tool": "clarify",
                    "arguments": {
                        "dfm_project_id": project_id,
                        "dfm_fact_name": fact_name,
                    },
                },
                "instruction": (
                    "Ask this next DFM question now. Do not end the turn or ask "
                    "whether the user wants to continue."
                ),
            }
    if next_action in {"discover", "plan"}:
        return {
            "continuation_required": True,
            "next_call": {
                "tool": "dfm_analysis",
                "arguments": {"action": next_action, "project_id": project_id},
            },
            "instruction": (
                "Continue the requested DFM analysis now. Do not end the turn "
                "or ask whether the user wants to continue."
            ),
        }
    return {}


def _dfm_review_followup(service, project_id, state, callback, session_id):
    """Open analysis questions in the same desktop call after Discovery review."""
    if (
        state.get("next_action") != "clarify"
        or callback is None
        or not _supports_clarify_context(callback)
    ):
        return None
    next_call = state.get("next_call") or {}
    arguments = next_call.get("arguments") or {}
    fact_name = arguments.get("dfm_fact_name")
    if (
        next_call.get("tool") != "clarify"
        or arguments.get("dfm_project_id") != project_id
        or not fact_name
        or f"clarification_{fact_name}" in _DFM_STARTUP_CLARIFICATIONS
    ):
        return None

    # Reuse the existing batch validation and persistence; never execute an
    # analysis here or rely on another model turn to display the input form.
    result = json.loads(clarify_tool(
        "", callback=callback, dfm_project_id=project_id,
        dfm_fact_name=fact_name, session_id=session_id,
    ))
    state = service.review_state(project_id)
    result["dfm_discovery_review"] = state
    if "error" not in result:
        for key in ("next_action", "next_call", "continuation_required", "instruction"):
            result[key] = state[key]
    if state.get("viewer_manifest"):
        result["viewer_manifest"] = state["viewer_manifest"]
    return result


def _flatten_choice(c) -> str:
    """Coerce a single choice into its user-facing display string.

    The schema declares choices as bare strings, but LLMs sometimes emit
    dict-shaped choices like ``[{"description": "..."}]``. A naive ``str(c)``
    turns the whole dict into its Python repr — ``{'description': '...'}`` —
    which then leaks onto every surface that renders the choice (CLI panel,
    Discord buttons, Telegram numbered list) AND is returned verbatim as the
    user's answer. Normalising here, at the one platform-agnostic entry point,
    fixes the whole class in one place instead of per-adapter.

    Dict unwrap order is the canonical LLM tool-call user-facing keys:
    ``label`` → ``description`` → ``text`` → ``title``. ``name`` and ``value``
    are deliberately excluded — they're component-shaped fields that could
    carry raw enum values or short identifiers, not human-readable labels. A
    dict with none of the canonical keys is dropped (returns ""), since a
    garbage label is worse than no choice at all.
    """
    if c is None:
        return ""
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, dict):
        for key in ("label", "description", "text", "title"):
            v = c.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""
    if isinstance(c, (list, tuple)):
        return " ".join(_flatten_choice(x) for x in c).strip()
    return str(c).strip()


def clarify_tool(
    question: str,
    choices: Optional[List[str]] = None,
    callback: Optional[Callable] = None,
    dfm_project_id: Optional[str] = None,
    dfm_fact_name: Optional[str] = None,
    dfm_discovery_review: bool = False,
    session_id: Optional[str] = None,
) -> str:
    """
    Ask the user a question, optionally with multiple-choice options.

    Args:
        question: The question text to present.
        choices:  Up to 4 predefined answer choices. When omitted the
                  question is purely open-ended.
        callback: Platform-provided function that handles the actual UI
                  interaction. Signature: callback(question, choices) -> str.
                  Injected by the agent runner (cli.py / gateway).
        dfm_project_id: Optional project whose open factor is being answered.
        dfm_fact_name: Factor reference from the open DFM clarification
                       (name or name@check_id); options come from ontology.
        dfm_discovery_review: Bind the fixed question to an editable Discovery
                              review and confirm it after the user continues.

    Returns:
        JSON string with the user's response.
    """
    question = question.strip() if isinstance(question, str) else ""
    if isinstance(dfm_fact_name, str):
        # DFM responses expose ``clarification_id`` while the clarify binding
        # uses a factor reference. Accept either representation at this API
        # boundary so callers cannot create invisible failed question rows by
        # forwarding the response identifier verbatim.
        dfm_fact_name = dfm_fact_name.strip().removeprefix("clarification_")

    dfm_service = None
    dfm_batch_context = None
    dfm_review_context = None
    if not dfm_project_id and not dfm_fact_name and session_id:
        from tools.dfm.errors import DFMError
        from tools.dfm.service import get_dfm_service
        from tools.dfm_tool import active_dfm_project_id

        active_project_id = active_dfm_project_id(session_id)
        if active_project_id:
            try:
                active_project = get_dfm_service().project(
                    "status", project_id=active_project_id
                )["project"]
            except DFMError:
                active_project = None
            if active_project is not None:
                discovery_review = (
                    active_project.get("capabilities", {})
                    .get("discovery_review", {})
                )
                if discovery_review.get("status") == "pending":
                    # Discovery owns the next user interaction. Bind the first
                    # clarify call here so an unbound Agent question cannot be
                    # rendered once and then repeated as a DFM review question.
                    dfm_project_id = active_project_id
                    dfm_discovery_review = True
                open_facts = active_project["open_clarifications"]
                if open_facts and not dfm_discovery_review:
                    # The active DFM workflow owns the next interaction. Bind
                    # before rendering so a model-authored generic clarify
                    # cannot create completed-but-never-shown question rows.
                    dfm_project_id = active_project_id
                    dfm_fact_name = open_facts[0][
                        "clarification_id"
                    ].removeprefix("clarification_")
    if not question and not (
        dfm_discovery_review or (dfm_project_id and dfm_fact_name)
    ):
        return tool_error("Question text is required.")
    if dfm_discovery_review:
        if not dfm_project_id:
            return json.dumps({"error": "dfm_project_id is required for Discovery review."})
        from tools.dfm.errors import DFMError
        from tools.dfm.service import get_dfm_service

        try:
            dfm_service = get_dfm_service()
            project = dfm_service.project("status", project_id=dfm_project_id)["project"]
            review = project.get("capabilities", {}).get("discovery_review", {})
            if review.get("status") != "pending":
                state = dfm_service.review_state(dfm_project_id)
                followup = _dfm_review_followup(
                    dfm_service, dfm_project_id, state, callback, session_id
                )
                if followup is not None:
                    return json.dumps(followup, ensure_ascii=False)
                return json.dumps({"dfm_discovery_review": state, **{
                    key: state[key] for key in ("next_action", "next_call", "continuation_required", "instruction")
                }}, ensure_ascii=False)
            question = "请在右侧三维模型中核对识别到的特征区域；如需调整，请先编辑并保存，然后继续。"
            choices = ["确认最终特征区域并继续"]
            if (callback is not None and _supports_clarify_context(callback)
                    and getattr(callback, "supports_dfm_review_context", lambda: False)()):
                state = dfm_service.review_state(dfm_project_id)
                dfm_review_context = {
                    "mode": "dfm_discovery_review", "project_id": dfm_project_id,
                    "snapshot_id": state.get("snapshot_id"), "revision": state.get("revision"),
                }
        except DFMError as exc:
            return json.dumps(exc.to_dict(), ensure_ascii=False)
    elif dfm_project_id or dfm_fact_name:
        if not dfm_project_id or not dfm_fact_name:
            return json.dumps({"error": "Both dfm_project_id and dfm_fact_name are required."})
        from tools.dfm.errors import DFMError
        from tools.dfm.service import get_dfm_service

        try:
            dfm_service = get_dfm_service()
            project = dfm_service.project("status", project_id=dfm_project_id)["project"]
            def canonical_ref(value):
                if hasattr(dfm_service, "_fact_scope_reference"):
                    name, check_id, feature_id = dfm_service._fact_scope_reference(
                        value
                    )
                else:
                    scoped, _separator, feature_id = str(value).partition("#")
                    name, _separator, check_id = scoped.partition("@")
                    name = dfm_service._canonical_fact_name(name)
                return name, (check_id or "").casefold(), feature_id or ""

            requested_ref = canonical_ref(dfm_fact_name)
            pending = next((
                item for item in project["open_clarifications"]
                if canonical_ref(
                    str(item.get("clarification_id") or "")
                    .removeprefix("clarification_")
                ) == requested_ref
            ), None)
            if pending is None:
                return json.dumps({"error": "This DFM fact is not awaiting a user answer."})
            fact_name = pending["clarification_id"].removeprefix("clarification_")
            question = pending["question"]
            choices = list(dfm_service.clarification_choices(
                project.get("process") or dfm_service.config.default_process,
                fact_name,
            ))
            if callback is not None and _supports_clarify_context(callback):
                dfm_batch_context = _dfm_analysis_batch_context(
                    dfm_service, dfm_project_id, project
                )
                if dfm_batch_context is not None:
                    question = (
                        "特征识别已完成，请在右侧 DFM 模型中一次性补充 "
                        f"{len(dfm_batch_context['items'])} 项分析条件。"
                    )
                    choices = None
        except DFMError as exc:
            return json.dumps(exc.to_dict(), ensure_ascii=False)
    # Generic clarifications retain their existing four-choice limit. DFM
    # choices come from the published ontology and must not be truncated.
    if choices is not None:
        if not isinstance(choices, list):
            return tool_error("choices must be a list of strings.")
        # LLMs sometimes emit dict-shaped choices (e.g. [{"description": "..."}])
        # instead of bare strings. _flatten_choice unwraps them to their
        # user-facing text here — the single platform-agnostic entry point —
        # so the CLI panel, Discord buttons, and Telegram list all render clean
        # text and the resolved answer is never a raw Python dict repr.
        choices = [s for s in (_flatten_choice(c) for c in choices) if s]
        if dfm_service is None and len(choices) > MAX_CHOICES:
            choices = choices[:MAX_CHOICES]
        if not choices:
            choices = None  # empty list → open-ended

    if callback is None:
        return json.dumps(
            {"error": "Clarify tool is not available in this execution context."},
            ensure_ascii=False,
        )

    try:
        context = dfm_batch_context or dfm_review_context
        user_response = (
            callback(question, choices, context)
            if context is not None
            else callback(question, choices)
        )
    except Exception as exc:
        return json.dumps(
            {"error": f"Failed to get user input: {exc}"},
            ensure_ascii=False,
        )

    if dfm_discovery_review:
        if str(user_response).strip() != "确认最终特征区域并继续":
            return json.dumps(
                {
                    "question": question,
                    "choices_offered": choices,
                    "user_response": str(user_response).strip(),
                    "error": "The final Discovery regions were not confirmed.",
                },
                ensure_ascii=False,
            )
        try:
            saved_review = dfm_service.review_state(dfm_project_id)
            if dfm_review_context is not None:
                # Desktop confirmation is already committed by the review API.
                # Never confirm-all here: another edit may have arrived after
                # the gateway accepted the answer but before this thread woke.
                accepted = dfm_review_context.get("_accepted_state") or {}
                if (saved_review.get("pending_review_group_count") != 0
                        or (accepted and any(saved_review.get(key) != accepted.get(key)
                                             for key in ("snapshot_id", "revision")))):
                    return json.dumps({
                        "error": "DFM review changed after confirmation; review the current saved state.",
                        "dfm_discovery_review": saved_review,
                    }, ensure_ascii=False)
                confirmation = {}
            else:
                confirmation = dfm_service.analysis("confirm_discovery", project_id=dfm_project_id)
            discovery_review = dfm_service.review_state(dfm_project_id)
            followup = _dfm_review_followup(
                dfm_service, dfm_project_id, discovery_review, callback, session_id
            )
            if followup is not None:
                if confirmation.get("viewer_manifest"):
                    followup.setdefault("viewer_manifest", confirmation["viewer_manifest"])
                return json.dumps(followup, ensure_ascii=False)
        except DFMError as exc:
            return json.dumps(exc.to_dict(), ensure_ascii=False)
        confirmed = None
    elif dfm_service is not None and dfm_batch_context is not None:
        try:
            response = json.loads(str(user_response))
            raw_answers = response.get("answers") if isinstance(response, dict) else None
        except (json.JSONDecodeError, TypeError):
            raw_answers = None
        if not isinstance(raw_answers, list):
            return json.dumps(
                {"error": "The DFM analysis answers were not submitted as a batch."},
                ensure_ascii=False,
            )
        answers = {
            str(item.get("fact_name") or ""): item.get("value")
            for item in raw_answers
            if isinstance(item, dict)
        }
        expected = [item["fact_name"] for item in dfm_batch_context["items"]]
        missing = [name for name in expected if not str(answers.get(name) or "").strip()]
        if missing:
            return json.dumps(
                {"error": "Every DFM analysis question requires an answer.", "missing": missing},
                ensure_ascii=False,
            )
        if (len(raw_answers) != len(answers) or set(answers) != set(expected)
                or any(not isinstance(item, dict) for item in raw_answers)):
            return json.dumps({"error": "Submit each current DFM analysis answer exactly once."}, ensure_ascii=False)
        accepted = dfm_batch_context.get("_accepted_state") or dfm_batch_context
        try:
            confirmed = dfm_service.confirm_analysis_facts(
                dfm_project_id,
                [{"fact_name": name, "fact_value": str(answers[name]).strip()} for name in expected],
                expected_snapshot_id=accepted.get("snapshot_id"),
                expected_revision=accepted.get("revision"),
            )
            confirmed_facts = confirmed["facts"]
        except DFMError as exc:
            return json.dumps(exc.to_dict(), ensure_ascii=False)
    elif dfm_service is not None:
        if not str(user_response).strip():
            return json.dumps({"error": "The user did not answer the DFM fact."})
        try:
            confirmed = dfm_service.project(
                "confirm_fact",
                project_id=dfm_project_id,
                fact_name=fact_name,
                fact_value=str(user_response).strip(),
            )
        except DFMError as exc:
            return json.dumps(exc.to_dict(), ensure_ascii=False)
    else:
        confirmed = None

    next_action = (
        discovery_review.get("next_action")
        if dfm_discovery_review
        else confirmed.get("next_action")
        if confirmed is not None
        else None
    )
    continuation = (
        {key: discovery_review[key] for key in ("next_call", "continuation_required", "instruction")}
        if dfm_discovery_review else
        _dfm_continuation(dfm_service, dfm_project_id, next_action)
        if dfm_service is not None and dfm_project_id and next_action
        else {}
    )

    result = {
        "question": question,
        "choices_offered": choices,
        "user_response": str(user_response).strip(),
        **({"dfm_fact": confirmed["fact"]} if confirmed is not None else {}),
        **(
            {"dfm_facts": confirmed_facts}
            if dfm_batch_context is not None else {}
        ),
        **(
            {"next_action": confirmed["next_action"]}
            if confirmed is not None and "next_action" in confirmed else {}
        ),
        **(
            {
                "dfm_discovery_review": discovery_review,
                "next_action": discovery_review["next_action"],
                **({"viewer_manifest": confirmation["viewer_manifest"]}
                   if confirmation.get("viewer_manifest") else {}),
            }
            if dfm_discovery_review
            else {}
        ),
        **continuation,
    }
    if dfm_batch_context is not None:
        # Oversized results may be shown to the model as a prefix only.
        # Preserve the complete answer echo and all continuation values.
        first = ("next_action", "next_call", "continuation_required", "instruction")
        result = {**{key: result[key] for key in first if key in result}, **result}
    return json.dumps(result, ensure_ascii=False)


def check_clarify_requirements() -> bool:
    """Clarify tool has no external requirements -- always available."""
    return True


# =============================================================================
# OpenAI Function-Calling Schema
# =============================================================================

CLARIFY_SCHEMA = {
    "name": "clarify",
    "description": (
        "Ask the user a question when you need clarification, feedback, or a "
        "decision before proceeding. Supports two modes:\n\n"
        "1. **Multiple choice** — provide up to 4 choices. The user picks one "
        "or types their own answer via a 5th 'Other' option.\n"
        "2. **Open-ended** — omit choices entirely. The user types a free-form "
        "response.\n\n"
        "CRITICAL: when you are offering options, put each option ONLY in the "
        "`choices` array — NEVER enumerate the options inside the `question` "
        "text. The UI renders `choices` as selectable rows; options written "
        "into the question string render as dead prose the user can't pick. "
        "Right: question='Which deployment target?', choices=['staging', "
        "'prod']. Wrong: question='Which target? 1) staging 2) prod', choices=[].\n\n"
        "Use this tool when:\n"
        "- The task is ambiguous and you need the user to choose an approach\n"
        "- You want post-task feedback ('How did that work out?')\n"
        "- You want to offer to save a skill or update memory\n"
        "- A decision has meaningful trade-offs the user should weigh in on\n\n"
        "Do NOT use this tool for simple yes/no confirmation of dangerous "
        "commands (the terminal tool handles that). Prefer making a reasonable "
        "default choice yourself when the decision is low-stakes. For a DFM "
        "open clarification, provide dfm_project_id and dfm_fact_name and omit "
        "choices. If those bindings are omitted in a session with one active "
        "DFM project, the tool binds the next open factor before rendering. "
        "The tool fetches every "
        "published option and records the user's answer without a separate "
        "confirmation call. When its result has continuation_required=true, "
        "execute next_call immediately; do not end the turn or ask whether "
        "the user wants to continue. For status=discovery_review_required, provide "
        "dfm_project_id and dfm_discovery_review=true; the tool owns the fixed "
        "confirmation wording and atomically confirms the latest saved regions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "The question text for an ordinary clarification. Omit it "
                    "for a bound DFM factor or Discovery review because the "
                    "tool loads the canonical question. Do not embed answer "
                    "options here; pass them in `choices`."
                ),
            },
            "choices": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": MAX_CHOICES,
                "description": (
                    "REQUIRED whenever you are presenting selectable options: "
                    "each distinct option is its own array element (up to 4). "
                    "The UI renders these as pickable rows and auto-appends an "
                    "'Other (type your answer)' option. Omit this parameter "
                    "entirely ONLY for a genuinely open-ended free-text question."
                ),
            },
            "dfm_project_id": {
                "type": "string",
                "description": "DFM project ID when answering a DFM open clarification.",
            },
            "dfm_fact_name": {
                "type": "string",
                "description": "DFM factor reference from the open clarification (name or name@check_id).",
            },
            "dfm_discovery_review": {
                "type": "boolean",
                "description": "Bind this question to the pending editable DFM Discovery review.",
            },
        },
        "required": [],
    },
}


# --- Registry ---
from tools.registry import registry, tool_error

registry.register(
    name="clarify",
    toolset="clarify",
    schema=CLARIFY_SCHEMA,
    handler=lambda args, **kw: clarify_tool(
        question=args.get("question", ""),
        choices=args.get("choices"),
        callback=kw.get("callback"),
        dfm_project_id=args.get("dfm_project_id"),
        dfm_fact_name=args.get("dfm_fact_name"),
        dfm_discovery_review=bool(args.get("dfm_discovery_review", False)),
        session_id=kw.get("session_id")),
    check_fn=check_clarify_requirements,
    emoji="❓",
)
