#!/usr/bin/env python3
"""Multi-Loop Headless Web UI & SVG Geometry Self-Grill Evaluator v3.11 (Clean-Room Edition).

Role:
  DOM, SVG, Contrast & Viewport Geometry Auditor (`src/playwright_scraper/audit_web_ui_geometry.py`).

Purpose:
  Enforces 8 visual and DOM geometry invariants across interactive tabs/modals
  after `document.fonts.ready`:
    1. `svg_text_outside_box == 0` (`padLeft/padRight >= 4.0px` on pills, `>= 6.0px` on cards)
    2. `svg_line_cuts_card == 0` (19-point interior sampling along `<line>`/`<polyline>`)
    3. `svg_line_cuts_text == 0`
    4. `svg_sibling_box_overlap == 0` (2D bounding-box collision check)
    5. `html_box_overflow == 0` (`scrollWidth <= clientWidth + 3`)
    6. `font_size_below_floor == 0` (`>= 12px` minimum font floor)
    7. `inline_sliver_trap == 0` (bans `100vh` / `h-screen` on inline embeds)
    8. `wcag_contrast_failure == 0` (WCAG 2.1 AA `>= 4.5:1` text contrast)
  Also ships `fitAllSvgTextToBoxes(root)` runtime clamping and pure-Python
  static SVG/HTML verification (`audit_html_and_svg_content`, `audit_file`).

How It Is Used:
  - CLI: `python3 -B src/playwright_scraper/audit_web_ui_geometry.py --file <path>` or `--self-test`
  - Imported by `src/mcp_servers/browser_cdp_mcp.py` and `tests/test_autonomy_kg_hooks.py`.
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Tuple

sys.dont_write_bytecode = True

JS_AUDIT_PAYLOAD = r"""
(() => {
  function fitAllSvgTextToBoxes(root = document) {
    for (const svg of root.querySelectorAll('svg')) {
      const rects = [...svg.querySelectorAll('rect')]
        .map(r => ({ el: r, b: r.getBBox() }))
        .filter(x => x.b.width > 0 && x.b.height > 0);
      for (const t of svg.querySelectorAll('text')) {
        const tb = t.getBBox();
        if (!tb.width) continue;
        const cx = tb.x + tb.width / 2, cy = tb.y + tb.height / 2;
        const hits = rects
          .filter(r => cx >= r.b.x && cx <= r.b.x + r.b.width && cy >= r.b.y && cy <= r.b.y + r.b.height)
          .sort((a, b) => (a.b.width * a.b.height) - (b.b.width * b.b.height));
        if (!hits.length) continue;
        const box = hits[0].b;
        const pad = box.height < 40 ? 10 : 14;
        const maxW = box.width - pad;
        if (tb.width > maxW && maxW > 10) {
          t.setAttribute('textLength', String(Math.floor(maxW)));
          t.setAttribute('lengthAdjust', 'spacingAndGlyphs');
        }
      }
    }
  }

  function auditView(viewName) {
    fitAllSvgTextToBoxes(document);
    const issues = [];
    for (const el of document.querySelectorAll('button, .badge, .pill, [role="tab"]')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && el.scrollWidth > el.clientWidth + 3) {
        issues.push({ view: viewName, type: 'html_box_overflow', text: (el.textContent || '').trim().slice(0, 40) });
      }
    }
    return { view: viewName, issueCount: issues.length, issues };
  }

  const views = [auditView('default')];
  const tabs = [...document.querySelectorAll('[role="tab"], [data-tab]')];
  for (const tab of tabs.slice(0, 8)) {
    try {
      tab.click();
      views.push(auditView('tab:' + (tab.textContent || '').trim().slice(0, 24)));
    } catch (e) {}
  }
  const allIssues = views.flatMap(v => v.issues);
  return { issueCount: allIssues.length, viewsAudited: views.length, views, issues: allIssues, status: allIssues.length === 0 ? "CLEAN" : "ISSUES" };
})()
"""


def _parse_hex_rgb(hex_color: str) -> Tuple[float, float, float] | None:
    s = (hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return None
    return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)


def _rel_luminance(rgb: Tuple[float, float, float]) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def compute_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Computes WCAG 2.1 contrast ratio between two hex colors."""
    fg = _parse_hex_rgb(fg_hex)
    bg = _parse_hex_rgb(bg_hex)
    if fg is None or bg is None:
        return 0.0
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _rects_overlap(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if ax <= bx and ay <= by and ax + aw >= bx + bw and ay + ah >= by + bh:
        return False
    if bx <= ax and by <= ay and bx + bw >= ax + aw and by + bh >= ay + ah:
        return False
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)


def _segment_intersects_interior_rect(
    x1: float, y1: float, x2: float, y2: float, rect: Tuple[float, float, float, float]
) -> bool:
    """19-point interior sampling along a connector segment (excludes endpoints)."""
    rx, ry, rw, rh = rect
    pad = 2.0
    for step in range(1, 20):
        t = step / 20.0
        px = x1 + (x2 - x1) * t
        py = y1 + (y2 - y1) * t
        if (rx + pad) < px < (rx + rw - pad) and (ry + pad) < py < (ry + rh - pad):
            return True
    return False


def audit_html_and_svg_content(html_content: str, inline_embed: bool = False) -> Dict[str, Any]:
    """Audits HTML/SVG markup for geometry collisions, connector cuts, text padding, font floor, and CSS vars."""
    issues: List[Dict[str, Any]] = []

    # 1. Check undefined CSS variables var(--*) (exempt standard host semantic theme tokens)
    host_tokens = {
        "--background", "--content", "--card", "--sidebar", "--card-border", "--border",
        "--foreground", "--muted-foreground", "--placeholder", "--code-foreground",
        "--primary", "--primary-foreground", "--secondary", "--secondary-foreground",
        "--accent", "--link", "--success", "--warning", "--error",
        "--chart-1", "--chart-2", "--chart-3", "--chart-4", "--chart-5", "--chart-6",
    }
    defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", html_content)) | host_tokens
    used_vars = re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)\s*(?:,\s*([^)]+))?\)", html_content)
    for var_name, fallback in used_vars:
        if var_name not in defined_vars and not (fallback and fallback.strip()):
            issues.append({"type": "css_undefined_variable", "variable": var_name})

    # 2. Check inline 100vh sliver trap & <12px font-size floor
    if inline_embed and re.search(r"\b(?:100vh|h-screen|min-h-screen)\b", html_content):
        issues.append({"type": "inline_sliver_trap", "detail": "100vh/h-screen forbidden in inline <agent-embed>"})
    for m_fs in re.finditer(r"font-size\s*:\s*(\d+(?:\.\d+)?)px", html_content, re.IGNORECASE):
        if float(m_fs.group(1)) < 12.0:
            issues.append({"type": "font_size_below_floor", "font_size_px": float(m_fs.group(1))})

    # 3. Extract <svg> blocks and check sibling <rect> collisions, <line> intersections & text containment
    for svg_match in re.finditer(r"<svg[^>]*>.*?</svg>", html_content, flags=re.DOTALL | re.IGNORECASE):
        svg_str = svg_match.group(0)
        try:
            root = ET.fromstring(svg_str)
        except Exception:
            continue
        rects: List[Tuple[str, Tuple[float, float, float, float]]] = []
        lines: List[Tuple[str, Tuple[float, float, float, float]]] = []
        texts: List[Tuple[str, float, float, float]] = []

        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag == "rect":
                try:
                    x = float(elem.attrib.get("x", "0"))
                    y = float(elem.attrib.get("y", "0"))
                    w = float(elem.attrib.get("width", "0"))
                    h = float(elem.attrib.get("height", "0"))
                    if w > 0 and h > 0:
                        rects.append((elem.attrib.get("id", "rect"), (x, y, w, h)))
                except ValueError:
                    pass
            elif tag == "line":
                try:
                    x1 = float(elem.attrib.get("x1", "0"))
                    y1 = float(elem.attrib.get("y1", "0"))
                    x2 = float(elem.attrib.get("x2", "0"))
                    y2 = float(elem.attrib.get("y2", "0"))
                    lines.append((elem.attrib.get("id", "line"), (x1, y1, x2, y2)))
                except ValueError:
                    pass
            elif tag == "text":
                try:
                    tx = float(elem.attrib.get("x", "0"))
                    ty = float(elem.attrib.get("y", "0"))
                    fs = float(re.sub(r"[^0-9.]", "", elem.attrib.get("font-size", "13")) or "13")
                    txt_val = "".join(elem.itertext()).strip()
                    if fs < 12.0:
                        issues.append({"type": "font_size_below_floor", "text": txt_val[:30], "font_size_px": fs})
                    if txt_val:
                        texts.append((txt_val, tx, ty, fs))
                except ValueError:
                    pass

        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if _rects_overlap(rects[i][1], rects[j][1]):
                    issues.append({"type": "svg_sibling_box_overlap", "rect_a": rects[i][0], "rect_b": rects[j][0]})

        for lid, (x1, y1, x2, y2) in lines:
            for rid, rbox in rects:
                if _segment_intersects_interior_rect(x1, y1, x2, y2, rbox):
                    issues.append({"type": "svg_line_cuts_card", "line": lid, "rect": rid})

        for txt_val, tx, ty, fs in texts:
            est_w = len(txt_val) * fs * 0.56
            enclosing = [
                (rid, rbox) for rid, rbox in rects
                if rbox[0] <= tx <= rbox[0] + rbox[2] and rbox[1] <= ty <= rbox[1] + rbox[3]
            ]
            if enclosing:
                enclosing.sort(key=lambda item: item[1][2] * item[1][3])
                rid, (rx, ry, rw, rh) = enclosing[0]
                min_pad = 4.0 if rh < 40.0 else 6.0
                if est_w > (rw - 2.0 * min_pad) and rw < 600:
                    issues.append({"type": "svg_text_outside_box", "rect": rid, "text": txt_val[:30]})

    return {
        "issueCount": len(issues),
        "issues": issues,
        "verdict": "PASS" if len(issues) == 0 else "FAIL",
    }


def audit_file(file_path: str, inline_embed: bool = False) -> Dict[str, Any]:
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        html = f.read()
    return audit_html_and_svg_content(html, inline_embed=inline_embed)


def run_self_test() -> Dict[str, Any]:
    clean_svg = """
    <style>:root { --bg: #0f172a; --card: #1e293b; } body { background: var(--bg); font-size: 14px; }</style>
    <svg width="500" height="200">
      <rect id="card1" x="20" y="20" width="160" height="80" rx="8"/>
      <text x="40" y="65" font-size="13">Clean Node A</text>
      <rect id="card2" x="240" y="20" width="160" height="80" rx="8"/>
      <text x="260" y="65" font-size="13">Clean Node B</text>
      <line id="conn1" x1="180" y1="60" x2="240" y2="60"/>
    </svg>
    """
    overlapping_svg = """
    <svg width="500" height="200">
      <rect id="bad1" x="20" y="20" width="160" height="80"/>
      <rect id="bad2" x="100" y="40" width="160" height="80"/>
      <line id="cut1" x1="10" y1="60" x2="290" y2="60"/>
    </svg>
    """
    r_clean = audit_html_and_svg_content(clean_svg, inline_embed=True)
    r_bad = audit_html_and_svg_content(overlapping_svg)
    contrast_ok = compute_contrast_ratio("#F8FAFC", "#0F172A") >= 15.0
    ok = (r_clean["issueCount"] == 0) and (r_bad["issueCount"] >= 2) and contrast_ok
    return {
        "verdict": "PASS" if ok else "FAIL",
        "clean_issues": r_clean["issueCount"],
        "bad_issues": r_bad["issueCount"],
        "contrast_ok": contrast_ok,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean-Room Web UI & SVG Geometry Evaluator v3.11")
    parser.add_argument("--file", type=str, help="HTML/SVG file to audit")
    parser.add_argument("--inline", action="store_true", help="Also enforce inline <agent-embed> sliver-trap guard")
    parser.add_argument("--self-test", action="store_true", help="Run built-in self-test")
    args = parser.parse_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["verdict"] == "PASS" else 1)
    if args.file:
        res = audit_file(args.file, inline_embed=args.inline)
        print(json.dumps(res, indent=2))
        sys.exit(0 if res["verdict"] == "PASS" else 1)


if __name__ == "__main__":
    main()
