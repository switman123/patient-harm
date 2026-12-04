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
"""

from pydantic import ValidationError

from checks.quote_check import quote_in_text
from schemas.claim_schema import Claim
from schemas.judgement_schema import CitationResult, ClaimJudgement, JudgeOutput
from services import library_service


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
                    prompt_sha256: str = "") -> ClaimJudgement:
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
    return ClaimJudgement(outcome="needs_review" if problems else "verified", status=output.status,
                          explanation=output.explanation, citations=citations, problems=problems, **base)
