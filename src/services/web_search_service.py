"""Tavily web search, restricted to trusted clinical sites. External I/O only.

Why a wrapper rather than calling tavily-python directly:
  - tavily-python reads TAVILY_API_KEY from the environment when no key is passed, and with no
    key at all it searches in a keyless mode. Neither is allowed here: the key comes only from
    `Tavily:ApiKey` in config, and a missing or XXXX key raises WebSearchConfigError.
  - Every search is limited to `WebSearch:TrustedDomains` twice: Tavily's include_domains filter,
    then our own check of each result's host, so a result from any other site is dropped and
    logged even if the filter lets it through.
  - Each page returned is saved (content-addressed by sha256) under
    `WebSearch:SnapshotDirectory`, so a quote taken from it can be re-verified later against
    exactly what the model saw, whatever the live page says by then.
  - Every search, sent or failed, is emitted to utils/telemetry.py: the query, domains and the
    pages returned (url, title, sha256; the page text is in the snapshot, not the record).

Web results never decide a finding. The curated library stays the authority; a web page can only
raise a currency flag that sends the claim to a person (see checks/citation_check.py).
"""

import hashlib
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from utils import telemetry
from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

# Draft list for the committee (chosen 2026-12-10): AAP (with Red Book and its journals), CDC, FDA,
# NIH (DailyMed, NCBI Bookshelf/StatPearls and PubMed Central, MedlinePlus), WHO, ACOG, the AHA,
# and the pediatric rheumatology and infectious disease societies.
DEFAULT_TRUSTED_DOMAINS = ("aap.org", "cdc.gov", "fda.gov", "nih.gov", "medlineplus.gov", "who.int", "acog.org", "heart.org", "ahajournals.org", "rheumatology.org", "idsociety.org", "pids.org")
DEFAULT_MAX_RESULTS = 5
DEFAULT_SEARCH_DEPTH = "basic"
DEFAULT_MAX_PAGE_CHARS = 6000
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_SNAPSHOT_DIRECTORY = "data/interim/web_snapshots"

_client = None
_client_lock = threading.Lock()


class WebSearchConfigError(LLMConfigError):
    """Web search is enabled but cannot run (missing key, no trusted domains). Aborts the run."""


def enabled() -> bool:
    return bool(config.get("WebSearch:Enabled", False))


def trusted_domains() -> list[str]:
    return [d.strip().lower() for d in config.get("WebSearch:TrustedDomains", list(DEFAULT_TRUSTED_DOMAINS))
            if isinstance(d, str) and d.strip()]


def is_trusted(url: str, domains: list[str] | None = None) -> bool:
    """True when the URL's host is a trusted domain or a subdomain of one."""
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and any(host == d or host.endswith("." + d) for d in (domains or trusted_domains()))


def _api_key() -> str:
    key = config.get("Tavily:ApiKey", "")
    if not isinstance(key, str) or not key.strip() or "XXXX" in key:
        raise WebSearchConfigError("Tavily:ApiKey is missing or a placeholder in config.json")
    return key.strip()


def check_config() -> None:
    """Raise WebSearchConfigError if web search is enabled but cannot run. Call before a run starts."""
    if not enabled():
        return
    _api_key()
    if not trusted_domains():
        raise WebSearchConfigError("WebSearch:TrustedDomains is empty; web search must be restricted")


def get_client():
    """The cached Tavily client, built with the key from config (never the environment)."""
    global _client
    with _client_lock:
        if _client is None:
            from tavily import TavilyClient  # only this module imports the Tavily SDK

            _client = TavilyClient(api_key=_api_key(), client_name="patient-harm")
        return _client


def set_client(client) -> None:
    """Tests install a fake client here; None resets to the real one."""
    global _client
    with _client_lock:
        _client = client


def snapshot_dir() -> Path:
    return config.resolve_path(config.get("WebSearch:SnapshotDirectory", DEFAULT_SNAPSHOT_DIRECTORY))


def _save_snapshot(url: str, text: str, retrieved: str) -> str:
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    folder = snapshot_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("%s.txt" % sha)
    if not path.exists():
        path.write_text("URL: %s\nRetrieved: %s\n\n%s" % (url, retrieved, text), encoding="utf-8")
    return sha


def load_snapshot(sha256: str) -> str | None:
    """The page text saved under `sha256`, without its header; None if it is not there."""
    path = snapshot_dir() / ("%s.txt" % sha256)
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").split("\n\n", 1)[1]


def search(query: str, domains: list[str] | None = None, start_date: str | None = None,
           agent: str | None = None) -> list[dict]:
    """Search trusted domains. Returns pages: url, title, text, retrieved, sha256.

    `domains` narrows the trusted list (never widens it). Raises on Tavily errors; callers turn
    them into structured tool errors. `agent` names the caller in telemetry (default: the
    current telemetry scope's agent, else "web_search").
    """
    rec = telemetry.begin(telemetry.KIND_WEB_SEARCH, agent=agent or telemetry.current_scope().get("agent", "web_search"),
                          provider="Tavily", user_sha256=telemetry.sha256(query),
                          request={"query": query, "domains": domains, "start_date": start_date})
    try:
        pages = _search(query, domains, start_date, rec)
        rec.response = {"results": [{k: p[k] for k in ("url", "title", "published", "sha256")} for p in pages]}
        return pages
    except BaseException as exc:
        rec.fail(exc)
        raise
    finally:
        telemetry.emit(rec)


def _search(query: str, domains: list[str] | None, start_date: str | None, rec: telemetry.Interaction) -> list[dict]:
    allowed = trusted_domains()
    if domains is not None:
        allowed = [d for d in (x.lower() for x in domains) if is_trusted("https://%s/" % d, allowed)]
    if not allowed:
        raise WebSearchConfigError("no trusted domain to search")
    kwargs = dict(query=query, include_domains=allowed,
                  max_results=int(config.get("WebSearch:MaxResults", DEFAULT_MAX_RESULTS)),
                  search_depth=config.get("WebSearch:SearchDepth", DEFAULT_SEARCH_DEPTH),
                  include_raw_content="text", include_answer=False,
                  timeout=float(config.get("WebSearch:TimeoutSeconds", DEFAULT_TIMEOUT_SECONDS)))
    if start_date:
        kwargs["start_date"] = start_date
    rec.request["domains"] = allowed
    response = get_client().search(**kwargs)
    retrieved = datetime.now(timezone.utc).isoformat(timespec="seconds")
    limit = int(config.get("WebSearch:MaxPageChars", DEFAULT_MAX_PAGE_CHARS))
    pages = []
    for r in response.get("results", []):
        url = r.get("url") or ""
        if not is_trusted(url, allowed):
            logger.warning("web search dropped a result outside the trusted domains: %s", url)
            continue
        text = (r.get("raw_content") or r.get("content") or "").strip()[:limit]
        if not text:
            continue
        pages.append({"url": url, "title": r.get("title") or "", "text": text, "retrieved": retrieved,
                      "published": r.get("published_date") or "", "sha256": _save_snapshot(url, text, retrieved)})
    return pages


# --- page extract (build step 7c) -------------------------------------------------------------------

DEFAULT_MAX_EXTRACT_CHARS = 200_000


def may_extract(url: str) -> bool:
    """A page an item itself cites may be fetched when it is on a trusted site, or on a government
    or WHO site (public by law or mandate). Search stays limited to the trusted list."""
    return may_extract_with(url, trusted_domains())


def may_extract_with(url: str, trusted: list[str]) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return is_trusted(url, trusted) or (bool(host) and (host.endswith(".gov") or host == "who.int"
                                                        or host.endswith(".who.int")))


def extract(urls: list[str], agent: str = "library_intake") -> tuple[list[dict], dict[str, str]]:
    """Fetch the text of cited pages through Tavily. Returns (pages, problems by url).

    A url that may not be extracted is refused before any call. Each page is saved as a snapshot
    and the call is one telemetry record, like a search.
    """
    allowed = [u for u in urls if may_extract(u)]
    problems = {u: "not a trusted or public site" for u in urls if u not in allowed}
    if not allowed:
        return [], problems
    rec = telemetry.begin(telemetry.KIND_WEB_SEARCH, agent=agent, provider="Tavily",
                          user_sha256=telemetry.sha256(" ".join(allowed)), request={"extract": allowed})
    try:
        response = get_client().extract(urls=allowed, extract_depth="basic", format="text",
                                        timeout=float(config.get("WebSearch:TimeoutSeconds", DEFAULT_TIMEOUT_SECONDS)))
        retrieved = datetime.now(timezone.utc).isoformat(timespec="seconds")
        limit = int(config.get("WebSearch:MaxExtractChars", DEFAULT_MAX_EXTRACT_CHARS))
        pages = []
        for r in response.get("results", []):
            url = r.get("url") or ""
            text = (r.get("raw_content") or "").strip()
            if not may_extract(url):
                problems[url] = "redirected outside the trusted and public sites"
                continue
            if not text:
                problems[url] = "page had no text"
                continue
            pages.append({"url": url, "text": text[:limit], "truncated": len(text) > limit, "retrieved": retrieved,
                          "sha256": _save_snapshot(url, text[:limit], retrieved)})
        for f in response.get("failed_results", []):
            problems[f.get("url") or "?"] = str(f.get("error") or "extract failed")[:500]
        rec.response = {"pages": [{k: p[k] for k in ("url", "sha256", "truncated")} for p in pages],
                        "problems": problems}
        return pages, problems
    except BaseException as exc:
        rec.fail(exc)
        raise
    finally:
        telemetry.emit(rec)
