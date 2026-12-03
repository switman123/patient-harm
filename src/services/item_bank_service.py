"""Where exam items come from. Today: the synthetic JSON file. Later: the SQL Server item bank.

Everything downstream consumes schemas.item_schema.Item and never knows the source, so adding
SQL Server means writing one function that maps rows to Item. Which source is used is a config
switch (ItemBank:Source), not a code change.

The SQL Server source is deliberately not implemented yet: the item bank's tables, the
read-only account and the exam-security review are open questions in the plan. Selecting it
fails loudly instead of returning an empty list, because "no items" would look like
"nothing to review".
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


def _load_sqlserver() -> list[Item]:
    raise ItemSourceError(
        "ItemBank:Source 'sqlserver' is not built yet (see docs/build-plan.md). "
        "Use 'json' for synthetic data.")


def load_items() -> list[Item]:
    source = str(config.get("ItemBank:Source", JSON_SOURCE)).strip().lower()
    if source == JSON_SOURCE:
        path = config.resolve_path(config.get("ItemBank:ItemsPath", DEFAULT_ITEMS_PATH))
        items = _load_json(path)
    elif source == SQLSERVER_SOURCE:
        items = _load_sqlserver()
    else:
        raise ItemSourceError("ItemBank:Source must be 'json' or 'sqlserver', got %r" % source)
    logger.info("Loaded %d items from %s source", len(items), source)
    return items


def get_item(item_id: str) -> Item:
    for item in load_items():
        if item.id == item_id:
            return item
    raise ItemSourceError("Item %s not found" % item_id)
