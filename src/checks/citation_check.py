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

The judge may also cite the item's own references as fetched by library intake (step 7c-2), by
their key (pmid:N, pmc:PMCN, doi:..., url:...). They are checked the same way, but only against
the text of the source the judge's tools actually showed it (passages or the opened document,
ToolSession.shown_texts), not the whole SourceDocument row. They are uncurated (authority level 6), so:
  - a status other than not_found that rests only on uncurated sources is never verified: a
    person confirms it against curated guidance;
  - citing a source PubMed marks as retracted, or a search match not yet confirmed as the cited
    article, is valid as a quote but always sends the claim to a person.
They count as current (not retired) for the status rules.

A claim may hold several points (step 2c). The judge gives each point a status and citations;
each point is checked by the rules above on its own, and code combines the points' statuses
(combine_status): any contradicted, then conflicting, then expired wins; all supported is
supported; some supported and the rest not found is partly_supported; none supported is not_found.
A problem with any point makes the whole judgement needs_review.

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
from schemas.judgement_schema import CitationResult, ClaimJudgement, CurrencyFlagResult, JudgeOutput, PointJudgement, PointOutput
from schemas.library_schema import FetchedSource
from services import library_service, web_search_service
from tools.web_tools import SEARCH_WEB


def _check_source(src: FetchedSource, quote: str, seen_doc_ids: set[str], shown: list[str] | None) -> CitationResult:
    base = dict(doc_id=src.key, quote=quote, doc_status="uncurated", source=src.label(),
                authority_level=src.authority_level, curation_status=src.curation_status,
                source_document_id=src.source_document_id or "", text_sha256=src.text_sha256 or "")
    if src.key not in seen_doc_ids:
        return CitationResult(ok=False, reason="%s was never returned by the judge's tools" % src.key, **base)
    if not any(quote_in_text(quote, t) for t in (shown if shown is not None else [src.text])):
        return CitationResult(ok=False, reason="quote is not word for word in the text of %s the judge was shown"
                              % src.key, **base)
    return CitationResult(ok=True, **base)


def _check_citation(doc_id: str, quote: str, seen_doc_ids: set[str],
                    sources: dict[str, FetchedSource] | None = None,
                    shown_texts: dict[str, list[str]] | None = None) -> CitationResult:
    if sources and doc_id in sources:
        shown = shown_texts.get(doc_id, []) if shown_texts is not None else None
        return _check_source(sources[doc_id], quote, seen_doc_ids, shown)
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
                          overdue=library_service.is_overdue(doc), source=doc.source,
                          authority_level=doc.authority_level, curation_status="curated")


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


def source_problems(status: str, citations: list[CitationResult], sources: dict[str, FetchedSource]) -> list[str]:
    """Why a judgement citing fetched (uncurated) sources cannot be verified."""
    problems = []
    for i, c in enumerate(citations):
        src = sources.get(c.doc_id) if c.ok and c.curation_status == "uncurated" else None
        if src is not None and src.retracted:
            problems.append("citation %d: %s: %s; it cannot support or settle a claim" % (i, c.doc_id, src.retracted))
        if src is not None and src.unconfirmed:
            problems.append("citation %d: %s was matched by a PubMed search and is not yet confirmed as the cited "
                            "article" % (i, c.doc_id))
    valid = [c for c in citations if c.ok]
    if status != "not_found" and valid and all(c.curation_status == "uncurated" for c in valid):
        problems.append("%s rests only on uncurated sources (%s); a person must confirm it against curated guidance"
                        % (status, ", ".join(sorted({c.doc_id for c in valid}))))
    return problems


def combine_status(statuses: list[str]) -> str:
    """The claim's status from its points' statuses. Code, never the model."""
    for worst in ("contradicted", "conflicting", "expired"):
        if worst in statuses:
            return worst
    if statuses and all(s == "supported" for s in statuses):
        return "supported"
    return "partly_supported" if "supported" in statuses else "not_found"


def build_judgement(claim: Claim, raw_output, seen_doc_ids: set[str], *, tool_calls=None,
                    prompt_sha256: str = "", web_pages: dict[str, dict] | None = None,
                    web_check_required: bool = False,
                    sources: dict[str, FetchedSource] | None = None,
                    shown_texts: dict[str, list[str]] | None = None) -> ClaimJudgement:
    """`shown_texts`: what of each fetched source the judge was shown (ToolSession.shown_texts); a quote
    from a source must be in it. None (offline checks only) means the source's whole text."""
    base = dict(claim_id=claim.id, item_id=claim.item_id, library_version=library_service.library_version(),
                tool_calls=list(tool_calls or []), prompt_sha256=prompt_sha256)
    try:
        output = JudgeOutput.model_validate(raw_output)
    except ValidationError as exc:
        return ClaimJudgement(outcome="failed", problems=["judge output has a bad shape: %s" % exc.errors()[0]["msg"]],
                              **base)

    sources = sources or {}
    raw_points = output.points or ([] if output.status is None else [  # whole-claim shape: one point
        PointOutput(point=claim.proposition, status=output.status, citations=output.citations,
                    explanation=output.explanation)])
    if not raw_points:
        return ClaimJudgement(outcome="failed", problems=["judge output has no points and no status"], **base)
    points, problems = [], []
    for n, p in enumerate(raw_points, 1):
        cited = [_check_citation(c.doc_id, c.quote, seen_doc_ids, sources, shown_texts) for c in p.citations]
        mine = ["citation %d: %s" % (i, c.reason) for i, c in enumerate(cited) if not c.ok]
        mine += ["citation %d: %s is overdue for review (due %s); it cannot settle the claim"
                 % (i, c.doc_id, library_service.get_document(c.doc_id).review_due)
                 for i, c in enumerate(cited) if c.ok and c.overdue]
        mine += _status_problems(p.status, cited)
        mine += source_problems(p.status, cited, sources)
        points.append(PointJudgement(point=p.point, status=p.status, explanation=p.explanation, citations=cited,
                                     problems=mine))
        prefix = "point %d: " % n if len(raw_points) > 1 else ""
        problems += [prefix + m for m in mine]
    status = combine_status([p.status for p in points])
    citations = [c for p in points for c in p.citations]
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
    return ClaimJudgement(outcome="needs_review" if problems else "verified", status=status,
                          explanation=output.explanation, citations=citations, points=points, currency_flags=flags,
                          problems=problems, **base)
