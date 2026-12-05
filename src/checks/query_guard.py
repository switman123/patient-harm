"""What may leave ABP in a web search query. Code only.

Real exam items are cleared for Tavily, but only as short clinical keywords: never the item's
wording. The judge writes the query; this check decides whether it is sent. A rejected query is
returned to the judge as a structured validation error saying why, so it can try shorter
keywords, and every attempt (sent or not) is recorded in the tool trace.

A query is rejected when it:
  - is longer than `WebSearch:MaxQueryWords` words or 200 characters;
  - contains exam wording ("which of the following", "most appropriate", "best next step", ...)
    or names an option ("option B", "answer C", "B)");
  - copies `WebSearch:MaxVerbatimWords` or more consecutive words from the item (stem, options,
    rationale) or from the claim's source text.
"""

import re

from utils.config_loader import config

DEFAULT_MAX_QUERY_WORDS = 12
DEFAULT_MAX_VERBATIM_WORDS = 6
MAX_QUERY_CHARS = 200

_EXAM_WORDING = re.compile(
    r"\b(?:which of the following|most (?:appropriate|likely)|best (?:next )?(?:step|answer|initial)|"
    r"next (?:best )?step|correct answer|keyed answer|exam(?:ination)? (?:item|question)|"
    r"this (?:question|item|patient)|the (?:stem|rationale|distractors?))\b", re.I)
_OPTION = re.compile(r"\b(?:option|answer|choice)\s+[A-E]\b|(?:^|\s)[A-E]\)", re.I)
_WORD = re.compile(r"[a-z0-9]+(?:[.'/-][a-z0-9]+)*")


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def _shared_run(query_words: list[str], text: str, n: int) -> str | None:
    """The first run of n consecutive query words that also appears in text, else None."""
    if len(query_words) < n:
        return None
    words = _words(text)
    grams = {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}
    for i in range(len(query_words) - n + 1):
        run = tuple(query_words[i:i + n])
        if run in grams:
            return " ".join(run)
    return None


def query_problems(query: str, guard_texts: list[str]) -> list[str]:
    """Why this query may not be sent. Empty when it may."""
    if not isinstance(query, str) or not query.strip():
        return ["query must be a non-empty string"]
    words = _words(query)
    max_words = int(config.get("WebSearch:MaxQueryWords", DEFAULT_MAX_QUERY_WORDS))
    problems = []
    if len(words) > max_words or len(query) > MAX_QUERY_CHARS:
        problems.append("query has %d words; use at most %d clinical keywords" % (len(words), max_words))
    if _EXAM_WORDING.search(query):
        problems.append("query contains exam wording (%r); use clinical keywords only"
                        % _EXAM_WORDING.search(query).group(0))
    if _OPTION.search(query):
        problems.append("query names an answer option; use clinical keywords only")
    n = int(config.get("WebSearch:MaxVerbatimWords", DEFAULT_MAX_VERBATIM_WORDS))
    for text in guard_texts:
        run = _shared_run(words, text, n)
        if run:
            problems.append("query copies %d or more consecutive words from the item (%r); "
                            "rephrase as keywords" % (n, run))
            break
    return problems
