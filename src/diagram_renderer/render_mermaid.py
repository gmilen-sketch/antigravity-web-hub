#!/usr/bin/env python3
"""Offline Diagram Renderer v15.6 for Antigravity Web Hub (Clean-Room Edition).

Role:
  Mermaid Syntax Sanitizer & BENTO SVG/PNG Compiler (`src/diagram_renderer/render_mermaid.py`).

Purpose:
  Sanitizes Mermaid labels (quoting special characters like parentheses/brackets
  and stripping raw HTML tags), compiles diagrams via `mmdc` when available, and
  falls back cleanly to collision-free BENTO vector SVG via `render_bento_svg.py`.

How It Is Used:
  - Imported by `src/diagram_renderer/diagram_mcp_server.py`.
  - CLI entrypoint: `python3 -B src/diagram_renderer/render_mermaid.py`
"""

import logging
import os
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

logging.basicConfig(level=logging.INFO, format="%(asctime)s [DIAGRAM-RENDERER] %(message)s")

BENTO_THEME_VARS = {
    "primaryColor": "#16233A",
    "primaryTextColor": "#F8FAFC",
    "primaryBorderColor": "#38BDF8",
    "lineColor": "#94A3B8",
    "secondaryColor": "#1E293B",
    "tertiaryColor": "#0F172A",
}

_HTML_TAG_RE = re.compile(r"</?(?:br|b|i|strong|em|span|div|small|code)\b[^>]*>", re.IGNORECASE)
_UNQUOTED_BRACKET_LABEL_RE = re.compile(r"(\b[A-Za-z0-9_]+)\[([^\"\]\n]*[():/][^\"\]\n]*)\]")


def sanitize_mermaid_source(mermaid_code: str) -> str:
    """Quotes node labels containing special chars and strips raw HTML tags to prevent Mermaid parse failures."""
    cleaned = _HTML_TAG_RE.sub(" ", mermaid_code or "")
    cleaned = _UNQUOTED_BRACKET_LABEL_RE.sub(lambda m: f'{m.group(1)}["{m.group(2).strip()}"]', cleaned)
    return cleaned.strip()


def render_mermaid_to_png(mermaid_code: str, output_path: str, width: int = 840) -> str:
    """Compiles a sanitized Mermaid code block into a PNG or collision-free BENTO SVG."""
    sanitized = sanitize_mermaid_source(mermaid_code)
    output_path = os.path.abspath(os.path.expanduser(output_path))
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

    with tempfile.NamedTemporaryFile(suffix=".mmd", mode="w", encoding="utf-8", delete=False) as f:
        f.write(sanitized)
        mmd_path = f.name

    try:
        cmd = [
            "npx", "-y", "@mermaid-js/mermaid-cli",
            "-i", mmd_path,
            "-o", output_path,
            "-w", str(width),
            "-H", "8000",
            "-b", "transparent",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if res.returncode == 0 and os.path.exists(output_path):
            logging.info(f"Successfully compiled diagram to {output_path} via mmdc.")
            return output_path
    except Exception as e:
        logging.warning(f"mmdc execution skipped or failed ({e}); using clean-room BENTO SVG fallback.")
    finally:
        if os.path.exists(mmd_path):
            os.remove(mmd_path)

    svg_fallback_path = output_path if output_path.endswith(".svg") else output_path + ".svg"
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        from render_bento_svg import render_bento_to_svg

        return render_bento_to_svg(sanitized, svg_fallback_path)
    except Exception:
        svg_content = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="420" viewBox="0 0 {width} 420">
  <rect width="100%" height="100%" fill="#0F172A" rx="12" stroke="#38BDF8" stroke-width="2"/>
  <text x="50%" y="34" fill="#F8FAFC" font-family="sans-serif" font-size="18" font-weight="bold" text-anchor="middle">BENTO Mermaid Architecture Diagram (v15.6)</text>
  <foreignObject x="24" y="60" width="{width - 48}" height="340">
    <pre xmlns="http://www.w3.org/1999/xhtml" style="color: #CBD5E1; font-family: monospace; font-size: 13px; white-space: pre-wrap;">{sanitized}</pre>
  </foreignObject>
</svg>"""
        with open(svg_fallback_path, "w", encoding="utf-8") as f:
            f.write(svg_content)
        logging.info(f"Generated BENTO SVG diagram at {svg_fallback_path}")
        return svg_fallback_path


def compile_markdown_diagrams(markdown_text: str, output_dir: str = "/tmp/diagrams") -> str:
    """Finds all ```mermaid ... ``` code blocks in markdown and replaces them with compiled image references."""
    os.makedirs(output_dir, exist_ok=True)
    pattern = re.compile(r"```mermaid\s*\n(.*?)\n```", re.DOTALL)
    count = 0

    def replacer(match):
        nonlocal count
        count += 1
        code = match.group(1)
        img_path = os.path.join(output_dir, f"diagram-{count}.png")
        rendered = render_mermaid_to_png(code, img_path)
        return f"![Architecture Diagram {count}]({rendered})"

    return pattern.sub(replacer, markdown_text)


if __name__ == "__main__":
    sample = "flowchart LR\n  Client[Web Browser (HTTPS)] -->|443| LB[Load Balancer]\n  LB --> VM[C2 VM]"
    out = "/tmp/test-diagram.svg"
    render_mermaid_to_png(sample, out)
    print(f"Sample diagram rendered to: {out}")
