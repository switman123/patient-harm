"""Contracts for claims extracted from an exam item.

The plan checks claims, not whole items. A claim is one teaching point, not one atomic fact:
an idea stated completely enough to check on its own (a full criteria list, a drug with its
dose and basis, a test result with its units and normal range), because splitting further
loses the context that makes it right or wrong. Each claim is tagged with the part of the item
it came from and its role. Role is the trap this design exists for: a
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
# case_detail: a stem detail about the patient (history, symptom, exam finding, test result with its units
#       and normal range). Never judged alone: it is checked with the whole case and the patient profile.
# care: something done to or around the patient (sleep setup, feeding, a drug given), checkable even
#       when stated as background.
# assertion: a clinical teaching point presented as true, or an option that states care or management.
# answer_choice: an option that is a bare label (a diagnosis, a test name); the blind answer tests it.
# scenario: the pre-teaching-point name for a stem detail; kept only so older stored reviews still load.
ExtractedKind = Literal["case_detail", "care", "assertion", "answer_choice"]
ClaimKind = Literal["case_detail", "care", "assertion", "answer_choice", "scenario"]
ProfileField = Literal["age", "sex", "weight", "height", "gestational_age", "setting", "history"]
PROFILE_FIELDS = ("age", "sex", "weight", "height", "gestational_age", "setting", "history")


class ExtractedClaim(BaseModel):
    """One claim as the extraction model returned it. Not trusted until checked."""

    model_config = ConfigDict(extra="forbid")

    part: ModelPart
    option: str  # option letter when part == "option", else ""
    kind: ExtractedKind
    topic: str
    proposition: str
    quote: str


class ProfileFact(BaseModel):
    """One fact about the patient as the stem states it (age, sex, weight, ...), with its exact quote."""

    model_config = ConfigDict(extra="forbid")

    field: ProfileField
    value: str
    quote: str


class ExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ExtractedClaim]
    patient_profile: list[ProfileFact] = []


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
    # Set when code, not the extractor, made the claim (step 2b): "coverage" (a stem value no claim
    # quoted) or "breakdown" (a smaller unit of the case detail `parent_id`).
    added_by: Literal["", "coverage", "breakdown"] = ""
    parent_id: str | None = None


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
    # the patient as the stem describes them, every quote checked in the stem; sent with every claim
    patient_profile: list[ProfileFact] = []
    rejected: list[RejectedClaim] = []
    problems: list[str] = []
    prompt_sha256: str = ""
