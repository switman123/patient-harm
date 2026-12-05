"""Contract for the evidence library: curated, dated, human-owned sources.

The plan requires every document to carry its source, publication date, status, retrieval
date and license terms, because retrieval must exclude retired guidance and every citation is
checked word for word against `text`. dose_rules give code the numbers for dose and unit
math, which a model must never do. restrictions give code the age limits for a drug, whether or
not it has a dose rule; each carries the sentence it comes from, which must be in `text` word
for word, so a curator cannot add a limit the document does not state.

Every current document also carries `review_due`, the date a named curator must next confirm
it is still current. Past that date it is "overdue": code lets it raise a flag but never clear
one (services/library_service.is_overdue and the checks that call it).
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from checks.quote_check import quote_in_text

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


class DrugRestriction(BaseModel):
    """A drug is not given below an age. `quote` is the document sentence that says so."""

    model_config = ConfigDict(extra="forbid")

    drug: str
    min_age_months: float = Field(gt=0)
    quote: str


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
    review_due: date | None = None  # required unless retired; see _current_docs_have_a_review_date
    issuer_domain: str | None = None  # the publisher's website, searched by the currency sweep
    license: str
    topics: list[str] = Field(default_factory=list)
    drugs: list[str] = Field(default_factory=list)
    text: str
    dose_rules: list[DoseRule] = Field(default_factory=list)
    restrictions: list[DrugRestriction] = Field(default_factory=list)

    @model_validator(mode="after")
    def _only_retired_docs_are_superseded(self):
        if self.superseded_by and self.status != "retired":
            raise ValueError("%s has superseded_by but status %s" % (self.id, self.status))
        return self

    @model_validator(mode="after")
    def _current_docs_have_a_review_date(self):
        if self.status != "retired" and self.review_due is None:
            raise ValueError("%s is %s but has no review_due" % (self.id, self.status))
        return self

    @model_validator(mode="after")
    def _restrictions_quote_the_text(self):
        for r in self.restrictions:
            if not quote_in_text(r.quote, self.text):
                raise ValueError("%s restriction for %s quotes text not in the document" % (self.id, r.drug))
        return self


class Library(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_version: str
    notice: str
    documents: list[LibraryDocument]


class CurrencyCandidate(BaseModel):
    """A page the sweep found on the issuer's site, published after the document. For a curator."""

    url: str
    title: str = ""
    published: str = ""  # as the search reported it, often empty
    retrieved: str
    sha256: str  # the saved copy of the page


class CurrencyTask(BaseModel):
    """One library document checked by the currency sweep. Never edits the library.

    outcome: "candidates" (a curator should check whether any page supersedes the document),
    "none_found" (the search returned nothing newer; this is not proof the document is current),
    "skipped" (no issuer domain, or it is not trusted) or "failed" (the search errored).
    """

    doc_id: str
    source: str
    published: date
    review_due: date | None = None
    issuer_domain: str | None = None
    query: str = ""
    outcome: Literal["candidates", "none_found", "skipped", "failed"]
    reason: str = ""
    candidates: list[CurrencyCandidate] = Field(default_factory=list)
