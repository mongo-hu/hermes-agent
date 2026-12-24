"""DFM desktop profile routing: real profile, SQLite, RPC and offline transport."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml


@pytest.fixture
def desktop(monkeypatch):
    import run_agent
    from hermes_constants import get_hermes_home
    from hermes_state import SessionDB
    from tui_gateway import server

    home = get_hermes_home()
    db = SessionDB(db_path=home / "state.db")
    cfg = {
        "platform_toolsets": {"cli": ["dfm"]},
        "model": {"default": "gpt-6.3-astra", "provider": "tokens1688"},
        "providers": {
            "tokens1688": {
                "base_url": "https://relay.invalid/v1",
                "key_env": "TEST_RELAY_API_KEY",
                "api_mode": "codex_responses",
            }
        },
        "agent": {"reasoning_effort": "high"},
    }

    def save():
        (home / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")

    save()
    (home / ".env").write_text(
        "TEST_RELAY_API_KEY=offline-test-only\n", encoding="utf-8"
    )
    monkeypatch.setenv("TEST_RELAY_API_KEY", "stale-process-test-value")
    monkeypatch.setenv("HERMES_MODEL", "old-launch-model")
    monkeypatch.setattr(server, "_hermes_home", home)
    monkeypatch.setattr(server, "_get_db", lambda: db)
    monkeypatch.setattr(server, "_sessions", {})
    # A title task can outlive its session and reach the next test's HTTP capture.
    monkeypatch.setattr("agent.title_generator.maybe_auto_title", lambda *a, **k: None)
    monkeypatch.setattr(server, "_SlashWorker", MagicMock())
    monkeypatch.setattr(
        server, "_claim_active_session_slot", lambda *a, **k: (None, None)
    )
    for attr in (
        "_schedule_agent_build",
        "_start_notification_poller",
        "_notify_session_boundary",
        "_schedule_session_cap_enforcement",
        "_enable_gateway_prompts",
        "_wire_callbacks",
        "_load_enabled_toolsets",
        "_restart_slash_worker",
        "_schedule_mcp_late_refresh",
    ):
        monkeypatch.setattr(server, attr, lambda *a, **k: None)
    events = []
    monkeypatch.setattr(server, "_emit", lambda *args: events.append(args))
    real_agent = run_agent.AIAgent
    monkeypatch.setattr(
        run_agent,
        "AIAgent",
        lambda **kw: SimpleNamespace(_session_db=kw["session_db"], **kw),
    )
    key = "20000101_000000_abcdef"
    db.create_session(
        key,
        source="desktop",
        model="MiniMax-M2.7-highspeed",
        model_config={
            "provider": "minimax-cn",
            "api_mode": "anthropic_messages",
            "base_url": "https://old.invalid/anthropic",
            "reasoning_config": {"enabled": False},
            "service_tier": "priority",
            "max_iterations": 30,
        },
    )
    db.update_session_billing_route(
        key, provider="minimax-cn", base_url="https://old.invalid/anthropic"
    )
    db.append_message(key, "user", "old-drawing-private")
    db.append_message(key, "assistant", "old-result-private")

    def rpc(method="session.resume", **kwargs):
        params = {"session_id": key, "source": "desktop", **kwargs}
        response = server.handle_request({"method": method, "id": 1, "params": params})
        assert "error" not in response, response
        return response["result"]

    def build(result):
        sid = result["session_id"]
        session = server._sessions[sid]
        if session.get("agent") is None:
            server._start_agent_build(sid, session)
            assert session["agent_ready"].wait(15)
            assert not session["agent_error"]
        return sid, session

    yield SimpleNamespace(
        server=server,
        key=key,
        db=db,
        rpc=rpc,
        build=build,
        cfg=cfg,
        home=home,
        events=events,
        save=save,
        real_agent=real_agent,
    )
    server._sessions.clear()
    db.close()


@pytest.mark.parametrize("eager", [False, True])
def test_resume_then_submit_isolates_old_route_and_preserves_transcript(desktop, eager):
    d = desktop
    response = d.rpc(eager_build=eager)
    assert response["info"]["model"] == "gpt-6.3-astra"
    assert response["info"]["provider"] == "tokens1688"
    assert response["message_count"] == 2
    sid, session = d.build(response)
    assert not session.get("model_override") and not session.get(
        "resume_runtime_overrides"
    )
    agent = session["agent"]
    assert agent.api_mode == "codex_responses"
    assert agent.reasoning_config == {"effort": "high", "enabled": True}
    assert agent.service_tier is None and agent.api_key == "offline-test-only"
    assert "https://relay.invalid/v1" in agent.ephemeral_system_prompt
    assert d.db.get_session(d.key)["model"] == "MiniMax-M2.7-highspeed"
    calls = []
    dispatched = threading.Event()

    def send(text, conversation_history, **kw):
        calls.append((text, conversation_history))
        dispatched.set()
        d.db.append_message(d.key, "user", text)
        d.db.append_message(d.key, "assistant", "new answer")
        return {
            "messages": d.db.get_messages_as_conversation(d.key)[-2:],
            "final_response": "new answer",
        }

    agent.run_conversation = send
    session["running"] = True
    d.server._run_prompt_submit(1, sid, session, "new question")
    session["_run_thread"].join(10)
    assert calls == [("new question", [])], d.events
    assert [m["content"] for m in session["history"]] == ["new question", "new answer"]
    assert d.rpc()["message_count"] == 4
    row = d.db.get_session(d.key)
    assert row["model"] == "gpt-6.3-astra" and row["billing_provider"] == "minimax-cn"
    assert row["billing_base_url"] == "https://old.invalid/anthropic"
    assert "offline-test-only" not in row["model_config"]
    assert json.loads(row["model_config"])["max_iterations"] == 30
    d.server._sessions.clear()
    result = d.rpc(eager_build=not eager)
    assert result["message_count"] == 4
    sid, reopened = d.build(result)
    d.server._sync_agent_model_with_config(sid, reopened)
    assert [m["content"] for m in reopened["history"]] == ["new question", "new answer"]
    rejected = d.server.handle_request({
        "id": 2,
        "method": "prompt.submit",
        "params": {
            "session_id": sid,
            "text": "do not replay",
            "truncate_before_user_ordinal": 0,
        },
    })
    assert rejected["error"]["code"] == 4018
    reopened["agent"].run_conversation = send
    dispatched.clear()
    d.rpc(
        "prompt.submit",
        session_id=sid,
        text="edited question",
        truncate_before_user_ordinal=1,
    )
    assert dispatched.wait(10), d.events
    reopened["_run_thread"].join(10)
    assert calls[-1] == ("edited question", [])
    assert [m["content"] for m in d.db.get_messages_as_conversation(d.key)] == [
        "old-drawing-private",
        "old-result-private",
        "edited question",
        "new answer",
    ]


def test_warm_profile_switch_credentials_protocol_and_same_model_new_url(desktop):
    d = desktop
    sid, s = d.build(d.rpc("session.create"))
    d.server._ensure_session_db_row(s)

    def sync():
        d.server._sync_agent_model_with_config(sid, s)

    sync()
    old = s["agent"]
    sync()
    assert s["agent"] is old
    d.db.append_message(s["session_key"], "user", "protected")
    s["history"] = d.db.get_messages_as_conversation(s["session_key"])
    (d.home / ".env").write_text(
        "TEST_RELAY_API_KEY=offline-replacement\n", encoding="utf-8"
    )
    sync()
    assert s["agent"].api_key == "offline-replacement" and s["history"]
    entry = d.cfg["providers"]["tokens1688"]
    entry["api_mode"] = "chat_completions"
    d.cfg["agent"]["reasoning_effort"] = "none"
    d.save()
    sync()
    assert s["agent"].api_mode == "chat_completions" and s["history"]
    assert s["agent"].reasoning_config == {"enabled": False}
    entry["base_url"] = "https://second.invalid/v1"
    d.save()
    sync()
    assert s["agent"].base_url == entry["base_url"] and not s["history"]
    assert s["display_history_prefix"][0]["content"] == "protected"
    d.cfg["model"]["default"] = "another-model"
    d.save()
    assert d.rpc(session_id=s["session_key"])["info"]["model"] == "another-model"
    sync()
    assert s["agent"].model == "another-model"
    d.cfg["model"]["default"] = ""
    d.save()
    with pytest.raises(ValueError, match="model.default"):
        sync()


def test_other_surfaces_keep_explicit_session_pins(desktop):
    d = desktop
    info = d.rpc(source="tui")["info"]
    assert info["model"] == "MiniMax-M2.7-highspeed"
    assert info["provider"] == "minimax-cn"
    assert (
        d.server._dfm_target(
            "desktop", row={"model_config": {"_delegate_from": "parent"}}
        )
        is None
    )
    explicit = d.rpc("session.create", model="picked", provider="picked-provider")
    assert explicit["info"]["model"] == "picked"
    assert not d.server._sessions[explicit["session_id"]]["dfm_profile"]
    d.cfg.pop("platform_toolsets")
    d.save()
    assert d.server._dfm_target("desktop") is None


def test_bad_credentials_fail_closed_then_recover_in_same_tab(desktop):
    d = desktop
    result = d.rpc()
    sid = result["session_id"]
    session = d.server._sessions[sid]
    (d.home / ".env").write_text("TEST_RELAY_API_KEY=\n", encoding="utf-8")
    d.server._start_agent_build(sid, session)
    assert session["agent_ready"].wait(10)
    assert session["agent_error"] and session["agent"] is None
    (d.home / ".env").write_text(
        "TEST_RELAY_API_KEY=new-offline-key\n", encoding="utf-8"
    )
    d.build(result)
    assert session["agent"].api_key == "new-offline-key"
    d.cfg["agent"]["reasoning_effort"] = "medium"
    d.save()
    info = d.server._reset_session_agent(sid, session)
    assert info["reasoning_effort"] == "medium"
    assert info["provider"] == "tokens1688"


def test_legacy_same_destination_preserves_history(desktop):
    d = desktop
    d.db.update_session_meta(d.key, "{}", "previous-model")
    d.db.update_session_billing_route(
        d.key, provider="custom", base_url="https://relay.invalid/v1/"
    )
    sid, s = d.build(d.rpc())
    d.server._sync_agent_model_with_config(sid, s)
    assert s["agent"].model == d.cfg["model"]["default"]
    assert len(s["history"]) == 2
    assert not s["dfm_replay_after"]


def test_offline_real_agent_responses_request(desktop, monkeypatch):
    """Exercise AIAgent, request builder and SDK, intercept before networking."""
    import socket
    import httpx
    import run_agent

    d = desktop
    requests = []

    def deny(*args, **kwargs):
        raise AssertionError("network disabled for offline request capture")

    def capture(self, request, **kwargs):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "resp_local",
                "object": "response",
                "status": "completed",
                "output": [],
            },
            request=request,
        )

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(httpx.Client, "send", capture)
    monkeypatch.setattr(run_agent, "AIAgent", d.real_agent)
    monkeypatch.setattr(d.server, "_load_enabled_toolsets", lambda: ["dfm"])
    sid, session = d.build(d.rpc(eager_build=True))
    d.server._sync_agent_model_with_config(sid, session)
    agent = session["agent"]
    assert not session["history"]
    assert agent.api_mode == "codex_responses"
    assert agent.api_key == "offline-test-only"
    agent.tools = [
        {
            "type": "function",
            "function": {
                "name": "dfm_analyze",
                "description": "test",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    params = agent._build_api_kwargs([
        {"role": "system", "content": agent.ephemeral_system_prompt},
        {"role": "user", "content": "test"},
    ])
    requests.clear()
    agent.client.responses.create(**params)
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://relay.invalid/v1/responses"
    body = json.loads(request.content)
    assert body["model"] == d.cfg["model"]["default"]
    assert body["tools"][0]["type"] == "function"
    assert body["reasoning"]["effort"] == "high"
    assert "reasoning_effort" not in body
    assert "old-drawing-private" not in str(body)
    assert "offline-test-only" not in str(body)
    agent.client.close()
