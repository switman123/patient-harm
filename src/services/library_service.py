"""Reads the evidence library: curated, dated, human-owned sources.

The library is the only evidence a judge may cite, so it is loaded once, validated against
schemas/library_schema.py, and served read-only. Search excludes retired guidance unless the
caller asks for it explicitly, because the plan forbids citing retired guidance as current;
the judge asks for retired documents only to recognise an "expired" claim.

Search is plain keyword overlap. That is enough for the synthetic library; a real library
would put a proper index behind the same function without changing the tools above it.
"""

import json
import re
from functools import lru_cache

from schemas.library_schema import Library, LibraryDocument
from utils.config_loader import config

DEFAULT_LIBRARY_PATH = "data/raw/synthetic/library.json"
DEFAULT_SEARCH_LIMIT = 5

_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or should that the this to was "
    "were with without who what when which".split())


@lru_cache(maxsize=4)
def _load(path: str) -> Library:
    return Library.model_validate(json.loads(config.resolve_path(path).read_text(encoding="utf-8")))


def load_library() -> Library:
    return _load(config.get("Library:Path", DEFAULT_LIBRARY_PATH))


def library_version() -> str:
    return load_library().library_version


def get_document(doc_id: str) -> LibraryDocument | None:
    return next((d for d in load_library().documents if d.id == doc_id), None)


def _terms(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower()) if t not in _STOPWORDS}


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
