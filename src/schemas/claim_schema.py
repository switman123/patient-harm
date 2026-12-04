"""Contracts for claims extracted from an exam item.

The plan checks claims, not whole items: each claim is one clinical assertion, tagged with the
part of the item it came from and its role. Role is the trap this design exists for: a
dangerous distractor is fine teaching, a dangerous key is not, so a judge must know whether
the item presents a claim as correct or as wrong.

Two shapes on purpose. ExtractedClaim is what the model returns and is untrusted. Claim is
what code builds from it after checking the quote word for word and assigning part and role
from the item's key, so the model never decides whether something is a key or a distractor.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

ModelPart = Literal["stem", "option", "rationale"]
ClaimPart = Literal["stem", "key", "distractor", "rationale"]
ClaimRole = Literal["presented_as_correct", "presented_as_wrong"]
ClaimSetStatus = Literal["ok", "needs_review", "failed"]
# scenario: a bare patient detail (age, weight, symptom, finding) with nothing to check against guidance.
# care: something done to or around the patient (sleep setup, feeding, a drug given), checkable even
#       when stated as background. assertion: a clinical statement presented as true or as an answer.
ClaimKind = Literal["scenario", "care", "assertion"]


class ExtractedClaim(BaseModel):
    """One claim as the extraction model returned it. Not trusted until checked."""

    model_config = ConfigDict(extra="forbid")

    part: ModelPart
    option: str  # option letter when part == "option", else ""
    kind: ClaimKind
    topic: str
    proposition: str
    quote: str


class ExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ExtractedClaim]


class Claim(BaseModel):
    """A checked claim: quote verified in the item, part and role assigned by code."""

    model_config = ConfigDict(extra="forbid")

    id: str
    item_id: str
    item_version: int
    part: ClaimPart
    option: str | None
    role: ClaimRole
    kind: ClaimKind = "assertion"
    topic: str
    proposition: str
    quote: str


class RejectedClaim(BaseModel):
    """A claim the model returned that failed a code check. Kept for a person, never dropped."""

    model_config = ConfigDict(extra="forbid")

    index: int
    reason: str
    raw: dict


class ClaimSet(BaseModel):
    """Everything extraction produced for one item version.

    status:
      ok            every claim passed its checks and every option has a claim
      needs_review  usable claims, but something was rejected or not covered; a person looks
      failed        no usable output (model error, refusal, bad shape); a person reviews the item
    """

    model_config = ConfigDict(extra="forbid")

    item_id: str
    item_version: int
    status: ClaimSetStatus
    claims: list[Claim] = []
    rejected: list[RejectedClaim] = []
    problems: list[str] = []
    prompt_sha256: str = ""
