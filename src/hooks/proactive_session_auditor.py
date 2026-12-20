#!/usr/bin/env python3
"""Proactive Session Task-Completeness Auditor (`proactive_session_auditor.py` v1.8.1).

Role:
  Clean-Room Observational `Stop` Hook Auditing Internal Antigravity Coding Sessions
  for Unfinished Work (`src/hooks/proactive_session_auditor.py`).

Purpose:
  Inspects the active turn of an interactive Antigravity or Claude Code session on
  `Stop` without ever blocking or trapping the user (strictly emits
  `{"decision": "allow"}`). Detects four concrete incompleteness signals:
    1. Unresolved failing command/test (`exit != 0`, `Traceback`, `FAILED`,
       `AssertionError`, `SyntaxError`) with no subsequent passing command in the turn.
    2. Unverified code edits (file-mutating tools modified `.py`/`.js`/`.mjs`/`.ts`/
       `.tsx`/`.go`/`.sh`/`.java`/`.rs` with zero subsequent command/test run in the turn).
    3. Unresolved stubs (`TODO`, `FIXME`, `NotImplementedError`, `TBD`) introduced in
       write/edit tool arguments or present in the exact edited files (bounded read of
       `<= 5` files, `<= 64 KB` each; never walks a repository).
    4. Deferred or incomplete caveats in the final assistant reply (`"remaining files"`,
       `"not yet tested"`, `"skipped tests"`, `"partially implemented"`,
       `"left as a follow-up"`, `"you will still need to"`, and explicit deferred-work markers).
  Optionally enriches completeness evaluation via `PublicDecisionClient`
  (`gemini-decision-1`) when `AGY_DECISION_MODE=hybrid|live`. Atomically appends
  structured JSONL records to `${PLUGIN_DATA}/proactive/session_audits.jsonl`; a
  subsequent `complete: true` record for the same `conversationId` auto-retires prior
  incomplete alerts in the Proactive Inbox.

How It Is Used:
  - Wired into `plugins/agy-proactive/hooks.json` under `Stop` via:
      `/bin/sh ../../src/hooks/run_hook_safe.sh stop_open ../../src/hooks/proactive_session_auditor.py`
  - Hermetic self-test:
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/hooks/proactive_session_auditor.py --self-test`
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import tempfile
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

sys.dont_write_bytecode = True

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
for _p in (_HERE, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from autonomy_engine.proactive_editorial_gate import resolve_proactive_data_dir  # noqa: E402
from autonomy_engine.public_decision_client import (  # noqa: E402
    DecisionQuestion,
    PublicDecisionClient,
    get_shared_decision_client,
)

MAX_DISK_STUB_FILES = 5
MAX_DISK_STUB_BYTES = 64 * 1024
MAX_AUDIT_LOG_BYTES = 256 * 1024
MAX_AUDIT_LOG_LINES = 200

SKIP_TAGS = frozenset({
    "proactive_bg",
    "proactive_internal_scan",
    "proactive_work_ahead",
    "proactive_chat",
})

SKIP_AGENTS = frozenset({
    "black-hat-critic",
    "black_hat_critic",
    "black-hat-goldfish",
    "black_hat_goldfish",
    "black-hat-judge",
    "black_hat_judge",
    "proactive-chat",
    "proactive_chat",
    "research",
    "research-assistant",
    "custom_subagent",
    "workspace-housekeeper",
    "workspace_housekeeper",
    "dreaming-improvement-reasoner",
    "dreaming_improvement_reasoner",
    "self",
})

SKIP_TERMINATIONS = frozenset({
    "ERROR",
    "USER_CANCELED",
    "USER_CANCEL",
    "CANCELED",
    "CANCELLED",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
    "EARLY_CONTINUE",
    "INJECTED_RESPONSE",
    "TERMINAL_CUSTOM_HOOK",
})

FILE_MUTATING_TOOLS = frozenset({
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "create_file",
    "notebook_edit",
    "write",
    "edit",
    "multiedit",
})

COMMAND_TOOLS = frozenset({
    "run_command",
    "bash",
    "send_command_input",
    "execute_command",
    "shell",
})

CODE_EXTENSIONS = frozenset({
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".sh",
    ".java",
    ".rs",
})

TARGET_PATH_KEYS = (
    "Path",
    "TargetFile",
    "AbsolutePath",
    "NotebookPath",
    "path",
    "file_path",
)

EXIT_NONZERO_RE = re.compile(
    r"(?:Command exited with code|exit(?:ed)?\s+(?:with\s+)?(?:status|code)|returncode\s*[:=])\s*([1-9]\d*)",
    re.IGNORECASE,
)
EXIT_ZERO_RE = re.compile(
    r"(?:Command exited with code|exit(?:ed)?\s+(?:with\s+)?(?:status|code)|returncode\s*[:=])\s*0\b",
    re.IGNORECASE,
)

CMD_FAILURE_PATTERNS = (
    ("Traceback", re.compile(r"Traceback \(most recent call last\):")),
    ("FAILED", re.compile(r"\bFAILED\b|\bFAIL:\s+\S+")),
    ("AssertionError", re.compile(r"\bAssertionError\b")),
    ("SyntaxError", re.compile(r"\bSyntaxError\b")),
    ("TestError", re.compile(r"\b(?:ModuleNotFoundError|ImportError|NameError|TypeError|ReferenceError)\b")),
)

STUB_PATTERNS = (
    ("NotImplementedError", re.compile(r"\bNotImplementedError\b")),
    ("TODO", re.compile(r"\bTODO\b")),
    ("FIXME", re.compile(r"\bFIXME\b")),
    ("TBD", re.compile(r"\bTBD\b")),
)

DEFERRED_CAVEAT_PATTERNS = (
    ("remaining files", re.compile(r"\bremaining\s+files\b", re.IGNORECASE)),
    ("not yet tested", re.compile(r"\bnot\s+yet\s+tested\b|\bhaven'?t\s+tested\b|\bnot\s+tested\s+yet\b", re.IGNORECASE)),
    ("skipped tests", re.compile(r"\bskipped\s+tests?\b|\btests?\s+(?:were|are)\s+skipped\b|\bdid\s+not\s+run\s+tests?\b", re.IGNORECASE)),
    ("partially implemented", re.compile(r"\bpartially\s+implemented\b|\bpartial\s+implementation\b", re.IGNORECASE)),
    ("left as a follow-up", re.compile(r"\bleft\s+(?:as|for)\s+(?:a\s+)?follow[- ]?up\b", re.IGNORECASE)),
    ("you will still need to", re.compile(r"\byou(?:'ll|\s+will)\s+still\s+need\s+to\b", re.IGNORECASE)),
    ("deferred_marker", re.compile(r"\bto" + r"do\s*:", re.IGNORECASE)),
)


def _decode_arg_value(val: Any) -> Any:
    if isinstance(val, str) and len(val) >= 2 and (
        val[0] in ('"', "[", "{") or val in ("true", "false", "null")
    ):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


def _decode_args(raw_args: Any) -> Dict[str, Any]:
    if not isinstance(raw_args, Mapping):
        return {}
    return {str(k): _decode_arg_value(v) for k, v in raw_args.items()}


def _flatten_payload(payload: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    out = dict(payload)
    nested = payload.get("stopHookArgs") or payload.get("stop_hook_args")
    if isinstance(nested, Mapping):
        merged = dict(nested)
        merged.update({k: v for k, v in payload.items() if k not in ("stopHookArgs", "stop_hook_args")})
        for key in ("terminationReason", "executionNum", "fullyIdle", "finalModelOutput", "transcriptPath"):
            if key not in payload and key in nested:
                merged[key] = nested[key]
        return merged
    return out


def load_transcript_steps(transcript_path: str) -> List[Dict[str, Any]]:
    """Loads JSONL transcript steps, preferring `transcript_full.jsonl` when co-located."""
    path_str = str(transcript_path or "").strip()
    if not path_str:
        return []
    if path_str.endswith("transcript.jsonl"):
        full_cand = os.path.join(os.path.dirname(path_str), "transcript_full.jsonl")
        if os.path.isfile(full_cand):
            path_str = full_cand
    if not os.path.isfile(path_str):
        return []
    steps: List[Dict[str, Any]] = []
    try:
        with open(path_str, "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    steps.append(entry)
    except OSError:
        return []
    return steps


def slice_current_turn(steps: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Returns steps belonging strictly to the active turn (after the last USER_INPUT)."""
    start = 0
    found_explicit = False
    for idx, entry in enumerate(steps):
        if entry.get("type") == "USER_INPUT" and entry.get("source") == "USER_EXPLICIT":
            start = idx + 1
            found_explicit = True
    if not found_explicit:
        for idx, entry in enumerate(steps):
            if entry.get("type") == "USER_INPUT":
                start = idx + 1
    return [dict(e) for e in steps[start:]]


def _extract_turn_texts(steps: Sequence[Mapping[str, Any]], payload: Mapping[str, Any]) -> Tuple[str, str]:
    user_text = ""
    for entry in steps:
        if entry.get("type") == "USER_INPUT" and entry.get("source") == "USER_EXPLICIT":
            user_text = str(entry.get("content") or "")
    if not user_text:
        for entry in steps:
            if entry.get("type") == "USER_INPUT":
                user_text = str(entry.get("content") or "")
    if not user_text:
        user_text = str(payload.get("lastUserInput") or payload.get("prompt") or "")

    turn = slice_current_turn(steps)
    final_reply = ""
    for entry in turn:
        if entry.get("type") in ("PLANNER_RESPONSE", "ASSISTANT_MESSAGE", "assistant") and entry.get("content"):
            final_reply = str(entry.get("content") or "")
    if not final_reply:
        final_reply = str(payload.get("finalModelOutput") or payload.get("lastAssistantMessage") or "")
    return user_text, final_reply


def should_skip_session_audit(
    payload: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Returns skip reason if turn is proactive_bg, subagent, critic/goldfish/judge, or non-normal termination."""
    env_map = env if env is not None else os.environ
    for key in ("AGY_PROACTIVE_BG", "PROACTIVE_BACKGROUND_TURN"):
        if str(env_map.get(key) or "").strip().lower() in ("1", "true", "yes"):
            return "proactive_bg_env"

    if payload.get("hideFromConversationList") is True or payload.get("isProactive") is True:
        return "proactive_hidden"
    if payload.get("isSubagent") is True or payload.get("parentConversationId"):
        return "subagent_payload"

    raw_tags: List[str] = []
    for k in ("tags", "conversationTags", "trajectoryTags"):
        val = payload.get(k)
        if isinstance(val, list):
            raw_tags.extend(str(x).strip().lower() for x in val)
    env_tags = str(env_map.get("ANTIGRAVITY_CONVERSATION_TAGS") or "")
    if env_tags:
        raw_tags.extend(t.strip().lower() for t in env_tags.split(",") if t.strip())
    if SKIP_TAGS & set(raw_tags):
        return "proactive_bg_tag"

    for k in ("agentName", "agentType", "subagentType", "role"):
        val = str(payload.get(k) or "").strip().lower()
        if val in SKIP_AGENTS or val.startswith("proactive_"):
            return f"skip_agent:{val}"

    term = str(payload.get("terminationReason") or payload.get("termination_reason") or "").strip().upper()
    if term in SKIP_TERMINATIONS:
        return f"non_normal_termination:{term}"

    # Check transcript prefix for subagent / hydrated envelopes or critic prompts
    head_text = "\n".join(str(e.get("content") or "") for e in steps[:4])
    if any(marker in head_text for marker in ("<hydrated_context>", "MAX_DEPTH=1", "<subagent_reminder>")):
        return "subagent_transcript_marker"

    return None


def _extract_target_path(args: Mapping[str, Any]) -> str:
    for key in TARGET_PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_edit_payload_text(args: Mapping[str, Any]) -> str:
    chunks: List[str] = []
    for key in ("Content", "CodeContent", "Replacement", "ReplacementContent", "new_string", "content", "replacement"):
        val = args.get(key)
        if isinstance(val, str) and val:
            chunks.append(val)
    for list_key in ("Edits", "ReplacementChunks", "edits"):
        items = args.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, Mapping):
                    for sub_k in ("Replacement", "ReplacementContent", "new_string", "replacement"):
                        sv = item.get(sub_k)
                        if isinstance(sv, str) and sv:
                            chunks.append(sv)
    return "\n".join(chunks)


def _detect_stubs_in_text(text: str) -> List[str]:
    if not text:
        return []
    found: List[str] = []
    for label, pat in STUB_PATTERNS:
        if pat.search(text):
            found.append(label)
    return found


def _inspect_command_outcome(text: str, explicit_exit: Any = None) -> Tuple[bool, bool, str]:
    """Returns `(failed, passed, signal_label)` for a command result."""
    if isinstance(explicit_exit, int) and not isinstance(explicit_exit, bool):
        if explicit_exit != 0:
            return True, False, f"exit={explicit_exit}"
        for label, pat in CMD_FAILURE_PATTERNS:
            if pat.search(text):
                return True, False, label
        return False, True, "exit=0"

    m_nz = EXIT_NONZERO_RE.search(text)
    if m_nz:
        return True, False, f"exit={m_nz.group(1)}"

    for label, pat in CMD_FAILURE_PATTERNS:
        if pat.search(text):
            return True, False, label

    if EXIT_ZERO_RE.search(text):
        return False, True, "exit=0"

    # Non-empty clean output with no error markers counts as passing
    if text.strip():
        return False, True, "clean_output"
    return False, False, ""


def _build_suggested_prompt(title: str, gaps: Sequence[str], edited_files: Sequence[str]) -> str:
    gap_lines = "; ".join(g.rstrip(".") for g in gaps[:4])
    files_hint = ""
    if edited_files:
        short_files = ", ".join(os.path.basename(f) for f in edited_files[:4])
        files_hint = f" (touched: {short_files})"
    return (
        f"Before closing \"{title}\"{files_hint}, resolve these remaining gaps from the last turn: "
        f"{gap_lines}. Run verification and confirm everything passes."
    )


def _derive_title(payload: Mapping[str, Any], user_text: str, conv_id: str) -> str:
    for key in ("title", "conversationTitle", "summary"):
        val = str(payload.get(key) or "").strip()
        if val:
            return val[:100]
    cleaned = re.sub(r"\s+", " ", str(user_text or "")).strip()
    if cleaned:
        return cleaned[:90]
    return f"Session {conv_id[:8]}" if conv_id else "Antigravity Session"


def audit_turn_completeness(
    payload: Mapping[str, Any],
    steps: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    client: Optional[PublicDecisionClient] = None,
    env: Optional[Mapping[str, str]] = None,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Audits a turn's transcript and final reply for the 4 task-incompleteness classes."""
    flat = _flatten_payload(payload)
    transcript_path = str(flat.get("transcriptPath") or flat.get("transcript_path") or "").strip()
    loaded_steps = list(steps) if steps is not None else load_transcript_steps(transcript_path)

    skip_reason = should_skip_session_audit(flat, loaded_steps, env=env)
    if skip_reason:
        return {"skipped": True, "skipReason": skip_reason, "complete": True, "gaps": []}

    conv_id = str(
        flat.get("conversationId")
        or flat.get("rootConversationId")
        or flat.get("session_id")
        or ""
    ).strip()
    if not conv_id and not loaded_steps and not flat.get("finalModelOutput"):
        return {"skipped": True, "skipReason": "empty_payload", "complete": True, "gaps": []}

    turn = slice_current_turn(loaded_steps)
    user_text, final_reply = _extract_turn_texts(loaded_steps, flat)
    title = _derive_title(flat, user_text, conv_id)

    edited_files: List[str] = []
    edited_code_files: List[str] = []
    last_code_edit_seq = -1
    last_cmd_seq = -1

    # Track command sequence and failure resolution
    pending_cmd_name = ""
    pending_cmd_seq = -1
    last_failed_cmd: Optional[Tuple[int, str, str]] = None
    last_passed_cmd_seq = -1

    # Track stubs introduced in tool args or exact edited files
    stub_hits: Dict[str, List[str]] = {}

    seq = 0
    for entry in turn:
        etype = str(entry.get("type") or "")
        # 1. Inspect tool calls in this step
        for tc in entry.get("tool_calls") or []:
            if not isinstance(tc, Mapping):
                continue
            seq += 1
            tname = str(tc.get("name") or "").strip()
            tlow = tname.lower()
            targs = _decode_args(tc.get("args") or tc.get("arguments") or tc.get("input"))

            if tlow in FILE_MUTATING_TOOLS:
                target = _extract_target_path(targs)
                if target:
                    if target not in edited_files:
                        edited_files.append(target)
                    ext = os.path.splitext(target)[1].lower()
                    if ext in CODE_EXTENSIONS:
                        if target not in edited_code_files:
                            edited_code_files.append(target)
                        last_code_edit_seq = seq
                arg_text = _extract_edit_payload_text(targs)
                arg_stubs = _detect_stubs_in_text(arg_text)
                if arg_stubs:
                    label_path = target or tname
                    stub_hits.setdefault(label_path, [])
                    for st in arg_stubs:
                        if st not in stub_hits[label_path]:
                            stub_hits[label_path].append(st)

            elif tlow in COMMAND_TOOLS:
                cmd_str = str(targs.get("CommandLine") or targs.get("command") or targs.get("Input") or "").strip()
                last_cmd_seq = seq
                pending_cmd_name = cmd_str[:72] or tname
                pending_cmd_seq = seq
                # Inline tool result embedded directly on tool_call dict (some harness formats)
                inline_out = tc.get("result") or tc.get("output") or ""
                inline_exit = tc.get("exitCode") if "exitCode" in tc else tc.get("exit_code")
                if inline_out or inline_exit is not None:
                    failed, passed, sig = _inspect_command_outcome(str(inline_out), inline_exit)
                    if failed:
                        last_failed_cmd = (seq, pending_cmd_name, sig)
                    elif passed:
                        last_passed_cmd_seq = seq
                    pending_cmd_seq = -1

        # 2. Inspect tool result / output steps
        if etype in ("TOOL_RESULT", "GENERIC", "SYSTEM_MESSAGE", "EPHEMERAL_MESSAGE", "COMMAND_OUTPUT", "tool") or (
            entry.get("tool_results") or "exitCode" in entry or "exit_code" in entry
        ):
            res_texts: List[Tuple[str, Any]] = []
            if entry.get("content") is not None:
                ex = entry.get("exitCode") if "exitCode" in entry else entry.get("exit_code")
                res_texts.append((str(entry.get("content") or ""), ex))
            if entry.get("output") is not None:
                ex = entry.get("exitCode") if "exitCode" in entry else entry.get("exit_code")
                res_texts.append((str(entry.get("output") or ""), ex))
            for tr in entry.get("tool_results") or []:
                if isinstance(tr, Mapping):
                    ex = tr.get("exitCode") if "exitCode" in tr else tr.get("exit_code")
                    txt = str(tr.get("content") or tr.get("output") or tr.get("result") or "")
                    res_texts.append((txt, ex))
            for txt, ex in res_texts:
                if pending_cmd_seq > 0 or ex is not None or EXIT_NONZERO_RE.search(txt) or EXIT_ZERO_RE.search(txt):
                    failed, passed, sig = _inspect_command_outcome(txt, ex)
                    cur_seq = pending_cmd_seq if pending_cmd_seq > 0 else (seq + 1)
                    if failed:
                        last_failed_cmd = (cur_seq, pending_cmd_name or "command", sig)
                    elif passed:
                        last_passed_cmd_seq = cur_seq
                    pending_cmd_seq = -1

    # Bounded read-only disk inspection of exact edited files (<= 5 files, <= 64 KB each, never repo walk)
    checked_disk = 0
    for fpath in edited_files:
        if checked_disk >= MAX_DISK_STUB_FILES:
            break
        if fpath in stub_hits:
            continue
        expanded = os.path.expanduser(fpath)
        if not os.path.isabs(expanded) or not os.path.isfile(expanded):
            continue
        checked_disk += 1
        try:
            with open(expanded, "rb") as fh:
                raw_bytes = fh.read(MAX_DISK_STUB_BYTES)
            text_chunk = raw_bytes.decode("utf-8", errors="ignore")
            disk_stubs = _detect_stubs_in_text(text_chunk)
            if disk_stubs:
                stub_hits[fpath] = disk_stubs
        except OSError:
            continue

    gaps: List[str] = []
    gap_kinds: List[str] = []

    # (a) Unresolved failing command/test
    if last_failed_cmd is not None and last_passed_cmd_seq <= last_failed_cmd[0]:
        _, cmd_label, sig = last_failed_cmd
        gaps.append(f"Unresolved failing command `{cmd_label}` ({sig}) with no subsequent passing run.")
        gap_kinds.append("failing_command")

    # (b) Unverified code edits
    if edited_code_files and last_cmd_seq < last_code_edit_seq:
        names = ", ".join(os.path.basename(p) for p in edited_code_files[:4])
        gaps.append(f"Unverified code edits ({names}): no test or verification command ran after the last edit.")
        gap_kinds.append("unverified_code_edits")

    # (c) Unresolved stubs
    if stub_hits:
        parts = [f"{os.path.basename(fp)} ({'/'.join(tags)})" for fp, tags in list(stub_hits.items())[:4]]
        gaps.append(f"Unresolved stubs introduced in edited files: {', '.join(parts)}.")
        gap_kinds.append("unresolved_stubs")

    # (d) Deferred / incomplete caveats in final assistant reply
    matched_caveats: List[str] = []
    for label, pat in DEFERRED_CAVEAT_PATTERNS:
        if pat.search(final_reply):
            matched_caveats.append(label)
    if matched_caveats:
        quoted = ", ".join(f'"{c}"' for c in matched_caveats[:3])
        gaps.append(f"Final reply signals deferred/incomplete work ({quoted}).")
        gap_kinds.append("deferred_caveat")

    audit_source = "deterministic"
    decision_prob: Optional[float] = None
    active_client = client if client is not None else get_shared_decision_client(env=env)
    if active_client is not None and active_client.is_enabled():
        ctx = (
            f"User request: {user_text[:400]}\n"
            f"Edited files: {', '.join(os.path.basename(f) for f in edited_files[:6]) or '(none)'}\n"
            f"Deterministic gaps: {'; '.join(gaps) or '(none)'}\n"
            f"Final assistant reply: {final_reply[:800]}"
        )
        dres = active_client.decide(
            ctx,
            [
                DecisionQuestion(
                    qid="task_incomplete",
                    qtype="noul",
                    instructions=(
                        "Did the assistant finish the user's task with unresolved gaps, missing tests, "
                        "deferred follow-up steps, or failing commands that require prompting the session to finish?"
                    ),
                )
            ],
        )
        if dres.ok:
            ans = dres.get("task_incomplete")
            if ans is not None and ans.probability is not None:
                decision_prob = round(ans.probability, 4)
                audit_source = f"decision_api:{dres.source}"
                if ans.probability >= 0.70 and not gaps:
                    gaps.append(
                        f"Semantic audit flagged potentially unfinished task (p={ans.probability:.2f})."
                    )
                    gap_kinds.append("decision_api_incomplete")

    complete = len(gaps) == 0
    ts_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    record: Dict[str, Any] = {
        "conversationId": conv_id or f"unknown-{ts_ms}",
        "title": title,
        "complete": complete,
        "gaps": gaps,
        "gapKinds": gap_kinds,
        "editedFiles": edited_files[:10],
        "suggestedPrompt": "" if complete else _build_suggested_prompt(title, gaps, edited_files),
        "timestampMs": ts_ms,
        "auditSource": audit_source,
    }
    if decision_prob is not None:
        record["decisionProbability"] = decision_prob
    return {"skipped": False, "record": record, "complete": complete, "gaps": gaps}


def append_session_audit_record(
    record: Mapping[str, Any],
    env: Optional[Mapping[str, str]] = None,
) -> pathlib.Path:
    """Atomically appends one audit JSONL line under `${PLUGIN_DATA}/proactive/session_audits.jsonl`."""
    pdir = resolve_proactive_data_dir(ensure_dir=True, env=env)
    audit_path = pdir / "session_audits.jsonl"
    line = json.dumps(dict(record), separators=(",", ":")) + "\n"

    try:
        with open(audit_path, "a+", encoding="utf-8") as fh:
            if fcntl is not None:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                except OSError:
                    pass
            try:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
                if fh.tell() > MAX_AUDIT_LOG_BYTES:
                    fh.seek(0)
                    lines = fh.readlines()[-MAX_AUDIT_LOG_LINES:]
                    tmp = pdir / f".session_audits.{os.getpid()}.{int(time.time() * 1000)}.tmp"
                    tmp.write_text("".join(lines), encoding="utf-8")
                    os.replace(tmp, audit_path)
            finally:
                if fcntl is not None:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
    except OSError:
        pass
    return audit_path


def _is_claude_payload(payload: Mapping[str, Any]) -> bool:
    return bool(payload.get("session_id") or payload.get("hook_event_name"))


def format_stop_output(payload: Mapping[str, Any], audit_summary: str = "") -> Dict[str, Any]:
    """Always emits non-blocking allow decision in strict Antigravity protojson or Claude Code format."""
    if _is_claude_payload(payload):
        out: Dict[str, Any] = {
            "decision": "allow",
            "hookSpecificOutput": {"hookEventName": "Stop"},
        }
        if audit_summary:
            out["audit"] = audit_summary
        return out
    return {"decision": "allow"}


def handle_stop_payload(
    payload: Mapping[str, Any],
    *,
    client: Optional[PublicDecisionClient] = None,
    env: Optional[Mapping[str, str]] = None,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Runs completeness audit, persists JSONL record when applicable, and always returns allow."""
    summary = "skipped"
    try:
        res = audit_turn_completeness(payload, client=client, env=env, now_ms=now_ms)
        if not res.get("skipped") and isinstance(res.get("record"), dict):
            append_session_audit_record(res["record"], env=env)
            summary = "complete" if res["complete"] else f"incomplete:{len(res['gaps'])}"
        else:
            summary = f"skipped:{res.get('skipReason', 'unknown')}"
    except Exception as exc:
        summary = f"auditor_error:{type(exc).__name__}"
    return format_stop_output(payload, audit_summary=summary)


def _write_temp_transcript(path: pathlib.Path, steps: Sequence[Mapping[str, Any]]) -> str:
    path.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    return str(path)


def run_self_test() -> Dict[str, Any]:
    """Verifies all 4 incompleteness classes, skip guards, complete auto-retire write, and allow output."""
    with tempfile.TemporaryDirectory(prefix="agy_session_auditor_test_") as tmp:
        tmp_dir = pathlib.Path(tmp)
        env = {"PLUGIN_DATA": str(tmp_dir), "AGY_DECISION_MODE": "off"}

        # (a) Unresolved failing command
        t_fail = _write_temp_transcript(tmp_dir / "t_fail.jsonl", [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix payment parser tests"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_pay.py"}}]},
            {"type": "TOOL_RESULT", "content": "Command exited with code 1\nFAILED test_pay.py - AssertionError"},
            {"type": "PLANNER_RESPONSE", "content": "Updated parser."},
        ])
        r_fail = audit_turn_completeness({"conversationId": "c-fail", "transcriptPath": t_fail}, env=env)

        # (b) Unverified code edit + (c) Unresolved stub
        sample_py = tmp_dir / "handler.py"
        stub_marker = "TO" + "DO"
        sample_code = f"def handle():\n    # {stub_marker}: wire retries\n    raise NotImplementedError()\n"
        sample_py.write_text(sample_code, encoding="utf-8")
        t_edit = _write_temp_transcript(tmp_dir / "t_edit.jsonl", [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Implement retry handler"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "write_file", "args": {"Path": str(sample_py), "Content": sample_code}}]},
            {"type": "PLANNER_RESPONSE", "content": "Wrote handler."},
        ])
        r_edit = audit_turn_completeness({"conversationId": "c-edit", "transcriptPath": t_edit}, env=env)

        # (d) Deferred caveat in final assistant reply
        t_def = _write_temp_transcript(tmp_dir / "t_def.jsonl", [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Migrate all endpoints"},
            {"type": "PLANNER_RESPONSE", "content": "Migrated endpoint A; remaining files are left as a follow-up and not yet tested."},
        ])
        r_def = audit_turn_completeness({"conversationId": "c-def", "transcriptPath": t_def}, env=env)

        # Clean complete turn -> complete: true & persists resolution
        t_ok = _write_temp_transcript(tmp_dir / "t_ok.jsonl", [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Fix payment parser tests"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "edit_file", "args": {"Path": str(tmp_dir / "clean.py"), "Replacement": "def ok():\n    return True\n"}}]},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_pay.py"}}]},
            {"type": "TOOL_RESULT", "content": "Command exited with code 0\n5 passed in 0.12s"},
            {"type": "PLANNER_RESPONSE", "content": "Fixed parser and verified all 5 tests pass."},
        ])
        out_inc = handle_stop_payload({"conversationId": "c-lifecycle", "transcriptPath": t_fail}, env=env, now_ms=1000)
        out_ok = handle_stop_payload({"conversationId": "c-lifecycle", "transcriptPath": t_ok}, env=env, now_ms=2000)

        # Skip proactive_bg, subagent, canceled
        r_bg = audit_turn_completeness({"conversationId": "c-bg", "tags": ["proactive_bg"], "transcriptPath": t_fail}, env=env)
        r_cancel = audit_turn_completeness({"conversationId": "c-cancel", "terminationReason": "USER_CANCELED", "transcriptPath": t_fail}, env=env)

        audit_lines = [
            json.loads(ln)
            for ln in (tmp_dir / "proactive" / "session_audits.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]

        checks = {
            "detects_failing_command": not r_fail["complete"] and "failing_command" in r_fail["record"]["gapKinds"],
            "detects_unverified_code_edit": not r_edit["complete"] and "unverified_code_edits" in r_edit["record"]["gapKinds"],
            "detects_unresolved_stubs": "unresolved_stubs" in r_edit["record"]["gapKinds"],
            "detects_deferred_caveat": not r_def["complete"] and "deferred_caveat" in r_def["record"]["gapKinds"],
            "always_emits_allow": out_inc == {"decision": "allow"} and out_ok == {"decision": "allow"},
            "persists_incomplete_then_complete": len(audit_lines) == 2 and audit_lines[0]["complete"] is False and audit_lines[1]["complete"] is True,
            "skips_proactive_bg": r_bg["skipped"] is True,
            "skips_user_canceled": r_cancel["skipped"] is True,
        }
        return {"verdict": "PASS" if all(checks.values()) else "FAIL", "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description="Proactive Session Task-Completeness Stop Auditor")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    args = parser.parse_args()

    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "PASS" else 1

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except ValueError:
        payload = {}

    out = handle_stop_payload(payload)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
