"""Reads configs/rubric.json, the harm rubric and routing drafts.

The rubric's vocabularies (claim topics, problem types, severities) are owned by the content
committee, not by code, so agents and checks read them from here instead of hardcoding lists.
"""

import json
from functools import lru_cache

from utils.config_loader import config

DEFAULT_RUBRIC_PATH = "configs/rubric.json"


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    return json.loads(config.resolve_path(path).read_text(encoding="utf-8"))


def load_rubric() -> dict:
    return _load(config.get("Rubric:Path", DEFAULT_RUBRIC_PATH))


def claim_topics() -> list[str]:
    return list(load_rubric()["claim_topics"])
