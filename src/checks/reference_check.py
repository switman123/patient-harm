"""Reference status, checked by code: does the item cite library documents that exist and are current?

An item citing retired guidance is a currency problem whatever its claims say, and this is
a lookup, so no model is involved. So is citing a current document past its review date: the
item may still be right, but nobody has confirmed its source is, so a person sees it.
"""

from schemas.item_schema import Item
from schemas.review_schema import ReferenceFinding
from services import library_service


def check_item(item: Item) -> list[ReferenceFinding]:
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
    return findings
