"""Step 7b: what an item's own references point at, by code. Every citation here is invented."""

import pytest

import main_harm_review_cli as cli
from checks import item_sources
from schemas.item_schema import Item

TRUSTED = ["aap.org", "cdc.gov"]


@pytest.mark.parametrize("text, kind, plan, key", [
    ("Doe J. A trial. Pediatrics. 2018;141:e1. <https://www.ncbi.nlm.nih.gov/pubmed/12345678>",
     "pubmed", "fetch", "pmid:12345678"),
    ("Doe J. A trial. <https://pubmed.ncbi.nlm.nih.gov/12345678/>", "pubmed", "fetch", "pmid:12345678"),
    ("Doe J. A trial. <https://www.ncbi.nlm.nih.gov/pubmed/?term=12345678>", "pubmed", "fetch", "pmid:12345678"),
    ("Doe J. 1997 guidance. <https://www.ncbi.nlm.nih.gov/pubmed/?term=1997+guidance+for+x>",
     "journal_article", "find", "text:doe j 1997 guidance https www ncbi nlm nih gov pubmed term 1997 guidance for x"),
    ("Doe J. A trial. J Pediatr. 2019;200:1-5. PubMed PMID: 12345678.", "pubmed", "fetch", "pmid:12345678"),
    ("Roe K. Open text. <https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/>", "pmc", "fetch", "pmc:PMC1234567"),
    ("Poe L. A chapter. StatPearls. <https://www.ncbi.nlm.nih.gov/books/NBK123456/>",
     "ncbi_bookshelf", "fetch", "nbk:NBK123456"),
    ("Moe M. A review. Clin Pediatr. 2020;59:1. doi:10.1177/0009922820ABC.", "doi", "fetch", "doi:10.1177/0009922820abc"),
    ("Invented Society. Guidance. <https://www.cdc.gov/some/page.html>", "public_page", "fetch",
     "url:cdc.gov/some/page.html"),
    ("State page. <https://www.health.example.gov/a/>", "public_page", "fetch", "url:health.example.gov/a"),
    ("AAP page. <https://publications.aap.org/x/y>", "public_page", "fetch", "url:publications.aap.org/x/y"),
    ("A topic. UpToDate. <https://www.uptodate.com/contents/a-topic>", "licensed", "curator",
     "url:uptodate.com/contents/a-topic"),
    ("A blog. <https://example.com/post>", "web_page", "curator", "url:example.com/post"),
    ("Smith A, ed. A Pediatric Textbook. 3rd ed. Philadelphia, PA: Somepub; 2020.", "book", "curator", None),
    ("Invented Heart Group. Provider Manual. 2020.", "book", "curator", None),
    ("Smith A. A study. J Pediatr. 2019;200:10-15.", "journal_article", "find", None),
    ("Office of Something. A Report. 1979.", "unclassified", "curator", None),
])
def test_each_citation_gets_a_kind_a_plan_and_a_reason(text, kind, plan, key):
    s = item_sources.classify("I-1", text, TRUSTED)
    assert (s.kind, s.plan) == (kind, plan) and s.why and s.item_id == "I-1" and s.text == text
    if key:
        assert s.key == key


def test_an_identifier_beats_a_licensed_or_unknown_link():
    s = item_sources.classify("I", "Doe. UpToDate. PMID: 99999 <https://www.uptodate.com/x>", TRUSTED)
    assert s.kind == "pubmed" and s.urls == ["https://www.uptodate.com/x"]


def test_a_split_citation_is_joined_before_it_is_classified():
    item = Item(id="I", category="c", stem="s", options={"A": "a", "B": "b"}, key="A", rationale="r",
                citations=["Doe J. A trial. Pediatrics. 2018;141.", "10.1542/peds.0000 PubMed PMID: 12345678.",
                           "<https://www.ncbi.nlm.nih.gov/pubmed/7654321>", "Roe K. Another. 2020."])
    sources = item_sources.item_sources(item, TRUSTED)
    assert [s.key for s in sources] == ["pmid:7654321", "text:roe k another 2020"]  # the link's id first
    assert sources[0].text.endswith("PubMed PMID: 12345678. <https://www.ncbi.nlm.nih.gov/pubmed/7654321>")
    assert "also names 12345678, check which is meant" in sources[0].why  # two different ids: a person checks


def test_coverage_counts_items_plans_and_shared_sources(set_config):
    set_config({"WebSearch": {"TrustedDomains": TRUSTED}})

    def item(i, *cites):
        return Item(id=i, category="c", stem="s", options={"A": "a", "B": "b"}, key="A", rationale="r",
                    citations=list(cites))

    shared = "Doe J. A trial. <https://www.ncbi.nlm.nih.gov/pubmed/12345678>"
    report = item_sources.coverage([
        item("I-1", shared, "Smith A, ed. A Textbook. 2nd ed. 2020."),
        item("I-2", shared),
        item("I-3", "A topic. <https://www.uptodate.com/contents/x>"),
        item("I-4"),
    ])
    assert report["items"] == 4 and report["citations"] == 4 and report["distinct_sources"] == 3
    assert report["items_with_a_fetchable_source"] == 2 and report["items_only_curator"] == 1
    assert report["items_without_citations"] == 1 and report["most_cited_sources"] == [("pmid:12345678", 2)]
    assert dict(report["top_curator_sources"]) == {"book": 1, "uptodate.com": 1}


def test_the_command_runs_offline_on_the_configured_items(capsys):
    assert cli.main(["item-sources", "--limit", "3", "--verbose"]) == 0
    out = capsys.readouterr().out
    assert "ITEM-001" in out and "items: 3" in out and "items with at least one fetchable source" in out
