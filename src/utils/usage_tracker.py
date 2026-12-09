"""Per-run token, latency and cost accounting, shared across reviewer threads.

The plan requires every run to log model, timing and cost. Each CallRecord keeps what
was asked for (provider, requested model, effort) next to what happened (served model,
stop status), so a run record shows how every call was made, including failed ones.
"""

import threading
from dataclasses import asdict, dataclass


@dataclass
class CallRecord:
    agent: str
    model: str            # the model that served the request (billed)
    input_tokens: int
    output_tokens: int
    latency_ms: float
    cost: float | None    # None = no price known (never shown as free)
    provider: str = ""
    requested_model: str = ""
    effort: str = ""
    stop: str = ""        # ok | refusal | max_tokens | error


class UsageTracker:
    def __init__(self):
        self._lock = threading.Lock()
        self.calls: list[CallRecord] = []

    def record(self, record: CallRecord) -> None:
        with self._lock:
            self.calls.append(record)

    @property
    def total_cost(self) -> float:
        """Cost of the priced calls; see unpriced_calls for the ones left out."""
        with self._lock:
            return sum(c.cost for c in self.calls if c.cost is not None)

    @property
    def unpriced_calls(self) -> int:
        with self._lock:
            return sum(1 for c in self.calls if c.cost is None)

    def cost_line(self) -> str:
        """One-line summary for the CLI, naming unpriced calls so a total is never overstated as complete."""
        line = "cost=$%.4f over %d call(s)" % (self.total_cost, len(self.calls))
        unpriced = self.unpriced_calls
        return line + (" (%d unpriced, not included)" % unpriced if unpriced else "")

    def cost_by_agent(self) -> dict[str, float]:
        totals: dict[str, float] = {}
        with self._lock:
            for c in self.calls:
                totals[c.agent] = totals.get(c.agent, 0.0) + (c.cost or 0.0)
        return totals

    def as_dicts(self) -> list[dict]:
        with self._lock:
            return [asdict(c) for c in self.calls]
