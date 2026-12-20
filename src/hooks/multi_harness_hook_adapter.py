#!/usr/bin/env python3
"""Universal Multi-Harness Hook Adapter (v3.12.0 Clean-Room Edition).

Role:
  Cross-Harness Lifecycle Hook Translator (`src/hooks/multi_harness_hook_adapter.py`).

Purpose:
  Bridges Antigravity Core 2.36+ / CLI 1.5+ (`PreInvocation`, `PostInvocation`,
  `PreToolUse`, `PostToolUse`, `SessionStart`, `Stop`) and non-Google harnesses
  such as Claude Code (`UserPromptSubmit`, `PreToolUse`, `Stop`), Cursor, and
  Windsurf to the core autonomy hooks (`kg_pre_invocation_hook.py`,
  `black_hat_in_progress_ux_hook.py`, `sentinel_dispatch.py`, and
  `agent_stop_black_hat_gate.py`). Automatically projects strictly valid
  `hooks.proto` `protojson` fields under Antigravity Core 2.36+ while preserving
  `hookSpecificOutput` and metadata fields whenever Claude Code mode is active.

How It Is Used:
  - CLI entrypoint: `python3 -B src/hooks/multi_harness_hook_adapter.py --event <PreInvocation|PostInvocation|PreToolUse|PostToolUse|Stop>`
  - Imported in unit tests (`tests/test_autonomy_kg_hooks.py`).
"""

import json
import os
import resource
import subprocess
import sys
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True

HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.dirname(HOOKS_DIR)
for _p in (HOOKS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

CHILD_RLIMIT_AS_BYTES = 24 * 1024 * 1024 * 1024  # 24 GiB virtual address space guard

TOOL_NAME_MAP = {
    "Bash": "run_command",
    "bash": "run_command",
    "Write": "write_file",
    "Edit": "edit_file",
    "MultiEdit": "edit_file",
    "Read": "read_file",
}

ANTIGRAVITY_ALLOWED_RESULT_KEYS = {
    "PreToolUse": frozenset({"decision", "reason", "overwrite", "permissionOverrides"}),
    "PostToolUse": frozenset(),
    "PreInvocation": frozenset({"injectSteps", "terminationBehavior"}),
    "PostInvocation": frozenset({"injectSteps", "terminationBehavior"}),
    "Stop": frozenset({"decision", "reason"}),
    "SessionStart": frozenset({"injectSteps"}),
}

ANTIGRAVITY_PRE_TOOL_DECISIONS = frozenset({
    "allow",
    "deny",
    "ask",
    "force_ask",
    "deny_unless_prior_grant",
    "auto_approve",
})

_CLAUDE_ENV_VARS = (
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_REMOTE",
    "CLAUDE_PLUGIN_ROOT",
    "CLAUDE_ENV_FILE",
    "CLAUDE_SESSION_ID",
    "CLAUDECODE",
)
_CLAUDE_PAYLOAD_KEYS = frozenset({
    "tool_name",
    "tool_input",
    "session_id",
    "hook_event_name",
    "stop_hook_active",
    "permission_mode",
    "user_prompt",
})
_ANTIGRAVITY_PAYLOAD_KEYS = frozenset({
    "hookEventName",
    "conversationId",
    "rootConversationId",
    "toolCall",
    "toolName",
    "toolArgs",
    "transcriptPath",
    "artifactDirectoryPath",
    "workspacePaths",
    "lastUserInput",
    "invocationNum",
    "initialNumSteps",
    "executionNum",
    "terminationReason",
    "fullyIdle",
    "continuationActive",
})


def detect_target_harness(
    raw_payload: Optional[Dict[str, Any]] = None,
    mode: str = "",
    env: Optional[Dict[str, str]] = None,
) -> str:
    """Detects whether the caller is Antigravity Core (strict protojson) or Claude Code."""
    env_map = env if env is not None else os.environ
    explicit = str(env_map.get("AGY_HOOK_HARNESS") or env_map.get("MULTI_HARNESS_TARGET") or "").strip().lower()
    if explicit in ("claude", "claude-code", "claude_code"):
        return "claude"
    if explicit in ("antigravity", "agy"):
        return "antigravity"
    if mode == "UserPromptSubmit":
        return "claude"
    if any(env_map.get(k) for k in _CLAUDE_ENV_VARS):
        return "claude"
    if isinstance(raw_payload, dict):
        has_agy = any(k in raw_payload for k in _ANTIGRAVITY_PAYLOAD_KEYS)
        has_claude = any(k in raw_payload for k in _CLAUDE_PAYLOAD_KEYS)
        if has_claude and not has_agy:
            return "claude"
    return "antigravity"


def project_antigravity_hook_result(event_name: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Projects a hook result strictly to valid `hooks.proto` protojson keys for Antigravity Core 2.36+."""
    allowed = ANTIGRAVITY_ALLOWED_RESULT_KEYS.get(event_name, frozenset())
    if not allowed or not isinstance(result, dict):
        return {}
    projected: Dict[str, Any] = {}
    for k, v in result.items():
        if k not in allowed or v is None:
            continue
        if k == "injectSteps" and (not isinstance(v, list) or not v):
            continue
        if k in ("reason", "terminationBehavior") and v == "":
            continue
        projected[k] = v
    return projected


def apply_child_rlimit_as(max_bytes: int = CHILD_RLIMIT_AS_BYTES) -> bool:
    """Applies a 24 GiB RLIMIT_AS virtual memory ceiling to prevent runaway child OOMs."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        new_soft = max_bytes if (soft == resource.RLIM_INFINITY or soft > max_bytes) else soft
        new_hard = max_bytes if (hard == resource.RLIM_INFINITY or hard > max_bytes) else hard
        if new_soft > new_hard:
            new_soft = new_hard
        resource.setrlimit(resource.RLIMIT_AS, (new_soft, new_hard))
        return True
    except Exception:
        return False


def adapt_pre_tool_use(raw_payload: Dict[str, Any], harness: Optional[str] = None) -> Dict[str, Any]:
    """Translates Antigravity / Claude Code PreToolUse payload to Sentinel Dispatcher and back."""
    event_name = str(raw_payload.get("hookEventName") or raw_payload.get("event") or "PreToolUse")
    if event_name == "PostToolUse":
        return {}

    nested = raw_payload.get("toolCall") if isinstance(raw_payload.get("toolCall"), dict) else {}
    tool_name = (
        raw_payload.get("toolName")
        or nested.get("name")
        or raw_payload.get("tool_name")
        or ""
    )
    tool_args = (
        raw_payload.get("toolArgs")
        or nested.get("args")
        or raw_payload.get("tool_input")
        or {}
    )
    mapped_tool = TOOL_NAME_MAP.get(tool_name, tool_name)
    norm_args = dict(tool_args) if isinstance(tool_args, dict) else {}
    if mapped_tool == "run_command" and "command" in norm_args and "CommandLine" not in norm_args:
        norm_args["CommandLine"] = norm_args["command"]
    elif mapped_tool in ("read_file", "write_file", "edit_file") and "file_path" in norm_args and "Path" not in norm_args:
        norm_args["Path"] = norm_args["file_path"]

    agy_payload: Dict[str, Any] = {
        "hookEventName": event_name,
        "toolName": mapped_tool,
        "toolArgs": norm_args,
        "agentName": raw_payload.get("agentName") or raw_payload.get("agent_name") or "",
        "conversationId": raw_payload.get("conversationId") or raw_payload.get("conversation_id") or "",
        "transcriptPath": raw_payload.get("transcriptPath") or raw_payload.get("transcript_path") or "",
        "rootConversationId": (
            raw_payload.get("rootConversationId")
            or raw_payload.get("conversationId")
            or raw_payload.get("session_id")
            or "multi-harness-session"
        ),
    }
    for passthrough_key in ("agentType", "subagentType", "role", "cwd"):
        if passthrough_key in raw_payload:
            agy_payload[passthrough_key] = raw_payload[passthrough_key]

    proc = subprocess.run(
        [sys.executable, "-B", os.path.join(HOOKS_DIR, "sentinel_dispatch.py")],
        input=json.dumps(agy_payload),
        text=True,
        capture_output=True,
        preexec_fn=lambda: apply_child_rlimit_as(CHILD_RLIMIT_AS_BYTES),
    )
    try:
        res = json.loads(proc.stdout.strip()) if proc.stdout.strip() else {"decision": "allow"}
    except Exception:
        res = {"decision": "allow"}

    decision = res.get("decision", "allow")
    reason = res.get("reason") or res.get("message") or ""
    target = harness or detect_target_harness(raw_payload, mode="PreToolUse")

    if target == "claude":
        claude_perm = "allow" if decision == "allow" else ("ask" if decision in ("ask", "force_ask") else "deny")
        out: Dict[str, Any] = {
            "decision": decision,
            "rootConversationId": agy_payload["rootConversationId"],
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": claude_perm,
            },
        }
        if isinstance(res.get("overwrite"), dict):
            out["overwrite"] = res["overwrite"]
        if reason:
            out["reason"] = reason
            out["hookSpecificOutput"]["permissionDecisionReason"] = reason
        return out

    agy_decision = "deny" if decision == "block" else decision
    if agy_decision not in ANTIGRAVITY_PRE_TOOL_DECISIONS:
        agy_decision = "deny"
    agy_out: Dict[str, Any] = {"decision": agy_decision}
    if isinstance(res.get("overwrite"), dict):
        agy_out["overwrite"] = res["overwrite"]
    if isinstance(res.get("permissionOverrides"), list):
        agy_out["permissionOverrides"] = res["permissionOverrides"]
    if reason:
        agy_out["reason"] = reason
    return project_antigravity_hook_result("PreToolUse", agy_out)


def extract_injected_message_text(step: Dict[str, Any]) -> str:
    """Extracts grounding prose from HookSystemMessage (`systemMessage`), legacy `ephemeralMessage`, or an `injectSteps` envelope."""
    if not isinstance(step, dict):
        return ""
    if isinstance(step.get("injectSteps"), list) and step["injectSteps"]:
        first = step["injectSteps"][0]
        if isinstance(first, dict):
            step = first
    sm = step.get("systemMessage")
    if isinstance(sm, dict) and isinstance(sm.get("systemMessage"), str):
        return sm["systemMessage"]
    if isinstance(sm, str):
        return sm
    em = step.get("ephemeralMessage")
    return em if isinstance(em, str) else ""


def adapt_pre_invocation(raw_payload: Dict[str, Any], harness: Optional[str] = None) -> Dict[str, Any]:
    """Translates Antigravity PreInvocation or Claude Code UserPromptSubmit to KG grounding."""
    from kg_pre_invocation_hook import extract_root_conversation_id, run_pre_invocation_grounding

    root_cid = extract_root_conversation_id(raw_payload)
    prompt_text = str(
        raw_payload.get("prompt")
        or raw_payload.get("user_prompt")
        or raw_payload.get("lastUserInput")
        or raw_payload.get("query")
        or ""
    )
    ws_paths = raw_payload.get("workspacePaths")
    fallback_cwd = ws_paths[0] if isinstance(ws_paths, list) and ws_paths and isinstance(ws_paths[0], str) else ""
    grounding = run_pre_invocation_grounding(
        prompt_text=prompt_text,
        session_id=str(raw_payload.get("session_id") or root_cid),
        root_conversation_id=root_cid,
        cwd=str(raw_payload.get("cwd") or raw_payload.get("workspacePath") or fallback_cwd),
    )
    msg_txt = grounding.get("system_message") or grounding.get("ephemeral_message") or ""
    target = harness or detect_target_harness(raw_payload, mode="PreInvocation")

    if target == "claude":
        out: Dict[str, Any] = {
            "decision": "allow",
            "rootConversationId": root_cid,
            "matched_skills": grounding.get("matched_skills", []),
            "pinned_entities_count": len(grounding.get("pinned_entities", [])),
        }
        if msg_txt:
            out["injectSteps"] = [{"systemMessage": {"systemMessage": msg_txt}}]
            out["hookSpecificOutput"] = {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": msg_txt,
            }
        return out

    agy_out: Dict[str, Any] = {}
    if msg_txt:
        agy_out["injectSteps"] = [{"systemMessage": {"systemMessage": msg_txt}}]
    return project_antigravity_hook_result("PreInvocation", agy_out)


def adapt_post_invocation(raw_payload: Dict[str, Any], harness: Optional[str] = None) -> Dict[str, Any]:
    """Forwards Antigravity PostInvocation payload to Black-Hat UX progress controller."""
    from black_hat_in_progress_ux_hook import evaluate_post_invocation

    res = evaluate_post_invocation(raw_payload)
    out = dict(res) if isinstance(res, dict) else {}
    target = harness or detect_target_harness(raw_payload, mode="PostInvocation")
    if target == "claude":
        out.setdefault("decision", "allow")
        return out
    return project_antigravity_hook_result("PostInvocation", out)


def adapt_stop(raw_payload: Dict[str, Any], harness: Optional[str] = None) -> Dict[str, Any]:
    """Translates Antigravity or Claude Code Stop hook payload to Black-Hat Gate v4.21."""
    from agent_stop_black_hat_gate import evaluate

    target = harness or detect_target_harness(raw_payload, mode="Stop")
    if raw_payload.get("stop_hook_active") is True:
        if target == "claude":
            return {"decision": "allow", "audit": "stop_hook_active guard prevented infinite loop"}
        return {"decision": "allow"}

    res = evaluate(raw_payload)
    decision = res.get("decision", "allow")
    if target == "claude":
        out: Dict[str, Any] = {
            "decision": decision,
            "audit": res.get("audit", ""),
            "rootConversationId": res.get("rootConversationId", ""),
        }
        if decision == "continue" and res.get("reason"):
            out["reason"] = res["reason"]
        return out

    agy_out: Dict[str, Any] = {"decision": decision}
    if decision == "continue" and res.get("reason"):
        agy_out["reason"] = res["reason"]
    return project_antigravity_hook_result("Stop", agy_out)


def _resolve_event_mode(argv: List[str]) -> str:
    """Resolves the hook event mode from `--event <mode>`, `--event=<mode>`, or positional `argv[1]`."""
    if len(argv) <= 1:
        return "pre-tool-use"
    for idx in range(1, len(argv)):
        arg = argv[idx]
        if arg == "--event" and idx + 1 < len(argv):
            return argv[idx + 1]
        if arg.startswith("--event="):
            return arg.split("=", 1)[1]
    return argv[1]


def main() -> None:
    mode = _resolve_event_mode(sys.argv)
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    harness = detect_target_harness(payload, mode=mode)
    if mode in ("pre-tool-use", "PreToolUse"):
        out = adapt_pre_tool_use(payload, harness=harness)
    elif mode in ("post-tool-use", "PostToolUse"):
        out = {}
    elif mode in ("pre-invocation", "PreInvocation", "UserPromptSubmit"):
        out = adapt_pre_invocation(payload, harness=harness)
    elif mode in ("post-invocation", "PostInvocation"):
        out = adapt_post_invocation(payload, harness=harness)
    elif mode in ("stop", "Stop"):
        out = adapt_stop(payload, harness=harness)
    else:
        out = {"decision": "allow"} if harness == "claude" else {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
