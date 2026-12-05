"""The evidence library as tools: plain functions, Messages API definitions, and a per-claim session.

The tools are ordinary Python so the judge loop (utils/llm_clients.run_tool_loop) and the MCP
server (mcp_servers/library_server.py) run exactly the same code; MCP is only a transport.

Repo rules applied here:
  - Tool errors are structured, {isError, isRetryable, errorCategory, message}, never raised
    into the loop and never silent, so the model can recover and the run record shows it.
  - Every agent gets an explicitly scoped tool list (AGENT_TOOLS). An agent not listed gets none.
  - A ToolSession remembers which documents the tools showed the model. The citation check
    accepts a citation only from those, so a judge cannot cite a document it never retrieved.
    It keeps the web pages search_web returned (tools/web_tools.py) for the same reason.
  - search_web is added to the judge's list only when `WebSearch:Enabled` is true.
"""

import logging
import threading

from schemas.library_schema import LibraryDocument
from services import library_service, web_search_service
from tools import web_tools

logger = logging.getLogger(__name__)

SEARCH_LIBRARY = "search_library"
GET_DOCUMENT = "get_document"
SEARCH_WEB = web_tools.SEARCH_WEB

# Explicitly scoped tool lists. Extraction, blind answer, reviewers and comment extraction have none.
AGENT_TOOLS = {"claim_judge": [SEARCH_LIBRARY, GET_DOCUMENT]}
# Tools an agent gets only when web search is enabled in config.
AGENT_WEB_TOOLS = {"claim_judge": [SEARCH_WEB]}

_DOC_FIELDS = ("source", "doc_type", "authority_level", "status", "superseded_by")


def tool_error(category: str, message: str, retryable: bool = False) -> dict:
    return {"isError": True, "isRetryable": retryable, "errorCategory": category, "message": message}


def _doc_view(doc: LibraryDocument) -> dict:
    """What the model sees of a document. dose_rules are left out: dose math is done by code."""
    view = {"doc_id": doc.id, **{f: getattr(doc, f) for f in _DOC_FIELDS}}
    view["published"] = doc.published.isoformat()
    view["text"] = doc.text
    return view


def search_library(query: str, drug: str = "", include_retired: bool = False) -> dict:
    if not isinstance(query, str) or not query.strip():
        return tool_error("validation", "query must be a non-empty string")
    if not isinstance(drug, str) or not isinstance(include_retired, bool):
        return tool_error("validation", "drug must be a string and include_retired a boolean")
    docs = library_service.search(query, drug=drug, include_retired=include_retired)
    return {"library_version": library_service.library_version(), "results": [_doc_view(d) for d in docs]}


def get_document(doc_id: str) -> dict:
    if not isinstance(doc_id, str) or not doc_id.strip():
        return tool_error("validation", "doc_id must be a non-empty string")
    doc = library_service.get_document(doc_id.strip())
    if doc is None:
        return tool_error("not_found", "no library document with id %r" % doc_id)
    return {"library_version": library_service.library_version(), "document": _doc_view(doc)}


_FUNCTIONS = {SEARCH_LIBRARY: search_library, GET_DOCUMENT: get_document}

_DESCRIPTIONS = {
    SEARCH_LIBRARY: (
        "Search the curated evidence library by keywords. Returns matching documents with their id, "
        "source, authority level (1 is highest), status, publication date and full text. Retired "
        "guidance is excluded unless include_retired is true; set it only to check whether a claim "
        "matches guidance that has been retired. Pass the drug name in `drug` when the claim names one, "
        "otherwise an empty string."),
    GET_DOCUMENT: "Fetch one library document by its id, with its status and full text.",
    SEARCH_WEB: web_tools.DESCRIPTION,
}

_SCHEMAS = {
    SEARCH_LIBRARY: {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Keywords from the claim"},
            "drug": {"type": "string", "description": "Drug name, or an empty string"},
            "include_retired": {"type": "boolean", "description": "Also return retired guidance"},
        },
        "required": ["query", "drug", "include_retired"],
        "additionalProperties": False,
    },
    GET_DOCUMENT: {
        "type": "object",
        "properties": {"doc_id": {"type": "string", "description": "Library document id, e.g. LIB-001"}},
        "required": ["doc_id"],
        "additionalProperties": False,
    },
    SEARCH_WEB: web_tools.SCHEMA,
}


def tool_definitions(names: list[str]) -> list[dict]:
    """Messages API tool definitions for `names`; strict so arguments always match the schema."""
    return [{"name": n, "description": _DESCRIPTIONS[n], "input_schema": _SCHEMAS[n], "strict": True}
            for n in names]


def tools_for(agent: str) -> list[str]:
    tools = list(AGENT_TOOLS.get(agent, []))
    if web_search_service.enabled():
        tools += AGENT_WEB_TOOLS.get(agent, [])
    return tools


class ToolSession:
    """Runs one agent's tool calls and keeps the trace the citation check needs. One per claim."""

    def __init__(self, agent: str, guard_texts: list[str] | None = None):
        self.agent = agent
        self.allowed = tools_for(agent)
        self.guard_texts = list(guard_texts or [])  # item text a web query must not copy
        self.trace: list[dict] = []
        self.seen_doc_ids: set[str] = set()
        self.web_pages: dict[str, dict] = {}  # url -> page as returned (text, sha256, retrieved)
        self._lock = threading.Lock()

    def definitions(self) -> list[dict]:
        return tool_definitions(self.allowed)

    def execute(self, name: str, arguments) -> dict:
        if name not in self.allowed:
            result = tool_error("permission", "tool %r is not available to %s" % (name, self.agent))
        elif not isinstance(arguments, dict):
            result = tool_error("validation", "tool input must be an object")
        else:
            try:
                if name == SEARCH_WEB:
                    result = web_tools.search_web(**arguments, guard_texts=self.guard_texts)
                else:
                    result = _FUNCTIONS[name](**arguments)
            except TypeError as exc:  # unexpected or missing argument names
                result = tool_error("validation", str(exc))
            except Exception as exc:  # a library failure must reach the model and the log, not vanish
                logger.exception("tool %s failed", name)
                result = tool_error("internal", "%s: %s" % (type(exc).__name__, exc), retryable=True)
        pages = result.pop("_pages", [])
        with self._lock:
            entry = {"tool": name, "input": arguments, "isError": bool(result.get("isError"))}
            if name == SEARCH_WEB:  # an audit of what left ABP and what came back
                entry["sent"] = not result.get("isError") or result.get("errorCategory") != "validation"
                entry["urls"] = [p["url"] for p in pages]
                if result.get("isError"):
                    entry["message"] = result.get("message", "")
            self.trace.append(entry)
            for page in pages:
                self.web_pages[page["url"]] = page
            if name != SEARCH_WEB:
                for doc in result.get("results", []) + ([result["document"]] if "document" in result else []):
                    self.seen_doc_ids.add(doc["doc_id"])
        return result
