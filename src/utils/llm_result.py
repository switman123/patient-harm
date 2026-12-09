"""Provider-neutral shape of one model response.

Why this exists: the Anthropic Messages API and the LiteLLM proxy (OpenAI-compatible,
used for the second-vendor reviewer) report refusals, truncation and usage differently. Each backend normalizes its
response into a ModelResult so llm_clients.call_model can do usage accounting and
the refusal/truncation policy once, identically for every provider.
"""

from dataclasses import dataclass, field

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
    # USD the provider itself reported for this call (LiteLLM's x-litellm-response-cost);
    # None when it reported nothing, so llm_clients falls back to our Pricing table.
    reported_cost: float | None = None
    # Routing facts the provider reported (proxy model group, deployment, region, call id).
    provider_meta: dict = field(default_factory=dict)
