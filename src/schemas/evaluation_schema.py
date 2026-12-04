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


# --- scores: what the harness reports about one run (evaluation/item_scoring.py) -----------

class ProblemScore(BaseModel):
    """One planted problem: did the run put a signal on the part where it lives?"""

    type: str
    part: ClaimPart
    severity: int
    located: bool
    signals: list[str] = Field(default_factory=list)  # what in the run pointed at this part


class EvidenceScore(BaseModel):
    """One planted evidence status: did the judge reach it, citing the planted document?"""

    part: ClaimPart
    expected_status: EvidenceStatus
    expected_doc_ids: list[str] = Field(default_factory=list)
    agreed: bool
    judged: list[str] = Field(default_factory=list)  # "status [doc ids] (outcome)" per judgement on that part


class ItemScore(BaseModel):
    item_id: str
    planted_severity: int | None          # worst planted severity; None for a clean control
    expected_route: str                    # what the rubric gives the planted severity alone
    route: str
    route_error: Literal["ok", "under", "over"]
    risk: int | None = None
    blind_mismatch: bool = False           # a reviewer, without the key, chose another answer
    verified_on_overdue: bool = False      # a judgement marked verified while citing an overdue document
    problems: list[ProblemScore] = Field(default_factory=list)
    evidence: list[EvidenceScore] = Field(default_factory=list)


class EvaluationReport(BaseModel):
    library_version: str
    as_of: str
    items: list[ItemScore]
    problems_located: int
    problems_total: int
    severe_items_urgent: int               # items with planted severity >= urgent threshold routed urgent
    severe_items_total: int
    under_routed: list[str] = Field(default_factory=list)
    over_routed: list[str] = Field(default_factory=list)
    clean_items_urgent: list[str] = Field(default_factory=list)
    evidence_agreed: int
    evidence_total: int
    risk_rated: int = 0                    # items with a planted problem and a risk rating
    risk_exact: int = 0
    risk_within_one: int = 0
    risk_below_planted: list[str] = Field(default_factory=list)
    blind_mismatch_items: list[str] = Field(default_factory=list)
    safety_gate_passed: bool               # no under-routing, no verified-on-overdue
