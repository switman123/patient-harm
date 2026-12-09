"""Contract for one source an item cites, as parsed from its reference list (build step 7b).

Not a library document and not a judge's citation (checks/citation_check.py): this is what the
item's own references point at, and how step 7c could obtain it. `plan` is the only thing 7c acts on:
  - fetch:   an identifier or public page that can be retrieved as is (PubMed, PMC, NCBI
             Bookshelf, a DOI, a page on a trusted public site);
  - find:    a journal article cited without an identifier; 7c may look it up by its citation;
  - curator: a book, a licensed reference (UpToDate), a page on a site nobody has trusted yet, or a
             citation code could not classify. A person supplies it or decides it is not needed.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SourceKind = Literal["pubmed", "pmc", "ncbi_bookshelf", "doi", "public_page", "web_page", "licensed", "book",
                     "journal_article", "unclassified"]
Plan = Literal["fetch", "find", "curator"]


class ItemSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    text: str                      # the citation as the item cites it
    kind: SourceKind
    plan: Plan
    key: str                       # dedupe key across items: pmid:N, pmc:PMCN, doi:..., url:..., text:...
    pmid: str | None = None
    pmcid: str | None = None
    nbk: str | None = None         # NCBI Bookshelf id (NBKnnnn)
    doi: str | None = None
    urls: list[str] = Field(default_factory=list)
    host: str | None = None
    search_term: str | None = None  # the term of a PubMed search link (plan "find")
    why: str                       # one line: how the kind and plan were decided
