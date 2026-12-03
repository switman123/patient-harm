"""Our own error types for model responses that arrived but cannot be used.

Transport and API failures are not wrapped here: the SDKs raise typed exceptions
(anthropic.APIError, openai.APIError and subclasses), and callers catch
llm_clients.API_ERRORS instead of classifying error strings. A content-filter block
from the LiteLLM proxy is the one exception: it is converted to ModelRefusal, because
it is a safety refusal, not an infrastructure failure.

Pipelines turn every one of these into a structured, human-routed result. None of
them may be swallowed: "no finding" must never be the result of a failed call.
"""


class LLMConfigError(Exception):
    """The LLM client cannot be built (missing key, wrong endpoint, unknown provider)."""


class ModelRefusal(Exception):
    """The model declined the request (Anthropic stop_reason 'refusal' or a proxy content filter)."""


class ModelOutputError(Exception):
    """The response was empty, truncated, or not valid against the requested schema."""
