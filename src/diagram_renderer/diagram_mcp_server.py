#!/usr/bin/env python3
"""Role: Clean-Room FastMCP Server for Diagram Rendering (`diagram_renderer`).

Purpose:
  Compiles Mermaid, GCP Draw DSL, and BENTO interactive vector architecture diagrams
  into SVG/PNG artifacts over MCP stdio transport using `<= 64`-char tool names
  (`render_mmd`, `render_gcp`, `render_md`, `render_svg`) with backward-compatible
  Python aliases.

How It Is Used:
  Launched via `mcp_config.json` (`python3 -B src/diagram_renderer/diagram_mcp_server.py`).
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
from render_mermaid import render_mermaid_to_png, compile_markdown_diagrams
from render_gcp_draw import render_gcp_draw_to_svg

EAGER_TOOL_META = {"antigravity/alwaysLoad": True}

mcp = FastMCP("diagram_renderer", version="3.12.0")


def _eager_tool():
    try:
        return mcp.tool(meta=EAGER_TOOL_META)
    except TypeError:
        return mcp.tool()


@_eager_tool()
def render_mmd(mermaid_code: str, output_path: str = "/tmp/diagram.png") -> str:
    """Compiles a raw Mermaid code block into a PNG or SVG image artifact."""
    result_path = render_mermaid_to_png(mermaid_code, output_path)
    return f"Successfully compiled diagram artifact to: {result_path}"


@_eager_tool()
def render_gcp(gcpdraw_code: str, output_path: str = "/tmp/gcp-architecture.svg") -> str:
    """Compiles a GCP Draw DSL specification into a BENTO SVG architecture diagram."""
    result_path = render_gcp_draw_to_svg(gcpdraw_code, output_path)
    return f"Successfully compiled GCP architecture diagram to: {result_path}"


@_eager_tool()
def render_md(markdown_content: str, output_dir: str = "/tmp/diagrams") -> str:
    """Scans markdown content for ```mermaid ... ``` code blocks and replaces them with compiled image references."""
    return compile_markdown_diagrams(markdown_content, output_dir=output_dir)


@_eager_tool()
def render_svg(source_dsl: str, output_path: str = "/tmp/diagram.svg") -> str:
    """Compiles a BENTO or Mermaid architecture spec into a clean-room interactive vector SVG diagram."""
    try:
        from render_bento_svg import render_bento_to_svg
        result_path = render_bento_to_svg(source_dsl, output_path)
    except ImportError:
        result_path = render_gcp_draw_to_svg(source_dsl, output_path)
    return f"Successfully compiled BENTO vector diagram artifact to: {result_path}"


# Backward-compatible Python aliases for internal callers and tests
render_diagram = render_mmd
render_gcp_architecture = render_gcp
render_gcp_arch = render_gcp
process_markdown_diagrams = render_md
render_md_diags = render_md
render_bento = render_svg


if __name__ == "__main__":
    mcp.run(transport="stdio")
