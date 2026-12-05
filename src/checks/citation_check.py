"""Code checks on a judge's answer. The repo rule: every evidence status except `not_found` must
cite a library passage, verified word for word by code.

Each citation must name a library document the judge's tools actually returned in this session
and quote it word for word (checks/quote_check.py, the same check claims pass). The status must
also fit what is cited:
  - not_found cites nothing;
  - supported and contradicted rest on current guidance only (no retired document);
  - conflicting cites at least two different current documents;
  - expired cites at least one retired document.
Any failure keeps the judge's answer but marks the judgement needs_review, so a person decides.

A citation of a document past its review date is valid but cannot make a judgement verified:
stale evidence may raise a flag (its status still routes the claim) but never settles one.

Currency flags (web search) are checked the same way: the URL must be a page search_web returned
in this session, from a trusted domain, and the quote must be in that page word for word. A
flag never changes the status. Any flag, checked or not, makes the judgement needs_review: a
checked one says newer or conflicting guidance may exist, an unchecked one says the judge
claimed so and code could not confirm it. Either way a person looks.

A required web check is checked from the tool trace, not from the judge's word. When the
pipeline requires one (web search on, high-risk claim), at least one search_web call must have
been sent and answered without error. Otherwise "found nothing newer" and "never looked" would
look the same, so the judgement is needs_review with the reason.
"""

from pydantic import ValidationError

from checks.quote_check import quote_in_text
from schemas.claim_schema import Claim
from schemas.judgement_schema import CitationResult, ClaimJudgement, CurrencyFlagResult, JudgeOutput
from services import library_service, web_search_service
from tools.web_tools import SEARCH_WEB


def _check_citation(doc_id: str, quote: str, seen_doc_ids: set[str]) -> CitationResult:
    doc = library_service.get_document(doc_id)
    if doc is None:
        return CitationResult(doc_id=doc_id, quote=quote, ok=False, reason="no library document %s" % doc_id)
    if doc_id not in seen_doc_ids:
        return CitationResult(doc_id=doc_id, quote=quote, ok=False, doc_status=doc.status,
                              reason="%s was never returned by the judge's tools" % doc_id)
    if not quote_in_text(quote, doc.text):
        return CitationResult(doc_id=doc_id, quote=quote, ok=False, doc_status=doc.status,
                              reason="quote is not in %s word for word" % doc_id)
    return CitationResult(doc_id=doc_id, quote=quote, ok=True, doc_status=doc.status,
                          overdue=library_service.is_overdue(doc))


def _check_flag(url: str, quote: str, note: str, web_pages: dict[str, dict]) -> CurrencyFlagResult:
    page = web_pages.get(url)
    if page is None:
        return CurrencyFlagResult(url=url, quote=quote, note=note, ok=False,
                                  reason="%s was never returned by the judge's web search" % url)
    base = dict(url=url, quote=quote, note=note, retrieved=page.get("retrieved", ""), sha256=page.get("sha256", ""))
    if not web_search_service.is_trusted(url):
        return CurrencyFlagResult(ok=False, reason="%s is not a trusted domain" % url, **base)
    if not quote_in_text(quote, page.get("text", "")):
        return CurrencyFlagResult(ok=False, reason="quote is not in the page word for word", **base)
    return CurrencyFlagResult(ok=True, **base)


def web_check_problem(tool_calls: list[dict] | None) -> str | None:
    """Why a required web check did not happen, or None if a search was sent and answered."""
    searches = [t for t in tool_calls or [] if t.get("tool") == SEARCH_WEB]
    if any(t.get("sent") and not t.get("isError") for t in searches):
        return None
    if not searches:
        why = "the judge did not call search_web"
    elif not any(t.get("sent") for t in searches):
        why = "every search_web query was rejected by the query guard and none was sent"
    else:
        why = "every search_web call failed: %s" % "; ".join(t.get("message", "") for t in searches if t.get("sent"))
    return "web currency not checked on a high-risk claim: %s" % why


def _status_problems(status: str, citations: list[CitationResult]) -> list[str]:
    valid = [c for c in citations if c.ok]
    current = {c.doc_id for c in valid if c.doc_status != "retired"}
    retired = {c.doc_id for c in valid if c.doc_status == "retired"}
    if status == "not_found":
        return ["not_found must cite nothing"] if citations else []
    if not valid:
        return ["%s needs at least one verified citation" % status]
    if status in ("supported", "contradicted") and retired:
        return ["%s must rest on current guidance, but cites retired %s" % (status, ", ".join(sorted(retired)))]
    if status == "conflicting" and len(current) < 2:
        return ["conflicting needs two or more current documents"]
    if status == "expired" and not retired:
        return ["expired needs a citation from a retired document"]
    return []


def build_judgement(claim: Claim, raw_output, seen_doc_ids: set[str], *, tool_calls=None,
                    prompt_sha256: str = "", web_pages: dict[str, dict] | None = None,
                    web_check_required: bool = False) -> ClaimJudgement:
    base = dict(claim_id=claim.id, item_id=claim.item_id, library_version=library_service.library_version(),
                tool_calls=list(tool_calls or []), prompt_sha256=prompt_sha256)
    try:
        output = JudgeOutput.model_validate(raw_output)
    except ValidationError as exc:
        return ClaimJudgement(outcome="failed", problems=["judge output has a bad shape: %s" % exc.errors()[0]["msg"]],
                              **base)

    citations = [_check_citation(c.doc_id, c.quote, seen_doc_ids) for c in output.citations]
    problems = ["citation %d: %s" % (i, c.reason) for i, c in enumerate(citations) if not c.ok]
    problems += ["citation %d: %s is overdue for review (due %s); it cannot settle the claim"
                 % (i, c.doc_id, library_service.get_document(c.doc_id).review_due)
                 for i, c in enumerate(citations) if c.ok and c.overdue]
    problems += _status_problems(output.status, citations)
    flags = [_check_flag(f.url, f.quote, f.note, web_pages or {}) for f in output.currency_flags]
    for i, f in enumerate(flags):
        if f.ok:
            problems.append("currency flag %d: newer or conflicting guidance may exist at %s: %s" % (i, f.url, f.note))
        else:
            problems.append("currency flag %d could not be checked: %s" % (i, f.reason))
    if web_check_required:
        missing = web_check_problem(tool_calls)
        if missing:
            problems.append(missing)
    return ClaimJudgement(outcome="needs_review" if problems else "verified", status=output.status,
                          explanation=output.explanation, citations=citations, currency_flags=flags,
                          problems=problems, **base)
