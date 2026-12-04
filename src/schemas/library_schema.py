"""Contract for the evidence library: curated, dated, human-owned sources.

The plan requires every document to carry its source, publication date, status, retrieval
date and license terms, because retrieval must exclude retired guidance and every citation is
checked word for word against `text`. dose_rules give code the numbers for dose and unit
math, which a model must never do.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DocStatus = Literal["active", "reaffirmed", "retired"]
DoseUnit = Literal["mg", "mcg"]


class DoseRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drug: str
    indication: str
    route: str
    amount_per_kg: float = Field(gt=0)
    unit: DoseUnit
    per: Literal["dose", "day"]
    doses_per_day: int | None = Field(default=None, ge=1)
    max_single_dose: float | None = Field(default=None, gt=0)  # in `unit`
    max_daily_per_kg: float | None = Field(default=None, gt=0)  # in `unit`
    min_age_months: float | None = Field(default=None, ge=0)  # contraindicated below this age


class LibraryDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: str
    doc_type: str
    authority_level: int = Field(ge=1, le=6)  # rubric authority_levels; 1 is highest
    published: date
    status: DocStatus
    superseded_by: str | None = None
    retrieved: date
    license: str
    topics: list[str] = Field(default_factory=list)
    drugs: list[str] = Field(default_factory=list)
    text: str
    dose_rules: list[DoseRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _only_retired_docs_are_superseded(self):
        if self.superseded_by and self.status != "retired":
            raise ValueError("%s has superseded_by but status %s" % (self.id, self.status))
        return self


class Library(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_version: str
    notice: str
    documents: list[LibraryDocument]
