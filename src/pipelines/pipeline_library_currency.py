"""Library currency sweep: look on each publisher's site for something newer than our copy.

The noticing is automated; the deciding is not. For each current library document with an
`issuer_domain`, code builds a query from the document's own title (no exam content is
involved), searches only that domain through web_search_service (which also enforces the
trusted list), and asks for pages published after the document. Every page found becomes a
candidate on a curator task. Nothing here edits the library: a curator decides whether a
candidate supersedes the document, and updates status, superseded_by or review_due by hand.

Every document gets a task, so nothing disappears: "none_found" is not proof a document is
current, and a document without an issuer domain is listed as "skipped" with the reason. A
failed search is "failed" for that document and the sweep goes on.
"""

import logging
import re

from checks.query_guard import DEFAULT_MAX_QUERY_WORDS
from schemas.library_schema import CurrencyCandidate, CurrencyTask, LibraryDocument
from services import library_service, web_search_service
from utils.config_loader import config

logger = logging.getLogger(__name__)


def sweep_query(doc: LibraryDocument) -> str:
    """Keywords from the document's title, cut to the query word limit."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", doc.source)
    limit = int(config.get("WebSearch:MaxQueryWords", DEFAULT_MAX_QUERY_WORDS))
    return " ".join(words[:limit])


def sweep_document(doc: LibraryDocument) -> CurrencyTask:
    base = dict(doc_id=doc.id, source=doc.source, published=doc.published, review_due=doc.review_due,
                issuer_domain=doc.issuer_domain)
    if not doc.issuer_domain:
        return CurrencyTask(outcome="skipped", reason="no issuer_domain recorded; a curator must check by hand",
                            **base)
    if not web_search_service.is_trusted("https://%s/" % doc.issuer_domain):
        return CurrencyTask(outcome="skipped", reason="issuer domain %s is not in WebSearch:TrustedDomains"
                            % doc.issuer_domain, **base)
    query = sweep_query(doc)
    try:
        pages = web_search_service.search(query, domains=[doc.issuer_domain], start_date=doc.published.isoformat(),
                                          agent="library_currency_sweep")
    except web_search_service.WebSearchConfigError:
        raise
    except Exception as exc:  # one document's failure is recorded and the sweep continues
        logger.error("currency sweep failed for %s: %s: %s", doc.id, type(exc).__name__, exc)
        return CurrencyTask(outcome="failed", query=query, reason="%s: %s" % (type(exc).__name__, exc), **base)
    candidates = [CurrencyCandidate(url=p["url"], title=p["title"], published=p["published"],
                                    retrieved=p["retrieved"], sha256=p["sha256"]) for p in pages]
    if not candidates:
        return CurrencyTask(outcome="none_found", query=query,
                            reason="no page on %s since %s; not proof the document is current"
                            % (doc.issuer_domain, doc.published), **base)
    return CurrencyTask(outcome="candidates", query=query, candidates=candidates,
                        reason="a curator should check whether any of these supersedes %s" % doc.id, **base)


def sweep(doc_ids: list[str] | None = None) -> list[CurrencyTask]:
    """One task per current document (or per id given). Retired documents are not swept."""
    docs = [d for d in library_service.load_library().documents if d.status != "retired"]
    if doc_ids:
        wanted = set(doc_ids)
        missing = wanted - {d.id for d in docs}
        if missing:
            raise ValueError("not a current library document: %s" % ", ".join(sorted(missing)))
        docs = [d for d in docs if d.id in wanted]
    if any(d.issuer_domain for d in docs):
        web_search_service.get_client()  # a missing key aborts before any search
    return [sweep_document(d) for d in docs]
