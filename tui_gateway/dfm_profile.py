"""Profile-owned routing for DFM desktop chats (not TUI or delegate sessions)."""

import json
from urllib.parse import urlsplit


def stored_config(row):
    raw = (row or {}).get("model_config") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def target(cfg, source, row=None):
    if source != "desktop" or stored_config(row).get("_delegate_from"):
        return None
    toolsets = cfg.get("platform_toolsets") or {}
    dfm = cfg.get("dfm") or {}
    if not (isinstance(dfm, dict) and dfm.get("runtime")) and not (
        isinstance(toolsets, dict) and "dfm" in (toolsets.get("cli") or [])
    ):
        return None
    model = cfg.get("model") or {}
    if not isinstance(model, dict):
        model = {"default": model}
    return (
        str(model.get("default") or "").strip(),
        str(model.get("provider") or "").strip(),
    )


def resolve(cfg):
    """Resolve the selected profile only; never fall back to an old endpoint."""
    from hermes_cli.config import load_env
    from hermes_cli.runtime_provider import resolve_runtime_provider

    selected = target(cfg, "desktop")
    if not selected or not selected[0]:
        raise ValueError("DFM 模型配置无效，请检查 config.yaml 中的 model.default。")
    model, name = selected
    entry = (cfg.get("providers") or {}).get(name.removeprefix("custom:")) or {}
    key_env = str(entry.get("key_env") or "").strip()
    runtime = resolve_runtime_provider(requested=name or None, target_model=model)
    if (
        key_env
        and runtime.get("provider") == "custom"
        and not runtime.get("credential_pool")
    ):
        # The desktop process has a launch-time copy of .env. A rotation must
        # not reuse it or mutate the process environment shared by other chats.
        from agent.secret_scope import current_secret_scope
        from hermes_constants import get_hermes_home_override

        scope = current_secret_scope()
        values = scope if scope is not None else load_env()
        if key_env in values or scope is not None or get_hermes_home_override():
            runtime["api_key"] = (values.get(key_env) or "").strip()
        if runtime.get("api_key") in (None, "", "no-key-required"):
            raise ValueError("DFM 模型凭证未配置，请检查当前配置目录的 .env。")
    return {
        **runtime,
        "model": model,
        "profile_provider": name or runtime.get("provider"),
    }


def matches(agent, runtime, reasoning, tier):
    return (
        all(
            getattr(agent, field, None) == runtime.get(field)
            for field in ("model", "provider", "api_mode", "api_key")
        )
        and (agent.base_url or "").rstrip("/")
        == (runtime.get("base_url") or "").rstrip("/")
        and getattr(agent, "_dfm_provider", None) == runtime["profile_provider"]
        and agent.reasoning_config == reasoning
        and agent.service_tier == tier
    )


def with_identity(prompt, runtime):
    """Expose the named route, not credentials or arbitrary URL components."""
    url = urlsplit(runtime.get("base_url") or "")
    address = ""
    if url.scheme in ("http", "https") and url.hostname:
        host = url.hostname
        if ":" in host:
            host = f"[{host}]"
        port = f":{url.port}" if url.port else ""
        path = "/v1" if url.path.rstrip("/") == "/v1" else ""
        address = f"，API 服务地址 {url.scheme}://{host}{port}{path}"
    identity = (
        f"DFM 当前主模型：{runtime['model']}，配置供应商：{runtime['profile_provider']}"
        f"{address}，调用协议：{runtime.get('api_mode')}。"
        "回答当前模型和接口问题时以此配置为准，不要读取或输出凭证。"
    )
    return "\n\n".join(filter(None, (prompt, identity)))


def replay_boundary(row):
    return int(stored_config(row).get("_dfm_replay_after") or 0)


def same_destination(row, agent):
    cfg = stored_config(row)
    previous = str(cfg.get("provider") or row.get("billing_provider") or "").lower()
    url = str(cfg.get("base_url") or row.get("billing_base_url") or "").rstrip("/")
    if not url or url != (agent.base_url or "").rstrip("/"):
        return False
    # Legacy rows recorded only the billing bucket ("custom") and the URL.
    return previous.removeprefix("custom:") in {
        agent.provider.lower(),
        agent._dfm_provider.lower().removeprefix("custom:"),
    }


def prepare_replay(session, agent, config):
    """Commit a replay boundary before the first send to a changed destination.

    Leave the stored messages and original billing fields intact. No writes on
    browsing alone. A later reopen must not resurrect the isolated turns.
    """
    key = session["session_key"]
    db = agent._session_db
    if db is None:
        raise RuntimeError("DFM 会话数据库不可用，已停止发送。")
    row = db.get_session(key)
    if not row:
        raise RuntimeError("DFM 会话记录不可用，已停止发送。")
    old = stored_config(row)
    separate = not same_destination(row, agent)
    if separate and not row.get("billing_base_url") and not old.get("base_url"):
        # Branch drafts can copy messages from their parent's local transcript.
        parent = old.get("_branched_from")
        if parent:
            parent_row = db.get_session(parent) or {}
            separate = bool(replay_boundary(parent_row)) or not same_destination(
                parent_row, agent
            )
    current = {**old, **config, "provider": agent._dfm_provider}
    for field in (
        "api_key",
        "service_tier",
        "reasoning_config",
        "api_mode",
        "base_url",
    ):
        if field not in config:
            current.pop(field, None)
    if separate:
        boundary = db.last_message_id(key)
        if boundary:
            current["_dfm_replay_after"] = boundary
    if current != old or row.get("model") != agent.model:
        db.update_session_meta(key, json.dumps(current), agent.model)
    if separate:
        with session["history_lock"]:
            session["dfm_replay_after"] = boundary
            if session["history"]:
                session.setdefault("display_history_prefix", []).extend(
                    session["history"]
                )
                session["history"] = []
                session["history_version"] = session.get("history_version", 0) + 1
