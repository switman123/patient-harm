"""Contract for a raw candidate comment as it enters the system.

A raw comment is untrusted text. It carries only what the quarantined extraction step may
see: no ground-truth labels, no item content. extra="forbid" is the guard that keeps
evaluation labels (which live in expected_findings.json) from leaking into model input.
"""

from pydantic import BaseModel, ConfigDict


class Comment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    item_id: str
    text: str
