"""Contracts for the stem case check and the breakdowns it triggers (step 2b).

The case check asks each reviewer model, with no tools, whether every case detail in the stem
is consistent and plausible for this patient: units and normal ranges for the age and sex, values
possible for the age and weight, findings that fit together. It answers from model knowledge, so
it can raise a concern ("model judgement only") but never clears anything.

Its main use is to tell code where to look closer. Code, not a model, decides which case details
are broken down into smaller units and checked against sources one by one (checks/case_check.py),
by fixed rules recorded on each Breakdown.

As elsewhere, two shapes: *Output is what a model returns (untrusted); the rest is built by code.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["consistent", "inconsistent", "unsure"]
Confidence = Literal["low", "medium", "high"]
BreakdownRule = Literal["coverage", "not_cleared", "high_risk", "audit"]


class CaseDetailVerdictOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    verdict: Verdict
    confidence: Confidence
    reason: str
    values_checked: list[str]  # each value the model checked, copied from the detail (e.g. "15 mg/dL")


class CaseCheckOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    details: list[CaseDetailVerdictOutput]


class CaseDetailVerdict(BaseModel):
    claim_id: str
    verdict: Verdict
    confidence: Confidence
    reason: str = ""
    values_checked: list[str] = Field(default_factory=list)  # only those code found in the detail's quote


class CaseCheck(BaseModel):
    """One reviewer model's case check of the stem."""

    reviewer: str                        # slot, e.g. "reviewer_a"
    model: str = ""
    outcome: Literal["ok", "failed"]
    verdicts: list[CaseDetailVerdict] = Field(default_factory=list)
    unrated_claim_ids: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    prompt_sha256: str = ""


class Breakdown(BaseModel):
    """A case detail code broke into smaller units, each judged on its own with the whole case attached.

    `rules` says why (fixed rules, never a model's choice); `reasons` gives the specifics.
    `unit_ids` are the claims built from it; empty when the detail has no smaller unit.
    """

    claim_id: str
    rules: list[BreakdownRule]
    reasons: list[str] = Field(default_factory=list)
    unit_ids: list[str] = Field(default_factory=list)
