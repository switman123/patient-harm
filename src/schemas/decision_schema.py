"""Contract for a person's decision on a stored review (build step 4f).

AI flags and people decide. A HumanDecision records what a named person decided about one stored
ItemReview (optionally one claim or one finding in it), why, and with what evidence. The engine
never acts on it: revising or retiring an item happens outside this tool. Vocabularies (verdicts,
actions, roles) are committee drafts in configs/rubric.json, checked by checks/decision_check.py.
"""

from pydantic import BaseModel, Field, field_validator


class HumanDecision(BaseModel):
    item_review_id: str
    claim_id: str | None = None          # narrows the decision to one claim of that review
    finding_id: int | None = None        # or to one ItemFinding row of that review
    verdict: str                         # does the person agree with what the engine flagged
    action: str                          # what they decided should happen to the item
    severity: int | None = Field(default=None, ge=0, le=4)  # the person's own severity, if they gave one
    rationale: str
    evidence: list[str] = Field(default_factory=list)       # doc ids, URLs, references the person relied on
    decided_by: str                      # the person's name or ABP account
    role: str
    supersedes: str | None = None        # DecisionId this corrects; the latest decision stands

    @field_validator("rationale", "decided_by")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be blank")
        return v.strip()


class ReviewContext(BaseModel):
    """What the store knows about the review being decided on, read back from the database."""

    item_review_id: str
    run_id: str
    item_id: str
    item_version: int
    route: str
    risk: int | None = None
    review_sha256: str
    item_sha256: str
    claim_ids: list[str] = Field(default_factory=list)
    finding_ids: list[int] = Field(default_factory=list)
    decision_ids: list[str] = Field(default_factory=list)  # earlier decisions on this review
