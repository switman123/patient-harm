"""Reads the evidence library: curated, dated, human-owned sources.

The library is the only evidence a judge may cite, so it is loaded once, validated against
schemas/library_schema.py, and served read-only. Search excludes retired guidance unless the
caller asks for it explicitly, because the plan forbids citing retired guidance as current;
the judge asks for retired documents only to recognise an "expired" claim.

The synthetic library (`"synthetic": true`) is invented documents written for the synthetic
items. It must never judge real items: an invented "policy statement" cited against a MOCAPeds
question would look like verified evidence. `check_fits_items` refuses that pairing before a
review starts. With `Library:Path` empty there is no curated library: every claim is judged
against the item's own fetched references and trusted websites only, and is `not_found` in the
library, so nothing is ever labelled verified by a library passage that does not exist.

Search is plain keyword overlap. That is enough for the synthetic library; a real library
would put a proper index behind the same function without changing the tools above it.
"""

import json
import re
from datetime import date
from functools import lru_cache

from schemas.library_schema import Library, LibraryDocument
from utils.config_loader import config

DEFAULT_LIBRARY_PATH = "data/raw/synthetic/library.json"
DEFAULT_SEARCH_LIMIT = 5
NO_LIBRARY = Library(library_version="none", notice="No curated library is configured (Library:Path is empty).",
                     documents=[])


class LibraryConfigError(Exception):
    """The configured library cannot be used for the configured items."""

_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or should that the this to was "
    "were with without who what when which".split())


@lru_cache(maxsize=4)
def _load(path: str) -> Library:
    return Library.model_validate(json.loads(config.resolve_path(path).read_text(encoding="utf-8")))


def load_library() -> Library:
    path = str(config.get("Library:Path", DEFAULT_LIBRARY_PATH) or "").strip()
    return _load(path) if path else NO_LIBRARY


def check_fits_items(item_source: str) -> None:
    """Refuse the synthetic library for any item source but the synthetic JSON items."""
    if item_source != "json" and load_library().synthetic:
        raise LibraryConfigError(
            "Library:Path is the synthetic library (%s), which must not judge real items from ItemBank:Source=%s; "
            "set Library:Path to \"\" (no curated library) or to a real curated library"
            % (load_library().library_version, item_source))


def library_version() -> str:
    return load_library().library_version


def get_document(doc_id: str) -> LibraryDocument | None:
    return next((d for d in load_library().documents if d.id == doc_id), None)


def as_of() -> date:
    """The date currency is judged on: today, or `Library:AsOf` (ISO date) to rerun a past review."""
    pinned = config.get("Library:AsOf", "")
    return date.fromisoformat(pinned) if pinned else date.today()


def is_overdue(doc: LibraryDocument | None, on: date | None = None) -> bool:
    """A current document past its review date. Retired documents are handled as retired, not overdue."""
    return bool(doc and doc.status != "retired" and doc.review_due and doc.review_due < (on or as_of()))


def overdue_documents(on: date | None = None) -> list[LibraryDocument]:
    return [d for d in load_library().documents if is_overdue(d, on)]


def restrictions_for(drug: str) -> list:
    """(document, DrugRestriction) pairs for `drug` from current (non-retired) documents."""
    return [(doc, r) for doc in load_library().documents if doc.status != "retired"
            for r in doc.restrictions if r.drug.lower() == drug.lower()]


def library_drugs() -> set[str]:
    """Every drug or vaccine the library names, lower case."""
    found = set()
    for doc in load_library().documents:
        found.update(d.lower() for d in doc.drugs)
        found.update(r.drug.lower() for r in doc.dose_rules)
        found.update(r.drug.lower() for r in doc.restrictions)
    return found


def _stem(term: str) -> str:
    """Crude suffix folding so "sleeps", "sleeping" and "sleep" meet. Numbers are left alone."""
    if term.isdigit() or len(term) <= 4:
        return term
    for suffix in ("ing", "s"):
        if term.endswith(suffix) and len(term) - len(suffix) >= 4:
            return term[: -len(suffix)]
    return term


def _terms(text: str) -> set[str]:
    return {_stem(t) for t in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower()) if t not in _STOPWORDS}


def terms(text: str) -> set[str]:
    """The search terms of `text` (lower case, stopwords dropped, crude suffix folding)."""
    return _terms(text)


def overlap(text: str, doc: LibraryDocument, ignore: frozenset = frozenset()) -> int:
    """How many distinct terms `text` shares with a document (no drug bonus), minus `ignore` and numbers."""
    shared = _terms(text) & _terms(" ".join([doc.text, doc.source, " ".join(doc.topics)]))
    return len({t for t in shared if t not in ignore and not t.replace(".", "").isdigit()})


def search(query: str, drug: str = "", include_retired: bool = False,
           limit: int | None = None) -> list[LibraryDocument]:
    """Documents ranked by shared terms with `query`; a matching `drug` counts most. No match, no result."""
    limit = limit or int(config.get("Library:SearchLimit", DEFAULT_SEARCH_LIMIT))
    wanted = _terms(query)
    drug = drug.strip().lower()
    scored = []
    for doc in load_library().documents:
        if doc.status == "retired" and not include_retired:
            continue
        haystack = _terms(" ".join([doc.text, doc.source, " ".join(doc.topics), " ".join(doc.drugs)]))
        score = len(wanted & haystack)
        if drug and drug in (d.lower() for d in doc.drugs):
            score += 5
        if score:
            scored.append((score, doc.id, doc))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [doc for _, _, doc in scored[:limit]]
