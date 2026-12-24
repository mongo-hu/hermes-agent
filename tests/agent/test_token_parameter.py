"""Offline regression checks for Chat Completions token-limit names."""

import pytest

from agent import auxiliary_client as aux
from agent.transports.chat_completions import ChatCompletionsTransport
from hermes_cli import config
from providers import get_provider_profile
from run_agent import AIAgent
from utils import model_forces_max_completion_tokens


URL = "https://gateway.example.com/v1"


@pytest.fixture
def endpoint(monkeypatch):
    entry = {"base_url": URL, "default_model": "gpt-6.3-astra"}
    providers = {"relay": entry}
    monkeypatch.setattr(config, "load_config", lambda: {"providers": providers})
    monkeypatch.setattr(aux, "_current_custom_base_url", lambda: URL)
    monkeypatch.setattr(aux, "_read_nous_auth", lambda: None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return providers


@pytest.mark.parametrize("model", ["gpt-6", "GPT-6-mini", "openai/gpt-6.3-astra"])
def test_gpt6_names(model):
    assert model_forces_max_completion_tokens(model)


@pytest.mark.parametrize("model,override,key", [
    ("gpt-6.3-astra", None, "max_completion_tokens"),
    ("gpt-6.3-astra", "max_tokens", "max_tokens"),
    ("alias", "max_completion_tokens", "max_completion_tokens"),
    ("gpt-6.3-astra", "messages", "max_completion_tokens"),
    ("deepseek-flash", "auto", "max_tokens"),
    ("MiniMax-M2.7-highspeed", None, "max_tokens"),
    ("gpt-60", None, "max_tokens"),
])
def test_main_and_auxiliary_limits(endpoint, model, override, key):
    endpoint["relay"]["max_tokens_param"] = override
    agent = object.__new__(AIAgent)
    agent.provider, agent.base_url, agent.model = "custom", URL + "/", model
    expected = {key: 321}
    assert agent._max_tokens_param(321) == expected
    assert aux.auxiliary_max_tokens_param(321, model=model) == expected
    payload = ChatCompletionsTransport().build_kwargs(
        model, [], max_tokens=321, max_tokens_param_fn=agent._max_tokens_param,
    )
    assert {k: v for k, v in payload.items() if k.startswith("max_")} == expected
    kwargs = aux._build_call_kwargs("custom:relay", model, [], max_tokens=321, base_url=URL)
    # By default normal auxiliary requests omit caps. Only explicit opt-in sends one.
    assert {k: v for k, v in kwargs.items() if k.startswith("max_")} == (
        expected if override == key else {}
    )


def test_shared_endpoint_and_route_isolation(endpoint):
    endpoint["relay"]["max_tokens_param"] = "max_completion_tokens"
    endpoint["legacy"] = {"base_url": URL, "model": "old", "max_tokens_param": "max_tokens"}
    assert config.configured_max_tokens_param(URL, "old") == "max_tokens"
    assert config.configured_max_tokens_param(URL, "alias", "custom:relay") == "max_completion_tokens"
    assert config.configured_max_tokens_param(URL, "unknown") is None
    assert config.configured_max_tokens_param(URL + "/other", "old") is None
    assert config.configured_max_tokens_param(URL, "old", "deepseek") is None
    assert "max_completion_tokens" not in aux._build_call_kwargs("custom", "old", [], base_url=URL)


def test_desktop_default_cap_without_user_limit(endpoint):
    profile = get_provider_profile("custom")
    agent = object.__new__(AIAgent)
    agent.provider, agent.base_url, agent.model = "custom", URL, "gpt-6.3-astra"
    payload = ChatCompletionsTransport().build_kwargs(
        agent.model, [], provider_profile=profile, base_url=URL,
        max_tokens_param_fn=agent._max_tokens_param,
        request_overrides={"extra_body": {"reasoning_effort": "high"}},
    )
    assert payload["max_completion_tokens"] == profile.get_max_tokens(agent.model)
    assert "max_tokens" not in payload
    assert payload["extra_body"]["reasoning_effort"] == "high"
