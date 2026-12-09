"""Reference status, checked by code: does the item cite library documents that exist and are current?

An item citing retired guidance is a currency problem whatever its claims say, and this is
a lookup, so no model is involved. So is citing a current document past its review date: the
item may still be right, but nobody has confirmed its source is, so a person sees it.

The item's own references, as fetched by library intake (step 7c), are checked the same way: an
item that cites an article PubMed marks as retracted (or a retraction notice) goes to a person,
whatever the judge made of its claims.
"""

from schemas.item_schema import Item
from schemas.library_schema import FetchedSource
from schemas.review_schema import ReferenceFinding
from services import library_service


def check_item(item: Item, sources: list[FetchedSource] | None = None) -> list[ReferenceFinding]:
    findings = []
    for doc_id in item.references:
        doc = library_service.get_document(doc_id)
        if doc is None:
            findings.append(ReferenceFinding(item_id=item.id, doc_id=doc_id, problem="unknown_document"))
        elif doc.status == "retired":
            findings.append(ReferenceFinding(item_id=item.id, doc_id=doc_id, problem="retired",
                                             superseded_by=doc.superseded_by))
        elif library_service.is_overdue(doc):
            findings.append(ReferenceFinding(item_id=item.id, doc_id=doc_id, problem="overdue_for_review",
                                             review_due=doc.review_due.isoformat()))
    seen = set()
    for s in sources or []:
        if s.retracted and s.key not in seen:
            seen.add(s.key)
            findings.append(ReferenceFinding(item_id=item.id, doc_id=s.key, problem="retracted_source",
                                             note="%s: %s" % (s.retracted, s.label())))
    return findings
