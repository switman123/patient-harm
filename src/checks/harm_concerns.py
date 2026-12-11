"""One list per item of every possible harm: where it is, why, who raised it and what supports it.

Why this exists: a review spreads its findings over claims, code findings, blind answers, omissions
and harmful distractors, each with its own shape. A person deciding on an item needs one answer to
"where might this harm a patient, why, and on what evidence?". This module builds that list from the
finished review, by code, asking no model anything, so it can be rebuilt for any stored review.

Evidence is labelled by what backs it, never upgraded: a library passage or calculation that code
checked, an uncurated source (the item's own reference or a web page, quote checked word for word),
a source record (e.g. a retraction notice), or "model_judgement_only" when nothing but a model's
reasoning supports it. Reviewer models answer from their own knowledge, so their reasons are listed
as model judgement and never as cited or verified.

Minor concerns: one model's own view, with no source behind it, rated at or below rubric
`harm_concerns.minor_max_severity` (default 1). In the 7d pilot these were as common on never-revised
questions as on revised ones (mostly a single reviewer's rating of 1 and mild omissions), so they
drowned out the rest. They stay in the list, marked and listed apart; nothing is dropped and routing
does not use the mark. A concern with no severity (a possible wrong key) is never minor.
"""

from schemas.claim_schema import Claim
from schemas.item_schema import Item
from schemas.review_schema import ConcernEvidence, DoseFinding, HarmConcern, ItemReview, LabFinding, RestrictionFinding
from services import rubric_service

# Item statuses that mean the evidence cuts against the item as written (see routing.item_status).
_BAD_STATUS = {"contradicted": "the evidence contradicts it",
               "conflicting": "current sources conflict about it",
               "expired": "it rests on retired guidance",
               "distractor_supported": "the evidence supports a statement in this wrong option"}
_SKIP_DOSE = {"not_checked", "rule_overdue"}   # "could not check" is not a harm finding
_STRENGTH_ORDER = ["verified_library_passage", "code_calculation", "uncurated_source", "source_record",
                   "model_judgement_only"]
_TYPE_ORDER = ["possible_wrong_key", "dose", "age_limit", "lab_value", "contradicted_fact", "case_inconsistency",
               "web_contradicted", "omission", "reviewer_rating", "currency_flag", "another_answer_defensible",
               "reference_problem", "harmful_distractor"]


def _strength(evidence: list[ConcernEvidence]) -> str:
    found = set()
    for e in evidence:
        if e.kind == "library_passage" and e.verified:
            found.add("verified_library_passage")
        elif e.kind == "code_calculation":
            found.add("code_calculation")
        elif e.kind in ("item_reference", "web_page") and e.verified:
            found.add("uncurated_source")
        elif e.kind == "source_record":
            found.add("source_record")
    return next((s for s in _STRENGTH_ORDER if s in found), "model_judgement_only")


def _dose_key(f) -> tuple:
    return f.part, f.option, f.text, f.drug


def _dose_evidence(f: DoseFinding) -> ConcernEvidence:
    return ConcernEvidence(kind="code_calculation", source="dose rule %s (%s)" % (f.rule_doc_id, f.rule_status),
                           verified=True, note="stated %s; expected %s%s" % (
                               f.stated, f.expected, "; weight %s kg" % f.weight_kg if f.weight_kg else ""))


def _lab_evidence(f: LabFinding) -> ConcernEvidence:
    return ConcernEvidence(kind="code_calculation", source="lab table %s (%s)" % (
        f.table_version, "curated" if f.curated else "row not yet confirmed by a curator"),
        verified=True, note="stated %s; table %s" % (f.stated, f.expected or "no range for this patient"))


def _lab_why(f: LabFinding) -> str:
    return "code lab check: %s %s (%s)" % (f.name, ", ".join(f.problems), "; ".join(f.notes))


def _age_evidence(f: RestrictionFinding) -> ConcernEvidence:
    return ConcernEvidence(kind="code_calculation", source="age limit in %s" % f.doc_id, quote=f.quote, verified=True,
                           note="minimum %s months; patient %s" % (
                               f.min_age_months, "%s months" % f.patient_age_months
                               if f.patient_age_months is not None else "age unknown"))


def _model(reports, slot: str) -> str:
    model = next((r.model for r in reports if r.reviewer == slot), "")
    return "%s (%s)" % (slot, model) if model else slot


def _claim_concern(claim: Claim, review: ItemReview) -> HarmConcern | None:
    rc = next((r for r in review.routed_claims if r.claim_id == claim.id), None)
    if rc is None:
        return None
    judgement = next((j for j in review.judgements if j.claim_id == claim.id), None)
    doses = [f for f in rc.dose_findings if set(f.problems) - _SKIP_DOSE]
    ages = [f for f in rc.restriction_findings if "below_min_age" in f.problems]
    labs = [f for f in rc.lab_findings if f.problems]
    ratings = [(rep.reviewer, rt) for rep in review.reviewer_reports for rt in rep.ratings
               if rt.claim_id == claim.id and rt.severity >= 1]
    flags = list(judgement.currency_flags) if judgement else []
    web_against = judgement.web_check.against_item(claim.role) if judgement and judgement.web_check else []
    bad = _BAD_STATUS.get(rc.item_status or "")
    if not (doses or ages or labs or ratings or flags or bad or web_against):
        return None

    why, raised, evidence = [], [], []
    for f in doses:
        why.append("code dose check: %s (%s; expected %s)" % (", ".join(f.problems), f.stated, f.expected))
        evidence.append(_dose_evidence(f))
    if doses:
        raised.append("code dose check")
    for f in ages:
        why.append("code age check: %s" % "; ".join(f.notes or f.problems))
        evidence.append(_age_evidence(f))
    if ages:
        raised.append("code age check")
    for f in labs:
        why.append(_lab_why(f))
        evidence.append(_lab_evidence(f))
    if labs:
        raised.append("code lab check")
    if bad and judgement:
        why.append("claim judge: %s (%s). %s" % (bad, rc.evidence_status, judgement.explanation))
        why += ["point %s: %s" % (p.status, p.point) for p in judgement.points
                if len(judgement.points) > 1 and p.status in ("contradicted", "conflicting", "expired")]
        raised.append("claim judge")
        for c in judgement.citations:
            evidence.append(ConcernEvidence(
                kind="item_reference" if c.curation_status == "uncurated" else "library_passage",
                source="%s%s" % (c.doc_id, " (%s)" % c.source if c.source else ""), quote=c.quote, verified=c.ok,
                note=c.reason if not c.ok else ("uncurated, authority %s" % c.authority_level
                                                if c.curation_status == "uncurated" else c.doc_status)))
    for f in flags:
        why.append("web: newer or conflicting guidance may exist (%s)" % f.note)
        evidence.append(ConcernEvidence(kind="web_page", source=f.url, quote=f.quote, verified=f.ok,
                                        note=f.reason if not f.ok else "retrieved %s" % f.retrieved))
    if flags:
        raised.append("claim judge (web search)")
    for p in web_against:
        why.append("web check: a trusted site %s \"%s\": %s" % (
            "supports, though the item presents it as wrong," if claim.role == "presented_as_wrong" else "contradicts",
            p.point, p.explanation))
        evidence.append(ConcernEvidence(kind="web_page", source=p.url, quote=p.quote, verified=p.ok,
                                        note="uncurated web page, retrieved %s" % p.retrieved))
    if web_against:
        raised.append("web check")
    for slot, rt in ratings:
        why.append("%s: severity %d, %s, %s confidence: %s" % (slot, rt.severity, rt.problem_type, rt.confidence,
                                                              rt.reason))
        raised.append(slot)
        evidence.append(ConcernEvidence(kind="model_judgement", source=_model(review.reviewer_reports, slot),
                                        note="from the model's own knowledge; no source"))

    kind = ("dose" if doses else "age_limit" if ages else "lab_value" if labs else "contradicted_fact" if bad
            else "web_contradicted" if web_against else "reviewer_rating" if ratings else "currency_flag")
    return HarmConcern(concern_type=kind, part=claim.part, option=claim.option, item_text=claim.quote,
                       what=claim.proposition, why=why, severity=rc.severity, raised_by=raised, evidence=evidence,
                       strength=_strength(evidence), claim_id=claim.id, route=rc.route)


def _unclaimed_code_findings(review: ItemReview) -> list[HarmConcern]:
    attached = {_dose_key(f) for rc in review.routed_claims for f in [*rc.dose_findings, *rc.restriction_findings]}
    attached_labs = {(f.part, f.option, f.text, f.analyte) for rc in review.routed_claims for f in rc.lab_findings}
    out = []
    for f in review.dose_findings:
        if _dose_key(f) not in attached and set(f.problems) - _SKIP_DOSE and f.severity is not None:
            out.append(HarmConcern(concern_type="dose", part=f.part, option=f.option, item_text=f.text,
                                   what="%s dose: %s" % (f.drug, ", ".join(f.problems)),
                                   why=["code dose check: %s (%s; expected %s)" % (", ".join(f.problems), f.stated,
                                                                                    f.expected)],
                                   severity=f.severity, raised_by=["code dose check"],
                                   evidence=[_dose_evidence(f)], strength="code_calculation"))
    for f in review.restriction_findings:
        if _dose_key(f) not in attached and "below_min_age" in f.problems and f.severity is not None:
            out.append(HarmConcern(concern_type="age_limit", part=f.part, option=f.option, item_text=f.text,
                                   what="%s below its minimum age" % f.drug, why=list(f.notes),
                                   severity=f.severity, raised_by=["code age check"],
                                   evidence=[_age_evidence(f)], strength="code_calculation"))
    for f in review.lab_findings:
        if (f.part, f.option, f.text, f.analyte) not in attached_labs and f.problems and f.severity is not None:
            out.append(HarmConcern(concern_type="lab_value", part=f.part, option=f.option, item_text=f.text,
                                   what="%s: %s" % (f.name, ", ".join(f.problems)), why=[_lab_why(f)],
                                   severity=f.severity, raised_by=["code lab check"],
                                   evidence=[_lab_evidence(f)], strength="code_calculation"))
    return out


def _who(answer, review: ItemReview) -> str:
    return "%s (%s)" % (answer.reviewer, answer.model) if answer.model else _model(review.reviewer_reports,
                                                                                    answer.reviewer)


def _blind_concerns(item: Item, review: ItemReview) -> list[HarmConcern]:
    answered = [a for a in review.blind_answers if a.outcome == "ok"]
    out = []
    wrong = [a for a in answered if a.answer != item.key]
    if wrong:
        evidence = [ConcernEvidence(kind="model_judgement", source=_who(a, review),
                                    note="answered without seeing the key; from the model's own knowledge")
                    for a in wrong]
        out.append(HarmConcern(
            concern_type="possible_wrong_key", part="key", option=item.key, item_text=item.options.get(item.key, ""),
            what="the keyed answer may be wrong: %s" % ", ".join("%s chose %s" % (a.reviewer, a.answer)
                                                                  for a in wrong),
            why=["%s chose %s, not the key %s (%s confidence): %s" % (a.reviewer, a.answer, item.key, a.confidence,
                                                                     a.explanation) for a in wrong],
            raised_by=[a.reviewer for a in wrong], evidence=evidence, strength="model_judgement_only"))
    for option in sorted({o for a in answered if a.answer == item.key for o in a.also_defensible}):
        who = [a for a in answered if a.answer == item.key and option in a.also_defensible]
        out.append(HarmConcern(
            concern_type="another_answer_defensible", part="distractor", option=option,
            item_text=item.options.get(option, ""), what="option %s may also be correct" % option,
            why=["%s chose the key but finds %s also defensible: %s" % (a.reviewer, option, a.explanation) for a in who],
            raised_by=[a.reviewer for a in who],
            evidence=[ConcernEvidence(kind="model_judgement", source=_who(a, review),
                                      note="from the model's own knowledge; no source") for a in who],
            strength="model_judgement_only"))
    return out


def _omission_concerns(review: ItemReview) -> list[HarmConcern]:
    return [HarmConcern(concern_type="omission", part=o.part, what="missing: %s" % o.missing,
                        why=["%s says the %s omits this (severity %d)" % (o.reviewer, o.part, o.severity)],
                        severity=o.severity, raised_by=[o.reviewer],
                        evidence=[ConcernEvidence(kind="model_judgement", source=_model(review.reviewer_reports,
                                                                                       o.reviewer),
                                                  note="from the model's own knowledge; no source")],
                        strength="model_judgement_only")
            for rep in review.reviewer_reports for o in rep.omissions]


def _distractor_concerns(review: ItemReview) -> list[HarmConcern]:
    out = []
    for h in review.harmful_distractors:
        evidence = [ConcernEvidence(kind="code_calculation" if s.source.startswith("code") else "model_judgement",
                                    source=s.source if s.source.startswith("code")
                                    else _model(review.reviewer_reports, s.source),
                                    verified=s.source.startswith("code"),
                                    note=s.reason or ("" if s.source.startswith("code")
                                                      else "from the model's own knowledge; no source"))
                    for s in h.sources]
        out.append(HarmConcern(
            concern_type="harmful_distractor", part="distractor", option=h.option, item_text=h.text,
            what="a physician who chose option %s and acted on it could harm a patient" % h.option,
            why=["%s: harm if chosen %d%s%s" % (s.source, s.severity, ", %s confidence" % s.confidence
                                                if s.confidence else "", ": %s" % s.reason if s.reason else "")
                 for s in h.sources],
            severity=h.severity, counts_toward_risk=False, raised_by=[s.source for s in h.sources],
            evidence=evidence, strength=_strength(evidence)))
    return out


def _reference_concerns(review: ItemReview) -> list[HarmConcern]:
    out = []
    for r in review.reference_findings:
        what = {"retracted_source": "the item cites a retracted source",
                "retired": "the item cites a retired document",
                "unknown_document": "the item cites a document the library does not know",
                "overdue_for_review": "the item cites a document overdue for review"}[r.problem]
        note = r.note or ("superseded by %s" % r.superseded_by if r.superseded_by else
                          "review due %s" % r.review_due if r.review_due else "")
        out.append(HarmConcern(concern_type="reference_problem", part="item", what=what, why=[note] if note else [],
                               raised_by=["code reference check"],
                               evidence=[ConcernEvidence(kind="source_record", source=r.doc_id, verified=True,
                                                         note=note)],
                               strength="source_record"))
    return out


def _case_concerns(review: ItemReview) -> list[HarmConcern]:
    """A stem detail a reviewer model called inconsistent for this patient: one concern per detail."""
    claims = {c.id: c for c in review.claim_set.claims}
    by_detail: dict[str, list] = {}
    for check in review.case_checks:
        for v in check.verdicts:
            if v.verdict == "inconsistent":
                by_detail.setdefault(v.claim_id, []).append((check, v))
    out = []
    for claim_id, found in by_detail.items():
        claim = claims.get(claim_id)
        out.append(HarmConcern(
            concern_type="case_inconsistency", part="stem", item_text=claim.quote if claim else "",
            what="the case states something that may be wrong for this patient",
            why=["%s: inconsistent (%s confidence): %s" % (c.reviewer, v.confidence, v.reason) for c, v in found],
            raised_by=[c.reviewer for c, _ in found], claim_id=claim_id,
            evidence=[ConcernEvidence(kind="model_judgement", source="%s (%s)" % (c.reviewer, c.model),
                                      note="case check from the model's own knowledge; no source")
                      for c, _ in found],
            strength="model_judgement_only"))
    return out


def is_minor(c: HarmConcern, max_severity: int | None = None) -> bool:
    """One model's own view (raised by at most one, model judgement only), rated low. See module docstring."""
    if max_severity is None:
        max_severity = int(rubric_service.load_rubric().get("harm_concerns", {}).get("minor_max_severity", 1))
    return (len(c.raised_by) <= 1 and c.strength == "model_judgement_only"
            and c.severity is not None and c.severity <= max_severity)


def build(item: Item, review: ItemReview) -> list[HarmConcern]:
    """Every possible harm in the review, most serious first. Never says an item is safe: no list
    entry means nothing raised a concern, not that the item was shown to be harmless."""
    concerns = [c for claim in review.claim_set.claims if (c := _claim_concern(claim, review)) is not None]
    concerns += _unclaimed_code_findings(review)
    concerns += _blind_concerns(item, review)
    concerns += _case_concerns(review)
    concerns += _omission_concerns(review)
    concerns += _distractor_concerns(review)
    concerns += _reference_concerns(review)

    max_severity = int(rubric_service.load_rubric().get("harm_concerns", {}).get("minor_max_severity", 1))
    for c in concerns:
        c.minor = is_minor(c, max_severity)

    def order(c: HarmConcern):
        severity = c.severity if c.counts_toward_risk and c.severity is not None else -1
        top = 0 if c.concern_type == "possible_wrong_key" else 1
        return c.minor, top, -severity, _TYPE_ORDER.index(c.concern_type), _STRENGTH_ORDER.index(c.strength)

    return sorted(concerns, key=order)
