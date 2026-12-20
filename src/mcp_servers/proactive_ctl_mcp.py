#!/usr/bin/env python3
"""Proactive Control-Plane MCP Server (`proactive_ctl_mcp.py` v1.8.1).

Role:
  Clean-Room Stdio FastMCP Control Server for Internal Session Completeness +
  Opt-In Action-Only Gmail Proactive Engine (`src/mcp_servers/proactive_ctl_mcp.py`).

Purpose:
  Exposes concise (`<= 64`-char) eager MCP tools so interactive conversations, the
  `proactive-chat` steering agent, Antigravity CLI (`agy`), and Claude Code can
  inspect proactive queue state, toggle opt-in connectors (`gmailConnectorEnabled`,
  default `false`) and settings (`proactive_settings`), triage items (`resolve`,
  `dismiss`, `snooze`, `not_useful`, `acted`, `reopen`), and manage user-owned
  `## Explicit Rules` vs tighten-only `## Learned Preferences` inside
  `${PLUGIN_DATA}/proactive/`.

How It Is Used:
  - Registered in `plugins/agy-proactive/mcp_config.json`.
  - Hermetic self-test:
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/mcp_servers/proactive_ctl_mcp.py --self-test`
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
for _p in (_HERE, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from autonomy_engine.proactive_editorial_gate import (  # noqa: E402
    MAX_EXPLICIT_RULES_CHARS,
    MAX_LEARNED_PREFS_CHARS,
    parse_preferences_markdown,
    render_preferences_markdown,
    resolve_proactive_data_dir,
)
from mcp_servers.stdio_fastmcp_compat import FastMCP  # noqa: E402

EAGER_TOOL_META = {"antigravity/alwaysLoad": True}
mcp = FastMCP("proactive_ctl")


def _state_path(data_dir: Optional[pathlib.Path] = None) -> pathlib.Path:
    root = data_dir or resolve_proactive_data_dir(ensure_dir=True)
    return root / "state.json"


def _prefs_path(data_dir: Optional[pathlib.Path] = None) -> pathlib.Path:
    root = data_dir or resolve_proactive_data_dir(ensure_dir=True)
    return root / "preferences.md"


def _default_state() -> Dict[str, Any]:
    return {
        "schemaVersion": 2,
        "scope": ["sessions"],
        "paused": False,
        "gmailConnectorEnabled": False,
        "allowGmailDrafts": True,
        "maxVisibleItems": 3,
        "maxPreparedItems": 10,
        "scanIntervalMinutes": 15,
        "lastScanIso": None,
        "lastFingerprint": "",
        "items": [],
        "resolved": [],
    }


def _load_state(data_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    sp = _state_path(data_dir)
    if not sp.is_file():
        return _default_state()
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = _default_state()
            merged.update(data)
            merged["gmailConnectorEnabled"] = bool(merged.get("gmailConnectorEnabled", False))
            merged["scope"] = ["sessions", "gmail"] if merged["gmailConnectorEnabled"] else ["sessions"]
            return merged
    except (OSError, ValueError):
        pass
    return _default_state()


def _save_state(state: Dict[str, Any], data_dir: Optional[pathlib.Path] = None) -> None:
    sp = _state_path(data_dir)
    sp.parent.mkdir(parents=True, exist_ok=True)
    state["scope"] = ["sessions", "gmail"] if bool(state.get("gmailConnectorEnabled", False)) else ["sessions"]
    tmp = sp.parent / f".state.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, sp)


def _load_prefs_text(data_dir: Optional[pathlib.Path] = None) -> str:
    pp = _prefs_path(data_dir)
    if pp.is_file():
        try:
            return pp.read_text(encoding="utf-8")
        except OSError:
            pass
    return render_preferences_markdown("", "")


def _save_prefs_text(text: str, data_dir: Optional[pathlib.Path] = None) -> None:
    pp = _prefs_path(data_dir)
    pp.parent.mkdir(parents=True, exist_ok=True)
    tmp = pp.parent / f".preferences.{os.getpid()}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, pp)


@mcp.tool()
def proactive_status() -> str:
    """Returns live Proactive Inbox status, connector toggles, item counts, and settings."""
    st = _load_state()
    items = st.get("items") or []
    ready = sum(1 for i in items if i.get("status") == "ready")
    snoozed = sum(1 for i in items if i.get("status") == "snoozed")
    incomplete_sessions = sum(
        1 for i in items if i.get("status") == "ready" and i.get("kind") == "incomplete_task"
    )
    resolved = len(st.get("resolved") or [])
    gmail_enabled = bool(st.get("gmailConnectorEnabled", False))
    return json.dumps(
        {
            "scope": ["sessions", "gmail"] if gmail_enabled else ["sessions"],
            "paused": bool(st.get("paused", False)),
            "gmailConnectorEnabled": gmail_enabled,
            "allowGmailDrafts": bool(st.get("allowGmailDrafts", True)),
            "scanIntervalMinutes": int(st.get("scanIntervalMinutes", 15)),
            "lastScanIso": st.get("lastScanIso"),
            "counts": {
                "ready": ready,
                "incompleteSessions": incomplete_sessions,
                "snoozed": snoozed,
                "resolved": resolved,
            },
            "dataDir": str(resolve_proactive_data_dir(ensure_dir=False)),
        },
        indent=2,
    )


@mcp.tool()
def proactive_list(source: str = "all", status: str = "ready") -> str:
    """Lists proactive items filtered by source (`all`|`session`|`gmail`) and status (`ready`|`snoozed`|`resolved`)."""
    st = _load_state()
    src = str(source or "all").strip().lower()
    want_status = str(status or "ready").strip().lower()
    pool: List[Dict[str, Any]] = list(st.get("resolved") or []) if want_status == "resolved" else list(st.get("items") or [])
    out = []
    for item in pool:
        if not isinstance(item, dict):
            continue
        if want_status != "resolved" and str(item.get("status") or "") != want_status:
            continue
        if src != "all" and str(item.get("source") or "").lower() != src:
            continue
        out.append(item)
    return json.dumps({"count": len(out), "items": out}, indent=2)


@mcp.tool()
def proactive_triage(
    item_id: str,
    action: str,
    note: str = "",
    snooze_minutes: int = 60,
) -> str:
    """Triages a proactive item (`resolve`, `dismiss`, `snooze`, `acted`, `not_useful`, `reopen`)."""
    st = _load_state()
    act = str(action or "").strip().lower()
    iid = str(item_id or "").strip()
    items: List[Dict[str, Any]] = list(st.get("items") or [])
    resolved: List[Dict[str, Any]] = list(st.get("resolved") or [])

    if act == "reopen":
        idx = next((i for i, x in enumerate(resolved) if x.get("id") == iid), -1)
        if idx < 0:
            return json.dumps({"ok": False, "error": "resolved_item_not_found"})
        item = resolved.pop(idx)
        item["status"] = "ready"
        items.insert(0, item)
        st["items"] = items
        st["resolved"] = resolved
        _save_state(st)
        return json.dumps({"ok": True, "action": "reopen", "itemId": iid})

    idx = next((i for i, x in enumerate(items) if x.get("id") == iid), -1)
    if idx < 0:
        return json.dumps({"ok": False, "error": "item_not_found"})
    item = items[idx]

    if act == "snooze":
        mins = max(5, min(7 * 24 * 60, int(snooze_minutes or 60)))
        wake_ms = int(time.time() * 1000) + mins * 60 * 1000
        item["status"] = "snoozed"
        item["snoozedUntilMs"] = wake_ms
    elif act in ("resolve", "acted"):
        items.pop(idx)
        item["status"] = "acted" if act == "acted" else "resolved"
        item["resolvedAtMs"] = int(time.time() * 1000)
        resolved.insert(0, item)
        resolved = resolved[:20]
    elif act == "dismiss":
        items.pop(idx)
    elif act == "not_useful":
        items.pop(idx)
        cleaned = str(note or "").strip()
        if cleaned:
            parsed = parse_preferences_markdown(_load_prefs_text())
            prev_lrn = parsed["learned_preferences"]
            bullet = f"- Skip: {cleaned[:140]}"
            new_lrn = f"{prev_lrn}\n{bullet}".strip() if prev_lrn and "(No learned" not in prev_lrn else bullet
            _save_prefs_text(render_preferences_markdown(parsed["explicit_rules"], new_lrn[:MAX_LEARNED_PREFS_CHARS]))
    else:
        return json.dumps({"ok": False, "error": f"unsupported_action:{act}"})

    st["items"] = items
    st["resolved"] = resolved
    _save_state(st)
    return json.dumps({"ok": True, "action": act, "itemId": iid})


@mcp.tool()
def proactive_settings(
    gmail_connector_enabled: Optional[bool] = None,
    allow_gmail_drafts: Optional[bool] = None,
    paused: Optional[bool] = None,
) -> str:
    """Reads or updates Proactive Inbox connector toggles (`gmail_connector_enabled`, `allow_gmail_drafts`, `paused`)."""
    st = _load_state()
    changed = False
    if gmail_connector_enabled is not None:
        next_val = bool(gmail_connector_enabled)
        if bool(st.get("gmailConnectorEnabled", False)) != next_val:
            st["gmailConnectorEnabled"] = next_val
            st["lastFingerprint"] = ""
            if not next_val:
                st["items"] = [i for i in (st.get("items") or []) if i.get("source") != "gmail"]
            changed = True
    if allow_gmail_drafts is not None:
        st["allowGmailDrafts"] = bool(allow_gmail_drafts)
        changed = True
    if paused is not None:
        st["paused"] = bool(paused)
        changed = True
    if changed:
        _save_state(st)
    gmail_on = bool(st.get("gmailConnectorEnabled", False))
    return json.dumps(
        {
            "ok": True,
            "scope": ["sessions", "gmail"] if gmail_on else ["sessions"],
            "gmailConnectorEnabled": gmail_on,
            "allowGmailDrafts": bool(st.get("allowGmailDrafts", True)),
            "paused": bool(st.get("paused", False)),
        },
        indent=2,
    )


@mcp.tool()
def proactive_prefs(
    mode: str = "read",
    explicit_rules: str = "",
    clear_learned: bool = False,
    gmail_connector_enabled: Optional[bool] = None,
) -> str:
    """Reads or updates `## Explicit Rules` (`mode`: `read`|`set`), learned suppressions, and optional Gmail toggle."""
    if gmail_connector_enabled is not None:
        proactive_settings(gmail_connector_enabled=gmail_connector_enabled)
    parsed = parse_preferences_markdown(_load_prefs_text())
    m = str(mode or "read").strip().lower()
    if m == "set":
        next_explicit = str(explicit_rules or "").strip()[:MAX_EXPLICIT_RULES_CHARS]
        next_learned = "" if clear_learned else parsed["learned_preferences"]
        _save_prefs_text(render_preferences_markdown(next_explicit, next_learned))
        parsed = parse_preferences_markdown(_load_prefs_text())
    elif clear_learned:
        _save_prefs_text(render_preferences_markdown(parsed["explicit_rules"], ""))
        parsed = parse_preferences_markdown(_load_prefs_text())
    st = _load_state()
    parsed["gmailConnectorEnabled"] = bool(st.get("gmailConnectorEnabled", False))
    return json.dumps(parsed, indent=2)


def run_self_test() -> Dict[str, Any]:
    """Runs hermetic CRUD self-test for status, settings (default-off Gmail), list, triage, and prefs."""
    with tempfile.TemporaryDirectory() as tmp:
        prev = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = tmp
        try:
            st = _default_state()
            st["items"] = [
                {"id": "session:s1", "source": "session", "kind": "incomplete_task", "title": "API plan", "status": "ready"},
            ]
            _save_state(st)
            s_default = json.loads(proactive_status())
            set_on = json.loads(proactive_settings(gmail_connector_enabled=True))
            st2 = _load_state()
            st2["items"].append({"id": "gmail:t1", "source": "gmail", "actionType": "approve", "title": "Approve Q4", "status": "ready"})
            _save_state(st2)
            l_gmail = json.loads(proactive_list(source="gmail", status="ready"))
            t_snooze = json.loads(proactive_triage("session:s1", "snooze", snooze_minutes=30))
            t_nu = json.loads(proactive_triage("gmail:t1", "not_useful", note="marketing blasts"))
            p_set = json.loads(proactive_prefs(mode="set", explicit_rules="- Focus: enterprise billing"))
            ok = (
                s_default["gmailConnectorEnabled"] is False
                and s_default["scope"] == ["sessions"]
                and s_default["counts"]["incompleteSessions"] == 1
                and set_on["gmailConnectorEnabled"] is True
                and set_on["scope"] == ["sessions", "gmail"]
                and l_gmail["count"] == 1
                and t_snooze["ok"] is True
                and t_nu["ok"] is True
                and "enterprise billing" in p_set["focus_terms"]
                and "marketing blasts" in p_set["skip_terms"]
            )
            return {"verdict": "PASS" if ok else "FAIL", "defaultStatus": s_default, "settings": set_on, "prefs": p_set}
        finally:
            if prev is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = prev


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Proactive Control-Plane MCP Server")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    args, _ = parser.parse_known_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        raise SystemExit(0 if res["verdict"] == "PASS" else 1)
    mcp.run(transport="stdio")
