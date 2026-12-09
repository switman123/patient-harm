"""What an item's own references point at, and whether step 7c could obtain it (build step 7b).

Why code and not a model: references are bibliographic strings with links, and the identifiers
that matter (PubMed ids, PMC ids, NCBI Bookshelf ids, DOIs, URLs) have fixed shapes. A regex either
finds an identifier or it does not, and a person can check why: every ItemSource carries a one-line
`why`. Nothing here touches the network; 7c fetches.

Order of precedence when a citation carries several identifiers: PubMed id, PMC id, Bookshelf id,
DOI, then its URL. A URL on a .gov site, who.int or a WebSearch:TrustedDomains site is a public page
that can be fetched; UpToDate and similar are licensed; any other site waits for a person to trust
it. Without an identifier or URL, a book (publisher, edition, "In:" editors) goes to a curator and a
journal article ("2019;144:e1") may be found by its citation.

MOCAPeds sometimes splits one citation over two paragraphs ("... Pediatrics. 2018;141." then
"10.1542/... PubMed PMID: 29406008."), so a paragraph that starts like a tail is joined to the one
before it.
"""

import re
from collections import Counter
from urllib.parse import unquote_plus, urlparse

from schemas.item_schema import Item
from schemas.item_source_schema import ItemSource
from services import web_search_service

_URL = re.compile(r"https?://[^\s<>\"]+", re.I)
_PMID_URL = re.compile(r"(?:ncbi\.nlm\.nih\.gov/pubmed/|pubmed\.ncbi\.nlm\.nih\.gov/)(\d{4,9})", re.I)
_PMID_TERM = re.compile(r"(?:ncbi\.nlm\.nih\.gov/pubmed/?|pubmed\.ncbi\.nlm\.nih\.gov/?)\?[^\s<>]*?\bterm=(\d{4,9})(?=&|$|[\s<>])", re.I)
_SEARCH_TERM = re.compile(r"(?:ncbi\.nlm\.nih\.gov/pubmed/?|pubmed\.ncbi\.nlm\.nih\.gov/?)\?[^\s<>]*?\bterm=([^&\s<>]+)", re.I)
_PMID_TEXT = re.compile(r"\bPMID:?\s*(\d{4,9})\b", re.I)
_PMC = re.compile(r"\b(PMC\d{4,9})\b", re.I)
_NBK = re.compile(r"\b(NBK\d{3,9})\b", re.I)
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s<>\"]+)", re.I)
_BOOK = re.compile(r"\bIn:\s|\beds?\.|\bedition\b|\b\d+(?:st|nd|rd|th) ed\b|Red Book|Nelson|Harriet Lane|"
                   r"Provider Manual|Elk Grove Village|Philadelphia|Elsevier|Saunders|Wolters Kluwer|Lippincott|"
                   r"McGraw|Springer|Oxford University Press|Textbook", re.I)
_JOURNAL = re.compile(r"\b(?:19|20)\d{2}\s*(?:[A-Z][a-z]{2}\s*\d{0,2}\s*)?;\s*\d+")
LICENSED_HOSTS = ("uptodate.com", "clinicalkey.com", "accessmedicine.mhmedical.com", "dynamed.com", "lexicomp.com",
                  "online.lexi.com", "micromedexsolutions.com")


def _is_tail(paragraph: str) -> bool:
    text = paragraph.lstrip("<")
    return bool(re.match(r"(?:10\.\d{4,9}/|doi\b|pmid\b|pubmed\b|pmcid\b|available\b|accessed\b|epub\b|review\.|"
                         r"https?://)", text, re.I)) or text[:1].islower()


def join_fragments(citations: list[str]) -> list[str]:
    """Join a paragraph that is only the tail of the citation before it (a DOI, PMID, link...)."""
    out: list[str] = []
    for c in citations:
        c = c.strip()
        if not c:
            continue
        if out and _is_tail(c):
            out[-1] = out[-1] + " " + c
        else:
            out.append(c)
    return out


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _norm_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url.strip().rstrip("/.").lower())


def _norm_text(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())[:200]


def classify(item_id: str, text: str, trusted: list[str] | None = None) -> ItemSource:
    """One citation -> ItemSource, by identifiers first, then by URL, then by its shape."""
    trusted = web_search_service.trusted_domains() if trusted is None else trusted
    urls = [u.rstrip(".,;)>") for u in _URL.findall(text)]
    joined = " ".join([text, *urls])
    pmid = next((m.group(1) for rx in (_PMID_URL, _PMID_TERM, _PMID_TEXT) for m in [rx.search(joined)] if m), None)
    pmc = (_PMC.search(joined).group(1).upper() if _PMC.search(joined) else None)
    nbk = (_NBK.search(joined).group(1).upper() if _NBK.search(joined) else None)
    doi_m = _DOI.search(joined)
    doi = doi_m.group(1).rstrip(".,;)>").lower() if doi_m else None
    host = _host(urls[0]) if urls else None
    base = dict(item_id=item_id, text=text, pmid=pmid, pmcid=pmc, nbk=nbk, doi=doi, urls=urls, host=host)
    if pmid:
        others = sorted({m for rx in (_PMID_URL, _PMID_TERM, _PMID_TEXT) for m in rx.findall(joined)} - {pmid})
        why = "PubMed id %s" % pmid + ("; the citation also names %s, check which is meant" % ", ".join(others)
                                       if others else "")
        return ItemSource(**base, kind="pubmed", plan="fetch", key="pmid:" + pmid, why=why)
    if pmc:
        return ItemSource(**base, kind="pmc", plan="fetch", key="pmc:" + pmc, why="PubMed Central id %s" % pmc)
    if nbk:
        return ItemSource(**base, kind="ncbi_bookshelf", plan="fetch", key="nbk:" + nbk,
                          why="NCBI Bookshelf id %s" % nbk)
    if doi:
        return ItemSource(**base, kind="doi", plan="fetch", key="doi:" + doi, why="DOI %s" % doi)
    for url in urls:
        term = _SEARCH_TERM.search(url)
        if term:  # a PubMed search link, not a page: 7c searches for it and keeps a single match
            words = unquote_plus(term.group(1)).strip()
            return ItemSource(**base, kind="journal_article", plan="find", key="text:" + _norm_text(text),
                              search_term=words, why="a PubMed search link for %r; may be found by searching" % words[:80])
    for url in urls:
        h = _host(url)
        if _matches(h, LICENSED_HOSTS):
            return ItemSource(**{**base, "host": h}, kind="licensed", plan="curator", key="url:" + _norm_url(url),
                              why="%s is a licensed reference; it cannot be fetched" % h)
    for url in urls:
        h = _host(url)
        if web_search_service.may_extract_with(url, trusted):
            return ItemSource(**{**base, "host": h}, kind="public_page", plan="fetch", key="url:" + _norm_url(url),
                              why="%s is a public or trusted site" % h)
    if urls:
        return ItemSource(**base, kind="web_page", plan="curator", key="url:" + _norm_url(urls[0]),
                          why="%s is not a trusted site (WebSearch:TrustedDomains); a person decides" % host)
    if _BOOK.search(text):
        return ItemSource(**base, kind="book", plan="curator", key="text:" + _norm_text(text),
                          why="cited as a book or manual (%s)" % _BOOK.search(text).group(0).strip())
    if _JOURNAL.search(text):
        return ItemSource(**base, kind="journal_article", plan="find", key="text:" + _norm_text(text),
                          why="a journal article cited without an identifier; may be found by its citation")
    return ItemSource(**base, kind="unclassified", plan="curator", key="text:" + _norm_text(text),
                      why="no identifier, link or recognisable book or journal citation")


def item_sources(item: Item, trusted: list[str] | None = None) -> list[ItemSource]:
    trusted = web_search_service.trusted_domains() if trusted is None else trusted
    return [classify(item.id, c, trusted) for c in join_fragments(item.citations)]


def coverage(items: list[Item]) -> dict:
    """What 7c could fill: per item and overall, by plan and kind, with distinct sources."""
    trusted = web_search_service.trusted_domains()
    per_item, all_sources = {}, []
    for item in items:
        sources = item_sources(item, trusted)
        per_item[item.id] = sources
        all_sources += sources
    plans = Counter(s.plan for s in all_sources)
    distinct = {}
    for s in all_sources:
        distinct.setdefault(s.key, s)
    curator_items = Counter()
    for s in all_sources:
        if s.plan == "curator":
            curator_items[s.host or s.kind] += 1
    return {
        "items": len(items),
        "citations": len(all_sources),
        "distinct_sources": len(distinct),
        "by_plan": dict(plans),
        "distinct_by_plan": dict(Counter(s.plan for s in distinct.values())),
        "by_kind": dict(Counter(s.kind for s in all_sources).most_common()),
        "items_with_a_fetchable_source": sum(1 for v in per_item.values() if any(s.plan == "fetch" for s in v)),
        "items_only_curator": sum(1 for v in per_item.values() if v and all(s.plan == "curator" for s in v)),
        "items_without_citations": sum(1 for v in per_item.values() if not v),
        "top_curator_sources": curator_items.most_common(10),
        "most_cited_sources": [(k, n) for k, n in Counter(s.key for s in all_sources).most_common(10) if n > 1],
        "per_item": per_item,
    }
