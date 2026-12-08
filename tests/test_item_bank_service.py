"""The item source switch: JSON works; an unreadable SQL Server or bad data fails loudly, never silently empty."""

import json

import pytest

from services import item_bank_service
from services.item_bank_service import ItemSourceError


def test_json_source_loads_synthetic_items():
    items = item_bank_service.load_items()
    assert len(items) == 19
    assert item_bank_service.get_item("ITEM-002").key == "B"


def test_sqlserver_source_is_not_silently_empty(set_config):
    set_config({"ItemBank": {"Source": "sqlserver"}})  # no Database* settings in the test config
    with pytest.raises(ItemSourceError, match="DatabaseServer"):
        item_bank_service.load_items()


def test_unknown_source_and_missing_item(set_config):
    with pytest.raises(ItemSourceError, match="not found"):
        item_bank_service.get_item("ITEM-999")
    set_config({"ItemBank": {"Source": "excel"}})
    with pytest.raises(ItemSourceError, match="must be"):
        item_bank_service.load_items()


@pytest.mark.parametrize("rows, message", [
    ([{"id": "X", "category": "c", "stem": "s", "options": {"A": "a", "B": "b"}, "key": "C", "rationale": "r"}],
     "Item contract"),
    ([{"id": "X", "category": "c", "stem": "s", "options": {"A": "a", "B": "b"}, "key": "A", "rationale": "r",
       "answer_stats": {}}], "Item contract"),
    ([{"id": "X", "category": "c", "stem": "s", "options": {"A": "a", "B": "b"}, "key": "A", "rationale": "r"}] * 2,
     "Duplicate"),
])
def test_bad_item_data_breaks_the_contract(tmp_path, set_config, rows, message):
    path = tmp_path / "items.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    set_config({"ItemBank": {"ItemsPath": str(path)}})
    with pytest.raises(ItemSourceError, match=message):
        item_bank_service.load_items()
