#!/usr/bin/env python3
"""Role: Clean-Room FastMCP Server for Knowledge Graph Memory (`knowledge_graph`).

Purpose:
  Exposes `search_kg`, `get_subgraph`, `upsert_node`, and `upsert_edge` over MCP
  stdio transport (`<= 64`-char plugin-qualified names) with backward-compatible
  Python aliases for internal callers.

How It Is Used:
  Launched via `mcp_config.json` (`python3 -B src/knowledge_graph/kg_mcp_server.py`).
"""

import json
import os
import sys

sys.dont_write_bytecode = True

_HERE = os.path.dirname(os.path.abspath(__file__))
_PARENT = os.path.dirname(_HERE)
for _cand in (
    _HERE,
    os.path.join(_PARENT, "mcp_servers"),
    _PARENT,
    os.path.expanduser("~/.gemini/antigravity/bin/mcp_servers"),
):
    if os.path.isdir(_cand) and _cand not in sys.path:
        sys.path.insert(0, _cand)

from stdio_fastmcp_compat import FastMCP
from kg_engine import get_kg_engine

EAGER_TOOL_META = {"antigravity/alwaysLoad": True}

mcp = FastMCP("knowledge_graph", version="3.12.0")


def _eager_tool():
    try:
        return mcp.tool(meta=EAGER_TOOL_META)
    except TypeError:
        return mcp.tool()


@_eager_tool()
def search_kg(query: str, limit: int = 10) -> str:
    """Search for entities or concepts stored in the long-term knowledge graph memory."""
    engine = get_kg_engine()
    results = engine.search_nodes(query, limit=limit)
    return json.dumps(results, indent=2)


@_eager_tool()
def get_subgraph(target_id: str, max_hops: int = 2) -> str:
    """Retrieve an ultra-compact prompt-ready context block for a target entity or concept."""
    engine = get_kg_engine()
    return engine.get_subgraph_context(target_id, max_hops=max_hops)


@_eager_tool()
def upsert_node(node_id: str, label: str, node_type: str = "entity", description: str = "") -> str:
    """Upsert a new entity, insight, or learning into long-term graph memory."""
    engine = get_kg_engine()
    engine.upsert_node(node_id, label, node_type, description)
    return f"Successfully saved entity '{label}' ({node_id}) to knowledge graph."


@_eager_tool()
def upsert_edge(source: str, target: str, relation: str = "relates_to", weight: float = 1.0) -> str:
    """Create a directional relationship/edge between two memory nodes."""
    engine = get_kg_engine()
    engine.upsert_edge(source, target, relation, weight)
    return f"Successfully linked '{source}' --({relation})--> '{target}'."


# Backward-compatible Python aliases for internal callers and tests
kg_search_entities = search_kg
search_entities = search_kg
kg_get_subgraph_context = get_subgraph
kg_upsert_node = upsert_node
kg_upsert_edge = upsert_edge


if __name__ == "__main__":
    mcp.run(transport="stdio")
