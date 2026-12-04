"""Contracts for judging one claim against the evidence library.

As with claims, two shapes on purpose: JudgeOutput is what the model returns and is untrusted;
ClaimJudgement is what code builds after checking every citation word for word against the
library document it names. The model's evidence status is kept as it said it, but a judgement
only counts as `verified` when every check passes; otherwise a person reviews it.

Severity and routing are not here yet: they arrive with the rubric checks (build step 3).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceStatus = Literal["supported", "contradicted", "not_found", "conflicting", "expired"]
JudgementOutcome = Literal["verified", "needs_review", "failed"]


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    quote: str


class JudgeOutput(BaseModel):
    """The judge model's answer. Not trusted until checks/citation_check.py passes it."""

    model_config = ConfigDict(extra="forbid")

    status: EvidenceStatus
    citations: list[Citation]
    explanation: str


class CitationResult(BaseModel):
    doc_id: str
    quote: str
    ok: bool
    reason: str = ""
    doc_status: str = ""  # active | reaffirmed | retired, when the document exists
    overdue: bool = False  # a current document past its review_due date


class ClaimJudgement(BaseModel):
    claim_id: str
    item_id: str
    outcome: JudgementOutcome
    status: EvidenceStatus | None = None  # None only when the judge call failed
    explanation: str = ""
    citations: list[CitationResult] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    library_version: str = ""
    tool_calls: list[dict] = Field(default_factory=list)
    prompt_sha256: str = ""
