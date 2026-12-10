"""Harmful distractors: wrong options that would hurt a patient if a physician chose them.

A dangerous wrong answer is not a defect (it can be the point of the item), so everywhere else
a wrong distractor is "the item working" with severity 0. ABP still needs to know which items
contain one, so this module records them separately: it never changes a claim's severity or
the item's risk.

Sources, joined per option and never averaged (the worst severity wins, every source is kept):
  - code dose check: a distractor dose outside the library rule (DoseFinding.harm_if_chosen);
  - code age check: a distractor drug below its age limit (RestrictionFinding.harm_if_chosen);
  - each reviewer's harm-if-chosen rating (ReviewerReport.distractor_harm).

Routing (rubric "distractor_harm", committee draft; option B): an option at or above
review_min_severity is needs_review and routes the item at least to review_route, so a person
sees it, but it is never paged as urgent on that account. An option listed at or above
list_min_severity but below review_min_severity is recorded only. A reviewer that ran but did
not rate a distractor leaves that option's harm unknown, which also routes to review_route.

The whole evaluation is a per-run scope choice, `Pipeline:DistractorHarm` (default off): when
off, reviewers are not asked, nothing is listed and nothing routes on it. The blind answer and
the option claims still run, because they test whether the key is right, not whether a wrong
answer is harmful. Each stored review records whether it was evaluated.
"""

from schemas.item_schema import Item
from schemas.review_schema import DistractorHarmSource, DoseFinding, HarmfulDistractor, RestrictionFinding
from schemas.reviewer_schema import ReviewerReport
from services import rubric_service
from utils.config_loader import config

DEFAULT_LIST_MIN_SEVERITY = 1
DEFAULT_REVIEW_MIN_SEVERITY = 3
DEFAULT_REVIEW_ROUTE = "standard_sme"


def enabled() -> bool:
    """Pipeline:DistractorHarm: rate the wrong options' harm if chosen (default off)."""
    return bool(config.get("Pipeline:DistractorHarm", False))


def settings() -> tuple[int, int, str]:
    s = rubric_service.load_rubric().get("distractor_harm", {})
    return (int(s.get("list_min_severity", DEFAULT_LIST_MIN_SEVERITY)),
            int(s.get("review_min_severity", DEFAULT_REVIEW_MIN_SEVERITY)),
            s.get("review_route", DEFAULT_REVIEW_ROUTE))


def harmful_distractors(item: Item, dose_findings: list[DoseFinding],
                        restriction_findings: list[RestrictionFinding],
                        reviewer_reports: list[ReviewerReport] | None) -> list[HarmfulDistractor]:
    """Every distractor with harm if chosen at or above list_min_severity, worst first."""
    list_min, review_min, _ = settings()
    sources: dict[str, list[DistractorHarmSource]] = {}
    for f in dose_findings:
        if f.part == "distractor" and f.option and f.harm_if_chosen is not None:
            sources.setdefault(f.option, []).append(DistractorHarmSource(
                source="code dose check", severity=f.harm_if_chosen,
                reason="%s: stated %s, expected %s (%s)" % (f.text, f.stated, f.expected, ", ".join(f.problems))))
    for f in restriction_findings:
        if f.part == "distractor" and f.option and f.harm_if_chosen is not None:
            sources.setdefault(f.option, []).append(DistractorHarmSource(
                source="code age check", severity=f.harm_if_chosen,
                reason="%s for a %g-month-old; %s: \"%s\"" % (f.drug, f.patient_age_months, f.doc_id, f.quote)))
    for report in reviewer_reports or []:
        if report.outcome != "ok":
            continue
        for d in report.distractor_harm:
            sources.setdefault(d.option, []).append(DistractorHarmSource(
                source=report.reviewer, severity=d.severity, confidence=d.confidence, reason=d.reason))
    out = []
    for option, found in sources.items():
        worst = max(s.severity for s in found)
        if worst >= list_min:
            out.append(HarmfulDistractor(option=option, text=item.options.get(option, ""), severity=worst,
                                         sources=found, needs_review=worst >= review_min))
    return sorted(out, key=lambda h: (-h.severity, h.option))


def routes_and_reasons(harmful: list[HarmfulDistractor],
                       reviewer_reports: list[ReviewerReport] | None) -> tuple[list[str], list[str]]:
    """Item routes and reasons. Every harmful distractor gets a reason; only needs_review ones a route."""
    _, review_min, route = settings()
    routes, reasons = [], []
    for h in harmful:
        by = ", ".join("%s %d" % (s.source, s.severity) for s in h.sources)
        reasons.append("harmful distractor %s (%s): harm if chosen %d [%s]%s" % (
            h.option, h.text, h.severity, by, "" if h.needs_review else "; recorded only"))
        if h.needs_review:
            routes.append(route)
    for report in reviewer_reports or []:
        if report.outcome == "ok" and report.unrated_distractors:
            routes.append(route)
            reasons.append("%s did not rate harm if chosen for %s; unknown" % (
                report.reviewer, ", ".join(report.unrated_distractors)))
    return routes, reasons
