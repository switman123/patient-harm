"""The production run over never-revised MOCAPeds questions, one year at a time, newest first.

A campaign is resumable: each finished question is one line in the campaign's progress file, and a
question already listed there is not reviewed again. The full review lives in the results store, as
for review-items; the progress line is only what is needed to resume and to summarize.
"""

from pydantic import BaseModel, Field


class CampaignQuestion(BaseModel):
    item_id: str
    created: str                      # Question.CreateTS, ISO date: the campaign goes newest first


class CampaignProgress(BaseModel):
    """One finished question."""
    item_id: str
    item_version: int
    year: int
    route: str
    risk: int | None = None
    stored: bool                      # saved to the results store (False: kept as a file; see the run log)
    cost: float | None = None         # this question's model cost; None when a call could not be priced
    finished_at: str


class CampaignPlan(BaseModel):
    name: str
    year: int
    candidates: int                   # never-revised active questions created that year
    done: int                         # already in the progress file
    to_review: int                    # this run (after --limit)
    estimated_cost: float             # to_review x cost per question
    cost_per_question: float
    cost_basis: str                   # where cost_per_question came from


class CampaignSummary(BaseModel):
    plan: CampaignPlan
    reviewed: int = 0                 # this run
    stopped_for_budget: bool = False
    cost: float = 0.0                 # this run
    routes: dict[str, int] = Field(default_factory=dict)   # every question in the progress file
