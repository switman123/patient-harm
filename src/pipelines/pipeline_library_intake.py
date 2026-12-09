"""Library intake: fetch what the items cite and keep it with its provenance (build step 7c-1).

Plain code, no model. For the given items: classify each citation (checks/item_sources.py), keep
the distinct sources whose plan is `fetch`, skip those already fetched (unless refetching), then
  - PubMed ids: one batched PubMed request per 200 ids (title, journal, year, publication types,
    abstract); records with a PMC id are then upgraded to the open-access full text when there is one;
  - PMC ids: the open-access full text, else recorded as partial;
  - DOIs: looked up in PubMed, then as above; a DOI PubMed does not index is not_found;
  - PubMed search links (plan `find`): searched; kept only when exactly one record matches, and then
    as partial with a note to confirm it is the cited article; journal articles cited with no link wait;
  - NCBI Bookshelf and public pages: Tavily extract (web_search_service), only when web search is
    enabled; otherwise they are counted as not attempted.
A record PubMed marks as retracted (or that is a retraction notice) is stored partial with the reason.
Sources that turn out to be the same article or page (a DOI and a PMID for one article, two links to
one page) are each stored, the later ones with SameSourceAs naming the first.
Every fetched source is stored uncurated (authority level 6) with its text, sha256, license, the
request it came from and the run id; every citation is linked to its item. Nothing a fetch
returns is trusted beyond that: the judge may cite these sources, but a claim resting only on
them goes to a person (step 7c-2).

Failure policy: a failed request marks its sources failed (stored, retried next run) and the run
goes on; NCBI batches run one after another and a failed batch loses only its own ids; when PubMed
answers but the PMC full-text request fails, the abstract is kept as partial and marked to retry; an unusable store or missing NCBI settings stop the run before anything is fetched.
"""

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from checks import item_sources
from schemas.item_schema import Item
from schemas.item_source_schema import ItemSource
from services import ncbi_service, source_store_service, web_search_service

logger = logging.getLogger(__name__)


@dataclass
class IntakeReport:
    items: int = 0
    citations: int = 0
    distinct: int = 0
    already_fetched: int = 0
    by_status: dict = field(default_factory=dict)        # this run's fetches: ok / partial / not_found / failed
    by_kind_status: dict = field(default_factory=dict)   # "pubmed ok" -> n
    not_attempted: dict = field(default_factory=dict)    # reason -> n (find, curator, web search off)
    full_texts: int = 0
    same_as: int = 0                                     # stored with SameSourceAs (same article or page)

    def count(self, kind: str, status: str) -> None:
        self.by_status[status] = self.by_status.get(status, 0) + 1
        k = "%s %s" % (kind, status)
        self.by_kind_status[k] = self.by_kind_status.get(k, 0) + 1


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _doc(src: ItemSource, status: str, now: datetime, **kw) -> dict:
    doc = {"key": src.key, "kind": src.kind, "pmid": src.pmid, "pmcid": src.pmcid, "doi": src.doi,
           "url": src.urls[0] if src.urls else None, "status": status, "retrieved_at": now, **kw}
    if doc.get("text"):
        doc["text_sha256"] = _sha(doc["text"])
    return doc


RETRACTION_TYPES = {
    "Retracted Publication": "PubMed marks this article as retracted",
    "Retraction of Publication": "this record is a retraction notice, not the cited article",
}


def _from_pubmed(src: ItemSource, rec: dict, full: dict | None, now: datetime, pmc_problem: str | None = None) -> dict:
    """A PubMed record as a document: full text when PMC has it, else the abstract.
    `pmc_problem`: the PMC request for this record failed, so it is partial and retried next run."""
    problems, retry = [], False
    if full and full.get("text"):
        text, kind, status, lic, frm = full["text"], "full_text", "ok", full.get("license"), \
            ncbi_service.source_url("pmc", rec["pmcid"])
    elif rec.get("abstract"):
        text, kind, status, lic, frm = rec["abstract"], "abstract", "ok", "PubMed abstract", \
            ncbi_service.source_url("pubmed", rec["pmid"])
    else:
        text, kind, status, lic, frm = None, "none", "partial", None, ncbi_service.source_url("pubmed", rec["pmid"])
        problems.append("PubMed has no abstract for this record")
    if pmc_problem:
        status, retry = "partial", True
        problems.append("full text not fetched (%s); retried next run" % pmc_problem)
    for ptype, why in RETRACTION_TYPES.items():
        if ptype in (rec.get("publication_types") or []):
            status = "partial"
            problems.insert(0, why)
    return _doc(src, status, now, pmid=rec["pmid"], pmcid=rec.get("pmcid") or src.pmcid, doi=rec.get("doi") or src.doi,
                title=rec.get("title"), journal=rec.get("journal"), year=rec.get("year"),
                publication_types=rec.get("publication_types"), text=text, text_kind=kind, license=lic,
                retrieved_from=frm, problem="; ".join(problems) or None, retry=retry)


def _fetch_pubmed(sources: list[ItemSource], now: datetime, report: IntakeReport) -> list[dict]:
    """PubMed and DOI sources (DOIs resolved to PubMed ids first), with PMC full text where open."""
    docs, by_pmid = [], {}
    for s in sources:
        if s.kind == "doi":
            try:
                pmid = ncbi_service.pmid_for_doi(s.doi)
            except ncbi_service.NcbiError as exc:
                docs.append(_doc(s, "failed", now, problem=str(exc)))
                continue
            if not pmid:
                docs.append(_doc(s, "not_found", now, problem="PubMed does not index this DOI",
                                 retrieved_from=ncbi_service.request_url("esearch.fcgi", {"db": "pubmed",
                                                                                          "term": s.doi})))
                continue
            by_pmid.setdefault(pmid, []).append(s)
        else:
            by_pmid.setdefault(s.pmid, []).append(s)
    if not by_pmid:
        return docs
    records, failed = ncbi_service.fetch_pubmed(sorted(by_pmid))
    pmcids = sorted({r["pmcid"].upper() for r in records.values() if r.get("pmcid")})
    full, pmc_failed = ncbi_service.fetch_pmc(pmcids) if pmcids else ({}, {})
    if pmc_failed:
        logger.warning("PMC full texts not fetched for %d record(s); abstracts kept, retried next run", len(pmc_failed))
    for pmid, group in by_pmid.items():
        rec = records.get(pmid)
        for s in group:
            if pmid in failed:
                docs.append(_doc(s, "failed", now, pmid=pmid, problem=failed[pmid]))
            elif rec is None:
                docs.append(_doc(s, "not_found", now, pmid=pmid, problem="PubMed has no record %s" % pmid,
                                 retrieved_from=ncbi_service.source_url("pubmed", pmid)))
            else:
                pmcid = (rec.get("pmcid") or "").upper()
                doc = _from_pubmed(s, rec, full.get(pmcid), now, pmc_failed.get(pmcid))
                report.full_texts += doc.get("text_kind") == "full_text"
                docs.append(doc)
    return docs


def _fetch_pmc(sources: list[ItemSource], now: datetime, report: IntakeReport) -> list[dict]:
    full, failed = ncbi_service.fetch_pmc([s.pmcid for s in sources])
    docs = []
    for s in sources:
        f = full.get(s.pmcid.upper())
        if s.pmcid.upper() in failed:
            docs.append(_doc(s, "failed", now, problem=failed[s.pmcid.upper()]))
        elif f and f.get("text"):
            report.full_texts += 1
            docs.append(_doc(s, "ok", now, text=f["text"], text_kind="full_text", license=f.get("license"),
                             retrieved_from=ncbi_service.source_url("pmc", s.pmcid)))
        else:
            docs.append(_doc(s, "partial", now, text_kind="none", retrieved_from=ncbi_service.source_url("pmc", s.pmcid),
                             problem="no open-access full text in PubMed Central"))
    return docs


FOUND_NOTE = "matched by a PubMed search for the cited title; unconfirmed until a person checks it is the cited article"
MIN_PAGE_CHARS = 500


def _fetch_found(sources: list[ItemSource], now: datetime, report: IntakeReport) -> list[dict]:
    """Search links: keep the PubMed record only when the search finds exactly one, and then only as
    partial: one search result is not proof that it is the cited article."""
    docs, by_pmid = [], {}
    for s in sources:
        try:
            ids = ncbi_service.search_pubmed(s.search_term, 2)
        except ncbi_service.NcbiError as exc:
            docs.append(_doc(s, "failed", now, problem=str(exc)))
            continue
        if len(ids) != 1:
            docs.append(_doc(s, "not_found", now, problem="PubMed search found %s records" % ("no" if not ids else "several"),
                             retrieved_from=ncbi_service.request_url("esearch.fcgi", {"db": "pubmed", "term": s.search_term})))
        else:
            by_pmid.setdefault(ids[0], []).append(s)
    if not by_pmid:
        return docs
    records, failed = ncbi_service.fetch_pubmed(sorted(by_pmid))
    for pmid, group in by_pmid.items():
        for s in group:
            rec = records.get(pmid)
            if pmid in failed:
                docs.append(_doc(s, "failed", now, pmid=pmid, problem=failed[pmid]))
                continue
            if rec is None:
                docs.append(_doc(s, "not_found", now, pmid=pmid, problem="PubMed has no record %s" % pmid))
                continue
            doc = _from_pubmed(s, rec, None, now)
            doc["status"] = "partial"
            doc["problem"] = "; ".join(x for x in (FOUND_NOTE, doc.get("problem")) if x)
            docs.append(doc)
    return docs


def _page_url(s: ItemSource) -> str:
    if s.urls:
        return s.urls[0]
    return "https://www.ncbi.nlm.nih.gov/books/%s/" % s.nbk


def _fetch_pages(sources: list[ItemSource], now: datetime) -> list[dict]:
    """Each address is fetched once; every source at that address gets its own row (intake marks the
    later ones SameSourceAs the first)."""
    urls: dict[str, list[ItemSource]] = {}
    for s in sources:
        urls.setdefault(_page_url(s), []).append(s)
    docs = []
    for start in range(0, len(urls), 20):  # Tavily extract takes up to 20 urls per call
        chunk = list(urls)[start:start + 20]
        try:
            pages, problems = web_search_service.extract(chunk)
        except Exception as exc:  # noqa: BLE001 - a failed extract marks its pages failed; the run goes on
            docs += [_doc(s, "failed", now, url=u, problem="%s: %s" % (type(exc).__name__, exc))
                     for u in chunk for s in urls[u]]
            continue
        got = {p["url"]: p for p in pages}
        for u, s in ((u, s) for u in chunk for s in urls[u]):
            page = got.get(u)
            if page:
                short = len(page["text"]) < MIN_PAGE_CHARS
                problem = ("page text is very short (%d characters); probably not the cited content" % len(page["text"])
                           if short else "page longer than WebSearch:MaxExtractChars; truncated" if page["truncated"]
                           else None)
                docs.append(_doc(s, "partial" if (short or page["truncated"]) else "ok", now, url=u, text=page["text"],
                                 text_kind="page", retrieved_from=u, license="as published on %s" % s.host,
                                 problem=problem))
            else:
                docs.append(_doc(s, "failed", now, url=u, retrieved_from=u, problem=problems.get(u, "no page returned")))
    return docs


def _identities(doc: dict) -> list[tuple[str, str]]:
    """What makes two documents the same source: the PubMed id, the PMC id, the page address."""
    out = [("pmid", doc["pmid"])] if doc.get("pmid") else []
    out += [("pmc", doc["pmcid"].upper())] if doc.get("pmcid") else []
    if doc.get("url") and doc["kind"] in ("public_page", "ncbi_bookshelf"):
        out.append(("url", doc["url"]))
    return out


def _mark_same(docs: list[dict], seen: dict, report: IntakeReport) -> None:
    """Name the first source in this run that a document is the same as (SameSourceAs)."""
    for d in docs:
        ids = _identities(d)
        first = next((seen[i] for i in ids if i in seen and seen[i] != d["key"]), None)
        if first:
            d["same_as"] = first
            report.same_as += 1
        for i in ids:
            seen.setdefault(i, d["key"])


def intake(items: list[Item], run_id: str | None = None, refetch: bool = False,
           store: source_store_service.SourceStore | None = None) -> IntakeReport:
    store = store or source_store_service.SourceStore()
    store.check_writable()
    ncbi_service.settings()  # NCBI:Email must be set before anything is fetched
    report = IntakeReport(items=len(items))
    linked_at = datetime.now(timezone.utc)
    trusted = web_search_service.trusted_domains()
    links, distinct = [], {}
    for item in items:
        for seq, s in enumerate(item_sources.item_sources(item, trusted), start=1):
            links.append(source_store_service.link_row(s, seq, item.version, run_id, linked_at))
            distinct.setdefault(s.key, s)
    report.citations, report.distinct = len(links), len(distinct)
    for s in distinct.values():
        if s.plan == "curator" or (s.plan == "find" and not s.search_term):
            why = s.plan if s.plan == "curator" else "find (no search link)"
            report.not_attempted[why] = report.not_attempted.get(why, 0) + 1
    todo = [s for s in distinct.values() if s.plan == "fetch" or (s.plan == "find" and s.search_term)]
    if todo and not refetch:
        done = store.latest_status([s.key for s in todo])
        report.already_fetched = sum(1 for s in todo if done.get(s.key) in source_store_service.DONE)
        todo = [s for s in todo if done.get(s.key) not in source_store_service.DONE]
    pages = [s for s in todo if s.kind in ("public_page", "ncbi_bookshelf")]
    if pages and not web_search_service.enabled():
        report.not_attempted["page (web search off)"] = len(pages)
        pages = []
    fetched, seen = 0, {}
    steps = ((_fetch_pubmed, [s for s in todo if s.kind in ("pubmed", "doi")]),
             (_fetch_found, [s for s in todo if s.plan == "find"]),
             (_fetch_pmc, [s for s in todo if s.kind == "pmc"]),
             (_fetch_pages, pages))
    for fetch, group in steps:
        for start in range(0, len(group), 1000):  # store as we go: a later failure loses nothing fetched
            now = datetime.now(timezone.utc)
            part = group[start:start + 1000]
            docs = fetch(part, now) if fetch is _fetch_pages else fetch(part, now, report)
            _mark_same(docs, seen, report)
            for d in docs:
                report.count(d["kind"], d["status"])
            store.add_documents([source_store_service.doc_row(d, run_id) for d in docs])
            fetched += len(docs)
    store.add_links(links)
    logger.info("library intake: %d item(s), %d distinct source(s), %d fetched now, %d already fetched",
                report.items, report.distinct, fetched, report.already_fetched)
    return report
