#!/usr/bin/env python3
"""Fail-Closed Proactive Background Safety Guard (`proactive_guard.py` v1.8.1).

Role:
  Clean-Room `PreToolUse` `type: "command"` Safety Hook for Sessions + Gmail Proactive
  Background Runs (`src/hooks/proactive_guard.py`).

Purpose:
  Enforces the reversible-only background execution boundary strictly when a turn is
  marked as an unattended proactive background run (`AGY_PROACTIVE_BG=1`,
  `PROACTIVE_BACKGROUND_TURN=1`, or payload `tags`/`conversationTags` containing
  `proactive_bg` or `proactive_internal_scan`). Interactive user turns pass through
  immediately (`{"decision": "allow"}`). On background proactive turns:
    - Hard-denies external sends/mutations (`gmail_send_email`, `calendar_create`,
      `sheets_create`), shell execution (`run_command`, `Bash`), workflow/schedule
      spawns (`schedule`, `run_workflow`), browser/Playwright tools, and file writes
      outside `${PLUGIN_DATA}/proactive/` or targeting `preferences.md` or
      `knowledge_graph.json`.
    - Permits read-only Gmail (`gmail_list_msgs`, `gmail_get_thread`), reversible
      Gmail draft creation (`gmail_create_draft`, toggleable off via
      `AGY_PROACTIVE_ALLOW_GMAIL_DRAFTS=0`), read-only session inspection, and
      confined `${PLUGIN_DATA}/proactive/` briefing/state writes.

How It Is Used:
  - Registered in `plugins/agy-proactive/hooks.json` as a `PreToolUse` command hook.
  - Hermetic self-test:
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/hooks/proactive_guard.py --self-test`
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
from typing import Any, Dict, Mapping, Optional, Tuple

sys.dont_write_bytecode = True

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from utils.runtime_paths import resolve_plugin_data_dir  # noqa: E402

PROACTIVE_BG_TAGS = frozenset({"proactive_bg", "proactive_internal_scan", "proactive_work_ahead"})

HARD_DENIED_TOOLS = frozenset({
    "run_command",
    "send_command_input",
    "bash",
    "schedule",
    "run_workflow",
    "gmail_send_email",
    "calendar_create",
    "calendar_create_event",
    "sheets_create",
    "sheets_create_spreadsheet",
    "webview_browser",
    "invoke_subagent",
})

WRITE_TOOLS = frozenset({
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "create_file",
    "write",
    "edit",
    "multiedit",
})

BROWSER_TOOL_RE = re.compile(
    r"(browser|playwright|puppeteer|selenium|chrome[_-]?devtools|cdp[_-])",
    re.IGNORECASE,
)

PROTECTED_PROACTIVE_FILES = frozenset({
    "preferences.md",
    "knowledge_graph.json",
    "hooks.json",
    "mcp_config.json",
    "sidecar.json",
})


def _extract_tool_and_args(payload: Mapping[str, Any]) -> Tuple[str, Dict[str, Any]]:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), Mapping) else {}
    tool_name = str(
        tc.get("name")
        or payload.get("toolName")
        or payload.get("tool_name")
        or ""
    ).strip()
    raw_args = (
        tc.get("args")
        if isinstance(tc.get("args"), Mapping)
        else (
            payload.get("toolArgs")
            if isinstance(payload.get("toolArgs"), Mapping)
            else (payload.get("tool_input") if isinstance(payload.get("tool_input"), Mapping) else {})
        )
    )
    args = dict(raw_args)
    if tool_name.lower() == "call_mcp_tool":
        mcp_tool = str(args.get("ToolName") or args.get("tool_name") or args.get("name") or "").strip()
        if mcp_tool:
            tool_name = mcp_tool
        nested = args.get("Arguments") or args.get("arguments")
        if isinstance(nested, Mapping):
            args = dict(nested)
    return tool_name, args


def is_proactive_background_turn(
    payload: Mapping[str, Any],
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Returns True strictly when the active turn is an unattended proactive background run."""
    env_map = env if env is not None else os.environ
    for key in ("AGY_PROACTIVE_BG", "PROACTIVE_BACKGROUND_TURN"):
        if str(env_map.get(key) or "").strip().lower() in ("1", "true", "yes"):
            return True
    raw_tags = []
    for k in ("tags", "conversationTags", "trajectoryTags"):
        val = payload.get(k)
        if isinstance(val, list):
            raw_tags.extend(str(x).strip().lower() for x in val)
    env_tags = str(env_map.get("ANTIGRAVITY_CONVERSATION_TAGS") or "")
    if env_tags:
        raw_tags.extend(t.strip().lower() for t in env_tags.split(",") if t.strip())
    return bool(PROACTIVE_BG_TAGS & set(raw_tags))


def _resolve_allowed_write_root(env: Optional[Mapping[str, str]] = None) -> pathlib.Path:
    base = resolve_plugin_data_dir(fallback_subdir="agy-proactive", ensure_dir=False, env=dict(env) if env else None)
    return (base / "proactive").resolve()


def _is_confined_path(target_path: str, allowed_root: pathlib.Path) -> bool:
    if not target_path:
        return False
    try:
        resolved = pathlib.Path(os.path.expanduser(target_path)).resolve()
        resolved.relative_to(allowed_root)
        return True
    except (OSError, ValueError):
        return False


def evaluate_proactive_pre_tool_use(
    payload: Mapping[str, Any],
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Evaluates a `PreToolUse` payload and returns strict Antigravity protojson decision."""
    env_map = env if env is not None else os.environ
    if not is_proactive_background_turn(payload, env_map):
        return {"decision": "allow"}

    tool_name, args = _extract_tool_and_args(payload)
    low = tool_name.lower()

    if not low:
        return {"decision": "deny", "reason": "Proactive guard fail-closed: missing tool name on background turn."}

    if low in HARD_DENIED_TOOLS or BROWSER_TOOL_RE.search(low):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked by Proactive Safety Guard: `{tool_name}` is disabled on unattended "
                "Sessions + Gmail background turns (reversible read/draft actions only)."
            ),
        }

    if low in ("gmail_draft", "gmail_create_draft"):
        allow_drafts = str(env_map.get("AGY_PROACTIVE_ALLOW_GMAIL_DRAFTS", "1")).strip().lower() not in ("0", "false", "no")
        if not allow_drafts:
            return {
                "decision": "deny",
                "reason": "Blocked by Proactive Safety Guard: Gmail draft creation is disabled (AGY_PROACTIVE_ALLOW_GMAIL_DRAFTS=0).",
            }
        return {"decision": "allow"}

    if low in WRITE_TOOLS:
        target = ""
        for k in ("Path", "TargetFile", "AbsolutePath", "path", "file_path"):
            if args.get(k):
                target = str(args[k]).strip()
                break
        basename = os.path.basename(target).lower() if target else ""
        if basename in PROTECTED_PROACTIVE_FILES:
            return {
                "decision": "deny",
                "reason": f"Blocked by Proactive Safety Guard: `{basename}` is user-owned and read-only to background runs.",
            }
        allowed_root = _resolve_allowed_write_root(env_map)
        if not _is_confined_path(target, allowed_root):
            return {
                "decision": "deny",
                "reason": f"Blocked by Proactive Safety Guard: writes on background turns are confined to {allowed_root}.",
            }
        return {"decision": "allow"}

    # Allow read-only Gmail, proactive control reads, and file reads
    if low in {
        "gmail_list_msgs",
        "gmail_list_messages",
        "gmail_thread",
        "gmail_get_thread",
        "read_file",
        "view_file",
        "proactive_status",
        "proactive_list",
    }:
        return {"decision": "allow"}

    return {
        "decision": "deny",
        "reason": f"Blocked by Proactive Safety Guard (fail-closed): `{tool_name}` is not allowlisted for background runs.",
    }


def _detect_claude_payload(payload: Mapping[str, Any]) -> bool:
    return bool(payload.get("session_id") or payload.get("tool_name") or payload.get("hook_event_name"))


def format_hook_output(result: Dict[str, Any], payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Formats output strictly for Antigravity protojson or Claude Code hookSpecificOutput."""
    if _detect_claude_payload(payload):
        dec = result.get("decision", "allow")
        return {
            "decision": dec,
            "reason": result.get("reason", ""),
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny" if dec == "deny" else "allow",
                "permissionDecisionReason": result.get("reason", ""),
            },
        }
    out: Dict[str, Any] = {"decision": result.get("decision", "allow")}
    if result.get("reason"):
        out["reason"] = str(result["reason"])
    return out


def run_self_test() -> Dict[str, Any]:
    """Verifies fail-closed background blocks, reversible draft allowance, and interactive pass-through."""
    fake_env = {"PLUGIN_DATA": "/tmp/agy_proactive_guard_test", "AGY_PROACTIVE_BG": "1"}
    interactive_env = {"PLUGIN_DATA": "/tmp/agy_proactive_guard_test"}

    c_interactive = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "gmail_send_email", "args": {"to": "a@example.com"}}},
        env=interactive_env,
    )
    c_send_block = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "gmail_send_email", "args": {"to": "a@example.com"}}},
        env=fake_env,
    )
    c_shell_block = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}},
        env=fake_env,
    )
    c_draft_allow = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "gmail_create_draft", "args": {"to": "a@example.com", "subject": "Re: Test", "body": "Hi"}}},
        env=fake_env,
    )
    c_draft_disabled = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "gmail_create_draft", "args": {"to": "a@example.com"}}},
        env={**fake_env, "AGY_PROACTIVE_ALLOW_GMAIL_DRAFTS": "0"},
    )
    c_prefs_block = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "write_file", "args": {"Path": "/tmp/agy_proactive_guard_test/proactive/preferences.md"}}},
        env=fake_env,
    )
    c_outside_block = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "write_file", "args": {"Path": "/tmp/other_repo/main.py"}}},
        env=fake_env,
    )
    c_confined_allow = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "write_file", "args": {"Path": "/tmp/agy_proactive_guard_test/proactive/briefings/b1.html"}}},
        env=fake_env,
    )
    c_read_allow = evaluate_proactive_pre_tool_use(
        {"toolCall": {"name": "gmail_get_thread", "args": {"threadId": "t1"}}},
        env=fake_env,
    )

    checks = {
        "interactive_passthrough": c_interactive["decision"] == "allow",
        "bg_blocks_gmail_send": c_send_block["decision"] == "deny",
        "bg_blocks_shell": c_shell_block["decision"] == "deny",
        "bg_allows_gmail_draft": c_draft_allow["decision"] == "allow",
        "bg_blocks_gmail_draft_when_disabled": c_draft_disabled["decision"] == "deny",
        "bg_blocks_preferences_write": c_prefs_block["decision"] == "deny",
        "bg_blocks_outside_write": c_outside_block["decision"] == "deny",
        "bg_allows_confined_briefing_write": c_confined_allow["decision"] == "allow",
        "bg_allows_gmail_thread_read": c_read_allow["decision"] == "allow",
    }
    return {"verdict": "PASS" if all(checks.values()) else "FAIL", "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive Background PreToolUse Safety Guard")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    args = parser.parse_args()

    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "PASS" else 1

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    res = evaluate_proactive_pre_tool_use(payload)
    print(json.dumps(format_hook_output(res, payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
