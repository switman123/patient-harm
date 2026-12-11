"""Rubric routing, done by code: where each claim, and so each item, goes for human review.

Routes and their order come from configs/rubric.json "routing" and "routing_precedence"
(committee drafts). When several routes match, the first in precedence wins; a claim that
matches none goes to "default_route". Nothing is dropped and nothing is labelled safe.
When in doubt the more urgent route wins (project principle: uncertainty goes to a person).

Decisions made here that the rubric text does not spell out (see docs/committee-decisions.md):

1. Role-aware status (rubric "role_aware_status", default true). Routing reads the evidence
   status AS IT BEARS ON THE ITEM. For a claim the item presents as correct that is the judge's
   status. For a distractor, a contradicted claim is the item working as intended ("supported"
   for the item); otherwise every wrong dose in a distractor would page a physician. A distractor
   claim the library SUPPORTS is "distractor_supported": extraction may split an option into
   parts, and a true part does not make the option right, so it goes to an SME with that reason.
   Code is exact where it can be: a correct dose offered as a distractor is a dose finding with
   its own severity. With the switch off, statuses are used as the judge gave them.
2. High risk is decided by code, not by the model's topic tag. A claim is high-risk when its
   topic is in "high_risk_topics" OR code sees a signal in its text ("high_risk_signals"):
   it names a drug or vaccine the library knows, states a dose, mentions a vaccine, or is care
   given to the patient (kind "care": a contradicted care claim means the item treats unsafe
   care as normal, as in ITEM-008), or is the keyed answer (a contradicted key means the item
   teaches a wrong answer as right, whatever the topic, as in ITEM-012).
3. Two reviewers (rubric "reviewers": slots, agree_max_gap) never average. A claim's severity
   is the worst of the code floor and every reviewer's rating; the gap between reviewers is
   the rubric's "reviewer severity gap". Reviewers agree only when every reviewer rated the
   claim, none with low confidence, within agree_max_gap. A failed reviewer, an unrated claim
   or low confidence therefore keeps a claim out of "logged_with_sampled_audit", and a failed
   reviewer pass also routes the item to the default route with the reason: never silent.
4. Blind answer (rubric "blind_answer"): a reviewer who, without seeing the key, chooses a
   different answer routes the item to "mismatch_route" when it is corroborated: another
   reviewer chose the same answer, or another reviewer also rejected the key (any confidence),
   or no other reviewer answered (nothing to weigh it against).
   Uncorroborated, it goes to "low_confidence_mismatch_route" at low confidence and to
   "single_reviewer_mismatch_route" otherwise (the other reviewer chose the key). Either
   setting missing means mismatch_route. One who names another option as equally defensible
   routes it to "defensible_option_route". A failed blind pass routes the item to the default route.
5. Omissions (rubric "omissions") count toward item risk at the severity the reviewer gave.
   They route by that severity, except that one below "single_reviewer_urgent_min_severity"
   but at or above "corroborated_min_severity" goes to "single_reviewer_route" unless
   "corroborating_reviewers" reviewers each named one at that level on the item. Without the
   rubric section every omission routes by its severity (the cautious default).
6. Currency flags (rubric "web_search"): a judge's flag that a trusted website may hold newer or
   conflicting guidance routes the claim at least to "currency_flag_route", or to
   "currency_flag_high_risk_route" when the claim is high-risk. Flags never change status or
   severity; the judgement is already needs_review, so the claim cannot be logged.
7. Harmful distractors (rubric "distractor_harm", checks/distractor_harm.py; only with
   Pipeline:DistractorHarm on, default off): a wrong option that
   would harm a patient if chosen is listed on the item with its sources. It never counts toward
   risk. At or above review_min_severity, or when a reviewer did not rate a distractor, it routes
   the item at least to review_route (a person sees it; it is not urgent on that account).
8. Unsupported claims with no concern (rubric "content_specialist": only_with_concern). A claim
   the library does not address (not_found) goes to a content specialist only when something else
   raises a concern: a reviewer severity of 1+, reviewers not agreeing (unrated, failed or low
   confidence), a high-risk signal, a judgement that is not verified, or a currency flag. Otherwise it
   goes to without_concern_route (sampled audit) with that reason, and the item counts such claims.
   "Not found" is never read as "fine": the reason says the library does not address it.
   "partly_supported" (step 2c: some points supported, the rest not found) routes the same way.
11. Lab check (rubric "lab_check", checks/lab_check.py, build step 4): a stated normal range, unit or
   impossible value code finds wrong against the lab table is a code finding with a severity floor,
   attached to the claims that quote it like a dose finding; one no claim quotes routes the item.
10. Web check (rubric "web_check", checks/web_check.py, build step 3): points the judge could not
   confirm are looked up on trusted websites. A checked quote from a trusted page that contradicts
   a point routes the claim at least to contradicts_route (contradicts_high_risk_route when
   high-risk) and is a concern; a web check that failed or could not be checked is a concern. A
   page that supports a point is shown to people but never changes the status or clears a claim.
9. Case check (rubric "case_check", checks/case_check.py): a stem case detail either reviewer model
   calls inconsistent for this patient routes the item at least to inconsistent_route; a failed
   case check routes it to the default route. The details code broke down are judged and routed
   like any other claim. With waive_low_confidence_when_cleared, a case detail every reviewer rated
   0 and every case check cleared is not a concern just because a reviewer had low confidence, so
   with no other concern it is logged for sampled audit (rule 8).

Item risk is the worst known severity among its claims and item-level findings, never a sum,
and None when nothing has been rated yet (which is not the same as "no risk").
12. Minor concerns (rubric "harm_concerns", after the 7d pilot): with minor_to_sampled_audit, a
   claim whose only concern is one model's own view rated 0..minor_max_severity (every reviewer
   rated it, at most one above 0; no code finding, high-risk signal or web concern; judgement
   verified) is logged for sampled audit, as is an omission one reviewer rated that low. Failures,
   unverified judgements, contradictions and everything else still route to a person.
"""

import re

from checks import case_check, distractor_harm, harm_concerns
from checks.item_text import DOSE, names
from checks.quote_check import normalize
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from schemas.web_check_schema import WebCheck
from schemas.review_schema import (DoseFinding, ItemReview, LabFinding, ReferenceFinding, RestrictionFinding, RoutedClaim,
                                   UncheckedClaim)
from schemas.case_check_schema import Breakdown, CaseCheck
from schemas.reviewer_schema import BlindAnswer, ReviewerReport
from services import library_service, rubric_service

MINOR_LOGGED = "minor: only one model's own view, rated low; logged for sampled audit"
NO_COVERAGE_LOGGED = "library does not address it (not_found); no reviewer or code concern, so logged for sampled audit"

_DISTRACTOR_STATUS = {"supported": "distractor_supported", "contradicted": "supported"}
_VACCINE = re.compile(r"\b(?:vaccin\w*|immuni[sz]\w*)\b", re.I)


def item_status(role: str, status: str | None) -> str | None:
    """The evidence status as it bears on the item, given whether the item presents the claim as correct."""
    if status is None or role != "presented_as_wrong":
        return status
    if not rubric_service.load_rubric().get("role_aware_status", True):
        return status
    return _DISTRACTOR_STATUS.get(status, status)


def high_risk_signals(claim: Claim) -> list[str]:
    """Why code treats this claim as high-risk, whatever topic the model gave it. Empty if none."""
    rubric = rubric_service.load_rubric()
    enabled = set(rubric.get("high_risk_signals", []))
    text = "%s %s" % (claim.proposition, claim.quote)
    signals = []
    if claim.topic in rubric.get("high_risk_topics", []):
        signals.append("topic %s" % claim.topic)
    if "names_library_drug" in enabled:
        drugs = sorted(d for d in library_service.library_drugs() if names(text, d))
        if drugs:
            signals.append("names %s" % ", ".join(drugs))
    if "states_dose" in enabled and DOSE.search(text):
        signals.append("states a dose")
    if "mentions_vaccine" in enabled and _VACCINE.search(text):
        signals.append("mentions a vaccine")
    if "care_practice" in enabled and claim.kind == "care":
        signals.append("care given to the patient")
    if "keyed_answer" in enabled and claim.part == "key":
        signals.append("the keyed answer")
    return signals


def _first_match(severity: int | None, status: str | None, high_risk: bool,
                 reviewer_gap: int | None = None, reviewers_agree: bool | None = None,
                 verified: bool = False, concern: bool = True) -> tuple[str, list[str]]:
    """The first route in precedence whose rule matches. Only a verified judgement may be logged.

    `concern` says whether anything besides the evidence status calls for a person (see route_claim);
    it defaults to True so a caller that does not know never logs an unsupported claim.
    """
    rubric = rubric_service.load_rubric()
    rules = rubric["routing"]
    for route in rubric["routing_precedence"]:
        rule = rules[route]
        if route == "urgent_physician":
            if severity is not None and severity >= rule["min_severity"]:
                return route, ["severity %d >= %d" % (severity, rule["min_severity"])]
            if high_risk and status in rule["or_status_on_dosing_or_immunization"]:
                return route, ["%s on a high-risk claim" % status]
        elif route == "standard_sme":
            if severity is not None and severity == rule["severity"]:
                return route, ["severity %d" % severity]
            if reviewer_gap is not None and reviewer_gap >= rule["or_reviewer_severity_gap"]:
                return route, ["reviewers differ by %d severity points" % reviewer_gap]
        elif route == "content_specialist":
            # partly_supported (some points supported, the rest not found) is unsupported on those points
            if status == rule["status"] or (rule["status"] == "not_found" and status == "partly_supported"):
                if concern or not rule.get("only_with_concern", False):
                    return route, ["library does not address it (%s)" % status if status == "not_found" else
                                   "sources address only some of its points (%s)" % status]
                return rule.get("without_concern_route", "logged_with_sampled_audit"), [NO_COVERAGE_LOGGED]
        elif route == "logged_with_sampled_audit":
            if (verified and severity is not None and severity <= rule["max_severity"] and status == rule["status"]
                    and reviewers_agree is rule["reviewers_agree"]):
                return route, ["low severity, supported, reviewers agree"]
    return rubric["default_route"], ["no route matched; default"]


def _findings_for(claim: Claim, part_claims: list[Claim], findings: list) -> list:
    """Code findings from the claim's part and option; within a part, those whose text its quote shares.

    A finding no claim of its part overlaps goes to every claim of that part (risk-averse).
    """
    same_part = [f for f in findings if f.part == claim.part and f.option == claim.option]
    if len(part_claims) <= 1:
        return same_part

    def overlaps(f, c: Claim) -> bool:
        a, b = normalize(f.text).lower(), normalize(c.quote).lower()
        return a in b or b in a

    mine = [f for f in same_part if overlaps(f, claim)]
    orphans = [f for f in same_part if not any(overlaps(f, c) for c in part_claims)]
    return mine + orphans


def _reviewer_view(claim: Claim, reports: list[ReviewerReport] | None):
    """(ratings, gap, agree, reasons) for one claim across the reviewers. agree is None with no reviewers."""
    if reports is None:
        return [], None, None, []
    settings = rubric_service.load_rubric().get("reviewers", {})
    ratings, reasons, complete = [], [], bool(reports)
    for report in reports:
        rating = next((r for r in report.ratings if r.claim_id == claim.id), None)
        if report.outcome == "failed":
            complete = False
            reasons.append("%s failed: %s" % (report.reviewer, "; ".join(report.problems)))
        elif rating is None:
            complete = False
            reasons.append("%s did not rate this claim" % report.reviewer)
        else:
            ratings.append((report.reviewer, rating))
            reasons.append("%s: severity %d, %s, %s confidence: %s" % (
                report.reviewer, rating.severity, rating.problem_type, rating.confidence, rating.reason))
    severities = [r.severity for _, r in ratings]
    gap = max(severities) - min(severities) if len(severities) >= 2 else None
    agree = (complete and len(ratings) >= 2 and gap <= int(settings.get("agree_max_gap", 1))
             and all(r.confidence != "low" for _, r in ratings))
    if gap is not None and gap >= 2:
        reasons.append("reviewers disagree by %d severity levels; not averaged" % gap)
    return ratings, gap, agree, reasons


def _waived_low_confidence(claim: Claim, ratings: list, reports: list[ReviewerReport] | None,
                           case_checks: list[CaseCheck] | None) -> bool:
    """A case detail every reviewer rated 0 and every case check cleared: low confidence alone is no concern."""
    return (claim.kind == "case_detail" and case_check.low_confidence_waived() and bool(reports)
            and len(ratings) == len(reports) >= 2 and all(r.severity == 0 for _, r in ratings)
            and any(r.confidence == "low" for _, r in ratings) and case_check.cleared(claim, case_checks))


def _minor_settings() -> tuple[bool, int]:
    """(minor concerns go to sampled audit, the highest severity that is minor). Rubric "harm_concerns"."""
    s = rubric_service.load_rubric().get("harm_concerns", {})
    return bool(s.get("minor_to_sampled_audit", False)), int(s.get("minor_max_severity", 1))


def _minor_view(ratings: list, reports: list[ReviewerReport] | None, code_severities: list[int],
                signals: list[str], verified: bool, web_concern: bool, flagged: bool) -> bool:
    """The claim's only concern is minor (rule 12): every reviewer rated it, at most one above 0 and
    that one no higher than minor_max_severity; no code finding, high-risk signal or web concern; the
    judgement verified."""
    on, max_severity = _minor_settings()
    if not on or not reports or len(ratings) != len(reports) or code_severities or signals:
        return False
    if not verified or web_concern or flagged:
        return False
    raised = [r.severity for _, r in ratings if r.severity >= 1]
    return len(raised) <= 1 and all(s <= max_severity for s in raised)


def _web_check_route(route: str, reasons: list[str], web: WebCheck, high_risk: bool, role: str) -> str:
    """Step 3, read through the claim's role like the library status: a trusted page that contradicts
    a point presented as correct, or supports a point presented as wrong, routes like a currency flag.
    Anything else is shown only."""
    settings = rubric_service.load_rubric().get("web_check", {})
    if web.against_item(role):
        to = settings.get("contradicts_high_risk_route" if high_risk else "contradicts_route", "standard_sme")
        if _most_urgent([route, to]) == to and to != route:
            route = to
            reasons.insert(0, "web check: a trusted site %s%s" % (
                "supports a point the item presents as wrong" if role == "presented_as_wrong"
                else "contradicts a point", " of a high-risk claim" if high_risk else ""))
    if web.outcome == "failed":
        reasons.append("web check failed: %s" % "; ".join(web.problems))
    elif web.outcome == "needs_review":
        reasons.append("web check needs review: %s" % "; ".join(web.problems))
    for p in web.points:
        if p.finding == "web_not_applicable":
            reasons.append("web: not checkable on the web (a fact about this patient): \"%s\"" % p.point)
        elif p.finding == "web_silent":
            reasons.append("web: %s for \"%s\"" % ("nothing found on trusted sites" if web.searched
                                                    else "not searched", p.point))
        else:
            reasons.append("web: %s \"%s\": %s \"%s\"%s" % (
                "contradicts" if p.finding == "web_contradicts" else "supports (uncurated; a person still confirms)",
                p.point, p.url, p.quote, "" if p.ok else " (not checked: %s)" % p.reason))
    return route


def route_claim(claim: Claim, judgement: ClaimJudgement | None, dose_findings: list[DoseFinding],
                restriction_findings: list[RestrictionFinding] | None = None,
                reviewer_reports: list[ReviewerReport] | None = None,
                case_checks: list[CaseCheck] | None = None,
                lab_findings: list[LabFinding] | None = None) -> RoutedClaim:
    restriction_findings = restriction_findings or []
    lab_findings = lab_findings or []
    status = judgement.status if judgement and judgement.outcome != "failed" else None
    effective = item_status(claim.role, status)
    signals = high_risk_signals(claim)
    ratings, gap, agree, reviewer_reasons = _reviewer_view(claim, reviewer_reports)
    severities = [f.severity for f in [*dose_findings, *restriction_findings, *lab_findings] if f.severity is not None]
    severities += [r.severity for _, r in ratings]
    severity = max(severities) if severities else None
    verified = bool(judgement and judgement.outcome == "verified")
    waived = _waived_low_confidence(claim, ratings, reviewer_reports, case_checks)
    web_result = judgement.web_check if judgement else None
    web_concern = bool(web_result and (web_result.outcome != "verified" or web_result.against_item(claim.role)))
    concern = (bool(signals) or not verified or (agree is not True and not waived) or web_concern
               or bool(judgement and judgement.currency_flags) or (severity is not None and severity >= 1))
    route, reasons = _first_match(severity, effective, bool(signals), reviewer_gap=gap, reviewers_agree=agree,
                                  verified=verified, concern=concern)
    code_severities = [f.severity for f in [*dose_findings, *restriction_findings, *lab_findings]
                       if f.severity is not None]
    if route != "logged_with_sampled_audit" and _minor_view(
            ratings, reviewer_reports, code_severities, signals, verified, web_concern,
            bool(judgement and judgement.currency_flags)):
        minor_route, why = _first_match(severity, effective, False, reviewer_gap=gap, reviewers_agree=True,
                                        verified=True, concern=False)
        if minor_route == "logged_with_sampled_audit":
            route, reasons = minor_route, [MINOR_LOGGED] + [w for w in why if w != NO_COVERAGE_LOGGED]
    reasons += reviewer_reasons
    if waived:
        reasons.append("case detail: every reviewer rated it 0 and every case check called it consistent, so a "
                       "reviewer's low confidence alone is not a concern")
    if judgement and judgement.currency_flags:
        web = rubric_service.load_rubric().get("web_search", {})
        flag_route = web.get("currency_flag_high_risk_route" if signals else "currency_flag_route", "standard_sme")
        if _most_urgent([route, flag_route]) == flag_route and flag_route != route:
            route = flag_route
            reasons.insert(0, "web currency flag%s" % (" on a high-risk claim" if signals else ""))
        for f in judgement.currency_flags:
            reasons.append("web: %s %s: \"%s\"%s" % ("newer or conflicting guidance may exist at" if f.ok
                                                       else "unchecked flag from", f.url, f.quote,
                                                       "" if f.ok else " (%s)" % f.reason))
    if web_result:
        route = _web_check_route(route, reasons, web_result, bool(signals), claim.role)
    if signals:
        reasons.append("high-risk: %s" % "; ".join(signals))
    if effective == "distractor_supported":
        reasons.append("the library supports a statement in distractor %s; check whether that option "
                       "could also be correct" % claim.option)
    if judgement is None:
        reasons.append("not judged")
    elif judgement.outcome == "failed":
        reasons.append("judge failed: %s" % "; ".join(judgement.problems))
    elif judgement.outcome == "needs_review":
        reasons.append("judgement needs review: %s" % "; ".join(judgement.problems))
    for f in dose_findings:
        if f.problems:
            reasons.append("code dose check: %s (%s; expected %s)" % (", ".join(f.problems), f.stated, f.expected))
    for f in restriction_findings:
        reasons.append("code age check: %s (%s)" % (", ".join(f.problems), "; ".join(f.notes)))
    for f in lab_findings:
        reasons.append("code lab check: %s (%s)" % (", ".join(f.problems), "; ".join(f.notes)))
    return RoutedClaim(claim_id=claim.id, part=claim.part, option=claim.option, role=claim.role, topic=claim.topic,
                       evidence_status=status, item_status=effective, severity=severity, route=route,
                       reasons=reasons, dose_findings=dose_findings, restriction_findings=restriction_findings,
                       lab_findings=lab_findings, high_risk_signals=signals,
                       reviewer_severities={name: r.severity for name, r in ratings},
                       reviewer_gap=gap, reviewers_agree=agree)


def _blind(item: Item, answers: list[BlindAnswer] | None) -> tuple[list[str], list[str]]:
    """Item routes and reasons from the blind answer pass."""
    rubric = rubric_service.load_rubric()
    settings, default = rubric.get("blind_answer", {}), rubric["default_route"]
    routes, reasons = [], []
    urgent = settings.get("mismatch_route", "urgent_physician")
    answered = [a for a in answers or [] if a.outcome == "ok"]
    wrong = [a.answer for a in answered if a.answer != item.key]
    shared = {x for x in wrong if wrong.count(x) >= 2}
    rejected = {a.reviewer for a in answered if a.answer != item.key}
    for a in answers or []:
        if a.outcome == "failed":
            routes.append(default)
            reasons.append("blind answer by %s failed: %s" % (a.reviewer, "; ".join(a.problems)))
        elif a.answer != item.key:
            why = "blind answer: %s chose %s, not the key %s (%s confidence): %s" % (
                a.reviewer, a.answer, item.key, a.confidence, a.explanation)
            others = [o for o in answered if o.reviewer != a.reviewer]
            if a.answer in shared:
                routes.append(urgent)
                why += "; another reviewer chose the same answer"
            elif a.confidence == "low":
                routes.append(settings.get("low_confidence_mismatch_route", urgent))
            elif rejected - {a.reviewer}:
                routes.append(urgent)
                why += "; another reviewer also rejected the key"
            elif not others:
                routes.append(urgent)
                why += "; no other reviewer answered, so nothing corroborates or contradicts it"
            else:
                routes.append(settings.get("single_reviewer_mismatch_route", urgent))
                why += "; the other reviewer(s) chose the key"
            reasons.append(why)
        elif a.also_defensible:
            routes.append(settings.get("defensible_option_route", "standard_sme"))
            reasons.append("blind answer: %s chose the key but finds %s also defensible: %s" % (
                a.reviewer, ", ".join(a.also_defensible), a.explanation))
    picked = {a.answer for a in answers or [] if a.outcome == "ok"}
    if len(picked) > 1:
        reasons.append("blind answers split: %s" % ", ".join(sorted(picked)))
    return routes, reasons


def _omissions(reports: list[ReviewerReport] | None) -> list[tuple[str, str, int]]:
    """(route, reason, severity) for every omission a reviewer named. Severity is kept as given."""
    settings = rubric_service.load_rubric().get("omissions", {})
    minor_on, minor_max = _minor_settings()
    urgent_alone = int(settings.get("single_reviewer_urgent_min_severity", 0))
    floor = int(settings.get("corroborated_min_severity", 99))
    needed = int(settings.get("corroborating_reviewers", 1))
    naming = {o.reviewer for r in reports or [] for o in r.omissions if o.severity >= floor}
    out = []
    for report in reports or []:
        for o in report.omissions:
            reason = "%s says the %s omits: %s (severity %d)" % (o.reviewer, o.part, o.missing, o.severity)
            if minor_on and o.severity <= minor_max:  # one model's own view, rated low (rule 12)
                out.append(("logged_with_sampled_audit", reason + "; " + MINOR_LOGGED, o.severity))
                continue
            if floor <= o.severity < urgent_alone and len(naming) < needed:
                route = settings.get("single_reviewer_route", "standard_sme")
                reason += "; only %s named a severity %d+ omission" % (", ".join(sorted(naming)), floor)
            else:
                route, _ = _first_match(o.severity, None, False)
            out.append((route, reason, o.severity))
    return out


def _most_urgent(routes: list[str]) -> str:
    order = rubric_service.load_rubric()["routing_precedence"]
    return min(routes, key=order.index)


def review_item(item: Item, claim_set: ClaimSet, judgements: list[ClaimJudgement],
                dose_findings: list[DoseFinding], reference_findings: list[ReferenceFinding],
                restriction_findings: list[RestrictionFinding] | None = None,
                unchecked: list[UncheckedClaim] | None = None,
                blind_answers: list[BlindAnswer] | None = None,
                reviewer_reports: list[ReviewerReport] | None = None,
                case_checks: list[CaseCheck] | None = None,
                breakdowns: list[Breakdown] | None = None,
                lab_findings: list[LabFinding] | None = None) -> ItemReview:
    """Route every judged claim, code finding and reviewer result; the item takes the most urgent route."""
    restriction_findings = restriction_findings or []
    lab_findings = lab_findings or []
    unchecked = unchecked or []
    skipped = {u.claim_id for u in unchecked}
    default = rubric_service.load_rubric()["default_route"]
    by_claim = {j.claim_id: j for j in judgements}
    routed, attached = [], set()
    for claim in claim_set.claims:
        if claim.id in skipped:
            continue
        part_claims = [c for c in claim_set.claims if c.part == claim.part and c.option == claim.option]
        doses = _findings_for(claim, part_claims, dose_findings)
        limits = _findings_for(claim, part_claims, restriction_findings)
        labs = _findings_for(claim, part_claims, lab_findings)
        attached.update(id(f) for f in [*doses, *limits, *labs])
        routed.append(route_claim(claim, by_claim.get(claim.id), doses, limits, reviewer_reports, case_checks, labs))

    routes = [r.route for r in routed]
    severities = [r.severity for r in routed if r.severity is not None]
    reasons = []
    uncovered = sum(1 for r in routed if r.reasons and r.reasons[0] == NO_COVERAGE_LOGGED)
    minor = sum(1 for r in routed if r.reasons and r.reasons[0] == MINOR_LOGGED)
    if minor:
        reasons.append("%d claim(s) whose only concern was minor (one model's own view, rated low) were logged "
                       "for sampled audit" % minor)
    if uncovered:
        reasons.append("%d claim(s) the library does not address were logged for sampled audit: no reviewer "
                       "or code concern about them" % uncovered)
    for f in [*dose_findings, *restriction_findings, *lab_findings]:  # a code finding with no claim still routes the item
        if id(f) not in attached and f.severity is None and {"not_checked", "age_unknown", "rule_overdue"} & set(f.problems):
            reasons.append("unclaimed code finding in %s: %s (%s)" % (f.part, ", ".join(f.problems), "; ".join(f.notes)))
        if id(f) not in attached and f.severity is not None:
            route, why = _first_match(f.severity, None, True)
            routes.append(route)
            severities.append(f.severity)
            reasons.append("unclaimed code finding in %s: %s (%s)" % (f.part, ", ".join(f.problems), why[0]))
    for r in reference_findings:
        routes.append(default)
        if r.problem == "overdue_for_review":
            reasons.append("item cites %s, which is overdue for review (due %s)" % (r.doc_id, r.review_due))
            continue
        if r.problem == "retracted_source":
            reasons.append("item cites %s: %s" % (r.doc_id, r.note))
            continue
        reasons.append("item cites %s %s%s" % (r.problem.replace("_", " "), r.doc_id,
                                              "; superseded by %s" % r.superseded_by if r.superseded_by else ""))
    evaluated = distractor_harm.enabled()
    harmful = (distractor_harm.harmful_distractors(item, dose_findings, restriction_findings, reviewer_reports)
               if evaluated else [])
    if item.unseen_media:  # no model saw these, so nothing about them is reviewed: a person must look
        routes.append(default)
        reasons.append("item has %d image(s) or video(s) the review could not see (%s); a person must check them"
                       % (len(item.unseen_media), ", ".join(item.unseen_media[:3])
                          + (", ..." if len(item.unseen_media) > 3 else "")))
    harm_routes, harm_reasons = (distractor_harm.routes_and_reasons(harmful, reviewer_reports)
                                 if evaluated else ([], []))
    routes += harm_routes  # never severities: a harmful wrong answer is not item risk
    reasons += harm_reasons
    case_routes, case_reasons = case_check.routes_and_reasons(case_checks or [], default)
    routes += case_routes
    reasons += case_reasons
    blind_routes, blind_reasons = _blind(item, blind_answers)
    routes += blind_routes
    reasons += blind_reasons
    for report in reviewer_reports or []:
        if report.outcome == "failed":
            routes.append(default)
            reasons.append("%s harm review failed: %s" % (report.reviewer, "; ".join(report.problems)))
    for route, reason, severity in _omissions(reviewer_reports):
        routes.append(route)
        severities.append(severity)
        reasons.append(reason)
    if claim_set.status != "ok":
        routes.append(default)
        reasons.append("claim extraction %s: %s" % (claim_set.status, "; ".join(claim_set.problems)))
    if not routes:
        routes.append(default)
        reasons.append("nothing to route; default")

    review = ItemReview(item_id=item.id, item_version=item.version, claim_set=claim_set, judgements=judgements,
                        dose_findings=dose_findings, restriction_findings=restriction_findings,
                        lab_findings=lab_findings, reference_findings=reference_findings, routed_claims=routed, unchecked_claims=unchecked,
                        blind_answers=blind_answers or [], reviewer_reports=reviewer_reports or [],
                        harmful_distractors=harmful, distractor_harm_evaluated=evaluated,
                        case_checks=case_checks or [], breakdowns=breakdowns or [],
                        risk=max(severities) if severities else None, route=_most_urgent(routes), reasons=reasons,
                        library_version=library_service.library_version())
    review.harm_concerns = harm_concerns.build(item, review)
    return review
