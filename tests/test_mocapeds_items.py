"""Step 7a: MOCAPeds rows -> Items. Every row here is invented; no real item text is in the repo."""

import pytest

import main_harm_review_cli as cli
from checks import item_text, routing
from schemas.claim_schema import ClaimSet
from services import item_bank_service, mocapeds_item_service as mip
from utils import html_text


# --- HTML -> text ------------------------------------------------------------------------------------

def test_tables_keep_each_row_on_one_line_with_cells_separated():
    html = ("<p>Lab results:</p><table><colgroup><col></colgroup><tbody><tr><td><p>Sodium</p></td><td><p>128 mEq/L</p>"
            "</td></tr><tr><th>WBC</th><th>12 &#215; 10<sup>9</sup>/L</th></tr></tbody></table>")
    assert html_text.to_text(html) == "Lab results:\nSodium | 128 mEq/L\nWBC | 12 × 10^9/L"


def test_units_symbols_and_less_than_signs_survive():
    html = "<p>Give 5&#160;mg/m <sup>2</sup>; CO<sub>2</sub> 18; T 38.4&#176;C; 50 &#181;g; &lt;5 years; <5 mg</p>"
    assert html_text.to_text(html) == "Give 5 mg/m^2; CO2 18; T 38.4°C; 50 µg; <5 years; <5 mg"


def test_lists_images_and_links():
    text, images, links = html_text.convert('<ul><li>one</li><li>two</li></ul><img src="fig1.png">'
                                            '<p><a href="https://example.org/x">see</a></p>')
    assert text == "- one\n- two\n%s\nsee" % html_text.IMAGE_PLACEHOLDER
    assert images == ["fig1.png"] and links == ["https://example.org/x"]
    assert html_text.convert(None) == ("", [], []) and html_text.to_text("<p></p>") == ""


def test_reference_paragraphs_are_one_citation_each():
    html = ('<p>Doe J. <em>A made-up trial</em>. Pediatrics. 2020;1:2.</p><p></p>'
            '<p>Roe K. <a href="https://pubmed.ncbi.nlm.nih.gov/123/">Link</a></p>')
    assert html_text.paragraphs(html) == [("Doe J. A made-up trial. Pediatrics. 2020;1:2.", []),
                                          ("Roe K. Link", ["https://pubmed.ncbi.nlm.nih.gov/123/"])]


# --- rows -> Items -----------------------------------------------------------------------------------

def rows(**extra):
    base = {
        "questions": [
            (101, "Active", "Pharmacology", "<p>A 2-year-old weighing 12&#160;kg has synthetic otitis.</p>",
             "<p>The dose is 10 mg/kg/day.</p>", None, ""),
            (102, "Removed Question ", None, "<p>Stem with a picture <img src='p.png'></p>", "<p>Because.</p>",
             "https://img/q102.png", "https://img/t102.png"),
            (103, "Active", "Growth", "<p>Two keys</p>", "", None, None),
            (104, "Active", "Growth", "<p>No key</p>", "", None, None),
        ],
        "choices": [
            (101, "A", "<p>6 mg twice daily</p>", 0), (101, "B", "<p>60 mg twice daily</p>", 1),
            (101, "C", "<p>600 mg twice daily</p>", 0),
            (102, "A", "<p>yes <img src='a.png'></p>", 1), (102, "B", "no", 0),
            (103, "A", "x", 1), (103, "B", "y", 1),
            (104, "A", "x", 0), (104, "B", "y", 0),
        ],
        "references": [
            (101, "<p>Doe J. Made-up guideline. 2024.</p><p>Roe K. <a href='https://pubmed.ncbi.nlm.nih.gov/9/'>x</a></p>",
             "https://example.org/extra"),
        ],
        "resources": [(102, "RATNL", "VOD", "explainer.mp4")],
    }
    base.update(extra)
    return base


def test_rows_become_items_with_key_citations_and_provenance():
    items, skipped = mip.to_items(rows())
    by_id = {i.id: i for i in items}
    one = by_id["MOCAPEDS-101"]
    assert one.key == "B" and one.options == {"A": "6 mg twice daily", "B": "60 mg twice daily",
                                              "C": "600 mg twice daily"}
    assert one.stem == "A 2-year-old weighing 12 kg has synthetic otitis." and one.category == "Pharmacology"
    assert one.citations == ["Doe J. Made-up guideline. 2024.", "Roe K. x <https://pubmed.ncbi.nlm.nih.gov/9/>",
                             "<https://example.org/extra>"]
    assert one.references == [] and one.unseen_media == [] and one.source == "MOCAPeds.Question 101 (Active)"


def test_every_image_and_video_is_listed_as_unseen():
    [two] = [i for i in mip.to_items(rows())[0] if i.id == "MOCAPEDS-102"]
    assert two.category == "uncategorized" and two.source == "MOCAPeds.Question 102 (Removed Question)"
    assert two.unseen_media == ["VOD explainer.mp4 in rationale", "image in the stem: p.png",
                                "question image: https://img/q102.png",
                                "table shown as an image: https://img/t102.png", "image in option A: a.png"]


def test_questions_without_exactly_one_key_are_skipped_with_a_reason_never_dropped():
    items, skipped = mip.to_items(rows())
    assert {i.id for i in items} == {"MOCAPEDS-101", "MOCAPEDS-102"}
    assert dict(skipped) == {"MOCAPEDS-103": "has 2 correct choices (A, B); the review needs exactly one",
                             "MOCAPEDS-104": "has 0 correct choices (none); the review needs exactly one"}


def test_code_checks_read_weight_and_age_from_the_converted_text():
    [one] = [i for i in mip.to_items(rows())[0] if i.id == "MOCAPEDS-101"]
    assert item_text.weight_kg(one) == 12.0 and item_text.age_months(one) == 24.0  # "12&#160;kg" -> "12 kg"


# --- which questions --------------------------------------------------------------------------------

def test_the_active_set_is_the_real_one_and_the_test_set_is_removed_plus_replaced(set_config):
    sql, params = mip._selection(None, None)
    assert "QuestionStateType IN (?)" in sql and params == [1, "%TestSecurity%"] and "TOP" not in sql
    assert "ORDER BY" not in sql  # a CTE may only order with TOP
    set_config({"ItemBank": {"SqlServer": {"Set": "test", "ExcludeDomainsLike": []}}})
    sql, params = mip._selection(None, 5)
    assert params == [2, 3] and "TOP (5)" in sql and "ORDER BY q.QuestionID" in sql and "NOT LIKE" not in sql
    sql, params = mip._selection([7, 8], None)
    assert "QuestionID IN (?, ?)" in sql and params == [7, 8] and "QuestionStateType IN" not in sql
    set_config({"ItemBank": {"SqlServer": {"Set": "everything"}}})
    with pytest.raises(mip.ItemBankReadError):
        mip._selection(None, None)
    set_config({"ItemBank": {"SqlServer": {"Schema": "x]; DROP TABLE y--"}}})
    with pytest.raises(Exception):
        mip._selection(None, None)


def test_named_items_come_back_in_order_and_unknown_ids_are_reported(monkeypatch, set_config):
    set_config({"ItemBank": {"Source": "sqlserver"}})
    asked = []

    def read(ids=None, limit=None):
        asked.append(ids)
        r = rows()
        r["questions"] = [q for q in r["questions"] if q[0] in ids]
        return r

    monkeypatch.setattr(mip, "read_rows", read)
    found, skipped = mip.fetch(["MOCAPEDS-102", "mocapeds-101", "MOCAPEDS-999", "MOCAPEDS-103"])
    assert [i.id for i in found] == ["MOCAPEDS-102", "MOCAPEDS-101"] and asked == [[102, 101, 999, 103]]
    assert dict(skipped)["MOCAPEDS-999"] == "not in the item bank" and "MOCAPEDS-103" in dict(skipped)
    with pytest.raises(item_bank_service.ItemSourceError, match="MOCAPEDS-999 not in the item bank"):
        item_bank_service.get_items(["MOCAPEDS-101", "MOCAPEDS-999"])
    with pytest.raises(item_bank_service.ItemSourceError, match="not a MOCAPeds item id"):
        item_bank_service.get_item("ITEM-002")
    assert item_bank_service.get_item("MOCAPEDS-101").key == "B"


def test_load_passes_the_limit_and_returns_what_was_skipped(monkeypatch, set_config):
    set_config({"ItemBank": {"Source": "sqlserver"}})
    seen = {}
    monkeypatch.setattr(mip, "read_rows", lambda ids=None, limit=None: seen.update(limit=limit) or rows())
    items, skipped = item_bank_service.load(limit=3)
    assert seen["limit"] == 3 and len(items) == 2 and len(skipped) == 2
    assert len(item_bank_service.load_items()) == 2


def test_an_unreadable_bank_stops_the_command(monkeypatch, set_config):
    set_config({"ItemBank": {"Source": "sqlserver"}})

    def down(ids=None, limit=None):
        raise mip.ItemBankReadError("could not read the item bank (OperationalError): timeout")

    monkeypatch.setattr(mip, "read_rows", down)
    with pytest.raises(item_bank_service.ItemSourceError, match="could not read"):
        item_bank_service.load_items()


def test_json_source_honours_the_limit():
    assert [i.id for i in item_bank_service.load_items(limit=2)] == ["ITEM-001", "ITEM-002"]


# --- routing and CLI --------------------------------------------------------------------------------

def test_an_item_with_unseen_images_goes_to_a_person():
    [two] = [i for i in mip.to_items(rows())[0] if i.id == "MOCAPEDS-102"]
    cs = ClaimSet(item_id=two.id, item_version=1, status="ok", claims=[])
    review = routing.review_item(two, cs, [], [], [])
    assert review.route == "standard_sme"
    assert any("5 image(s) or video(s) the review could not see" in r and r.endswith("a person must check them")
               for r in review.reasons)


def test_limit_selects_the_first_n_and_cannot_be_mixed_with_ids(monkeypatch, capsys):
    got = {}
    monkeypatch.setattr(cli, "run_command", lambda args, argv: got.update(args=args) or 0)
    assert cli.main(["review-items", "--limit", "3"]) == 0 and got["args"].limit == 3
    for bad in (["review-items", "ITEM-001", "--limit", "2"], ["review-items"], ["check-doses", "--limit", "0"]):
        with pytest.raises(SystemExit):
            cli.main(bad)


def test_list_items_prints_skipped_items(monkeypatch, set_config, capsys):
    set_config({"ItemBank": {"Source": "sqlserver"}})
    monkeypatch.setattr(mip, "read_rows", lambda ids=None, limit=None: rows())
    assert cli.main(["list-items"]) == 0
    out = capsys.readouterr().out
    assert "MOCAPEDS-102" in out and "5 unseen image(s)" in out and "3 citation(s)" in out
    assert "SKIPPED MOCAPEDS-103: has 2 correct choices" in out and "2 item(s), 2 skipped" in out
