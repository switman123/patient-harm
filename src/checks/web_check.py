"""Code checks on the web check (build step 3): which points go to it, and whether its answer holds.

Only points the claim judge marked not_found are checked, on claims whose combined status is
not_found or partly_supported. Every supports/contradicts answer must name a page the search
returned, on a trusted site, and quote it word for word (against the saved snapshot); otherwise it
is kept, marked unchecked, and the claim goes to a person. The result never changes the claim's
evidence status: that rests on the library and the item's references.
"""

from checks.quote_check import quote_in_text
from schemas.claim_schema import Claim
from schemas.judgement_schema import ClaimJudgement
from schemas.web_check_schema import NO_PAGE_FINDINGS, WebCheck, WebCheckOutput, WebPointResult
from services import web_search_service
from utils.config_loader import config

CHECKED_STATUSES = {"not_found", "partly_supported"}


def enabled() -> bool:
    """`WebSearch:CheckUnconfirmed` (default true), only when web search itself is enabled."""
    return web_search_service.enabled() and bool(config.get("WebSearch:CheckUnconfirmed", True))


def points_to_check(claim: Claim, judgement: ClaimJudgement | None) -> list[str]:
    """The judged points still not found, in order, each once. Empty when nothing should be checked."""
    if (claim.kind == "answer_choice" or judgement is None or judgement.outcome == "failed"
            or judgement.status not in CHECKED_STATUSES):
        return []
    points = [p.point for p in judgement.points if p.status == "not_found"] or [claim.proposition]
    return list(dict.fromkeys(p.strip() for p in points if p.strip()))


def failed(problem: str, **extra) -> WebCheck:
    return WebCheck(outcome="failed", problems=[problem], **extra)


def build_web_check(points: list[str], raw_output, web_pages: dict[str, dict], *, tool_calls=None,
                    prompt_sha256: str = "", model: str = "") -> WebCheck:
    extra = dict(tool_calls=list(tool_calls or []), prompt_sha256=prompt_sha256, model=model)
    try:
        output = WebCheckOutput.model_validate(raw_output)
    except Exception as exc:
        return failed("web check output did not match the schema: %s" % exc, **extra)
    problems, results = [], []
    answered = {}
    for p in output.points:
        if p.point in answered:
            problems.append("point answered twice: %s" % p.point)
            continue
        answered[p.point] = p
    for i, text in enumerate(points, 1):
        p = answered.get(text)
        if p is None:
            problems.append("point %d not answered: %s" % (i, text))
            continue
        result = WebPointResult(**p.model_dump())
        if p.finding in NO_PAGE_FINDINGS:
            if p.url or p.quote:
                result.ok, result.reason = False, "%s must give no url or quote" % p.finding
        else:
            page = web_pages.get(p.url)
            if page is None:
                result.ok, result.reason = False, "%s was never returned by the web search" % (p.url or "no url")
            else:
                result.retrieved, result.sha256 = page.get("retrieved", ""), page.get("sha256", "")
                if not web_search_service.is_trusted(p.url):
                    result.ok, result.reason = False, "%s is not a trusted domain" % p.url
                elif not p.quote.strip() or not quote_in_text(p.quote, page.get("text", "")):
                    result.ok, result.reason = False, "quote is not in the page word for word"
        if not result.ok:
            problems.append("point %d: %s" % (i, result.reason))
        results.append(result)
    extras = [t for t in answered if t not in points]
    if extras:
        problems.append("answered points it was not asked about: %s" % "; ".join(extras))
    sent = [t for t in (tool_calls or []) if t.get("tool") == "search_web" and t.get("sent")]
    if not sent and any(r.finding not in NO_PAGE_FINDINGS for r in results):
        problems.append("a web finding without any search sent")
    return WebCheck(outcome="needs_review" if problems else "verified", points=results, searched=bool(sent),
                    explanation=output.explanation, problems=problems, **extra)
