"""Provider-neutral shape of one model response.

Why this exists: the Anthropic Messages API and the LiteLLM proxy (OpenAI-compatible,
used for the second-vendor reviewer) report refusals, truncation and usage differently. Each backend normalizes its
response into a ModelResult so llm_clients.call_model can do usage accounting and
the refusal/truncation policy once, identically for every provider.
"""

from dataclasses import dataclass

STOP_OK = "ok"
STOP_REFUSAL = "refusal"
STOP_MAX_TOKENS = "max_tokens"
STOP_ERROR = "error"


@dataclass
class ModelResult:
    served_model: str
    input_tokens: int
    output_tokens: int
    text: str
    stop: str = STOP_OK
    detail: str = ""
