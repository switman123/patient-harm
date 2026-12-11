"""Contracts for code findings, routing and the item-level result.

Dose findings and reference findings are made by code alone (checks/), never by a model, so they
are trustworthy even when every model call fails. Routing joins them with the judge's evidence
status into one route per claim, and the item's risk is the worst claim's severity, not a sum.
"""

from typing import Literal

from pydantic import BaseModel, Field

from schemas.case_check_schema import Breakdown, CaseCheck
from schemas.claim_schema import ClaimSet
from schemas.judgement_schema import ClaimJudgement
from schemas.library_schema import FetchedSource
from schemas.reviewer_schema import BlindAnswer, ReviewerReport

DoseProblem = Literal["unit_error", "tenfold_overdose", "exceeds_max", "overdose", "underdose",
                      "below_min_age", "correct_dose_presented_as_wrong", "not_checked", "rule_overdue"]


class DoseFinding(BaseModel):
    """One dose stated in one part of an item, recomputed from a library dose rule."""

    item_id: str
    part: Literal["stem", "key", "distractor", "rationale"]
    option: str | None = None
    text: str                       # the span that was parsed, e.g. "600 mg twice daily"
    drug: str
    rule_doc_id: str
    rule_status: str                # active | reaffirmed | retired
    weight_kg: float | None = None
    stated: str                     # normalized reading, e.g. "600 mg per dose, 2 per day"
    expected: str                   # e.g. "60 mg per dose, 120 mg per day"
    ratio: float | None = None      # stated / expected (per day when both are known, else per dose)
    matches: bool = False
    problems: list[DoseProblem] = Field(default_factory=list)
    severity: int | None = None     # rubric dose_check floor; None when the part is presented as wrong
    harm_if_chosen: int | None = None  # distractors only: the floor this dose would carry if acted on
    notes: list[str] = Field(default_factory=list)


LabProblem = Literal["range_mismatch", "unexpected_unit", "implausible_value"]


class LabFinding(BaseModel):
    """A lab value or a stated normal range in one sentence, checked by code against the lab table."""

    item_id: str
    part: Literal["stem", "key", "distractor", "rationale"]
    option: str | None = None
    text: str                        # the sentence
    analyte: str                     # table id, e.g. "crp"
    name: str
    stated: str = ""                 # what the item says, e.g. "15 mg/dL (normal < 10 mg/dL)"
    value: float | None = None       # in the item's unit
    unit: str = ""
    stated_range: str = ""           # the item's normal range as written, e.g. "< 10 mg/dL"
    expected: str = ""               # the table's range for this patient, e.g. "< 1.0 mg/dL (age 9 y)"
    patient_age_months: float | None = None
    patient_sex: str | None = None
    table_version: str = ""
    curated: bool = False            # the table row was confirmed by a curator
    problems: list[LabProblem] = Field(default_factory=list)
    severity: int | None = None      # rubric lab_check floor; None in a part presented as wrong
    notes: list[str] = Field(default_factory=list)


class RestrictionFinding(BaseModel):
    """A restricted drug named in one sentence of an item, checked against the patient's age."""

    item_id: str
    part: Literal["stem", "key", "distractor", "rationale"]
    option: str | None = None
    text: str                        # the sentence that names the drug
    drug: str
    doc_id: str
    quote: str                       # the library sentence stating the limit
    min_age_months: float
    patient_age_months: float | None = None
    problems: list[Literal["below_min_age", "age_unknown"]] = Field(default_factory=list)
    severity: int | None = None
    harm_if_chosen: int | None = None  # distractors only: the floor if a physician gave this drug
    notes: list[str] = Field(default_factory=list)


class ReferenceFinding(BaseModel):
    item_id: str
    doc_id: str
    problem: Literal["unknown_document", "retired", "overdue_for_review", "retracted_source"]
    superseded_by: str | None = None
    review_due: str | None = None
    note: str = ""


Route = Literal["urgent_physician", "standard_sme", "content_specialist", "logged_with_sampled_audit"]


class RoutedClaim(BaseModel):
    claim_id: str
    part: str
    option: str | None = None
    role: str
    topic: str
    evidence_status: str | None = None   # as the judge said it, about the proposition
    item_status: str | None = None       # what that means for the item, given the claim's role
    severity: int | None = None          # worst of the code floor and every reviewer's rating
    route: Route
    reasons: list[str] = Field(default_factory=list)
    dose_findings: list[DoseFinding] = Field(default_factory=list)
    restriction_findings: list[RestrictionFinding] = Field(default_factory=list)
    lab_findings: list[LabFinding] = Field(default_factory=list)
    high_risk_signals: list[str] = Field(default_factory=list)
    reviewer_severities: dict[str, int] = Field(default_factory=dict)
    reviewer_gap: int | None = None
    reviewers_agree: bool | None = None  # None: no reviewer pass ran


class DistractorHarmSource(BaseModel):
    source: str                          # "code dose check", "code age check" or a reviewer slot
    severity: int
    confidence: str | None = None        # reviewers only
    reason: str = ""


class HarmfulDistractor(BaseModel):
    """A wrong option that would harm a patient if a physician chose it and acted on it.

    Not a defect: a dangerous wrong answer can be good teaching. It is recorded so ABP knows which
    items contain one, and does not count toward item risk.
    """

    option: str
    text: str
    severity: int                        # worst of every source, as everywhere else
    sources: list[DistractorHarmSource] = Field(default_factory=list)
    needs_review: bool = False           # severity at or above distractor_harm.review_min_severity


EvidenceKind = Literal["library_passage", "item_reference", "web_page", "code_calculation", "source_record",
                       "model_judgement"]
EvidenceStrength = Literal["verified_library_passage", "code_calculation", "uncurated_source", "source_record",
                           "model_judgement_only"]
ConcernType = Literal["dose", "age_limit", "contradicted_fact", "reviewer_rating", "currency_flag",
                      "possible_wrong_key", "another_answer_defensible", "omission", "harmful_distractor",
                      "reference_problem", "case_inconsistency", "web_contradicted", "lab_value"]


class ConcernEvidence(BaseModel):
    """One piece of support for a harm concern, and whether code checked it."""

    kind: EvidenceKind
    source: str                          # doc id, URL, dose rule doc id, or "reviewer_a (model)"
    quote: str = ""                      # the passage relied on, when there is one
    verified: bool = False               # code checked it (word for word, or by calculation)
    note: str = ""


class HarmConcern(BaseModel):
    """Where in the item a possible harm is, why, who raised it and what supports it.

    Built by code (checks/harm_concerns.py) from the rest of the review; no model is asked anything.
    `strength` is the best evidence it has: "model_judgement_only" means no source backs it.
    """

    concern_type: ConcernType
    part: str                            # stem | key | distractor | rationale | item
    option: str | None = None
    item_text: str = ""                  # the exact item wording the concern is about, when there is one
    what: str
    why: list[str] = Field(default_factory=list)
    severity: int | None = None          # None: not rated on the severity scale (e.g. a possible wrong key)
    counts_toward_risk: bool = True      # harmful distractors never do
    raised_by: list[str] = Field(default_factory=list)
    evidence: list[ConcernEvidence] = Field(default_factory=list)
    strength: EvidenceStrength = "model_judgement_only"
    claim_id: str | None = None
    route: Route | None = None           # the claim's route, for claim concerns
    minor: bool = False                  # one model's own view, rated low: listed apart (harm_concerns.is_minor)


class UncheckedClaim(BaseModel):
    """A claim not sent to the judge (a bare answer choice; before teaching points, a patient detail).
    Listed so a reader sees what was skipped and why."""

    claim_id: str
    proposition: str
    reason: str


class ItemReview(BaseModel):
    item_id: str
    item_version: int
    claim_set: ClaimSet
    judgements: list[ClaimJudgement] = Field(default_factory=list)
    dose_findings: list[DoseFinding] = Field(default_factory=list)
    restriction_findings: list[RestrictionFinding] = Field(default_factory=list)
    lab_findings: list[LabFinding] = Field(default_factory=list)
    reference_findings: list[ReferenceFinding] = Field(default_factory=list)
    routed_claims: list[RoutedClaim] = Field(default_factory=list)
    unchecked_claims: list[UncheckedClaim] = Field(default_factory=list)
    blind_answers: list[BlindAnswer] = Field(default_factory=list)
    reviewer_reports: list[ReviewerReport] = Field(default_factory=list)
    harmful_distractors: list[HarmfulDistractor] = Field(default_factory=list)  # never part of risk
    distractor_harm_evaluated: bool = True  # Pipeline:DistractorHarm; reviews stored before the switch evaluated it
    risk: int | None = None              # worst known severity; None means not yet rated, never "safe"
    route: Route                         # the most urgent route among the claims and item findings
    reasons: list[str] = Field(default_factory=list)
    library_version: str = ""
    item_sources: list[FetchedSource] = Field(default_factory=list)  # the item's own references offered to the judge
    harm_concerns: list[HarmConcern] = Field(default_factory=list)  # one list: where, why, who, evidence
    case_checks: list[CaseCheck] = Field(default_factory=list)  # each reviewer model's check of the stem (step 2b)
    breakdowns: list[Breakdown] = Field(default_factory=list)  # stem details code broke down, and the rule why
