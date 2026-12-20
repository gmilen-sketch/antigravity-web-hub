#!/usr/bin/env python3
"""Role: Clean-Room FastMCP Server for Autonomy Engine (`autonomy_engine`).

Purpose:
  Exposes `compress_txt`, `query_kg`, `record_fact`, `hydrate_env`, and
  `run_breakers` over MCP stdio transport (`<= 64`-char plugin-qualified names)
  with backward-compatible Python aliases for internal callers.

How It Is Used:
  Launched via `mcp_config.json` (`python3 -B src/autonomy_engine/mcp_autonomy_hub.py`).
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
from aaak_compressor import AAAKCompressor
from graph_memory import BitemporalKnowledgeGraph
from polyphonic_retriever import PolyphonicRetriever
from subagent_hydrator import SubagentContextHydrator
from anti_overfitting_gate import AntiOverfittingGate
from p0_quality_first_engine import P0QualityFirstEngine, run_self_test as run_p0_test
from p1_quality_first_engine import P1QualityFirstEngine, run_self_test as run_p1_test

EAGER_TOOL_META = {"antigravity/alwaysLoad": True}

mcp = FastMCP("autonomy_engine", version="3.12.0")

kg = BitemporalKnowledgeGraph()
retriever = PolyphonicRetriever(kg)
hydrator = SubagentContextHydrator()
sdt_gate = AntiOverfittingGate()
p0_engine = P0QualityFirstEngine()
p1_engine = P1QualityFirstEngine()


def _eager_tool():
    try:
        return mcp.tool(meta=EAGER_TOOL_META)
    except TypeError:
        return mcp.tool()


@_eager_tool()
def compress_txt(text: str) -> str:
    """3-pass deterministic token compression for tool logs and session transcripts."""
    return AAAKCompressor.compress_text(text)


@_eager_tool()
def query_kg(query: str, top_k: int = 5) -> str:
    """4-voice polyphonic factual search across bitemporal property graph."""
    results = retriever.search_polyphonic(query, top_k=top_k)
    return json.dumps(results, indent=2)


@_eager_tool()
def record_fact(entity_id: str, entity_type: str, properties: dict) -> str:
    """Records an entity or relationship into the bitemporal knowledge graph."""
    kg.record_entity(entity_id, entity_type, properties)
    return "Fact recorded successfully."


@_eager_tool()
def hydrate_env(
    role: str, task_description: str, core_payload: str, resource_pointers: list[str] | None = None
) -> str:
    """Builds a clean 3-pillar XML envelope (<hydrated_context>) with adaptive budget."""
    return hydrator.hydrate_context_envelope(
        role=role,
        task_description=task_description,
        core_payload=core_payload,
        resource_pointers=list(resource_pointers or []),
    )


@_eager_tool()
def run_breakers() -> str:
    """Executes the P0 (CB-1..CB-8), P1 (P1-CB-1..P1-CB-8), and 8-Mutant Saboteur self-tests."""
    return json.dumps(
        {
            "p0_engine": run_p0_test(),
            "p1_engine": run_p1_test(),
            "saboteur_benchmark": sdt_gate.run_saboteur_benchmark(),
        },
        indent=2,
    )


# Backward-compatible Python aliases for internal callers and tests
compress_text = compress_txt
query_knowledge_graph = query_kg
hydrate_subagent_envelope = hydrate_env
hydrate_envelope = hydrate_env
verify_quality_circuit_breakers = run_breakers
verify_breakers = run_breakers


if __name__ == "__main__":
    mcp.run(transport="stdio")
