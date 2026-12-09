"""Step 7c-1: library intake. NCBI and Tavily are faked; every record here is invented."""

from datetime import datetime, timezone

import httpx
import pytest

import main_harm_review_cli as cli
from pipelines import pipeline_library_intake as intake
from schemas.item_schema import Item
from services import ncbi_service, source_store_service, web_search_service

PUBMED_XML = """<?xml version="1.0"?><PubmedArticleSet>
<PubmedArticle><MedlineCitation><PMID>11111111</PMID><Article>
  <Journal><JournalIssue><PubDate><Year>2021</Year></PubDate></JournalIssue><Title>Invented Pediatrics</Title></Journal>
  <ArticleTitle>A made-up <i>guideline</i>.</ArticleTitle>
  <Abstract><AbstractText Label="BACKGROUND">Some background.</AbstractText>
            <AbstractText Label="RESULTS">Zorvamycin 10 mg/kg/day.</AbstractText></Abstract>
  <PublicationTypeList><PublicationType>Practice Guideline</PublicationType></PublicationTypeList>
</Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/abc</ArticleId><ArticleId IdType="pmc">PMC2222222</ArticleId>
</ArticleIdList></PubmedData></PubmedArticle>
<PubmedArticle><MedlineCitation><PMID>33333333</PMID><Article>
  <Journal><JournalIssue><PubDate><MedlineDate>2019 Jan-Feb</MedlineDate></PubDate></JournalIssue><Title>J Inv</Title></Journal>
  <ArticleTitle>A letter with no abstract.</ArticleTitle>
</Article></MedlineCitation><PubmedData><ArticleIdList/></PubmedData></PubmedArticle>
</PubmedArticleSet>"""

PMC_XML = """<?xml version="1.0"?><pmc-articleset>
<article><front><article-meta><article-id pub-id-type="pmc">2222222</article-id>
  <permissions><license xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="https://creativecommons.org/licenses/by/4.0/">
  <license-p>CC BY</license-p></license></permissions></article-meta></front>
  <body><sec><title>Dosing</title><p>Give zorvamycin 10 mg/kg/day in two doses.</p><p>Maximum 250 mg.</p></sec></body>
</article>
<article><front><article-meta><article-id pub-id-type="pmc">4444444</article-id></article-meta></front></article>
</pmc-articleset>"""


# --- NCBI parsing and requests ----------------------------------------------------------------------

def test_pubmed_records_keep_labelled_abstracts_ids_and_types():
    recs = ncbi_service.parse_pubmed(PUBMED_XML)
    one = recs["11111111"]
    assert one["title"] == "A made-up guideline." and one["journal"] == "Invented Pediatrics" and one["year"] == 2021
    assert one["abstract"] == "BACKGROUND: Some background.\nRESULTS: Zorvamycin 10 mg/kg/day."
    assert one["doi"] == "10.1/abc" and one["pmcid"] == "PMC2222222"
    assert one["publication_types"] == ["Practice Guideline"]
    assert recs["33333333"]["abstract"] == "" and recs["33333333"]["year"] == 2019


def test_pmc_full_text_only_when_the_body_is_there():
    full = ncbi_service.parse_pmc(PMC_XML)
    assert list(full) == ["PMC2222222"]
    assert full["PMC2222222"]["text"] == "Dosing\nGive zorvamycin 10 mg/kg/day in two doses.\nMaximum 250 mg."
    assert full["PMC2222222"]["license"].startswith("https://creativecommons.org/licenses/by/4.0/")


@pytest.fixture
def ncbi(set_config):
    set_config({"NCBI": {"Email": "team@example.org", "ApiKey": "secret-key-123"}})
    calls = []

    def handler(request):
        calls.append(dict(httpx.QueryParams(request.content.decode())))
        return responses.pop(0) if responses else httpx.Response(200, text="<PubmedArticleSet/>")

    responses = []
    ncbi_service.set_client(httpx.Client(transport=httpx.MockTransport(handler)))
    ncbi_service._last[0] = 0.0
    yield calls, responses
    ncbi_service.set_client(None)


def test_requests_name_the_tool_and_email_and_the_key_is_never_recorded(ncbi, monkeypatch):
    calls, responses = ncbi
    monkeypatch.setattr(ncbi_service.time, "sleep", lambda s: None)
    responses += [httpx.Response(503), httpx.Response(200, text=PUBMED_XML)]
    found, failed = ncbi_service.fetch_pubmed(["11111111", "33333333"])
    assert set(found) == {"11111111", "33333333"} and failed == {} and len(calls) == 2  # one retry after 503
    assert calls[-1]["tool"] == "abp-reference-checker" and calls[-1]["email"] == "team@example.org"
    assert calls[-1]["api_key"] == "secret-key-123" and calls[-1]["id"] == "11111111,33333333"
    url = ncbi_service.source_url("pubmed", "11111111")
    assert "secret-key-123" not in url and "api_key" not in url and "id=11111111" in url


def test_a_client_error_is_not_retried_and_a_missing_email_stops_everything(ncbi, set_config, monkeypatch):
    calls, responses = ncbi
    monkeypatch.setattr(ncbi_service.time, "sleep", lambda s: None)
    responses.append(httpx.Response(400))
    assert ncbi_service.fetch_pubmed(["1"]) == ({}, {"1": "NCBI efetch.fcgi failed: HTTP 400"})
    assert len(calls) == 1
    set_config({"NCBI": {"Email": "XXXX"}})
    with pytest.raises(ncbi_service.NcbiConfigError):
        ncbi_service.settings()


# --- the intake pipeline ----------------------------------------------------------------------------

class FakeStore:
    def __init__(self, done=None, writable=True):
        self.done, self.writable, self.docs, self.links = done or {}, writable, [], []

    def check_writable(self):
        if not self.writable:
            raise source_store_service.SourceStoreConfigError("library tables unavailable; run db-setup")

    def latest_status(self, keys):
        return {k: v for k, v in self.done.items() if k in keys}

    def add_documents(self, rows):
        self.docs += rows

    def add_links(self, rows):
        self.links += rows


def item(i, *citations):
    return Item(id=i, category="c", stem="s", options={"A": "a", "B": "b"}, key="A", rationale="r",
                citations=list(citations))


ITEMS = [
    item("I-1", "Doe. Guideline. <https://www.ncbi.nlm.nih.gov/pubmed/11111111>",
         "Roe. Letter. PMID: 33333333.", "Smith, ed. A Textbook. 2nd ed. 2020."),
    item("I-2", "Doe. Guideline. <https://www.ncbi.nlm.nih.gov/pubmed/11111111>", "Gone. PMID: 55555555.",
         "Moe. Review. doi:10.9999/xyz.", "Poe. Not indexed. doi:10.9999/none.", "Open. <https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4444444/>",
         "CDC. Page. <https://www.cdc.gov/x>", "Topic. <https://www.uptodate.com/contents/y>"),
]


@pytest.fixture
def fakes(set_config, monkeypatch):
    set_config({"NCBI": {"Email": "team@example.org"}, "WebSearch": {"Enabled": True}})
    asked = {"pubmed": [], "pmc": [], "pages": []}

    def fetch_pubmed(pmids):
        asked["pubmed"].append(list(pmids))
        recs = ncbi_service.parse_pubmed(PUBMED_XML)
        recs["77777777"] = {**recs["33333333"], "pmid": "77777777", "abstract": "From the DOI."}
        return {p: recs[p] for p in pmids if p in recs}, {}

    def fetch_pmc(ids):
        asked["pmc"].append(list(ids))
        return {k: v for k, v in ncbi_service.parse_pmc(PMC_XML).items() if k in {i.upper() for i in ids}}, {}

    def extract(urls, agent="library_intake"):
        asked["pages"].append(list(urls))
        text = "Short landing page." if "short" in urls[0] else "CDC page text. " * 50
        return [{"url": urls[0], "text": text, "truncated": False, "retrieved": "t", "sha256": "s"}], {}

    monkeypatch.setattr(ncbi_service, "fetch_pubmed", fetch_pubmed)
    monkeypatch.setattr(ncbi_service, "fetch_pmc", fetch_pmc)
    monkeypatch.setattr(ncbi_service, "pmid_for_doi", lambda doi: "77777777" if doi == "10.9999/xyz" else None)
    monkeypatch.setattr(ncbi_service, "search_pubmed",
                        lambda term, max_ids=5: {"one invented trial": ["11111111"], "two hits": ["1", "2"]}.get(term, []))
    monkeypatch.setattr(web_search_service, "extract", extract)
    return asked


def docs_by_key(store):
    cols = source_store_service._DOC_COLUMNS
    return {r[1]: dict(zip(cols, r)) for r in store.docs}


def test_intake_fetches_each_distinct_source_once_and_records_how(fakes):
    store = FakeStore()
    report = intake.intake(ITEMS, run_id="11111111-0000-0000-0000-000000000000", store=store)
    docs = docs_by_key(store)
    full = docs["pmid:11111111"]
    assert full["FetchStatus"] == "ok" and full["TextKind"] == "full_text" and "250 mg" in full["[Text]"]
    assert full["AuthorityLevel"] == 6 and full["CurationStatus"] == "uncurated" and len(full["TextSha256"]) == 64
    assert full["License"].startswith("https://creativecommons.org") and full["Pmcid"] == "PMC2222222"
    assert docs["pmid:33333333"]["FetchStatus"] == "partial" and docs["pmid:33333333"]["[Text]"] is None
    assert docs["pmid:55555555"]["FetchStatus"] == "not_found"
    assert docs["doi:10.9999/xyz"]["FetchStatus"] == "ok" and docs["doi:10.9999/xyz"]["Pmid"] == "77777777"
    assert docs["doi:10.9999/none"]["FetchStatus"] == "not_found"
    assert docs["pmc:PMC4444444"]["FetchStatus"] == "partial"
    assert docs["url:cdc.gov/x"]["TextKind"] == "page" and docs["url:cdc.gov/x"]["FetchStatus"] == "ok"
    assert "api_key" not in (full["RetrievedFrom"] or "")
    assert fakes["pubmed"] == [["11111111", "33333333", "55555555", "77777777"]]  # one batch, the shared id once
    assert report.distinct == 9 and report.citations == 10 and report.full_texts == 1
    assert report.not_attempted == {"curator": 2}
    assert len(store.links) == 10 and store.links[0][:4] == ("I-1", 1, 1, "pmid:11111111")


def test_sources_already_fetched_are_skipped_unless_refetching(fakes):
    store = FakeStore(done={"pmid:11111111": "ok", "pmid:55555555": "not_found", "url:cdc.gov/x": "failed"})
    report = intake.intake(ITEMS, store=store)
    assert report.already_fetched == 2 and "pmid:11111111" not in docs_by_key(store)
    assert "url:cdc.gov/x" in docs_by_key(store)  # failed ones are retried
    store = FakeStore(done={"pmid:11111111": "ok"})
    intake.intake(ITEMS, refetch=True, store=store)
    assert "pmid:11111111" in docs_by_key(store)


def test_a_failed_request_is_recorded_and_the_run_goes_on(fakes, monkeypatch):
    def down(pmids):
        return {}, {p: "NCBI efetch.fcgi failed: HTTP 503" for p in pmids}

    monkeypatch.setattr(ncbi_service, "fetch_pubmed", down)
    store = FakeStore()
    report = intake.intake(ITEMS, store=store)
    docs = docs_by_key(store)
    assert docs["pmid:11111111"]["FetchStatus"] == "failed" and "503" in docs["pmid:11111111"]["FetchProblem"]
    assert docs["url:cdc.gov/x"]["FetchStatus"] == "ok" and report.by_status["failed"] == 4


def test_pages_wait_when_web_search_is_off(fakes, set_config):
    set_config({"NCBI": {"Email": "team@example.org"}, "WebSearch": {"Enabled": False}})
    store = FakeStore()
    report = intake.intake(ITEMS, store=store)
    assert report.not_attempted["page (web search off)"] == 1 and fakes["pages"] == []


def test_nothing_is_fetched_when_the_store_or_ncbi_settings_are_unusable(fakes, set_config):
    with pytest.raises(source_store_service.SourceStoreConfigError):
        intake.intake(ITEMS, store=FakeStore(writable=False))
    set_config({"NCBI": {"Email": ""}})
    with pytest.raises(ncbi_service.NcbiConfigError):
        intake.intake(ITEMS, store=FakeStore())
    assert fakes["pubmed"] == [] and fakes["pages"] == []


# --- page extract ------------------------------------------------------------------------------------

class FakeTavily:
    def __init__(self):
        self.asked = []

    def extract(self, urls, **kw):
        self.asked.append(urls)
        return {"results": [{"url": "https://www.cdc.gov/a", "raw_content": "x" * 50},
                            {"url": "https://evil.example.com/b", "raw_content": "redirected"}],
                "failed_results": [{"url": "https://www.health.example.gov/c", "error": "timeout"}]}


def test_extract_only_fetches_trusted_or_public_pages(set_config, tmp_path):
    set_config({"Tavily": {"ApiKey": "tvly-test"},
                "WebSearch": {"Enabled": True, "SnapshotDirectory": str(tmp_path), "MaxExtractChars": 20}})
    fake = FakeTavily()
    web_search_service.set_client(fake)
    try:
        pages, problems = web_search_service.extract(["https://www.cdc.gov/a", "https://www.health.example.gov/c",
                                                      "https://blog.example.com/d"])
    finally:
        web_search_service.set_client(None)
    assert fake.asked == [["https://www.cdc.gov/a", "https://www.health.example.gov/c"]]
    assert [p["url"] for p in pages] == ["https://www.cdc.gov/a"] and pages[0]["truncated"] and len(pages[0]["text"]) == 20
    assert problems == {"https://blog.example.com/d": "not a trusted or public site",
                        "https://evil.example.com/b": "redirected outside the trusted and public sites",
                        "https://www.health.example.gov/c": "timeout"}
    assert web_search_service.load_snapshot(pages[0]["sha256"]) == "x" * 20


def test_the_command_exits_non_zero_when_a_fetch_failed(monkeypatch):
    report = intake.IntakeReport(items=1, by_status={"ok": 1, "failed": 1})
    monkeypatch.setattr(intake, "intake", lambda items, run_id=None, refetch=False: report)
    assert cli.main(["library-intake", "ITEM-001"]) == 1
    report.by_status = {"ok": 2}
    assert cli.main(["library-intake", "--limit", "1"]) == 0


def test_a_pubmed_search_link_is_searched_and_kept_only_on_a_single_match(fakes):
    items = [item("I-3", "Doe. Invented. J Inv. 1997;25:1. https://www.ncbi.nlm.nih.gov/pubmed/?term=one+invented+trial",
                  "Roe. Other. https://www.ncbi.nlm.nih.gov/pubmed/?term=two+hits",
                  "Year first. https://www.ncbi.nlm.nih.gov/pubmed/?term=1997+guidelines+for+something",
                  "Moe. No link. J Inv. 2001;3:4.")]
    store = FakeStore()
    report = intake.intake(items, store=store)
    docs = list(docs_by_key(store).values())
    found = [d for d in docs if d["Pmid"] == "11111111"]
    assert len(found) == 1 and found[0]["FetchStatus"] == "partial" and found[0]["Kind"] == "journal_article"
    assert "unconfirmed until a person checks it is the cited article" in found[0]["FetchProblem"]
    assert sorted(d["FetchProblem"] for d in docs if d["FetchStatus"] == "not_found") == [
        "PubMed search found no records", "PubMed search found several records"]
    assert not any(d["Pmid"] == "1997" for d in docs)  # a year at the start of a term is not a PubMed id
    assert report.not_attempted == {"find (no search link)": 1}


def test_a_very_short_page_is_partial_not_ok(fakes):
    store = FakeStore()
    intake.intake([item("I-4", "CDC. Landing. <https://www.cdc.gov/short>")], store=store)
    doc = docs_by_key(store)["url:cdc.gov/short"]
    assert doc["FetchStatus"] == "partial" and "very short" in doc["FetchProblem"]


# --- review of 7c-1: retractions, PMC outages, batches, the same source twice -----------------------

def test_a_retracted_article_is_partial_with_the_reason(fakes, monkeypatch):
    recs = ncbi_service.parse_pubmed(PUBMED_XML)
    recs["11111111"]["publication_types"] = ["Journal Article", "Retracted Publication"]
    monkeypatch.setattr(ncbi_service, "fetch_pubmed", lambda pmids: ({p: recs[p] for p in pmids if p in recs}, {}))
    store = FakeStore()
    intake.intake([item("I-5", "Doe. Retracted. PMID: 11111111.")], store=store)
    doc = docs_by_key(store)["pmid:11111111"]
    assert doc["FetchStatus"] == "partial" and doc["FetchProblem"].startswith("PubMed marks this article as retracted")
    assert doc["[Text]"]  # the text is kept so a person can see what was cited


def test_when_pmc_fails_the_abstract_is_kept_as_partial_and_retried(fakes, monkeypatch):
    monkeypatch.setattr(ncbi_service, "fetch_pmc", lambda ids: ({}, {i.upper(): "NCBI efetch.fcgi failed: HTTP 503" for i in ids}))
    store = FakeStore()
    intake.intake([item("I-6", "Doe. Guideline. PMID: 11111111.")], store=store)
    doc = docs_by_key(store)["pmid:11111111"]
    assert doc["FetchStatus"] == "partial" and doc["TextKind"] == "abstract" and doc["RetryNextRun"] == 1
    assert "full text not fetched" in doc["FetchProblem"] and "503" in doc["FetchProblem"]
    store = FakeStore(done={"pmid:11111111": "retry"})  # latest_status reports RetryNextRun rows as 'retry'
    report = intake.intake([item("I-6", "Doe. Guideline. PMID: 11111111.")], store=store)
    assert report.already_fetched == 0 and "pmid:11111111" in docs_by_key(store)


def test_a_failed_batch_keeps_the_batches_that_worked(ncbi, monkeypatch):
    calls, responses = ncbi
    monkeypatch.setattr(ncbi_service.time, "sleep", lambda s: None)
    monkeypatch.setattr(ncbi_service, "PUBMED_BATCH", 1)
    responses += [httpx.Response(200, text=PUBMED_XML), httpx.Response(400)]
    found, failed = ncbi_service.fetch_pubmed(["11111111", "33333333"])
    assert [c["id"] for c in calls] == ["11111111", "33333333"]  # one batch at a time, in order
    assert "11111111" in found and failed == {"33333333": "NCBI efetch.fcgi failed: HTTP 400"}


def test_the_same_article_cited_two_ways_is_marked(fakes):
    store = FakeStore()
    report = intake.intake([item("I-7", "Doe. By PMID. PMID: 77777777.", "Doe. By DOI. doi:10.9999/xyz.")], store=store)
    docs = docs_by_key(store)
    assert docs["pmid:77777777"]["SameSourceAs"] is None
    assert docs["doi:10.9999/xyz"]["SameSourceAs"] == "pmid:77777777" and report.same_as == 1


def test_two_sources_at_one_address_are_fetched_once_and_marked(fakes):
    from schemas.item_source_schema import ItemSource
    now = datetime.now(timezone.utc)
    a = ItemSource(item_id="I", text="a", kind="public_page", plan="fetch", key="url:a", urls=["https://www.cdc.gov/p"],
                   host="cdc.gov", why="w")
    b = a.model_copy(update={"key": "url:b", "text": "b"})
    docs = intake._fetch_pages([a, b], now)
    assert fakes["pages"] == [["https://www.cdc.gov/p"]] and [d["key"] for d in docs] == ["url:a", "url:b"]
    report = intake.IntakeReport()
    intake._mark_same(docs, {}, report)
    assert docs[0].get("same_as") is None and docs[1]["same_as"] == "url:a" and report.same_as == 1
