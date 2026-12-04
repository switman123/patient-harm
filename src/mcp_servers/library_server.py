"""The evidence library over MCP, for clients outside this pipeline (Claude Code, an SME's desktop).

MCP is only a transport: each tool here calls the same function in tools/library_tools.py that
the in-process judge loop uses, so results and structured errors are identical either way.
Read-only; there are no tools that change the library.

Run over stdio from the repo root:  python src/mcp_servers/library_server.py
"""

import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a script: put src/ on the path like the other entry points
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from tools import library_tools  # noqa: E402

INSTRUCTIONS = (
    "Read-only search over a curated pediatric evidence library (synthetic data). Cite a document "
    "only with text copied word for word from its `text` field.")


def build_server() -> MCPServer:
    server = MCPServer("patient-harm-library", instructions=INSTRUCTIONS)
    for name in (library_tools.SEARCH_LIBRARY, library_tools.GET_DOCUMENT):
        definition = library_tools.tool_definitions([name])[0]
        server.add_tool(getattr(library_tools, name), name=name, description=definition["description"])
    return server


if __name__ == "__main__":
    build_server().run()
