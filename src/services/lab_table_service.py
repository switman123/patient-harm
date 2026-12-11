"""Loads the lab reference table (`LabTable:Path`, default data/raw/lab_reference.json).

An empty path means no table: the lab check then finds nothing and says so in its notes, rather
than guessing ranges. The file is curated data, read once per path.
"""

import json
from functools import lru_cache

from schemas.lab_schema import LabTable
from utils.config_loader import config

DEFAULT_LAB_TABLE_PATH = "data/raw/lab_reference.json"
NO_TABLE = LabTable(version="none", notes="No lab reference table is configured (LabTable:Path is empty).")


@lru_cache(maxsize=4)
def _load(path: str) -> LabTable:
    return LabTable.model_validate(json.loads(config.resolve_path(path).read_text(encoding="utf-8")))


def load_table() -> LabTable:
    path = str(config.get("LabTable:Path", DEFAULT_LAB_TABLE_PATH) or "").strip()
    return _load(path) if path else NO_TABLE
