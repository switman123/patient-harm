"""The judge's web search tool: Tavily on trusted clinical sites, for currency checks only.

A plain function like the library tools, run through the same ToolSession, so errors are
structured and every call is in the trace. Offered to the judge only when `WebSearch:Enabled`
is true (tools/library_tools.tools_for). The query passes checks/query_guard.py first: a query
that is too long or copies the item is never sent, and the judge is told why.

Page text from the web is untrusted data. The judge may cite it only as a currency flag, never
as evidence for its status, and code re-checks every quote against the saved page.
"""

from checks.query_guard import query_problems
from services import web_search_service

SEARCH_WEB = "search_web"

DESCRIPTION = (
    "Search trusted clinical websites (for example AAP, CDC, FDA labels) to check whether the "
    "library's guidance on this claim is still current. Use it only after you have checked the "
    "library. The query must be a few clinical keywords (drug, condition, age group, dose), at most "
    "12 words; never copy the claim's or item's wording and never mention an exam, question or "
    "answer option: code rejects such queries. Results are web pages with url, title, publication "
    "date when known, and text. Web pages never change your status or citations; they can only "
    "support a currency flag.")

SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "A few clinical keywords"}},
    "required": ["query"],
    "additionalProperties": False,
}


def search_web(query: str, guard_texts: list[str] | None = None) -> dict:
    from tools.library_tools import tool_error  # shared error shape

    problems = query_problems(query, guard_texts or [])
    if problems:
        return tool_error("validation", "query not sent: %s" % "; ".join(problems))
    pages = web_search_service.search(query.strip())
    return {"query": query.strip(),
            "results": [{"url": p["url"], "title": p["title"], "published": p["published"], "text": p["text"]}
                        for p in pages],
            "_pages": pages}  # kept by the session for quote checks; stripped before the model sees it
