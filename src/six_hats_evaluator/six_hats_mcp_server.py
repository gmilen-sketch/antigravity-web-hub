#!/usr/bin/env python3
"""Role: Clean-Room FastMCP Server for Six Thinking Hats Reasoning (`six_hats_evaluator`).

Purpose:
  Exposes `six_hats` over MCP stdio transport (`<= 64`-char plugin-qualified name)
  with backward-compatible Python aliases (`evaluate_architecture_six_hats`, `eval_six_hats`).

How It Is Used:
  Launched via `python3 -B src/six_hats_evaluator/six_hats_mcp_server.py`.
"""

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
from six_hats import format_six_hats_prompt

EAGER_TOOL_META = {"antigravity/alwaysLoad": True}

mcp = FastMCP("six_hats_evaluator", version="3.12.0")


def _eager_tool():
    try:
        return mcp.tool(meta=EAGER_TOOL_META)
    except TypeError:
        return mcp.tool()


@_eager_tool()
def six_hats(topic: str, context: str = "") -> str:
    """Generates a comprehensive 360-degree Six Thinking Hats audit template to pressure-test code, API designs, or architectures."""
    return format_six_hats_prompt(topic, context)


# Backward-compatible Python aliases for internal callers and tests
evaluate_architecture_six_hats = six_hats
eval_six_hats = six_hats


if __name__ == "__main__":
    mcp.run(transport="stdio")
