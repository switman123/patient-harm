"""NCBI E-utilities (PubMed, PubMed Central): the only module that calls them (build step 7c).

Why a wrapper: NCBI asks every caller to name its tool and give a contact email, and limits
requests to 3 a second (10 with an API key); breaking that gets the caller blocked. So the tool
name, email and optional key come from config (NCBI:Tool, NCBI:Email, NCBI:ApiKey), requests are
spaced by a lock, and 429/5xx answers are retried with backoff. Only identifiers are sent (PubMed
ids, PMC ids, DOIs), never item text. The key is never logged or stored: `request_url` drops it.

PubMed gives title, journal, year, publication types and the abstract. PubMed Central returns a
full text only for articles whose publisher allows it (the open-access subset); otherwise there is
no <body> and the abstract stays the best text.
"""

import logging
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

import httpx

from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
DEFAULT_TOOL = "abp-reference-checker"
DEFAULT_TIMEOUT = 30.0
PUBMED_BATCH = 200
PMC_BATCH = 20

_lock = threading.Lock()
_last = [0.0]
_client: httpx.Client | None = None


class NcbiConfigError(LLMConfigError):
    """NCBI:Email is missing or a placeholder (NCBI requires a contact address)."""


class NcbiError(Exception):
    """NCBI could not be reached or answered with an error after retries."""


def settings() -> dict:
    email = str(config.get("NCBI:Email", "") or "").strip()
    if "@" not in email or "XXXX" in email:
        raise NcbiConfigError("NCBI:Email is missing or a placeholder; NCBI requires a contact address")
    key = str(config.get("NCBI:ApiKey", "") or "").strip()
    return {"tool": str(config.get("NCBI:Tool", DEFAULT_TOOL) or DEFAULT_TOOL), "email": email,
            "api_key": "" if (not key or "XXXX" in key) else key}


def set_client(client: httpx.Client | None) -> None:
    """Tests pass a client with a mock transport."""
    global _client
    _client = client


def _http() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(timeout=float(config.get("NCBI:TimeoutSeconds", DEFAULT_TIMEOUT)))
    return _client


def _wait(has_key: bool) -> None:
    gap = 0.11 if has_key else 0.34
    with _lock:
        delay = _last[0] + gap - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _last[0] = time.monotonic()


def request_url(endpoint: str, params: dict) -> str:
    """The request as recorded with a source: tool and email, never the key."""
    return BASE + endpoint + "?" + urlencode({k: v for k, v in params.items() if k != "api_key"})


def _call(endpoint: str, params: dict, attempts: int = 3) -> str:
    s = settings()
    full = {**params, "tool": s["tool"], "email": s["email"]}
    if s["api_key"]:
        full["api_key"] = s["api_key"]
    for attempt in range(1, attempts + 1):
        _wait(bool(s["api_key"]))
        try:
            r = _http().post(BASE + endpoint, data=full)
        except httpx.HTTPError as exc:
            problem = "%s: %s" % (type(exc).__name__, exc)
            r = None
        with _lock:
            _last[0] = time.monotonic()  # NCBI counts from when a request ends, so space from here
        if r is not None:
            if r.status_code == 200:
                return r.text
            problem = "HTTP %d" % r.status_code
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        if attempt < attempts:
            logger.warning("NCBI %s failed (%s); retrying", endpoint, problem)
            time.sleep(1.5 * attempt)
    raise NcbiError("NCBI %s failed: %s" % (endpoint, problem))


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def _year(article) -> int | None:
    for path in ("MedlineCitation/Article/Journal/JournalIssue/PubDate/Year",
                 "MedlineCitation/Article/ArticleDate/Year", "MedlineCitation/DateCompleted/Year"):
        el = article.find(path)
        if el is not None and (el.text or "").strip().isdigit():
            return int(el.text.strip())
    md = article.findtext("MedlineCitation/Article/Journal/JournalIssue/PubDate/MedlineDate") or ""
    digits = [w[:4] for w in md.split() if w[:4].isdigit()]
    return int(digits[0]) if digits else None


def parse_pubmed(xml_text: str) -> dict[str, dict]:
    """PubMed efetch XML -> {pmid: record}."""
    out = {}
    for art in ET.fromstring(xml_text).findall("PubmedArticle"):
        pmid = (art.findtext("MedlineCitation/PMID") or "").strip()
        if not pmid:
            continue
        parts = []
        for ab in art.findall("MedlineCitation/Article/Abstract/AbstractText"):
            label = ab.get("Label")
            text = _text(ab)
            if text:
                parts.append("%s: %s" % (label, text) if label else text)
        ids = {i.get("IdType"): (i.text or "").strip() for i in art.findall("PubmedData/ArticleIdList/ArticleId")}
        out[pmid] = {
            "pmid": pmid,
            "title": _text(art.find("MedlineCitation/Article/ArticleTitle")),
            "journal": _text(art.find("MedlineCitation/Article/Journal/Title")),
            "year": _year(art),
            "publication_types": [_text(p) for p in art.findall("MedlineCitation/Article/PublicationTypeList/PublicationType")],
            "abstract": "\n".join(parts),
            "doi": ids.get("doi") or None,
            "pmcid": ids.get("pmc") or None,
        }
    return out


def _batched(db: str, ids: list[str], size: int, parse) -> tuple[dict, dict[str, str]]:
    """One request per batch, each finished before the next; a failed batch does not lose the others.
    Returns (found, failed) where failed maps each id of a failed batch to the problem."""
    found, failed = {}, {}
    for start in range(0, len(ids), size):
        part = ids[start:start + size]
        try:
            found.update(parse(_call("efetch.fcgi", {"db": db, "id": ",".join(part), "retmode": "xml"})))
        except NcbiError as exc:
            failed.update({i: str(exc) for i in part})
    return found, failed


def fetch_pubmed(pmids: list[str]) -> tuple[dict[str, dict], dict[str, str]]:
    """(records for the PubMed ids that exist, {id: problem} for ids in failed batches).
    Ids absent from both do not exist in PubMed."""
    return _batched("pubmed", list(pmids), PUBMED_BATCH, parse_pubmed)


def parse_pmc(xml_text: str) -> dict[str, dict]:
    """PMC efetch XML -> {PMCID: {text, license}} for articles that include a body (full text)."""
    out = {}
    root = ET.fromstring(xml_text)
    for art in root.iter("article"):
        ids = {i.get("pub-id-type"): (i.text or "").strip() for i in art.iter("article-id")}
        pmcid = ids.get("pmc") or ids.get("pmcid") or ids.get("pmcaid")
        body = art.find("body")
        if not pmcid or body is None:
            continue
        pmcid = pmcid if pmcid.upper().startswith("PMC") else "PMC" + pmcid
        blocks = []
        for el in body.iter():
            if el.tag in ("title", "p"):
                text = _text(el)
                if text and (not blocks or blocks[-1] != text):
                    blocks.append(text)
        lic = art.find(".//permissions/license")
        license_text = ""
        if lic is not None:
            href = lic.get("{http://www.w3.org/1999/xlink}href") or ""
            license_text = (href + " " + _text(lic)).strip()
        out[pmcid.upper()] = {"text": "\n".join(blocks), "license": license_text[:1000]}
    return out


def fetch_pmc(pmcids: list[str]) -> tuple[dict[str, dict], dict[str, str]]:
    """(open-access full texts by PMCID, {PMCID: problem} for ids in failed batches).
    Ids absent from both have no open full text."""
    found, failed = _batched("pmc", [p.upper().removeprefix("PMC") for p in pmcids], PMC_BATCH, parse_pmc)
    return found, {"PMC" + i: problem for i, problem in failed.items()}


def source_url(db: str, ident: str) -> str:
    """The single-record request a source can be re-fetched with (recorded as RetrievedFrom)."""
    return request_url("efetch.fcgi", {"db": db, "id": ident, "retmode": "xml"})


def search_pubmed(term: str, max_ids: int = 5) -> list[str]:
    """PubMed ids matching a search term (at most `max_ids`)."""
    import json

    data = json.loads(_call("esearch.fcgi", {"db": "pubmed", "term": term, "retmax": max_ids, "retmode": "json"}))
    return data.get("esearchresult", {}).get("idlist", [])


def pmid_for_doi(doi: str) -> str | None:
    """The PubMed id indexed under a DOI, if exactly one."""
    ids = search_pubmed('"%s"[doi]' % doi, 2)
    return ids[0] if len(ids) == 1 else None
