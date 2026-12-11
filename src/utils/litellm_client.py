"""Second-vendor reviewer access through ABP's LiteLLM proxy, via the abp-ai-client package.

The plan needs at least two reviewers from different vendors. Claude is reached with the
native Anthropic SDK (llm_clients.py); the second reviewer is a non-Claude model (Azure or Ollama) behind
the LiteLLM proxy. abp-ai-client is ABP's shared helper for that proxy, so we use its
get_llm_client rather than building our own ChatOpenAI.

abp-ai-client has its own config loader that would search for a configs/ folder on its own.
We hand it OUR config singleton once (abp_ai_client.llm_clients.set_config) so there is one
source of truth; it reads the keys it expects (ServiceUrls:LiteLLMProxyUrl, LiteLLMApiKey,
LiteLLMModel). Our `config` is a lazy proxy, so tests that reset the singleton stay correct.
The import is deferred so a missing package becomes an LLMConfigError, not an import crash
of the whole app when no agent is routed to the proxy.

Cost and the served model come from the proxy's response headers. The proxy prices every call
itself (x-litellm-response-cost) and names the deployment that answered; "gpt-5.2-chat" is only
its model group, and LangChain's model_name echoes that group. So we ask LangChain for the
headers and keep an allow-listed few: never the whole header set.

Agents never import this module. llm_clients.py is the only app-facing entry point.
"""

import json
import logging
import threading

import openai

from utils.config_loader import config
from utils.llm_errors import LLMConfigError
from utils.llm_result import STOP_ERROR, STOP_MAX_TOKENS, STOP_OK, STOP_REFUSAL, ModelResult

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_abp_module = None

# The proxy wraps Azure/Ollama content-policy blocks inconsistently across versions, so a
# string check is the only reliable signal on this path (same markers abp-ai-client uses).
_CONTENT_FILTER_MARKERS = (
    "content_filter",
    "ContentPolicyViolation",
    "ResponsibleAIPolicyViolation",
    "content management policy",
)


def _load_abp_llm_clients():
    """Import abp_ai_client.llm_clients and point it at our config (once)."""
    global _abp_module
    with _lock:
        if _abp_module is not None:
            return _abp_module
        try:
            from abp_ai_client import llm_clients as module
        except ImportError as exc:
            raise LLMConfigError(
                "abp-ai-client is not installed; run conda env update -f environment.yml --prune") from exc
        module.set_config(config)
        _abp_module = module
        return module


# Response headers we keep, as provider_meta keys. Anything else the proxy sends is dropped.
_COST_HEADER = "x-litellm-response-cost"
_SERVED_MODEL_HEADER = "llm_provider-x-ms-served-model"   # Azure deployments only
_META_HEADERS = {
    "x-litellm-model-group": "model_group",
    "x-litellm-model-id": "proxy_deployment_id",
    "x-litellm-call-id": "proxy_call_id",
    "x-litellm-version": "proxy_version",
    "x-litellm-attempted-retries": "proxy_retries",
    "x-litellm-response-cost-original": "proxy_cost_original",
    _SERVED_MODEL_HEADER: "served_model",
    "llm_provider-x-ms-region": "provider_region",
    "llm_provider-x-request-id": "provider_request_id",
}


def build_client(model: str, temperature: float | None, seed: int | None, reasoning_effort: str | None):
    """Return abp-ai-client's cached ChatOpenAI for `model`, set to return response headers.

    model_copy is shallow, so the copy shares the cached client's HTTP connection pool.
    """
    abp = _load_abp_llm_clients()
    try:
        client = abp.get_llm_client(model, temperature=temperature, seed=seed, reasoning_effort=reasoning_effort)
    except RuntimeError as exc:  # abp-ai-client raises RuntimeError for missing proxy settings
        raise LLMConfigError(str(exc)) from exc
    return client.model_copy(update={"include_response_headers": True})


def _header_facts(headers) -> tuple[float | None, dict]:
    """(proxy-reported cost in USD or None, allow-listed routing facts) from the response headers."""
    if not headers:
        return None, {}
    lowered = {str(k).lower(): str(v) for k, v in dict(headers).items()}
    meta = {key: lowered[h] for h, key in _META_HEADERS.items() if lowered.get(h)}
    raw = lowered.get(_COST_HEADER)
    try:
        cost = float(raw) if raw not in (None, "", "None") else None
    except ValueError:
        logger.warning("Proxy cost header was not a number; using configured pricing")
        cost = None
    if cost is not None and cost < 0:
        cost = None
    return cost, meta


def _is_content_filter(exc: Exception) -> bool:
    text = str(exc)
    return any(marker in text for marker in _CONTENT_FILTER_MARKERS)


def call(client, *, agent: str, model: str, system: str, user: str, max_tokens: int,
         schema: dict | None) -> ModelResult:
    """One request through the proxy, normalized to a ModelResult.

    Structured output uses the OpenAI-compatible json_schema response_format. Whether the
    proxy and the model behind it honor it is checked again by llm_clients, which parses
    and rejects non-JSON output, so a model that ignores the schema fails loudly.
    """
    bind_kwargs = {"max_tokens": max_tokens}
    if schema is not None:
        bind_kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": agent, "schema": schema, "strict": True},
        }
    try:
        response = client.bind(**bind_kwargs).invoke([("system", system), ("human", user)])
    except openai.BadRequestError as exc:
        if _is_content_filter(exc):
            return ModelResult(served_model=model, input_tokens=0, output_tokens=0, text="",
                               stop=STOP_REFUSAL, detail="proxy content filter")
        raise
    except openai.ContentFilterFinishReasonError:
        # With structured output the OpenAI library parses the reply itself and raises this when the
        # filter cut it off (finish_reason content_filter), before we can read finish_reason below.
        return ModelResult(served_model=model, input_tokens=0, output_tokens=0, text="",
                           stop=STOP_REFUSAL, detail="proxy content filter")

    metadata = getattr(response, "response_metadata", None) or {}
    usage = getattr(response, "usage_metadata", None) or {}
    finish = metadata.get("finish_reason")
    content = response.content
    if isinstance(content, list):  # some LangChain versions return content parts
        content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)

    if finish == "content_filter":
        stop, detail = STOP_REFUSAL, "finish_reason=content_filter"
    elif finish == "length":
        stop, detail = STOP_MAX_TOKENS, ""
    elif not isinstance(content, str):
        stop, detail = STOP_ERROR, "unexpected content type %s" % type(content).__name__
        content = json.dumps(content, default=str)
    else:
        stop, detail = STOP_OK, ""
    cost, meta = _header_facts(metadata.get("headers"))
    return ModelResult(
        served_model=meta.get("served_model") or metadata.get("model_name") or model,
        input_tokens=int(usage.get("input_tokens", 0)),
        output_tokens=int(usage.get("output_tokens", 0)),
        text=content,
        stop=stop,
        detail=detail,
        reported_cost=cost,
        provider_meta=meta,
    )
