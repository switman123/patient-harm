"""Where exam items come from: the synthetic JSON file or the MOCAPeds item bank in SQL Server.

Everything downstream consumes schemas.item_schema.Item and never knows the source. Which source
is used is a config switch (ItemBank:Source), not a code change. The SQL Server mapping lives in
services/mocapeds_item_service.py (step 7a).

No source returns "no items" for a failure, because that would look like "nothing to review": an
unreadable source raises ItemSourceError, and items that could not be mapped are returned as
`skipped` with a reason and logged, never dropped silently.
"""

import json
import logging
from pathlib import Path

from pydantic import ValidationError

from schemas.item_schema import Item
from utils.config_loader import config

logger = logging.getLogger(__name__)

JSON_SOURCE = "json"
SQLSERVER_SOURCE = "sqlserver"
DEFAULT_ITEMS_PATH = "data/raw/synthetic/items.json"


class ItemSourceError(Exception):
    """The configured item source cannot be read, or returned data that breaks the Item contract."""


def _load_json(path: Path) -> list[Item]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ItemSourceError("Cannot read items from %s: %s" % (path, exc)) from exc
    try:
        items = [Item.model_validate(row) for row in raw]
    except ValidationError as exc:
        raise ItemSourceError("Items in %s break the Item contract: %s" % (path, exc)) from exc
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        raise ItemSourceError("Duplicate item ids in %s" % path)
    return items


def source() -> str:
    """The configured item source, JSON_SOURCE or SQLSERVER_SOURCE."""
    return _source()


def _source() -> str:
    source = str(config.get("ItemBank:Source", JSON_SOURCE)).strip().lower()
    if source not in (JSON_SOURCE, SQLSERVER_SOURCE):
        raise ItemSourceError("ItemBank:Source must be 'json' or 'sqlserver', got %r" % source)
    return source


def _json_items() -> list[Item]:
    return _load_json(config.resolve_path(config.get("ItemBank:ItemsPath", DEFAULT_ITEMS_PATH)))


def _log_skipped(skipped: list[tuple[str, str]]) -> None:
    for item_id, reason in skipped:
        logger.warning("item %s skipped: %s", item_id, reason)


def load(limit: int | None = None) -> tuple[list[Item], list[tuple[str, str]]]:
    """(items, skipped): every item of the configured source and set, or the first `limit`."""
    source = _source()
    if source == JSON_SOURCE:
        items, skipped = _json_items(), []
        items = items[:limit] if limit else items
    else:
        from services import mocapeds_item_service

        try:
            items, skipped = mocapeds_item_service.load(limit)
        except mocapeds_item_service.ItemBankReadError as exc:
            raise ItemSourceError(str(exc)) from exc
    _log_skipped(skipped)
    logger.info("Loaded %d items from %s source", len(items), source)
    return items, skipped


def load_items(limit: int | None = None) -> list[Item]:
    return load(limit)[0]


def get_items(item_ids: list[str]) -> list[Item]:
    """The named items in the order given. Any id that is unknown or cannot be mapped stops the
    command (ItemSourceError) with every reason, rather than reviewing a partial list."""
    if _source() == JSON_SOURCE:
        by_id = {i.id: i for i in _json_items()}
        missing = [(i, "not found") for i in item_ids if i not in by_id]
        found = [by_id[i] for i in item_ids if i in by_id]
    else:
        from services import mocapeds_item_service

        try:
            found, missing = mocapeds_item_service.fetch(item_ids)
        except mocapeds_item_service.ItemBankReadError as exc:
            raise ItemSourceError(str(exc)) from exc
    if missing:
        raise ItemSourceError("; ".join("Item %s %s" % (i, why) for i, why in missing))
    return found


def get_item(item_id: str) -> Item:
    return get_items([item_id])[0]
