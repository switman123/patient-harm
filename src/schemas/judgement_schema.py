"""Contracts for judging one claim against the evidence library.

As with claims, two shapes on purpose: JudgeOutput is what the model returns and is untrusted;
ClaimJudgement is what code builds after checking every citation word for word against the
library document it names. The model's evidence status is kept as it said it, but a judgement
only counts as `verified` when every check passes; otherwise a person reviews it.

The judge may also cite the item's own references as fetched by library intake (step 7c). They
are uncurated; a status resting only on them is never verified (checks/citation_check.py).

Currency flags are the only use of the web: a passage from a trusted site suggesting the library's
guidance on the claim may be outdated or contradicted. They never change the status or count as a
citation; code checks each one against the page the judge's search returned, and a flag sends the
claim to a person.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceStatus = Literal["supported", "contradicted", "not_found", "conflicting", "expired"]
JudgementOutcome = Literal["verified", "needs_review", "failed"]


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    quote: str


class CurrencyFlag(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    quote: str
    note: str


class JudgeOutput(BaseModel):
    """The judge model's answer. Not trusted until checks/citation_check.py passes it."""

    model_config = ConfigDict(extra="forbid")

    status: EvidenceStatus
    citations: list[Citation]
    explanation: str
    currency_flags: list[CurrencyFlag] = Field(default_factory=list)


class CitationResult(BaseModel):
    doc_id: str
    quote: str
    ok: bool
    reason: str = ""
    doc_status: str = ""  # active | reaffirmed | retired (curated library) or uncurated (fetched source)
    overdue: bool = False  # a current document past its review_due date
    source: str = ""  # who published it, for people and the harm reviewers
    authority_level: int | None = None  # rubric authority_levels; 6 for every uncurated source
    curation_status: str = ""  # curated (the library) or uncurated (fetched by library intake, step 7c)
    source_document_id: str = ""  # SourceDocument row the quote was checked against (fetched sources)
    text_sha256: str = ""  # that row's text, so the check can be repeated


class CurrencyFlagResult(BaseModel):
    url: str
    quote: str
    note: str = ""
    ok: bool
    reason: str = ""
    retrieved: str = ""  # when the page was fetched
    sha256: str = ""  # the saved copy of the page the quote was checked against


class ClaimJudgement(BaseModel):
    claim_id: str
    item_id: str
    outcome: JudgementOutcome
    status: EvidenceStatus | None = None  # None only when the judge call failed
    explanation: str = ""
    citations: list[CitationResult] = Field(default_factory=list)
    currency_flags: list[CurrencyFlagResult] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    library_version: str = ""
    tool_calls: list[dict] = Field(default_factory=list)
    prompt_sha256: str = ""
