"""The pilot on burned MOCAPeds questions (build step 7d): what is known about each question, and the scores.

The labels come from the item bank, not from a model: a replaced question's successor shows which
parts were changed, RevisionReason sometimes names a key problem, and active questions never
revised are the control group. A changed part says the item was edited there, not that it was
harmful, so the scores are a first signal, not a catch rate against ground truth.
"""

from typing import Literal

from pydantic import BaseModel, Field

PilotGroup = Literal["key_problem", "stem_changed", "options_changed", "rationale_only", "removed",
                     "replaced_unchanged", "control"]
Part = Literal["stem", "options", "key", "rationale"]


class PilotLabel(BaseModel):
    item_id: str
    group: PilotGroup
    state: int                                 # 1 active, 2 removed, 3 replaced
    successor_id: str | None = None
    reasons: list[str] = Field(default_factory=list)
    key_wrong: bool = False                    # RevisionReason says the key was wrong
    two_keys: bool = False                     # RevisionReason says two answers were correct
    changed_parts: list[Part] = Field(default_factory=list)  # by code, against the successor
    created_year: int | None = None            # Question.CreateTS: controls are matched to the others by year
    notes: list[str] = Field(default_factory=list)


class PilotItemScore(BaseModel):
    item_id: str
    group: PilotGroup
    route: str
    risk: int | None = None
    concerns: int = 0                          # harm concerns on the item, minor ones not counted
    minor_concerns: int = 0                    # one model's own view, rated low (harm_concerns.is_minor)
    concern_parts: list[str] = Field(default_factory=list)
    concern_types: list[str] = Field(default_factory=list)
    flagged_changed_part: bool | None = None   # a concern in a part that changed (None: nothing changed)
    key_flagged: bool = False                  # a blind answer disagreed with the key, or found a second answer
    serious: bool = False                      # a concern of severity 3 or more, or urgent
    failed_steps: int = 0                      # model steps that failed (they route to a person)


class PilotGroupScore(BaseModel):
    group: PilotGroup
    n: int
    any_concern: float
    flagged_changed_part: float | None = None
    key_flagged: float
    serious: float
    routes: dict[str, int] = Field(default_factory=dict)


class PilotReport(BaseModel):
    seed: int
    groups: list[PilotGroupScore]
    items: list[PilotItemScore]
    skipped: list[tuple[str, str]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
