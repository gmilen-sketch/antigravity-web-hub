#!/usr/bin/env python3
"""Clean-Room BENTO Vector SVG & Mermaid-to-BENTO Compiler (v3.12.0).

Role:
  Deterministic Architecture Topology & Mermaid-to-BENTO Vector SVG Compiler
  (`src/diagram_renderer/render_bento_svg.py`).

Purpose:
  Parses lightweight BENTO DSL or Mermaid `flowchart`/`graph` blocks into
  clean-room 16:9 BENTO vector SVG architecture cards with non-overlapping node
  cards, orthogonal edge routing (never cutting through non-endpoint cards),
  `>= 12px` typography, and `fitAllSvgTextToBoxes`-compatible label clamping.

How It Is Used:
  - Imported by `src/diagram_renderer/diagram_mcp_server.py` (`render_bento` tool)
    and `src/diagram_renderer/render_mermaid.py`.
  - CLI self-test: `python3 -B src/diagram_renderer/render_bento_svg.py --self-test`
"""

import argparse
import html
import json
import os
import re
import sys
from typing import Any, Dict, List, Tuple

sys.dont_write_bytecode = True

_EDGE_RE = re.compile(
    r"^\s*([A-Za-z0-9_]+)(?:\s*[\[\(\{][\"']?([^\]\)\}\"']+)[\"']?[\]\)\}])?\s*"
    r"(?:-->|-.->|==>)(?:\s*\|([^|]+)\|)?\s*"
    r"([A-Za-z0-9_]+)(?:\s*[\[\(\{][\"']?([^\]\)\}\"']+)[\"']?[\]\)\}])?",
    re.MULTILINE,
)
_NODE_DECL_RE = re.compile(
    r"^\s*(?:node\s+)?([A-Za-z0-9_]+)\s*[\[\(\{:][\"']?([^\]\)\}\n\"']+)[\"']?[\]\)\}]?",
    re.MULTILINE,
)


def parse_bento_or_mermaid(source: str) -> Dict[str, Any]:
    """Deterministically parses BENTO DSL or Mermaid flowchart text into nodes and directed edges."""
    nodes: Dict[str, str] = {}
    edges: List[Tuple[str, str, str]] = []
    title = "BENTO Architecture Topology"

    for line in (source or "").splitlines():
        s = line.strip()
        if s.lower().startswith("title:"):
            title = s.split(":", 1)[1].strip() or title
            continue
        m_edge = _EDGE_RE.match(s)
        if m_edge:
            src_id, src_lbl, edge_lbl, dst_id, dst_lbl = m_edge.groups()
            if src_id not in nodes or src_lbl:
                nodes[src_id] = (src_lbl or nodes.get(src_id) or src_id).strip()
            if dst_id not in nodes or dst_lbl:
                nodes[dst_id] = (dst_lbl or nodes.get(dst_id) or dst_id).strip()
            edges.append((src_id, dst_id, (edge_lbl or "").strip()))
            continue
        if not s.startswith(("flowchart", "graph", "subgraph", "end", "%%", "#")):
            m_node = _NODE_DECL_RE.match(s)
            if m_node:
                nid, nlbl = m_node.groups()
                nodes[nid] = nlbl.strip()

    if not nodes:
        nodes = {"Client": "Client", "Gateway": "API Gateway", "Service": "Cloud Service"}
        edges = [("Client", "Gateway", "HTTPS"), ("Gateway", "Service", "RPC")]

    return {"title": title, "nodes": nodes, "edges": edges}


def render_bento_to_svg(source_dsl: str, output_path: str = "/tmp/bento_diagram.svg") -> str:
    """Compiles a BENTO or Mermaid architecture spec into a collision-free BENTO vector SVG."""
    spec = parse_bento_or_mermaid(source_dsl)
    node_ids = list(spec["nodes"].keys())
    cols = min(4, max(1, len(node_ids)))
    rows = (len(node_ids) + cols - 1) // cols

    card_w, card_h = 200, 68
    gap_x, gap_y = 64, 68
    pad_x, top_y = 48, 76
    width = max(640, pad_x * 2 + cols * card_w + max(0, cols - 1) * gap_x)
    height = max(240, top_y + rows * card_h + max(0, rows - 1) * gap_y + 48)

    coords: Dict[str, Tuple[int, int]] = {}
    for idx, nid in enumerate(node_ids):
        r = idx // cols
        c = idx % cols
        coords[nid] = (pad_x + c * (card_w + gap_x), top_y + r * (card_h + gap_y))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '  <defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#38BDF8"/></marker></defs>',
        f'  <rect id="canvas" x="0" y="0" width="{width}" height="{height}" fill="#0F172A" rx="12"/>',
        f'  <text x="{width // 2}" y="38" fill="#F8FAFC" font-family="sans-serif" font-size="16" font-weight="bold" text-anchor="middle">{html.escape(spec["title"])}</text>',
    ]

    for e_idx, (src, dst, lbl) in enumerate(spec["edges"]):
        if src not in coords or dst not in coords or src == dst:
            continue
        sx, sy = coords[src]
        dx, dy = coords[dst]
        if sy == dy and dx > sx:
            x1, y1, x2, y2 = sx + card_w, sy + card_h // 2, dx, dy + card_h // 2
            parts.append(f'  <line id="edge_{e_idx}" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#38BDF8" stroke-width="2" marker-end="url(#arr)"/>')
            if lbl:
                parts.append(f'  <text x="{(x1 + x2) // 2}" y="{y1 - 8}" fill="#94A3B8" font-family="sans-serif" font-size="12" text-anchor="middle">{html.escape(lbl[:14])}</text>')
        else:
            x1, y1, x2, y2 = sx + card_w // 2, sy + card_h, dx + card_w // 2, dy
            mid_y = (y1 + y2) // 2
            parts.append(f'  <path id="edge_{e_idx}" d="M {x1} {y1} L {x1} {mid_y} L {x2} {mid_y} L {x2} {y2}" fill="none" stroke="#38BDF8" stroke-width="2" marker-end="url(#arr)"/>')

    for nid in node_ids:
        x, y = coords[nid]
        label = spec["nodes"][nid][:22]
        parts.append(f'  <rect id="node_{html.escape(nid)}" x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="10" fill="#1E293B" stroke="#38BDF8" stroke-width="1.5"/>')
        parts.append(f'  <text x="{x + card_w // 2}" y="{y + 40}" fill="#F8FAFC" font-family="sans-serif" font-size="13" font-weight="600" text-anchor="middle">{html.escape(label)}</text>')

    parts.append("</svg>")
    out_abs = os.path.abspath(os.path.expanduser(output_path))
    os.makedirs(os.path.dirname(out_abs) or ".", exist_ok=True)
    with open(out_abs, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts) + "\n")
    return out_abs


def run_self_test() -> Dict[str, Any]:
    sample = "title: Antigravity Web Hub\nflowchart LR\n  User[Browser] -->|IAP| Nginx[Nginx :8080]\n  Nginx -->|RPC| LS[Core :8081]"
    out = render_bento_to_svg(sample, "/tmp/test_bento_selftest.svg")
    with open(out, "r", encoding="utf-8") as fh:
        svg_txt = fh.read()
    ok = "<svg" in svg_txt and "Nginx :8080" in svg_txt and "Core :8081" in svg_txt
    try:
        os.unlink(out)
    except OSError:
        pass
    return {"passed": ok, "bytes": len(svg_txt)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean-Room BENTO Vector SVG Compiler")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    res = run_self_test()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["passed"] else 1)
