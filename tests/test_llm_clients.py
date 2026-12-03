"""llm_clients against fake clients only. No test here makes a network call."""

from types import SimpleNamespace

import anthropic
import openai
import pytest

from utils import litellm_client, llm_clients
from utils.llm_errors import LLMConfigError, ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

FORBIDDEN_PARAMS = {"temperature", "top_p", "top_k", "thinking", "tool_choice"}


class FakeMessages:
    def __init__(self, responses):
        self.calls = []
        self._responses = list(responses)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class FakeAnthropic:
    def __init__(self, *responses):
        self.beta = SimpleNamespace(messages=FakeMessages(responses))

    @property
    def calls(self):
        return self.beta.messages.calls


def claude_response(text="ok", stop_reason="end_turn", model="claude-haiku-5-5", inp=1000, out=200):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="bio") if stop_reason == "refusal" else None,
        model=model,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out),
        content=[SimpleNamespace(type="text", text=text)],
    )


class FakeChat:
    """Same surface litellm_client uses on LangChain's ChatOpenAI: bind(...).invoke(messages)."""

    def __init__(self, response=None, error=None):
        self.response, self.error, self.bound, self.messages = response, error, None, None

    def bind(self, **kwargs):
        self.bound = kwargs
        return self

    def invoke(self, messages):
        self.messages = messages
        if self.error:
            raise self.error
        return self.response


def chat_response(text, finish="stop", model="qwen3.5"):
    return SimpleNamespace(content=text, response_metadata={"finish_reason": finish, "model_name": model},
                           usage_metadata={"input_tokens": 40, "output_tokens": 10})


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
    assert (record.provider, record.model, record.cost, record.effort) == ("LiteLLM", "qwen3.5", 0.0, "")
    assert llm_clients.get_provider("someone_else") == "Foundry-Anthropic"


def test_litellm_truncation_and_content_filter(set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    with pytest.raises(ModelOutputError, match="max_tokens"):
        llm_clients.call_model(FakeChat(chat_response("x", finish="length")), UsageTracker(),
                               agent="reviewer_b", system="s", user="u")
    blocked = openai.BadRequestError.__new__(openai.BadRequestError)
    Exception.__init__(blocked, "Error code: 400 - content_filter triggered")
    with pytest.raises(ModelRefusal, match="content filter"):
        llm_clients.call_model(FakeChat(error=blocked), UsageTracker(), agent="reviewer_b", system="s", user="u")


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
    assert "proxy-from-our-config.invalid" in str(chat.openai_api_base)


def test_our_utils_package_is_not_shadowed():
    """0.0.1 shipped a top-level `utils`; make sure nothing installed shadows src/utils again."""
    import utils

    assert utils.__file__ is None or "site-packages" not in utils.__file__
    assert "src" in str(utils.__path__[0])
