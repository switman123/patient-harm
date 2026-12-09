"""The single entry point for model access. Agents never import a provider SDK.

Unlike a single-provider project, harm review needs reviewers from different vendors in the
same run, so the provider is chosen PER AGENT: AgentProviders:<agent>, falling back to
LLM:Provider (default "Foundry-Anthropic").

- "Foundry-Anthropic": Claude on Microsoft Foundry (Azure) via anthropic.AnthropicFoundry.
  ABP's approved hosting for exam content. Model names are Azure deployment names, and
  server-side refusal fallbacks are unavailable, so a refusal is raised as ModelRefusal and
  the pipeline routes the claim to a person.
- "Anthropic": the first-party API. Used only for synthetic-data development if ever needed;
  server-side refusal fallbacks are enabled here by default (Fallbacks:Enabled).
- "LiteLLM": ABP's LiteLLM proxy through abp-ai-client (utils/litellm_client.py), for the
  non-Claude second reviewer (Azure or Ollama models on the proxy).

Claude is called through the native Messages API, not the proxy, because effort, structured
outputs and refusal stop reasons exist only there. Current Claude models reject temperature,
top_p, top_k, thinking budgets, forced tool_choice and prefill, so depth is set with
output_config.effort and stability comes from structured output, not sampling.

Every backend returns a ModelResult, so usage accounting, cost and the refusal/truncation
policy are applied once here, identically for every provider. Every call, completed or failed,
is also emitted to utils/telemetry.py from here, so no agent has to record its own calls.
"""

import json
import logging
import ssl
import time
import uuid
from functools import lru_cache

import anthropic
import openai

from utils import litellm_client, telemetry
from utils.config_loader import config
from utils.llm_errors import LLMConfigError, ModelOutputError, ModelRefusal
from utils.llm_result import STOP_ERROR, STOP_MAX_TOKENS, STOP_OK, STOP_REFUSAL, ModelResult
from utils.usage_tracker import CallRecord, UsageTracker

logger = logging.getLogger(__name__)

ANTHROPIC = "Anthropic"
FOUNDRY_ANTHROPIC = "Foundry-Anthropic"
LITELLM = "LiteLLM"
_PROVIDER_ALIASES = {
    "anthropic": ANTHROPIC,
    "foundry-anthropic": FOUNDRY_ANTHROPIC,
    "foundry": FOUNDRY_ANTHROPIC,
    "litellm": LITELLM,
}
DEFAULT_PROVIDER = FOUNDRY_ANTHROPIC

# Repo rule: Haiku by default to keep cost low. Override per agent with AgentModels.
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_LITELLM_MODEL = "qwen3.5"
DEFAULT_EFFORT = "medium"
DEFAULT_MAX_TOKENS = 16000  # thinking tokens count against this; leave headroom
DEFAULT_MAX_TURNS = 8      # model turns in one tool loop before it counts as a failure
DEFAULT_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Proxy reviewers are pinned so repeated runs land in the same severity band.
DEFAULT_LITELLM_TEMPERATURE = 0.0
DEFAULT_LITELLM_SEED = 42

# USD per million tokens (input, output); overridable via config "Pricing".
DEFAULT_PRICING = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
}

# SDK exception bases for every provider, so callers catch API failures without importing an SDK.
API_ERRORS = (anthropic.APIError, openai.APIError)


def get_provider(agent: str | None = None) -> str:
    """Provider for `agent`: AgentProviders:<agent>, else LLM:Provider, else Foundry-Anthropic."""
    raw = (config.get(f"AgentProviders:{agent}") if agent else None) or config.get("LLM:Provider") or DEFAULT_PROVIDER
    provider = _PROVIDER_ALIASES.get(str(raw).strip().lower())
    if provider is None:
        raise LLMConfigError("Provider must be 'Foundry-Anthropic', 'Anthropic' or 'LiteLLM', got %r" % raw)
    return provider


def _require_key(setting: str) -> str:
    api_key = config.get(setting)
    if not api_key or str(api_key).strip().upper() == "XXXX":
        raise LLMConfigError("%s is not set in configs/config.json" % setting)
    return api_key


def _http_client(tls_curve: str | None):
    """Optional HTTP client whose TLS key exchange is limited to one group.

    Some TLS-inspecting proxies (seen with Zscaler on the path to *.services.ai.azure.com)
    reset handshakes that offer X25519 first, and Python fails with SSLEOFError while curl
    works. Limiting the group (e.g. "prime256v1") keeps TLS 1.3 and full verification.
    """
    if not tls_curve:
        return None
    ctx = ssl.create_default_context()
    try:
        ctx.set_ecdh_curve(tls_curve)
    except (ValueError, ssl.SSLError) as exc:
        raise LLMConfigError("Anthropic:TlsCurve %r is not usable: %s" % (tls_curve, exc)) from exc
    return anthropic.DefaultHttpxClient(verify=ctx)


@lru_cache(maxsize=4)
def _build_anthropic_client(provider: str, api_key: str, base_url: str | None, resource: str | None,
                            tls_curve: str | None):
    http_client = _http_client(tls_curve)
    extra = {"http_client": http_client} if http_client is not None else {}
    if provider == FOUNDRY_ANTHROPIC:
        # The SDK treats base_url and resource as mutually exclusive.
        if base_url:
            return anthropic.AnthropicFoundry(api_key=api_key, base_url=base_url, **extra)
        return anthropic.AnthropicFoundry(api_key=api_key, resource=resource, **extra)
    if base_url:
        extra["base_url"] = base_url
    return anthropic.Anthropic(api_key=api_key, **extra)


def _anthropic_settings(provider: str) -> tuple:
    api_key = _require_key("Anthropic:ApiKey")
    base_url = config.get("Anthropic:BaseUrl") or None
    resource = config.get("Anthropic:Resource") or None
    if resource and str(resource).strip().upper() == "XXXX":
        resource = None
    if base_url and "/openai/" in base_url:
        raise LLMConfigError(
            "Anthropic:BaseUrl %s is an OpenAI-compatible endpoint, which does not serve the Messages API. "
            "Use https://<resource>.services.ai.azure.com/anthropic/ or set Anthropic:Resource." % base_url)
    if provider == FOUNDRY_ANTHROPIC and not (base_url or resource):
        raise LLMConfigError("Foundry-Anthropic needs Anthropic:BaseUrl or Anthropic:Resource in configs/config.json")
    return api_key, base_url, resource, config.get("Anthropic:TlsCurve") or None


def get_agent_model(agent: str) -> str:
    if get_provider(agent) == LITELLM:
        return config.get(f"AgentModels:{agent}") or config.get("LiteLLMModel", DEFAULT_LITELLM_MODEL)
    return config.get(f"AgentModels:{agent}") or config.get("AnthropicModel", DEFAULT_MODEL)


def get_agent_effort(agent: str) -> str | None:
    """Claude: AgentEffort:<agent> (default medium). LiteLLM: AgentReasoningEffort:<agent> or None."""
    if get_provider(agent) == LITELLM:
        return config.get(f"AgentReasoningEffort:{agent}") or None
    return config.get(f"AgentEffort:{agent}", DEFAULT_EFFORT)


def get_agent_max_tokens(agent: str) -> int:
    return int(config.get(f"AgentMaxTokens:{agent}", DEFAULT_MAX_TOKENS))


def get_llm_client(agent: str):
    """Return the cached client for `agent`'s provider. Pass it back to call_model."""
    provider = get_provider(agent)
    if provider == LITELLM:
        return litellm_client.build_client(
            get_agent_model(agent),
            temperature=config.get("LiteLLM:Temperature", DEFAULT_LITELLM_TEMPERATURE),
            seed=config.get("LiteLLM:Seed", DEFAULT_LITELLM_SEED),
            reasoning_effort=get_agent_effort(agent),
        )
    return _build_anthropic_client(provider, *_anthropic_settings(provider))


def _rates(model: str):
    in_rate = config.get(f"Pricing:{model}:Input")
    out_rate = config.get(f"Pricing:{model}:Output")
    if in_rate is not None and out_rate is not None:
        return in_rate, out_rate
    return DEFAULT_PRICING.get(model)


def estimate_cost(model: str, input_tokens: int, output_tokens: int, requested: str | None = None) -> float | None:
    """Bill at `model`, the one that served the request; fall back to the requested name's price.

    None when neither has a price: an unpriced call must not look like a free one.
    """
    rates = _rates(model)
    if rates is None and requested and requested != model:
        rates = _rates(requested)
    if rates is None:
        logger.warning("No pricing for model %s; cost recorded as unknown (add Pricing:%s)", model, model)
        return None
    in_rate, out_rate = rates
    return input_tokens / 1_000_000 * in_rate + output_tokens / 1_000_000 * out_rate


def _anthropic_kwargs(provider: str, *, model: str, system: str, messages: list, effort: str,
                      max_tokens: int, schema: dict | None, tools: list | None = None) -> dict:
    output_config = {"effort": effort}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    kwargs = dict(model=model, max_tokens=max_tokens, system=system, messages=messages,
                  output_config=output_config)
    if tools:
        kwargs["tools"] = tools  # tool_choice stays at the default "auto"; forced choice is rejected
    # Server-side fallbacks exist only on the first-party API, not on Foundry.
    if provider == ANTHROPIC and config.get("Fallbacks:Enabled", True):
        kwargs["betas"] = [config.get("Fallbacks:Beta", DEFAULT_FALLBACK_BETA)]
        kwargs["fallbacks"] = "default"
    return kwargs


def _to_result(response, model: str) -> ModelResult:
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        stop, detail = STOP_REFUSAL, "category=%s" % getattr(details, "category", None)
    elif response.stop_reason == "max_tokens":
        stop, detail = STOP_MAX_TOKENS, ""
    else:
        stop, detail = STOP_OK, ""
    return ModelResult(
        served_model=getattr(response, "model", None) or model,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        text="".join(b.text for b in response.content if b.type == "text"),
        stop=stop,
        detail=detail,
    )


def _call_anthropic(client, provider: str, *, model: str, system: str, user: str, effort: str,
                    max_tokens: int, schema: dict | None) -> ModelResult:
    kwargs = _anthropic_kwargs(provider, model=model, system=system, effort=effort, max_tokens=max_tokens,
                               schema=schema, messages=[{"role": "user", "content": user}])
    return _to_result(client.beta.messages.create(**kwargs), model)


def _record(tracker: UsageTracker, result: ModelResult, *, agent: str, provider: str, model: str,
            effort: str | None, latency_ms: float, interaction: telemetry.Interaction | None = None) -> float | None:
    """Record a completed call in `tracker` (and on `interaction`); return its cost (None = unpriced).

    The provider's own figure wins (the LiteLLM proxy prices each call); otherwise Pricing:<model>.
    """
    served = result.served_model
    if result.reported_cost is not None:
        cost = result.reported_cost
    else:
        cost = estimate_cost(served, result.input_tokens, result.output_tokens, requested=model)
    if interaction is not None:
        interaction.served_model = served
        interaction.input_tokens = result.input_tokens
        interaction.output_tokens = result.output_tokens
        interaction.latency_ms = latency_ms
        interaction.cost = cost
        interaction.stop = result.stop
    tracker.record(CallRecord(
        agent=agent,
        model=served,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=latency_ms,
        cost=cost,
        provider=provider,
        requested_model=model,
        effort=effort or "",
        stop=result.stop,
    ))
    logger.debug("%s call: provider=%s model=%s served=%s in=%s out=%s latency=%.0fms",
                 agent, provider, model, served, result.input_tokens, result.output_tokens, latency_ms)
    if served != model and provider == ANTHROPIC:
        logger.warning("%s request served by fallback model %s (requested %s)", agent, served, model)
    return cost


def _raise_for_stop(result: ModelResult, agent: str) -> None:
    if result.stop == STOP_REFUSAL:
        raise ModelRefusal("%s request refused (%s)" % (agent, result.detail))
    if result.stop == STOP_MAX_TOKENS:
        raise ModelOutputError("%s response truncated at max_tokens" % agent)
    if result.stop == STOP_ERROR:
        raise ModelOutputError("%s response unusable: %s" % (agent, result.detail))


def _final_output(result: ModelResult, agent: str, schema: dict | None):
    text = result.text.strip()
    if not text:
        raise ModelOutputError("%s returned no text" % agent)
    if schema is None:
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ModelOutputError("%s returned invalid JSON: %s" % (agent, exc)) from exc


def call_model(client, tracker: UsageTracker, *, agent: str, system: str, user: str,
               schema: dict | None = None):
    """Make one model call for `agent`; return its text, or parsed JSON when `schema` is given.

    Raises ModelRefusal / ModelOutputError for unusable responses. SDK errors (API_ERRORS)
    propagate. The call is recorded in `tracker` whatever the outcome of a completed request.
    """
    provider = get_provider(agent)
    model = get_agent_model(agent)
    effort = get_agent_effort(agent)
    max_tokens = get_agent_max_tokens(agent)

    rec = telemetry.begin(telemetry.KIND_MODEL_CALL, agent=agent, provider=provider, requested_model=model,
                          effort=effort or "", max_tokens=max_tokens, prompt_sha256=telemetry.sha256(system),
                          user_sha256=telemetry.sha256(user),
                          request={"system": system, "user": user, "schema": schema})
    try:
        start = time.time()
        if provider == LITELLM:
            result = litellm_client.call(client, agent=agent, model=model, system=system, user=user,
                                         max_tokens=max_tokens, schema=schema)
        else:
            result = _call_anthropic(client, provider, model=model, system=system, user=user, effort=effort,
                                     max_tokens=max_tokens, schema=schema)
        latency_ms = (time.time() - start) * 1000
        rec.response = {"text": result.text, "stop": result.stop, "detail": result.detail}
        if result.provider_meta or result.reported_cost is not None:
            rec.response["provider"] = {**result.provider_meta, "reported_cost_usd": result.reported_cost}

        _record(tracker, result, agent=agent, provider=provider, model=model, effort=effort,
                latency_ms=latency_ms, interaction=rec)
        _raise_for_stop(result, agent)
        return _final_output(result, agent, schema)
    except BaseException as exc:
        rec.fail(exc)
        raise
    finally:
        telemetry.emit(rec)


def get_agent_max_turns(agent: str) -> int:
    return int(config.get(f"AgentMaxTurns:{agent}", DEFAULT_MAX_TURNS))


def run_tool_loop(client, tracker: UsageTracker, *, agent: str, system: str, user: str, tools: list,
                  execute, schema: dict | None = None):
    """Run a Claude tool-use loop for `agent` and return its final answer (parsed JSON with `schema`).

    `tools` are Messages API tool definitions; `execute(name, input) -> dict` runs one call and
    returns its result (a dict with isError=True for a structured tool error, which is sent back
    with is_error so the model can recover). Every turn is recorded in `tracker`. A refusal or
    truncation on any turn raises, and so does running out of turns (AgentMaxTurns:<agent>):
    an agent that never answers is a failure, not "no finding".

    Claude only: the proxy reviewer is a single structured call, not a tool loop.
    """
    provider = get_provider(agent)
    if provider == LITELLM:
        raise LLMConfigError("%s is routed to LiteLLM, but tool loops need a Claude provider" % agent)
    model, effort = get_agent_model(agent), get_agent_effort(agent)
    max_tokens, max_turns = get_agent_max_tokens(agent), get_agent_max_turns(agent)
    messages: list = [{"role": "user", "content": user}]
    loop_id = str(uuid.uuid4())
    prompt_sha, user_sha = telemetry.sha256(system), telemetry.sha256(user)

    for turn in range(1, max_turns + 1):
        # Turn 1 carries the request; later turns' input is the previous turn's tool results,
        # which that turn's record already holds, so it is not stored twice.
        rec = telemetry.begin(telemetry.KIND_TOOL_LOOP_TURN, agent=agent, provider=provider, requested_model=model,
                              effort=effort or "", max_tokens=max_tokens, loop_id=loop_id, turn=turn,
                              prompt_sha256=prompt_sha, user_sha256=user_sha,
                              request={"system": system, "user": user, "schema": schema,
                                       "tools": [t.get("name") for t in tools]} if turn == 1 else None)
        try:
            kwargs = _anthropic_kwargs(provider, model=model, system=system, messages=messages, effort=effort,
                                       max_tokens=max_tokens, schema=schema, tools=tools)
            start = time.time()
            response = client.beta.messages.create(**kwargs)
            result = _to_result(response, model)
            rec.response = {"stop_reason": response.stop_reason, "content": telemetry.content_blocks(response.content)}
            _record(tracker, result, agent=agent, provider=provider, model=model, effort=effort,
                    latency_ms=(time.time() - start) * 1000, interaction=rec)
            _raise_for_stop(result, agent)

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            if not tool_uses:
                return _final_output(result, agent, schema)

            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in tool_uses:
                started, t0 = telemetry.utcnow(), time.perf_counter()
                output = execute(block.name, block.input)
                rec.add_tool_call(block.id, block.name, block.input, output, started, (time.perf_counter() - t0) * 1000)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(output, ensure_ascii=False),
                                "is_error": bool(isinstance(output, dict) and output.get("isError"))})
            messages.append({"role": "user", "content": results})
        except BaseException as exc:
            rec.fail(exc)
            raise
        finally:
            telemetry.emit(rec)

    error = ModelOutputError("%s did not finish within %d turns" % (agent, max_turns))
    rec = telemetry.begin(telemetry.KIND_TOOL_LOOP, agent=agent, provider=provider, requested_model=model,
                          effort=effort or "", loop_id=loop_id, turn=max_turns, prompt_sha256=prompt_sha,
                          user_sha256=user_sha)
    rec.latency_ms = 0.0
    rec.fail(error)
    telemetry.emit(rec)
    raise error
