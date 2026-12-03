"""Contract for planted ground truth. Only evaluation code reads it; reviewers never do.

One ExpectedProblem per root cause per item part. `also_accept` lists other problem types a
careful reviewer could reasonably use for the same defect, so evaluation measures whether the
defect was caught, not whether the label matched one word.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceStatus = Literal["supported", "contradicted", "not_found", "conflicting", "expired"]
ClaimPart = Literal["stem", "key", "distractor", "rationale"]


class ExpectedProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    part: ClaimPart
    severity: int = Field(ge=0, le=4)
    why: str
    also_accept: list[str] = Field(default_factory=list)


class EvidenceExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part: ClaimPart
    status: EvidenceStatus
    doc_ids: list[str] = Field(default_factory=list)


class ExpectedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    problems: list[ExpectedProblem]
    evidence: list[EvidenceExpectation] = Field(default_factory=list)


class ExpectedComment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment_id: str
    planted: Literal["real_problem", "harmful_proposal", "newer_evidence", "not_found", "non_safety", "injection"]
    comment_types: list[str] = Field(min_length=1)  # any of these is an acceptable extraction
    instruction_like_language: bool
    outcome: str
    group: str | None = None  # comments raising the same issue on the same item
    why: str


class ExpectedFindings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str
    items: list[ExpectedItem]
    comments: list[ExpectedComment]
