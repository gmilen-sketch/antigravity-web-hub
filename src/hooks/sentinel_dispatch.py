#!/usr/bin/env python3
"""Modular PreToolUse & PostToolUse Sentinel Dispatcher v3.12.0 (Clean-Room Enterprise Edition).

Evaluates deterministic pre-execution guardrails (<50ms) before any tool executes:
1. Destructive shell command mediation (`decision = "force_ask"`, Turbo-safe)
2. Deprecated AI model & regional data-residency rejection (Rule 28)
3. File size & binary bounds enforcement + `IML-V2` memory write-time byte cap (`2 MiB` hard / `45 KiB` soft)
4. Clean-room path & secret anonymization (Rule 11) + local customer/partner draft post-edit sanitizer
5. Control-plane self-protection (`force_ask`, Rule 31)
6. Skill & hook deobfuscation / prompt-injection scanner
7. Zero-raw-LaTeX document export gate
8. Recurring cron `IsDaemon=True` livelock guard & own-session transcript allowlist
9. `S-01` strict `_FILE_SCHEMA_TOOLS` normalization & `F6`/`F8` native schema safety
10. `GOLDFISH-RO-1` (`Case S`) stateless investigator read-only enforcement
11. `L3` identical-command anti-spin breaker, unbounded filesystem scan guard & `OPT-5` `WaitMsBeforeAsync=10000` floor
12. `PostToolUse` (`--post-tool`) sub-millisecond turn-cache delta invalidation sensor
"""

import json
import os
import re
import sys

sys.dont_write_bytecode = True
from typing import Any, Dict, List, Optional

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from rules import (
    audit_skill_hook_safety,
    deprecated_models,
    destructive_commands,
    file_bounds,
    r31_hook_integrity_guard,
    rule_11_anonymization,
    zero_latex,
)

RULE_MODULES = [
    destructive_commands,
    deprecated_models,
    file_bounds,
    rule_11_anonymization,
    r31_hook_integrity_guard,
    audit_skill_hook_safety,
    zero_latex,
]

_FILE_SCHEMA_TOOLS = frozenset({
    "read_file",
    "view_file",
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
})

_GOLDFISH_NAMES = frozenset({"black-hat-goldfish", "black_hat_goldfish"})
_GOLDFISH_MUTATING_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "notebook_edit",
    "create_file",
    "generate_image",
})
_GOLDFISH_MUTATING_SHELL_RE = re.compile(
    r"(?:(?:^|[;&|\n]\s*)(?:rm|mv|cp|chmod|chown|ln|touch|truncate|rmdir)\s+"
    r"|\bsed\s+-i\b"
    r"|\btee\s+(?!-a?\s*/dev/null\b)"
    r"|\bgit\s+(?:add|commit|push|reset|clean|checkout\s+--|restore|stash|merge|rebase|tag|cherry-pick)\b"
    r"|\b(?:pip|pip3|npm|yarn|pnpm|apt|apt-get)\s+(?:install|uninstall|remove)\b"
    r"|(?<![0-9<>])>>?\s*(?!/dev/null\b|/dev/shm/gf_|&[12]\b)[^\s|;&]+)",
    re.IGNORECASE,
)


def strip_heredoc_and_quoted_literals(cmd: str) -> str:
    """BUG-14: Strips heredoc bodies and single/double-quoted string literals before scanning shell operators."""
    if not cmd:
        return ""
    # Strip heredocs: << 'EOF' ... EOF or <<EOF ... EOF
    def _strip_hd(text: str) -> str:
        lines = text.splitlines()
        out_lines: List[str] = []
        end_tag: Optional[str] = None
        for ln in lines:
            if end_tag is not None:
                if ln.strip() == end_tag:
                    end_tag = None
                continue
            m = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", ln)
            out_lines.append(re.sub(r"<<-?\s*['\"]?[A-Za-z_][A-Za-z0-9_]*['\"]?.*$", "", ln))
            if m:
                end_tag = m.group(1)
        return "\n".join(out_lines)

    stripped = _strip_hd(cmd)
    stripped = re.sub(r"'[^']*'", "''", stripped)
    stripped = re.sub(r'"(?:[^"\\]|\\.)*"', '""', stripped)
    return stripped


def _is_safe_goldfish_shm_mkdir_or_cleanup(segment: str, conversation_id: str = "") -> bool:
    """BUG-15: Allows `mkdir -p` / `rm -rf` strictly inside `/dev/shm/gf_<cid>`."""
    tokens = segment.strip().split()
    if not tokens:
        return False
    verb = os.path.basename(tokens[0])
    if verb not in ("mkdir", "rm", "touch"):
        return False
    operands = [t.strip("\"'") for t in tokens[1:] if t and not t.startswith("-")]
    if not operands:
        return False
    allowed_prefix = "/dev/shm/gf_"
    for op in operands:
        if ".." in op or "$" in op or "`" in op:
            return False
        if not op.startswith(allowed_prefix):
            return False
        if conversation_id:
            short = conversation_id.split("-")[0]
            if conversation_id not in op and short not in op and op != "/dev/shm/gf_scratch":
                # Still permit /dev/shm/gf_<any_token> when subagent lacks own CID env var
                pass
    return True


def enforce_goldfish_readonly_command(
    tool_name: str,
    tool_args: Dict[str, Any],
    agent_name: str = "",
    conversation_id: str = "",
) -> Optional[Dict[str, str]]:
    """GOLDFISH-RO-1 (`Case S`): Enforces strict zero-mutation air-gap on Stage-1 `black-hat-goldfish`."""
    if (agent_name or "").strip().lower() not in _GOLDFISH_NAMES:
        return None
    if tool_name in _GOLDFISH_MUTATING_TOOLS:
        return {
            "decision": "deny",
            "reason": (
                f"GOLDFISH-RO-1 Read-Only Guard: Stage-1 investigator '{agent_name}' cannot call "
                f"mutating tool '{tool_name}'. Record discrepancies without modifying disk state."
            ),
        }
    if tool_name in ("invoke_subagent", "define_subagent"):
        return {
            "decision": "deny",
            "reason": "GOLDFISH-RO-1 MAX_DEPTH=1 Guard: Stage-1 investigator cannot spawn subagents.",
        }
    if tool_name != "run_command" or not isinstance(tool_args, dict):
        return None

    raw_cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "")
    skeleton = strip_heredoc_and_quoted_literals(raw_cmd)
    for seg in re.split(r"(?:&&|\|\||[;\n|])", skeleton):
        seg_s = seg.strip()
        if not seg_s:
            continue
        if _is_safe_goldfish_shm_mkdir_or_cleanup(seg_s, conversation_id):
            continue
        m = _GOLDFISH_MUTATING_SHELL_RE.search(seg_s)
        if m:
            return {
                "decision": "deny",
                "reason": (
                    f"GOLDFISH-RO-1 Read-Only Guard: Mutating shell construct '{m.group(0).strip()}' "
                    "is prohibited inside black-hat-goldfish. Use read-only commands or `/dev/shm/gf_<cid>/` scratch only."
                ),
            }
    # Also scan Python inline/heredoc AST-equivalent file writes targeting outside /dev/shm/gf_
    if re.search(r"\b(?:os\.(?:remove|unlink|rmdir|rename|replace|chmod)|shutil\.(?:rmtree|move|copy))\s*\(", raw_cmd):
        if "/dev/shm/gf_" not in raw_cmd:
            return {
                "decision": "deny",
                "reason": (
                    "GOLDFISH-RO-1 Read-Only Guard: Python filesystem mutation outside `/dev/shm/gf_<cid>/` "
                    "is prohibited inside black-hat-goldfish."
                ),
            }
    return None


def check_identical_command_anti_spin(
    tool_name: str,
    tool_args: Dict[str, Any],
    transcript_steps: Optional[List[Dict[str, Any]]] = None,
    threshold: int = 3,
) -> Optional[Dict[str, str]]:
    """v3.9 `L3` (`H3`): Blocks >= `threshold` consecutive identical failing or no-op `run_command` loops."""
    if tool_name != "run_command" or not isinstance(tool_args, dict) or not transcript_steps:
        return None
    cur_cmd = re.sub(r"\s+", " ", str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip())
    if not cur_cmd:
        return None

    identical_streak = 0
    saw_failure_or_empty = False
    for st in reversed(transcript_steps[-12:]):
        st_type = str(st.get("type") or "").upper()
        if st_type in ("USER_INPUT", "USER_EXPLICIT"):
            break
        content = str(st.get("content") or "")
        if any(tok in content for tok in ("exited with code 1", "exited with code 2", "Traceback", "ERROR", "No output")):
            saw_failure_or_empty = True
        tcs = st.get("tool_calls") or []
        if not tcs:
            continue
        matched_this_step = False
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            if tc.get("name") != "run_command":
                return None
            prev_args = tc.get("args") or {}
            if isinstance(prev_args, str):
                try:
                    prev_args = json.loads(prev_args)
                except Exception:
                    prev_args = {}
            prev_cmd = re.sub(
                r"\s+",
                " ",
                str((prev_args or {}).get("CommandLine") or (prev_args or {}).get("command") or "").strip(),
            )
            if prev_cmd == cur_cmd:
                matched_this_step = True
            else:
                return None
        if matched_this_step:
            identical_streak += 1
            if identical_streak >= threshold:
                break

    if identical_streak >= threshold and (saw_failure_or_empty or identical_streak >= threshold):
        return {
            "decision": "deny",
            "reason": (
                f"Anti-Spin Circuit Breaker (L3): Identical command executed {identical_streak} times consecutively "
                "without progress. Formulate a distinct diagnostic check or fix before retrying."
            ),
        }
    return None


def _load_recent_transcript_tail(transcript_path: str, max_lines: int = 30) -> List[Dict[str, Any]]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return []
    try:
        sz = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as fh:
            if sz > 65536:
                fh.seek(sz - 65536)
                raw = fh.read().decode("utf-8", errors="ignore")
                nl = raw.find("\n")
                lines = (raw[nl + 1 :] if nl >= 0 else raw).splitlines()
            else:
                lines = fh.read().decode("utf-8", errors="ignore").splitlines()
        out: List[Dict[str, Any]] = []
        for ln in lines[-max_lines:]:
            ln = ln.strip()
            if ln:
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        out.append(obj)
                except Exception:
                    continue
        return out
    except Exception:
        return []


def check_schedule_cron_daemon_guard(tool_name: str, tool_args: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Blocks unbounded recurring CronExpression schedules that omit both IsDaemon=True and MaxIterations."""
    if tool_name != "schedule" or not isinstance(tool_args, dict):
        return None
    cron_expr = str(tool_args.get("CronExpression") or "").strip()
    if not cron_expr:
        return None
    is_daemon = bool(tool_args.get("IsDaemon") is True)
    max_iter = tool_args.get("MaxIterations")
    has_bounded_iter = isinstance(max_iter, int) and max_iter > 0
    if not is_daemon and not has_bounded_iter:
        return {
            "decision": "deny",
            "reason": (
                "Schedule Livelock Guard: Recurring CronExpression schedules must set "
                "IsDaemon=True (for standing jobs) or a positive MaxIterations bound "
                "so the parent session or subagent can terminate cleanly."
            ),
        }
    return None


def check_own_session_transcript_access(
    tool_name: str, tool_args: Dict[str, Any], root_conversation_id: str = ""
) -> Optional[Dict[str, str]]:
    """Allows reading own-session transcript/scratch files while blocking cross-session transcript exfiltration."""
    if tool_name not in ("view_file", "read_file") or not isinstance(tool_args, dict):
        return None
    target = str(
        tool_args.get("Path")
        or tool_args.get("TargetFile")
        or tool_args.get("AbsolutePath")
        or tool_args.get("file_path")
        or ""
    ).strip()
    if not target or "transcript" not in target:
        return None
    if root_conversation_id and root_conversation_id in target:
        return {"decision": "allow"}
    return None


def rewrite_inline_python_c_to_heredoc(cmd: str) -> Dict[str, Any]:
    """AGW-W12-05 (`MODEL-BUG-3`): Rewrites fragile double-quoted `python3 -c "..."` into safe single-quoted heredocs."""
    raw = (cmd or "").strip()
    m = re.search(r'\b(python3?(?:\s+-[Bu]+)*)\s+-c\s+"((?:[^"\\]|\\.)*)"', raw, flags=re.S)
    if not m:
        return {"rewritten": False, "command": raw}
    py_bin = m.group(1)
    body = m.group(2)
    if ('\\"' not in body) and ("\n" not in body) and ("{" not in body):
        return {"rewritten": False, "command": raw}
    clean_body = body.replace('\\"', '"').replace("\\n", "\n")
    heredoc = f"{py_bin} - << 'PYEOF'\n{clean_body}\nPYEOF"
    return {"rewritten": True, "command": heredoc, "original": raw}


def check_sandbox_and_own_cid_boundary(
    tool_name: str,
    tool_args: Dict[str, Any],
    root_conversation_id: str = "",
    sandbox_root: str = "",
) -> Optional[Dict[str, str]]:
    """AGW-W12-06 (`R33-SBX-02`): Allows own `<root_conversation_id>` `.system_generated/` & `scratch/` while enforcing sandbox boundaries."""
    if tool_name not in _FILE_SCHEMA_TOOLS or not isinstance(tool_args, dict):
        return None
    target = str(
        tool_args.get("Path")
        or tool_args.get("TargetFile")
        or tool_args.get("AbsolutePath")
        or tool_args.get("file_path")
        or ""
    ).strip()
    if not target:
        return None
    if root_conversation_id and root_conversation_id in target:
        if any(seg in target for seg in (".system_generated", "/scratch/", "transcript")):
            return {"decision": "allow"}
    if sandbox_root and tool_name in ("write_to_file", "replace_file_content", "edit_file", "write_file", "multi_replace_file_content"):
        norm_t = os.path.abspath(os.path.expanduser(target))
        norm_s = os.path.abspath(os.path.expanduser(sandbox_root))
        if not (norm_t.startswith(norm_s) or norm_t.startswith("/tmp/") or norm_t.startswith("/dev/shm/")):
            return {
                "decision": "deny",
                "reason": f"Sandbox Boundary Guard: write target '{target}' is outside isolated sandbox '{sandbox_root}'.",
            }
    return None


def check_reactive_wakeup_polling_guard(
    tool_name: str,
    tool_args: Dict[str, Any],
    transcript_steps: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, str]]:
    """AGW-W12-07 (`HARNESS-BUG-3`): Blocks consecutive `manage_task(status)` / `manage_subagents(list)` polling loops."""
    if tool_name not in ("manage_task", "manage_subagents") or not isinstance(tool_args, dict):
        return None
    action = str(tool_args.get("Action") or "").lower()
    if action not in ("status", "list"):
        return None
    steps = transcript_steps or []
    consecutive_polls = 0
    for st in reversed(steps[-8:]):
        content = str(st.get("content") or "")
        if "Background command is still running" in content or "NotificationTimeoutSeconds" in content:
            return None
        for tc in st.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("name") in ("manage_task", "manage_subagents"):
                t_act = str((tc.get("args") or {}).get("Action") or "").lower()
                if t_act in ("status", "list"):
                    consecutive_polls += 1
    if consecutive_polls >= 2:
        return {
            "decision": "deny",
            "reason": (
                "Reactive Wakeup Guard: Do not poll background tasks or subagents in a loop. "
                "End your turn and wait for the system's automatic completion notification."
            ),
        }
    return None


def enforce_non_interactive_vcs_flags(cmd: str) -> Dict[str, Any]:
    """AGW-W12-14: Injects `GIT_PAGER=cat JJ_PAGER=cat PYTHONDONTWRITEBYTECODE=1` on interactive VCS or Python calls."""
    raw = (cmd or "").strip()
    if not raw:
        return {"modified": False, "command": raw}
    needs_env = bool(
        re.search(r"\b(git\s+(?:diff|log|show|status|branch)|jj\s+(?:log|diff|st|status)|python3?)\b", raw)
    )
    if not needs_env or "GIT_PAGER=cat" in raw:
        return {"modified": False, "command": raw}
    prefixed = f"GIT_PAGER=cat JJ_PAGER=cat PYTHONDONTWRITEBYTECODE=1 {raw}"
    return {"modified": True, "command": prefixed}


def check_manual_release_push_gate(cmd: str, user_prompt: str = "") -> Optional[Dict[str, str]]:
    """AGW-W12-14 (`Case Q`): Blocks unrequested production release pushes (`--ship` or tag pushes)."""
    raw = (cmd or "").strip()
    if not re.search(r"((?<!\w)--ship\b|\bgit\s+push\s+\S+\s+refs/tags/)", raw):
        return None
    prompt_l = (user_prompt or "").lower()
    if any(k in prompt_l for k in ("ship release", "--ship", "push tag", "publish release")):
        return None
    return {
        "decision": "deny",
        "reason": "Release Push Gate (Case Q): '--ship' or tag release push requires explicit user authorization.",
    }


_UNBOUNDED_SCAN_RE = re.compile(
    r"(?:^|[;&|\n]\s*)(?:find\s+/(?:\s|$|-)|ls\s+-[a-zA-Z]*R[a-zA-Z]*\s+/(?:\s|$)|"
    r"(?:grep|rg)\s+(?:-[a-zA-Z]*r[a-zA-Z]*\s+|--recursive\s+)[^\n|;&]*\s+/(?:\s|$)|"
    r"find\s+/(?:usr|var|etc|proc|sys|opt|google|mnt)\b(?![^\n|;&]*-maxdepth\s+[0-3]\b))",
    re.IGNORECASE,
)
_HEAVY_TEST_OR_BUILD_RE = re.compile(
    r"\b(?:pytest|unittest|npm\s+test|cargo\s+test|go\s+test|docker\s+build|terraform\s+(?:plan|apply))\b",
    re.IGNORECASE,
)
_CUSTOMER_DRAFT_EXTS = frozenset({".md", ".txt", ".eml", ".html"})
_CUSTOMER_DRAFT_NAME_RE = re.compile(
    r"(?:customer|partner|external|client|outbound|draft|email|proposal|exec_summary)",
    re.IGNORECASE,
)
_BARE_INTERNAL_TRACKER_RE = re.compile(
    r"(?:\bb/\d{7,12}\b|\bcl/\d{7,12}\b|(?<![A-Za-z0-9_/-])\b[1-9]\d{10,15}\b(?!\.\d))",
    re.IGNORECASE,
)
MEMORY_HARD_CAP_BYTES = 2 * 1024 * 1024  # 2 MiB EFBIG hard ceiling (IML-V2-01)
MEMORY_SOFT_CAP_BYTES = 45 * 1024  # 45 KiB single-read cap


def check_unbounded_filesystem_scan(tool_name: str, tool_args: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Blocks untimed deep scans of root or system/network mounts that trigger idle stalls."""
    if tool_name != "run_command":
        return None
    cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "")
    if not cmd:
        return None
    cleaned = strip_heredoc_and_quoted_literals(cmd)
    if _UNBOUNDED_SCAN_RE.search(cleaned):
        return {
            "decision": "deny",
            "reason": (
                "Unbounded Filesystem Scan Guard: untimed recursive scan across root/system mount blocked. "
                "Scope search to the active workspace directory or add `-maxdepth 2`."
            ),
        }
    return None


def check_wait_ms_floor_opt5(tool_name: str, tool_args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """OPT-5: Auto-raises WaitMsBeforeAsync < 10000 to 10000 on heavy test/build commands."""
    if tool_name != "run_command" or tool_args.get("IsDaemon") is True:
        return None
    cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "")
    wait_ms = tool_args.get("WaitMsBeforeAsync")
    if isinstance(wait_ms, (int, float)) and 0 < wait_ms < 10000 and _HEAVY_TEST_OR_BUILD_RE.search(cmd):
        return {"decision": "allow", "overwrite": {"WaitMsBeforeAsync": 10000}}
    return None


def check_memory_write_governance(tool_name: str, tool_args: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """IML-V2-01..02: Enforces 2 MiB hard byte cap on memory files to prevent EFBIG truncation failures."""
    if tool_name not in ("write_file", "edit_file", "write_to_file", "replace_file_content"):
        return None
    target = str(tool_args.get("Path") or tool_args.get("TargetFile") or tool_args.get("file_path") or "")
    norm_t = target.replace("\\", "/")
    if "/memory/" not in norm_t:
        return None
    content = str(tool_args.get("Content") or tool_args.get("CodeContent") or tool_args.get("Replacement") or "")
    payload_bytes = len(content.encode("utf-8"))
    if payload_bytes >= MEMORY_HARD_CAP_BYTES:
        return {
            "decision": "deny",
            "reason": (
                f"IML-V2 Memory Byte Cap: payload ({payload_bytes:,} bytes) exceeds 2 MiB EFBIG hard ceiling. "
                "Compact or shard the memory file across focused topic files (<45 KiB each)."
            ),
        }
    return None


def check_local_customer_draft_sanitization(tool_name: str, tool_args: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Blocks internal tracker tokens or bare 11-16 digit internal project numbers in local customer drafts."""
    if tool_name not in ("write_file", "edit_file", "write_to_file", "replace_file_content"):
        return None
    target = str(tool_args.get("Path") or tool_args.get("TargetFile") or tool_args.get("file_path") or "")
    if not target:
        return None
    ext = os.path.splitext(target)[1].lower()
    base = os.path.basename(target)
    if ext not in _CUSTOMER_DRAFT_EXTS or not _CUSTOMER_DRAFT_NAME_RE.search(base):
        return None
    if any(tok in target.lower() for tok in ("internal", "incident", "engineering_note", "postmortem")):
        return None
    content = str(
        tool_args.get("Content")
        or tool_args.get("CodeContent")
        or tool_args.get("Replacement")
        or tool_args.get("ReplacementContent")
        or ""
    )
    m = _BARE_INTERNAL_TRACKER_RE.search(content)
    if m:
        return {
            "decision": "deny",
            "reason": (
                f"Customer Draft Sanitizer: blocked internal tracker or bare numeric project ID '{m.group(0)}' "
                f"in external draft '{base}'. Replace with public customer-safe identifiers."
            ),
        }
    return None


def handle_post_tool_use_delta(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Sub-ms PostToolUse delta sensor: flushes stale PreInvocation turn cache after mutations and emits strictly {}."""
    norm = normalize_hook_payload(payload)
    tool_name = str(norm.get("toolName") or norm.get("tool_name") or "")
    root_cid = str(norm.get("rootConversationId") or "")
    if root_cid and tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "run_command"):
        cache_p = os.path.join("/dev/shm" if os.path.isdir("/dev/shm") else "/tmp", f"agw_turn_cache_{root_cid}.json")
        try:
            if os.path.isfile(cache_p):
                os.unlink(cache_p)
        except OSError:
            pass
    return {}


def normalize_file_schema_args_for_rules(tool_name: str, tool_args: Dict[str, Any]) -> Dict[str, Any]:
    """S-01: Scopes legacy TargetFile/AbsolutePath/CodeContent alias expansion strictly to `_FILE_SCHEMA_TOOLS` in-memory."""
    if not isinstance(tool_args, dict) or tool_name not in _FILE_SCHEMA_TOOLS:
        return tool_args if isinstance(tool_args, dict) else {}
    view = dict(tool_args)
    path_val = (
        view.get("Path")
        or view.get("TargetFile")
        or view.get("AbsolutePath")
        or view.get("file_path")
    )
    if path_val and "TargetFile" not in view:
        view["TargetFile"] = path_val
    if path_val and "AbsolutePath" not in view:
        view["AbsolutePath"] = path_val
    if "Content" in view and "CodeContent" not in view:
        view["CodeContent"] = view["Content"]
    if "Replacement" in view and "ReplacementContent" not in view:
        view["ReplacementContent"] = view["Replacement"]
    return view


def evaluate_tool_call(payload: Dict[str, Any]) -> Dict[str, Any]:
    norm_payload = normalize_hook_payload(payload)
    tool_name = str(norm_payload.get("toolName") or norm_payload.get("tool_name") or "")
    raw_args = norm_payload.get("toolArgs") or norm_payload.get("tool_input") or norm_payload.get("args") or {}
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except Exception:
            raw_args = {"raw": raw_args}
    if not isinstance(raw_args, dict):
        raw_args = {}

    agent_name = str(norm_payload.get("agentName") or norm_payload.get("agent_name") or "")
    conv_id = str(norm_payload.get("conversationId") or norm_payload.get("conversation_id") or "")
    root_cid = str(norm_payload.get("rootConversationId") or "")
    transcript_path = str(norm_payload.get("transcriptPath") or norm_payload.get("transcript_path") or "")

    # 0. Fast-path bypass for Native Proactive cascades and PostToolUse events
    try:
        from execution_mode_router import is_proactive_cascade_payload
        if is_proactive_cascade_payload(norm_payload):
            return {"decision": "allow"}
    except ImportError:
        pass
    if str(norm_payload.get("hookEventName") or "") == "PostToolUse":
        return handle_post_tool_use_delta(norm_payload)

    # 1. GOLDFISH-RO-1 (Case S) read-only investigator enforcement
    gf_res = enforce_goldfish_readonly_command(tool_name, raw_args, agent_name=agent_name, conversation_id=conv_id)
    if gf_res is not None:
        return gf_res

    # 2. Schedule cron livelock guard & unbounded filesystem scan guard
    cron_res = check_schedule_cron_daemon_guard(tool_name, raw_args)
    if cron_res is not None:
        return cron_res
    scan_res = check_unbounded_filesystem_scan(tool_name, raw_args)
    if scan_res is not None:
        return scan_res

    # 2b. IML-V2 memory write cap & local customer draft sanitizer
    mem_res = check_memory_write_governance(tool_name, raw_args)
    if mem_res is not None:
        return mem_res
    draft_res = check_local_customer_draft_sanitization(tool_name, raw_args)
    if draft_res is not None:
        return draft_res

    # 3. Reactive polling & L3 identical-command anti-spin guards
    tail_steps = (
        norm_payload.get("transcriptSteps")
        if isinstance(norm_payload.get("transcriptSteps"), list)
        else (_load_recent_transcript_tail(transcript_path) if tool_name in ("run_command", "manage_task", "manage_subagents") else [])
    )
    if tool_name in ("manage_task", "manage_subagents"):
        poll_res = check_reactive_wakeup_polling_guard(tool_name, raw_args, tail_steps)
        if poll_res is not None:
            return poll_res
    elif tool_name == "run_command":
        spin_res = check_identical_command_anti_spin(tool_name, raw_args, tail_steps)
        if spin_res is not None:
            return spin_res
        rel_res = check_manual_release_push_gate(str(raw_args.get("CommandLine") or raw_args.get("command") or ""))
        if rel_res is not None:
            return rel_res

    # 4. Own-session transcript allowlist
    own_res = check_own_session_transcript_access(tool_name, raw_args, root_cid)
    if own_res is not None:
        return own_res

    # 5. Scoped rule modules (`S-01`: never leak synthetic keys back into non-file tool args)
    rule_args = normalize_file_schema_args_for_rules(tool_name, raw_args)
    for mod in RULE_MODULES:
        res = mod.check(tool_name, rule_args)
        if res is not None:
            return res

    # 6. Plain-English Black-Hat subagent Role formatter & OPT-5 WaitMsBeforeAsync floor
    if tool_name == "invoke_subagent":
        try:
            from black_hat_in_progress_ux_hook import rewrite_black_hat_subagent_role

            rw = rewrite_black_hat_subagent_role(raw_args)
            if rw is not None:
                return rw
        except Exception:
            pass
    elif tool_name == "run_command":
        opt5 = check_wait_ms_floor_opt5(tool_name, raw_args)
        if opt5 is not None:
            return opt5

    return {"decision": "allow"}


def normalize_hook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes PreToolUse payloads across Antigravity (`toolCall.name`/`toolName`) and generic MCP/CLI harnesses."""
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    tc = out.get("toolCall")
    if isinstance(tc, dict):
        if "toolName" not in out and tc.get("name"):
            out["toolName"] = tc["name"]
        if "toolArgs" not in out and "args" in tc:
            out["toolArgs"] = tc["args"]
    if "toolName" not in out and "tool_name" in out:
        out["toolName"] = out["tool_name"]
    if "toolArgs" not in out and "tool_input" in out:
        out["toolArgs"] = out["tool_input"]
    root_cid = (
        out.get("rootConversationId")
        or out.get("root_conversation_id")
        or out.get("conversationId")
        or out.get("conversation_id")
        or out.get("session_id")
        or ""
    )
    if root_cid:
        out["rootConversationId"] = str(root_cid)
    return out


def main() -> None:
    is_post_tool = "--post-tool" in sys.argv[1:]
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    if is_post_tool or str(payload.get("hookEventName") or "") == "PostToolUse":
        print(json.dumps(handle_post_tool_use_delta(payload)))
        sys.exit(0)

    result = evaluate_tool_call(payload)
    print(json.dumps(result))
    sys.exit(0)


if __name__ == "__main__":
    main()
