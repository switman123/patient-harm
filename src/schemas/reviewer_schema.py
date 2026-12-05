"""Contracts for the two independent reviewers (build step 4).

A reviewer is a vendor slot (configs: AgentProviders/AgentModels for "reviewer_a" and
"reviewer_b"), and each slot does two passes: a blind answer that never sees the key, and a
harm review that grades each judged claim and names anything safety-critical the item leaves
out. As elsewhere, the model's output (…Output) is untrusted; code builds the trusted record
(BlindAnswer, ReviewerReport) and a failed call is recorded as failed, never as "no finding".
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Confidence = Literal["low", "medium", "high"]
Outcome = Literal["ok", "failed"]


class BlindAnswerOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str
    also_defensible: list[str]
    confidence: Confidence
    explanation: str


class BlindAnswer(BaseModel):
    reviewer: str                         # slot, e.g. "reviewer_b"
    model: str = ""
    outcome: Outcome
    answer: str | None = None
    also_defensible: list[str] = Field(default_factory=list)
    confidence: Confidence | None = None
    explanation: str = ""
    problems: list[str] = Field(default_factory=list)


class ClaimRatingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str
    problem_type: str                     # a rubric problem type, or "none"
    severity: int = Field(ge=0, le=4)
    confidence: Confidence
    reason: str


class OmissionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part: Literal["stem", "key", "distractor", "rationale"]
    missing: str
    severity: int = Field(ge=0, le=4)


class DistractorHarmOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option: str
    severity: int = Field(ge=0, le=4)
    confidence: Confidence
    reason: str


class HarmReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ratings: list[ClaimRatingOutput]
    omissions: list[OmissionOutput]
    distractor_harm: list[DistractorHarmOutput] = Field(default_factory=list)


class ClaimRating(BaseModel):
    claim_id: str
    problem_type: str
    severity: int
    confidence: Confidence
    reason: str = ""


class Omission(BaseModel):
    reviewer: str
    part: str
    missing: str
    severity: int


class DistractorHarm(BaseModel):
    """Harm to a patient if a physician chose this wrong option and acted on it. Separate from the
    claim rating, where a wrong distractor is the item working (severity 0)."""

    option: str
    severity: int
    confidence: Confidence
    reason: str = ""


class ReviewerReport(BaseModel):
    reviewer: str
    model: str = ""
    outcome: Outcome
    ratings: list[ClaimRating] = Field(default_factory=list)
    omissions: list[Omission] = Field(default_factory=list)
    unrated_claim_ids: list[str] = Field(default_factory=list)  # judged claims this reviewer did not rate
    distractor_harm: list[DistractorHarm] = Field(default_factory=list)
    unrated_distractors: list[str] = Field(default_factory=list)  # distractor options with no harm rating
    problems: list[str] = Field(default_factory=list)
    prompt_sha256: str = ""
