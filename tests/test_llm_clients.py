"""llm_clients against fake clients only. No test here makes a network call."""

from types import SimpleNamespace

import anthropic
import openai
import pytest

from fakes import FakeAnthropic, FakeChat, chat_response, claude_response
from utils import litellm_client, llm_clients
from utils.llm_errors import LLMConfigError, ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

FORBIDDEN_PARAMS = {"temperature", "top_p", "top_k", "thinking", "tool_choice"}


def test_default_is_foundry_haiku_with_effort_and_no_forbidden_params():
    client, tracker = FakeAnthropic(claude_response("hello")), UsageTracker()
    assert llm_clients.call_model(client, tracker, agent="claim_extractor", system="s", user="u") == "hello"
    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"] == {"effort": "medium"}
    assert call["max_tokens"] == 16000
    assert not FORBIDDEN_PARAMS & call.keys()
    assert "fallbacks" not in call and "betas" not in call  # Foundry has no server-side fallbacks
    assert tracker.calls[0].provider == "Foundry-Anthropic"


def test_per_agent_model_effort_and_max_tokens_overrides(set_config):
    set_config({"AgentModels": {"claim_judge": "claude-sonnet-5-5"}, "AgentEffort": {"claim_judge": "high"},
                "AgentMaxTokens": {"claim_judge": 4000}})
    client = FakeAnthropic(claude_response(model="claude-sonnet-5-5"), claude_response())
    llm_clients.call_model(client, UsageTracker(), agent="claim_judge", system="s", user="u")
    llm_clients.call_model(client, UsageTracker(), agent="other", system="s", user="u")
    assert (client.calls[0]["model"], client.calls[0]["output_config"]["effort"], client.calls[0]["max_tokens"]) == (
        "claude-sonnet-5-5", "high", 4000)
    assert client.calls[1]["model"] == "claude-haiku-5-5"


def test_first_party_provider_enables_refusal_fallbacks(set_config):
    set_config({"LLM": {"Provider": "Anthropic"}})
    client = FakeAnthropic(claude_response())
    llm_clients.call_model(client, UsageTracker(), agent="a", system="s", user="u")
    assert client.calls[0]["fallbacks"] == "default"
    assert client.calls[0]["betas"] == ["server-side-fallback-2026-07-01"]


def test_schema_sets_output_format_and_returns_parsed_json():
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"],
              "additionalProperties": False}
    client = FakeAnthropic(claude_response('{"x": 3}'))
    assert llm_clients.call_model(client, UsageTracker(), agent="a", system="s", user="u", schema=schema) == {"x": 3}
    assert client.calls[0]["output_config"]["format"] == {"type": "json_schema", "schema": schema}


def test_invalid_json_is_a_model_output_error():
    with pytest.raises(ModelOutputError, match="invalid JSON"):
        llm_clients.call_model(FakeAnthropic(claude_response("not json")), UsageTracker(), agent="a",
                               system="s", user="u", schema={"type": "object"})


def test_refusal_raises_and_is_still_recorded():
    tracker = UsageTracker()
    with pytest.raises(ModelRefusal, match="bio"):
        llm_clients.call_model(FakeAnthropic(claude_response("", stop_reason="refusal")), tracker,
                               agent="a", system="s", user="u")
    assert tracker.calls[0].stop == "refusal"


def test_truncation_and_empty_text_are_errors():
    with pytest.raises(ModelOutputError, match="max_tokens"):
        llm_clients.call_model(FakeAnthropic(claude_response("partial", stop_reason="max_tokens")), UsageTracker(),
                               agent="a", system="s", user="u")
    with pytest.raises(ModelOutputError, match="no text"):
        llm_clients.call_model(FakeAnthropic(claude_response("  ")), UsageTracker(), agent="a", system="s", user="u")


def test_cost_is_billed_to_the_served_model():
    tracker = UsageTracker()
    llm_clients.call_model(FakeAnthropic(claude_response(model="claude-sonnet-5-5", inp=1_000_000, out=0)),
                           tracker, agent="a", system="s", user="u")
    record = tracker.calls[0]
    assert (record.requested_model, record.model, record.cost) == ("claude-haiku-5-5", "claude-sonnet-5-5", 2.0)


@pytest.mark.parametrize("overlay, message", [
    ({"Anthropic": {"ApiKey": "XXXX"}}, "Anthropic:ApiKey"),
    ({"Anthropic": {"Resource": ""}}, "needs Anthropic:BaseUrl or Anthropic:Resource"),
    ({"Anthropic": {"BaseUrl": "https://r.services.ai.azure.com/openai/v1"}}, "OpenAI-compatible"),
    ({"LLM": {"Provider": "azure"}}, "Provider must be"),
])
def test_bad_client_config_fails_loudly(set_config, overlay, message):
    set_config(overlay)
    with pytest.raises(LLMConfigError, match=message):
        llm_clients.get_llm_client("a")


def test_foundry_client_is_built_without_network():
    assert isinstance(llm_clients.get_llm_client("a"), anthropic.AnthropicFoundry)


def test_agent_can_be_routed_to_litellm_with_structured_output(set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    chat, tracker = FakeChat(chat_response('{"severity": 2}')), UsageTracker()
    result = llm_clients.call_model(chat, tracker, agent="reviewer_b", system="sys", user="usr",
                                    schema={"type": "object"})
    assert result == {"severity": 2}
    assert chat.bound["response_format"]["type"] == "json_schema"
    assert chat.bound["max_tokens"] == 16000
    assert chat.messages == [("system", "sys"), ("human", "usr")]
    record = tracker.calls[0]
    # No proxy cost header and no Pricing entry: the cost is unknown, never a free call.
    assert (record.provider, record.model, record.cost, record.effort) == ("LiteLLM", "qwen3.5", None, "")
    assert tracker.cost_line() == "cost=$0.0000 over 1 call(s) (1 unpriced, not included)"
    assert llm_clients.get_provider("someone_else") == "Foundry-Anthropic"


PROXY_HEADERS = {
    "x-litellm-response-cost": "0.000185",
    "x-litellm-response-cost-original": "0.000185",
    "x-litellm-model-group": "gpt-5.2-chat",
    "x-litellm-version": "1.85.0",
    "x-litellm-call-id": "call-1",
    "llm_provider-x-ms-served-model": "gpt-chat-latest-2026-05-05",
    "llm_provider-x-ms-region": "East US 2",
    "set-cookie": "never-kept",
    "authorization": "never-kept",
}


def test_proxy_reported_cost_and_served_deployment_are_recorded(set_config, monkeypatch):
    from utils import telemetry

    emitted = []
    monkeypatch.setattr(telemetry, "emit", emitted.append)
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}, "AgentModels": {"reviewer_b": "gpt-5.2-chat"},
                "Pricing": {"gpt-5.2-chat": {"Input": 100.0, "Output": 100.0}}})
    chat = FakeChat(chat_response('{"severity": 2}', model="gpt-5.2-chat", headers=PROXY_HEADERS))
    tracker = UsageTracker()
    llm_clients.call_model(chat, tracker, agent="reviewer_b", system="s", user="u", schema={"type": "object"})
    record = tracker.calls[0]
    # The proxy's figure wins over our Pricing table; the deployment that answered is the served model.
    assert record.cost == pytest.approx(0.000185)
    assert (record.model, record.requested_model) == ("gpt-chat-latest-2026-05-05", "gpt-5.2-chat")
    rec = emitted[0]
    assert rec.cost == pytest.approx(0.000185) and rec.served_model == "gpt-chat-latest-2026-05-05"
    provider = rec.response["provider"]
    assert provider["provider_region"] == "East US 2" and provider["model_group"] == "gpt-5.2-chat"
    assert provider["reported_cost_usd"] == pytest.approx(0.000185)
    assert "never-kept" not in str(provider)   # only allow-listed headers are kept


def test_proxy_without_cost_header_falls_back_to_pricing(set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}, "AgentModels": {"reviewer_b": "gpt-5.2-chat"},
                "Pricing": {"gpt-5.2-chat": {"Input": 2.0, "Output": 10.0}}})
    headers = {"llm_provider-x-ms-served-model": "gpt-chat-latest-2026-05-05", "x-litellm-response-cost": "junk"}
    tracker = UsageTracker()
    llm_clients.call_model(FakeChat(chat_response("ok", headers=headers)), tracker,
                           agent="reviewer_b", system="s", user="u")
    # Served deployment has no price of its own, so the requested group's price is used.
    assert tracker.calls[0].cost == pytest.approx(40 / 1e6 * 2.0 + 10 / 1e6 * 10.0)
    assert tracker.unpriced_calls == 0


def test_unpriced_claude_model_is_unknown_not_free(set_config):
    set_config({"AgentModels": {"a": "claude-unlisted"}})
    tracker = UsageTracker()
    llm_clients.call_model(FakeAnthropic(claude_response("hi", model="claude-unlisted")), tracker,
                           agent="a", system="s", user="u")
    assert tracker.calls[0].cost is None and tracker.unpriced_calls == 1


def test_litellm_truncation_and_content_filter(set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    with pytest.raises(ModelOutputError, match="max_tokens"):
        llm_clients.call_model(FakeChat(chat_response("x", finish="length")), UsageTracker(),
                               agent="reviewer_b", system="s", user="u")
    blocked = openai.BadRequestError.__new__(openai.BadRequestError)
    Exception.__init__(blocked, "Error code: 400 - content_filter triggered")
    with pytest.raises(ModelRefusal, match="content filter"):
        llm_clients.call_model(FakeChat(error=blocked), UsageTracker(), agent="reviewer_b", system="s", user="u")
    cut_off = openai.ContentFilterFinishReasonError()  # structured output: the library parses and raises itself
    with pytest.raises(ModelRefusal, match="content filter"):
        llm_clients.call_model(FakeChat(error=cut_off), UsageTracker(), agent="reviewer_b", system="s", user="u",
                               schema={"type": "object"})


def test_abp_ai_client_uses_our_config(set_config):
    """The real installed abp_ai_client must read OUR config (via set_config), not its own loader."""
    from utils.config_loader import config

    module = litellm_client._load_abp_llm_clients()
    assert module._cfg() is config
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}, "AgentModels": {"reviewer_b": "llama-test"},
                "ServiceUrls": {"LiteLLMProxyUrl": "http://proxy-from-our-config.invalid"}})
    chat = llm_clients.get_llm_client("reviewer_b")
    assert chat.model_name == "llama-test"
    assert chat.temperature == 0.0
    assert chat.include_response_headers is True   # needed to read the proxy's cost and served model
    assert "proxy-from-our-config.invalid" in str(chat.openai_api_base)


def test_our_utils_package_is_not_shadowed():
    """0.0.1 shipped a top-level `utils`; make sure nothing installed shadows src/utils again."""
    import utils

    assert utils.__file__ is None or "site-packages" not in utils.__file__
    assert "src" in str(utils.__path__[0])
