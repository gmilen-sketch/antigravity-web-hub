#!/usr/bin/env python3
"""Model-Aware Context Handoff (#T5e), Compaction Guard (IMP-02), Wave Cap (IMP-01) & Mid-Turn JIT Relay (v1.6.0).

Role:
  Shared Clean-Room Lifecycle Helper (`src/hooks/context_handoff_and_jit.py`).

Purpose:
  Consolidates four v1.6.0 runtime resilience primitives outside the primary hook monoliths:
  1. **Model-Aware Context Handoff (`#T5e`)**: Maps active model slugs across `128k–1M`
     context windows with native `512K` compaction defaults, assesses effective token
     pressure from transcript telemetry, and emits clean-context handoff alerts.
  2. **Compaction Handoff Gate (`IMP-02`)**: Blocks file edits and non-`self`/non-judge
     subagent spawns in turns that crossed `>= 3` `<CONTEXT_SUMMARY>` compactions without
     an intervening clean handoff, while preserving reads, `ask_question`, and read-only checks.
  3. **Adversarial Wave Cap (`IMP-01`) & AST Goldfish Read-Only Slow-Path (`IMP-07`)**:
     Caps `black-hat-goldfish` spawns at `MAX_ADVERSARIAL_WAVES = 3` per turn unless
     explicitly requested, and parses inline Python ASTs to eliminate regex false positives
     on read-only Goldfish probes containing quoted string literals.
  4. **Coalesced PostToolUse -> PreInvocation Mid-Turn JIT Relay**: Records newly discovered
     entity or CLI-error signals during `PostToolUse` into a bounded portable cache file and
     surfaces them once on the next `PreInvocation` step without extra RPCs.

How It Is Used:
  - Imported by `src/hooks/sentinel_dispatch.py` and `src/hooks/kg_pre_invocation_hook.py`.
  - Verified via `PYTHONDONTWRITEBYTECODE=1 python3 -B src/hooks/context_handoff_and_jit.py --self-test`.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

resolve_cache_dir: Optional[Any] = None
try:
    from utils.runtime_paths import resolve_cache_dir as _resolve_cache_dir
    resolve_cache_dir = _resolve_cache_dir
except ImportError:
    resolve_cache_dir = None

MODEL_CONTEXT_WINDOWS: Dict[str, int] = {
    "gemini-4-neon": 1_000_000,
    "gemini-4-carbon": 1_000_000,
    "gemini-4-argon": 1_000_000,
    "gemini-4-hydrogen": 1_000_000,
    "gemini-3.8-flash": 1_000_000,
    "gemini-3.5-flash-lite": 1_000_000,
    "claude-opus-5-5": 200_000,
    "claude-sonnet-5-5": 200_000,
    "claude-haiku-5-5": 200_000,
    "gemma-4-26b-a4b-it": 128_000,
}
NATIVE_COMPACTION_DEFAULT_TOKENS = 512_000
MAX_ADVERSARIAL_WAVES = 3
MAX_COMPACTIONS_BEFORE_HANDOFF = 3
JIT_RELAY_TTL_SECONDS = 300.0
_COMPACTION_STEP_TYPES = frozenset({
    "CHECKPOINT",
    "CORTEX_STEP_TYPE_CHECKPOINT",
    "CONTEXT_COMPACTION",
    "CONTEXT_SUMMARY",
})
_COMPLETED_STEP_STATUSES = frozenset({
    "",
    "DONE",
    "CORTEX_STEP_STATUS_DONE",
    "COMPLETED",
})
_TOKEN_OR_COMPACTION_LINE_HINTS = (
    "effectiveTokens",
    "totalTokens",
    "promptTokenCount",
    "usageMetadata",
    "input_tokens",
    "cache_read_tokens",
    "output_tokens",
    "CHECKPOINT",
    "CONTEXT_COMPACTION",
    "CONTEXT_SUMMARY",
    "usage",
    "metadata",
)

_WRITE_CALL_NAMES = frozenset({
    "write", "writelines", "write_text", "write_bytes", "touch", "unlink", "rmdir", "rmtree", "mkdir", "makedirs",
    "rename", "replace", "remove", "chmod", "chown", "lchmod", "lchown", "utime",
    "copy", "copy2", "copyfile", "copytree", "move", "mknod", "mkfifo", "link", "symlink",
    "system", "popen", "Popen", "run", "call", "check_output", "check_call",
    "execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp", "execlpe",
    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
    "fork", "forkpty", "kill", "killpg", "symlink_to", "hardlink_to", "truncate",
    "FileIO", "fdopen", "open_code", "eval", "exec", "compile", "getattr", "setattr",
    "delattr", "__import__", "breakpoint", "globals", "locals", "vars",
})
_BANNED_VALUE_REF_NAMES = frozenset({
    "write_text", "write_bytes", "touch", "unlink", "rmdir", "rmtree", "mkdir", "makedirs",
    "rename", "replace", "remove", "chmod", "chown", "lchmod", "lchown", "utime",
    "copy", "copy2", "copyfile", "copytree", "move", "mknod", "mkfifo", "link", "symlink",
    "system", "popen", "Popen", "execv", "execve", "execvp", "execvpe",
    "execl", "execle", "execlp", "execlpe", "spawnl", "spawnle", "spawnlp", "spawnlpe",
    "spawnv", "spawnve", "spawnvp", "spawnvpe", "fork", "forkpty", "kill", "killpg",
    "symlink_to", "hardlink_to", "truncate", "FileIO", "fdopen", "open_code",
    "eval", "exec", "compile", "getattr", "setattr", "delattr", "__import__",
    "breakpoint", "globals", "locals", "vars",
})
_BANNED_READONLY_MODULES = frozenset({
    "subprocess", "shutil", "ctypes", "importlib", "socket", "http", "urllib",
    "requests", "builtins", "pty", "fcntl", "signal", "multiprocessing", "tempfile",
})
_UNSAFE_SHELL_METACHAR_RE = re.compile(r"(?:>>?|\||&&|\|\||&|;|`|\$\()")
_CLI_ERROR_PATTERNS: List[Tuple[str, re.Pattern[str], str]] = [
    ("ERR_CLI_UNRECOGNIZED_FLAG", re.compile(r"unrecognized arguments:|unknown flag:|invalid option", re.I),
     "Run `--help` or read the matched SKILL.md instead of guessing CLI flags."),
    ("ERR_PERMISSION_DENIED", re.compile(r"PERMISSION_DENIED|403 Forbidden|EACCES", re.I),
     "Verify active credentials/IAM bindings or sandbox permissions before retrying."),
    ("ERR_MODULE_NOT_FOUND", re.compile(r"ModuleNotFoundError:|No module named", re.I),
     "Check PYTHONPATH or use stdlib fallbacks rather than installing global packages."),
]


def resolve_model_compaction_profile(model_name: str = "") -> Dict[str, Any]:
    """Resolves model context window and `#T5e` warning / handoff thresholds."""
    low = str(model_name or "").strip().lower()
    window = 1_000_000
    for key, lim in MODEL_CONTEXT_WINDOWS.items():
        if key in low:
            window = lim
            break
    effective_ceiling = min(window, NATIVE_COMPACTION_DEFAULT_TOKENS) if window >= 512_000 else window
    return {
        "model_name": model_name or "default",
        "context_window": window,
        "native_compaction_ceiling": effective_ceiling,
        "warn_threshold": int(effective_ceiling * 0.72),
        "handoff_threshold": int(effective_ceiling * 0.88),
    }


def _positive_int(val: Any) -> int:
    """Returns positive integer strictly excluding booleans, else 0."""
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return val
    return 0


def _is_compaction_step(entry: Any) -> bool:
    """Returns True only for completed compaction steps or untyped legacy `<CONTEXT_SUMMARY>` entries."""
    if not isinstance(entry, dict):
        return False
    raw_type = str(entry.get("type") or "").strip().upper()
    if raw_type:
        if raw_type not in _COMPACTION_STEP_TYPES:
            return False
        status = str(entry.get("status") or "").strip().upper()
        return status in _COMPLETED_STEP_STATUSES
    content = entry.get("content")
    return isinstance(content, str) and "<CONTEXT_SUMMARY>" in content


def _extract_nested_token_count(obj: Dict[str, Any]) -> int:
    best = 0
    for k in ("effectiveTokens", "totalTokens", "promptTokenCount"):
        val = _positive_int(obj.get(k))
        if val > best:
            best = val
    inp_total = _positive_int(obj.get("input_tokens")) + _positive_int(obj.get("cache_read_tokens"))
    if inp_total > best:
        best = inp_total
    for container_k in ("usageMetadata", "usage", "metadata"):
        sub = obj.get(container_k)
        if isinstance(sub, dict):
            nested = _extract_nested_token_count(sub)
            if nested > best:
                best = nested
    return best


def assess_t5e_context_pressure(
    transcript_path: str = "",
    model_name: str = "",
    effective_tokens_override: Optional[int] = None,
) -> Dict[str, Any]:
    """Assesses current post-compaction context pressure from transcript telemetry."""
    prof = resolve_model_compaction_profile(model_name)
    eff_tokens = int(effective_tokens_override) if effective_tokens_override is not None else 0
    compactions = 0

    if effective_tokens_override is None and transcript_path and os.path.isfile(transcript_path):
        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not any(k in line for k in _TOKEN_OR_COMPACTION_LINE_HINTS):
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if _is_compaction_step(obj):
                        compactions += 1
                        eff_tokens = _positive_int(obj.get("output_tokens"))
                        continue
                    if str(obj.get("type") or "").strip().upper() in _COMPACTION_STEP_TYPES:
                        continue
                    val = _extract_nested_token_count(obj)
                    if val > eff_tokens:
                        eff_tokens = val
        except OSError:
            eff_tokens = eff_tokens

    ratio = round(eff_tokens / max(1, prof["native_compaction_ceiling"]), 4)
    level = "ok"
    banner = ""
    if eff_tokens >= prof["handoff_threshold"]:
        level = "handoff_required"
        banner = (
            f"⚠️ [#T5e CONTEXT HANDOFF ALERT] Effective context ({eff_tokens:,} / "
            f"{prof['native_compaction_ceiling']:,} tokens, {ratio:.0%}) crossed handoff threshold. "
            "Write a concise state checkpoint and hand off to a clean session before large edits."
        )
    elif eff_tokens >= prof["warn_threshold"]:
        level = "warn"
        banner = (
            f"ℹ️ [#T5e CONTEXT PRESSURE] Context at {eff_tokens:,} / "
            f"{prof['native_compaction_ceiling']:,} tokens ({ratio:.0%}). Keep tool outputs compact."
        )
    return {
        "level": level,
        "effective_tokens": eff_tokens,
        "compactions_count": compactions,
        "ratio": ratio,
        "profile": prof,
        "banner": banner,
    }


def check_compaction_handoff_gate(
    tool_name: str,
    tool_args: Dict[str, Any],
    turn_entries: List[Dict[str, Any]],
) -> Optional[Dict[str, str]]:
    """IMP-02: Blocks file edits and non-self/non-judge subagents after >=3 compactions since last `self` handoff."""
    compactions_since_handoff = 0
    for entry in turn_entries or []:
        if not isinstance(entry, dict):
            continue
        if _is_compaction_step(entry):
            compactions_since_handoff += 1
        for tc in entry.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("name") == "invoke_subagent":
                targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                if str(targs.get("TypeName") or "").strip().lower() == "self":
                    compactions_since_handoff = 0
    if compactions_since_handoff < MAX_COMPACTIONS_BEFORE_HANDOFF:
        return None
    compactions = compactions_since_handoff

    mutating_edit_tools = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
    if tool_name in mutating_edit_tools:
        return {
            "decision": "deny",
            "reason": (
                f"IMP-02 Compaction Handoff Gate: {compactions} compactions occurred in this turn without "
                "a clean `self` handoff. Re-read target files or delegate to a fresh `self` subagent before editing."
            ),
        }
    if tool_name == "invoke_subagent":
        tname = str((tool_args or {}).get("TypeName") or "").strip().lower()
        if tname not in ("self", "black-hat-judge", "black_hat_judge"):
            return {
                "decision": "deny",
                "reason": (
                    f"IMP-02 Compaction Handoff Gate: {compactions} compactions reached; spawn `self` "
                    f"(clean handoff) or `black-hat-judge` instead of `{tname}`."
                ),
            }
    return None


def check_adversarial_wave_cap(
    tool_name: str,
    tool_args: Dict[str, Any],
    turn_entries: List[Dict[str, Any]],
    user_prompt: str = "",
) -> Optional[Dict[str, str]]:
    """IMP-01: Hard-caps `black-hat-goldfish` spawns at MAX_ADVERSARIAL_WAVES=3 per turn unless requested.

    Excludes denied/errored spawns (`status == "ERROR"`) and the pending trailing
    un-responded `PLANNER_RESPONSE` entry so Wave 3 is never prematurely capped and
    denied calls never consume wave budget or create phantom in-flight locks.
    """
    if tool_name != "invoke_subagent":
        return None
    tname = str((tool_args or {}).get("TypeName") or "").strip().lower()
    if tname not in ("black-hat-goldfish", "black_hat_goldfish"):
        return None
    if re.search(r"\b(wave\s*[4-9]|unlimited\s+waves?)\b", user_prompt or "", re.I):
        return None

    entries = list(turn_entries or [])
    last_planner_idx = max(
        (i for i, e in enumerate(entries) if isinstance(e, dict) and str(e.get("type") or "") == "PLANNER_RESPONSE"),
        default=-1,
    )
    prior_waves = 0
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        etype = str(entry.get("type") or "")
        if etype == "PLANNER_RESPONSE":
            if str(entry.get("status") or "").strip().upper() == "ERROR":
                continue
            resp_entries: List[Dict[str, Any]] = []
            has_sys_msg_after = False
            for nxt in entries[idx + 1 :]:
                if not isinstance(nxt, dict):
                    continue
                ntype = str(nxt.get("type") or "")
                if ntype in ("PLANNER_RESPONSE", "USER_INPUT"):
                    break
                if ntype in ("TOOL_RESPONSE", "GENERIC"):
                    resp_entries.append(nxt)
                elif ntype in ("SYSTEM_MESSAGE", "CORTEX_STEP_TYPE_SYSTEM_MESSAGE"):
                    has_sys_msg_after = True

            tcalls = entry.get("tool_calls") or []
            for c_idx, tc in enumerate(tcalls):
                if not isinstance(tc, dict) or tc.get("name") != "invoke_subagent":
                    continue
                resp = resp_entries[c_idx] if c_idx < len(resp_entries) else None
                if resp is None and len(tcalls) == 1 and resp_entries:
                    resp = resp_entries[-1]
                if resp is not None and str(resp.get("status") or "").strip().upper() == "ERROR":
                    continue
                if idx == last_planner_idx and resp is None and not has_sys_msg_after:
                    continue
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                if str(args.get("TypeName") or "").strip().lower() in ("black-hat-goldfish", "black_hat_goldfish"):
                    prior_waves += 1
        else:
            for tc in entry.get("tool_calls") or []:
                if isinstance(tc, dict) and tc.get("name") == "invoke_subagent":
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    if str(args.get("TypeName") or "").strip().lower() in ("black-hat-goldfish", "black_hat_goldfish"):
                        prior_waves += 1
    if prior_waves >= MAX_ADVERSARIAL_WAVES:
        return {
            "decision": "deny",
            "reason": (
                f"IMP-01 Adversarial Wave Cap: {prior_waves} black-hat-goldfish waves already executed "
                f"in this turn (cap={MAX_ADVERSARIAL_WAVES}). Fix root defects or ask user before spawning more."
            ),
        }
    return None


def goldfish_py_ast_allows_readonly(cmd: str) -> bool:
    """IMP-07: Strict AST slow-path confirming a single standalone inline Python command has zero writes/shell side-effects."""
    raw = (cmd or "").strip()
    if not raw:
        return False
    m_c = re.fullmatch(
        r"(?:[A-Z0-9_]+=\S+\s+)*python3?(?:\s+-[A-Za-z0-9]+)*\s+-c\s+'([^']*)'",
        raw,
        flags=re.DOTALL,
    )
    if m_c:
        prefix = raw[: raw.find("-c")]
        if _UNSAFE_SHELL_METACHAR_RE.search(prefix):
            return False
        src = m_c.group(1)
    else:
        # Strictly require single-quoted heredoc delimiter (`<< 'EOF'` / `<<-'EOF'`) so the shell performs zero expansion
        m_hd = re.fullmatch(
            r"(?:[A-Z0-9_]+=\S+\s+)*python(?:\d+(?:\.\d+)?)?(?:\s+-[A-Za-z0-9]+)*(?:\s+-)?\s*<<-?\s*'([A-Za-z_][A-Za-z0-9_]*)'[ \t]*\n(.*?)\n\1[ \t]*",
            raw,
            flags=re.DOTALL,
        )
        if not m_hd:
            return False
        first_line = raw.splitlines()[0]
        if _UNSAFE_SHELL_METACHAR_RE.search(first_line.split("<<", 1)[0]):
            return False
        delim = m_hd.group(1)
        src = m_hd.group(2)
        # Prevent heredoc delimiter smuggling (e.g. `EOF` inside a Python multiline string terminating sh heredoc early)
        if any(ln.strip() == delim for ln in src.splitlines()):
            return False

    if not src.strip():
        return False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False

    open_aliases = {"open"}
    bound_open_aliases: set[str] = set()
    banned_aliases = set(_WRITE_CALL_NAMES)
    os_aliases = {"os"}
    imported_module_names = {"os", "io", "codecs", "gzip", "bz2", "lzma", "tarfile", "zipfile"}

    # Check imports and seed aliases from `import ... as ...` / `from ... import ... as ...`
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_mod = alias.name.split(".", 1)[0]
                if top_mod in _BANNED_READONLY_MODULES:
                    return False
                bound_mod = alias.asname or top_mod
                imported_module_names.add(bound_mod)
                if alias.name == "os":
                    os_aliases.add(alias.asname or "os")
        elif isinstance(node, ast.ImportFrom):
            top_mod = (node.module or "").split(".", 1)[0]
            if top_mod in _BANNED_READONLY_MODULES:
                return False
            for alias in node.names:
                orig = alias.name
                bound = alias.asname or orig
                if orig == "*":
                    return False
                if orig in _WRITE_CALL_NAMES:
                    banned_aliases.add(bound)
                elif top_mod == "os" and orig == "open":
                    banned_aliases.add(bound)
                elif orig == "open":
                    open_aliases.add(bound)

    # Fixed-point alias propagation across assignments and walrus expressions
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            pairs: List[Tuple[Any, Any]] = []
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    pairs.append((tgt, node.value))
            elif isinstance(node, ast.NamedExpr):
                pairs.append((node.target, node.value))
            for tgt, val in pairs:
                if not isinstance(tgt, ast.Name):
                    continue
                is_banned = (
                    (isinstance(val, ast.Name) and val.id in banned_aliases)
                    or (isinstance(val, ast.Attribute) and val.attr in _WRITE_CALL_NAMES)
                    or (isinstance(val, ast.Attribute) and isinstance(val.value, ast.Name) and val.value.id in os_aliases and val.attr == "open")
                )
                if is_banned and tgt.id not in banned_aliases:
                    banned_aliases.add(tgt.id)
                    changed = True
                if isinstance(val, ast.Attribute) and val.attr == "open" and not (
                    isinstance(val.value, ast.Name) and val.value.id in os_aliases
                ):
                    is_mod_open_attr = isinstance(val.value, ast.Name) and val.value.id in imported_module_names
                    if tgt.id not in open_aliases:
                        open_aliases.add(tgt.id)
                        changed = True
                    if not is_mod_open_attr and tgt.id not in bound_open_aliases:
                        bound_open_aliases.add(tgt.id)
                        changed = True
                elif isinstance(val, ast.Name):
                    if val.id in open_aliases and tgt.id not in open_aliases:
                        open_aliases.add(tgt.id)
                        changed = True
                    if val.id in bound_open_aliases and tgt.id not in bound_open_aliases:
                        bound_open_aliases.add(tgt.id)
                        changed = True

    def _mode_node_is_safe(mode_node: Any) -> bool:
        if mode_node is None:
            return True
        if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
            return not any(ch in mode_node.value for ch in ("w", "a", "x", "+"))
        return False

    for node in ast.walk(tree):
        # Reject passing banned callables as first-class values (e.g. `list(map(os.system, ["id"]))`)
        if isinstance(node, ast.Name) and node.id in _BANNED_VALUE_REF_NAMES:
            return False
        if isinstance(node, ast.Attribute):
            if node.attr in _BANNED_VALUE_REF_NAMES:
                return False
            if isinstance(node.value, ast.Name) and node.value.id in os_aliases and node.attr == "open":
                return False
        if isinstance(node, ast.Call):
            fn = node.func
            # Block indirect/subscript calls such as `__builtins__['exec'](...)` or `get_fn()(...)`
            if isinstance(fn, (ast.Subscript, ast.Call, ast.Lambda)):
                return False
            is_attr_call = isinstance(fn, ast.Attribute)
            if is_attr_call:
                if isinstance(fn.value, ast.Name) and fn.value.id in os_aliases and fn.attr == "open":
                    return False
                fname = fn.attr
            else:
                fname = getattr(fn, "id", "")
            if fname in banned_aliases:
                return False
            if fname in open_aliases or fname == "open":
                if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
                    return False
                kw_mode = next((kw.value for kw in node.keywords if kw.arg == "mode"), None)
                if not _mode_node_is_safe(kw_mode):
                    return False
                is_bound_method = (
                    (is_attr_call and not (isinstance(fn.value, ast.Name) and fn.value.id in imported_module_names))
                    or (not is_attr_call and fname in bound_open_aliases)
                )
                if is_bound_method:
                    # `Path(p).open(mode=...)` or `fn = Path(p).open; fn("w")` passes mode as args[0]
                    if len(node.args) >= 1 and not _mode_node_is_safe(node.args[0]):
                        return False
                else:
                    # `open(p, mode)` / `io.open(p, mode)` / `codecs.open(p, mode)` / `gzip.open(p, mode)`
                    if len(node.args) >= 2 and not _mode_node_is_safe(node.args[1]):
                        return False
    return True


def _jit_relay_path(conversation_id: str) -> str:
    cid_hash = hashlib.sha256(str(conversation_id or "default").encode("utf-8")).hexdigest()[:16]
    cdir = str(resolve_cache_dir(ensure_dir=True)) if resolve_cache_dir is not None else tempfile.gettempdir()
    return os.path.join(cdir, f"agy_jit_relay_{cid_hash}.json")


def record_posttool_jit_signal(
    conversation_id: str,
    tool_name: str,
    tool_result_text: str,
) -> Optional[Dict[str, str]]:
    """Records a coalesced PostToolUse CLI-error or entity signal for the next PreInvocation step."""
    if not conversation_id or not tool_result_text:
        return None
    matched: Optional[Tuple[str, str]] = None
    for code, pat, hint in _CLI_ERROR_PATTERNS:
        if pat.search(tool_result_text):
            matched = (code, hint)
            break
    if matched is None:
        return None

    rpath = _jit_relay_path(conversation_id)
    now = time.time()
    signals: List[Dict[str, Any]] = []
    if os.path.isfile(rpath):
        try:
            with open(rpath, "r", encoding="utf-8") as fh:
                prev = json.load(fh)
            if isinstance(prev, list):
                signals = [s for s in prev if now - float(s.get("ts", 0)) <= JIT_RELAY_TTL_SECONDS]
        except (OSError, ValueError):
            signals = []

    code, hint = matched
    excerpt = ""
    for ln in str(tool_result_text or "").splitlines():
        if any(pat.search(ln) for c, pat, _ in _CLI_ERROR_PATTERNS if c == code):
            excerpt = ln.strip()[:160]
            break
    if not any(s.get("code") == code for s in signals):
        signals.append({"code": code, "hint": hint, "tool": tool_name, "excerpt": excerpt, "ts": now})
        try:
            os.makedirs(os.path.dirname(rpath), exist_ok=True)
            with open(rpath, "w", encoding="utf-8") as fh:
                json.dump(signals[-5:], fh)
        except OSError:
            return None
    return {"code": code, "hint": hint}


def score_jit_recovery_signals(
    signals: List[Dict[str, Any]],
    *,
    prompt_text: str = "",
    client: Optional[Any] = None,
    env: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Surface 4 (opt-in): Scores pending coalesced CLI error-recovery signals via 1 packed decision call."""
    if not signals:
        return []
    try:
        from autonomy_engine.public_decision_client import (
            DecisionQuestion,
            get_shared_decision_client,
            is_decision_mode_enabled,
        )
    except ImportError:
        return list(signals)

    active_client = client
    if active_client is None:
        if not is_decision_mode_enabled(env):
            return list(signals)
        active_client = get_shared_decision_client(env=env)
    elif not active_client.is_enabled():
        return list(signals)

    questions = [
        DecisionQuestion(
            qid=f"jit_{idx}",
            qtype="score",
            instructions=(
                f"Rate urgency (0.0 to 1.0) of surfacing recovery hint '{s.get('code')}: {s.get('hint')}' "
                f"from tool '{s.get('tool', 'unknown')}' on the next turn."
            ),
            criteria={"low": "Stale or irrelevant noise", "high": "Actionable blocker requiring immediate recovery"},
        )
        for idx, s in enumerate(signals)
    ]
    lines = [f"Next user prompt: {(prompt_text or '(unspecified)')[:600]}", "Pending tool error signals:"]
    for idx, s in enumerate(signals):
        lines.append(f"- [{idx}] {s.get('code')} ({s.get('tool')}): {s.get('hint')} | {s.get('excerpt', '')}")

    res = active_client.decide("\n".join(lines), questions)
    if not res.ok:
        return list(signals)

    scored: List[Tuple[float, int, Dict[str, Any]]] = []
    for idx, sig in enumerate(signals):
        ans = res.get(f"jit_{idx}")
        item = dict(sig)
        if ans is not None and ans.score is not None:
            sc = max(0.0, min(1.0, float(ans.score)))
            if sc < 0.25 and ans.confidence >= 0.70:
                continue
            item["recovery_score"] = round(sc, 3)
            scored.append((sc, -idx, item))
        else:
            scored.append((0.5, -idx, item))
    scored.sort(key=lambda tup: (-tup[0], tup[1]))
    return [item for _, _, item in scored]


def consume_posttool_jit_relay(
    conversation_id: str,
    *,
    prompt_text: str = "",
    client: Optional[Any] = None,
    env: Optional[Dict[str, str]] = None,
) -> str:
    """Consumes, optionally decision-scores (Surface 4), and clears pending Mid-Turn JIT signals."""
    if not conversation_id:
        return ""
    rpath = _jit_relay_path(conversation_id)
    if not os.path.isfile(rpath):
        return ""
    now = time.time()
    try:
        with open(rpath, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        os.unlink(rpath)
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, list):
        return ""
    fresh = [s for s in raw if isinstance(s, dict) and now - float(s.get("ts", 0)) <= JIT_RELAY_TTL_SECONDS]
    if not fresh:
        return ""
    prioritized = score_jit_recovery_signals(fresh, prompt_text=prompt_text, client=client, env=env)
    if not prioritized:
        return ""
    parts: List[str] = []
    for s in prioritized[:3]:
        tag = f" (priority={s['recovery_score']:.2f})" if "recovery_score" in s else ""
        parts.append(f"`{s['code']}`{tag}: {s['hint']}")
    return "⚡ [MID-TURN JIT CONTEXT RELAY] " + " | ".join(parts)


def run_self_test() -> Dict[str, Any]:
    """Runs hermetic verification across #T5e, IMP-02, IMP-01, IMP-07, and Mid-Turn JIT Relay."""
    t5e = assess_t5e_context_pressure(model_name="gemini-4-neon", effective_tokens_override=460_000)
    imp02 = check_compaction_handoff_gate(
        "edit_file", {}, [{"content": "<CONTEXT_SUMMARY>"} for _ in range(3)]
    )
    imp01 = check_adversarial_wave_cap(
        "invoke_subagent",
        {"TypeName": "black-hat-goldfish"},
        [{"tool_calls": [{"name": "invoke_subagent", "args": {"TypeName": "black-hat-goldfish"}}]} for _ in range(3)],
    )
    ast_ro = goldfish_py_ast_allows_readonly("python3 -B -c 'x = \"open(a, w)\"; print(len(x))'")
    ast_wr = goldfish_py_ast_allows_readonly("python3 -B -c 'open(\"x.txt\", \"w\").write(\"hi\")'")
    cid = f"selftest-{os.getpid()}"
    record_posttool_jit_signal(cid, "run_command", "error: unrecognized arguments: --bogus")
    relay = consume_posttool_jit_relay(cid)
    relay_second = consume_posttool_jit_relay(cid)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tfh:
        tf_path = tfh.name
        tfh.write(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 3000, "cache_read_tokens": 500000}) + "\n")
        tfh.write(json.dumps({"type": "TOOL_RESPONSE", "content": "<CONTEXT_SUMMARY>"} ) + "\n")
        tfh.write(json.dumps({"type": "CHECKPOINT", "status": "ERROR", "input_tokens": 900000, "output_tokens": 100}) + "\n")
        tfh.write(json.dumps({"type": "CHECKPOINT", "status": "RUNNING", "output_tokens": 50}) + "\n")
        tfh.write(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": True, "cache_read_tokens": True, "promptTokenCount": True}) + "\n")
    try:
        t5e_pre = assess_t5e_context_pressure(transcript_path=tf_path, model_name="gemini-4-neon")
        with open(tf_path, "a", encoding="utf-8") as tfh:
            tfh.write(json.dumps({"type": "CHECKPOINT", "status": "DONE", "input_tokens": 505000, "cache_read_tokens": 5000, "output_tokens": 4800}) + "\n")
            tfh.write(json.dumps({"type": "CORTEX_STEP_TYPE_CHECKPOINT", "status": "CORTEX_STEP_STATUS_DONE", "output_tokens": True}) + "\n")
        t5e_post = assess_t5e_context_pressure(transcript_path=tf_path, model_name="gemini-4-neon")
    finally:
        try:
            os.unlink(tf_path)
        except OSError:
            pass
    imp02_false = check_compaction_handoff_gate(
        "edit_file",
        {},
        [
            {"type": "GENERIC", "content": "<CONTEXT_SUMMARY>"},
            {"type": "TOOL_RESPONSE", "content": "<CONTEXT_SUMMARY>"},
            {"type": "TOOL_RESULT", "content": "<CONTEXT_SUMMARY>"},
            {"type": "PLANNER_RESPONSE", "content": "<CONTEXT_SUMMARY>"},
            {"type": "USER_INPUT", "content": "<CONTEXT_SUMMARY>"},
            {"type": "SYSTEM_MESSAGE", "content": "<CONTEXT_SUMMARY>"},
            {"type": "CHECKPOINT", "status": "ERROR"},
            {"type": "CHECKPOINT", "status": "DONE"},
        ],
    )
    ok = (
        t5e["level"] == "handoff_required"
        and imp02 is not None and imp02["decision"] == "deny"
        and imp02_false is None
        and t5e_pre["effective_tokens"] == 503000
        and t5e_pre["compactions_count"] == 0
        and t5e_post["effective_tokens"] == 0
        and t5e_post["compactions_count"] == 2
        and imp01 is not None and imp01["decision"] == "deny"
        and ast_ro is True and ast_wr is False
        and "ERR_CLI_UNRECOGNIZED_FLAG" in relay
        and relay_second == ""
    )
    return {"verdict": "PASS" if ok else "FAIL", "t5e_level": t5e["level"], "relay": relay}


def main() -> int:
    parser = argparse.ArgumentParser(description="Context Handoff & Mid-Turn JIT Relay (v1.6.0)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "PASS" else 1
    print(json.dumps(resolve_model_compaction_profile()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
