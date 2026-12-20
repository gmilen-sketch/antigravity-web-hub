#!/usr/bin/env python3
"""Clean-Room Execution Mode Router (v5.1 — SWE Sandbox vs. Enterprise Portfolio).

Role:
  Dual-Mode Execution & Proactive Cascade Classifier (`src/hooks/execution_mode_router.py`).

Purpose:
  Routes sessions cleanly between lightweight `SWE_BENCHMARK_MODE` (isolated
  `/tmp`, `/dev/shm`, `/testbed`, or `/workspace` coding sandboxes) and full
  `PORTFOLIO_MODE` (enterprise cloud architecture, FinOps, and multi-system
  governance), while closing all 6 Gate-3 `case_8` routing edge cases:
    1. Explicit enterprise/project workspace precedence over incidental `/tmp` mentions
    2. Scratch prefix & file-extension guards (`.tmp`, `.log`, `.json` outputs do not flip mode)
    3. Strict `/workspace` path-boundary matching (`^/workspace(?:/|$)`)
    4. Cross-tag XML metadata stripping (`<ADDITIONAL_METADATA>`, `<SYSTEM_MESSAGE>`, `<CONTEXT_SUMMARY>`)
    5. Clean `/compact` command detection so hooks exit immediately without suppressing wakeups
    6. Fast `<1ms` Native Proactive cascade detection

How It Is Used:
  Imported by `src/hooks/kg_pre_invocation_hook.py`, `src/hooks/sentinel_dispatch.py`,
  and `src/hooks/agent_stop_black_hat_gate.py`.
"""

import os
import re
from typing import Any, Dict, List, Optional

_WRAPPER_BLOCK_RE = re.compile(
    r"<(ADDITIONAL_METADATA|SYSTEM_MESSAGE|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE|EPHEMERAL_MESSAGE)\b[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)
_USER_REQ_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL | re.IGNORECASE)

_SWE_CWD_RE = re.compile(
    r"^(?:/testbed(?:/|$)|/workspace(?:/|$)|/tmp/[^/\s]+(?:/|$)|/dev/shm/[^/\s]+(?:/|$))"
)
_ENTERPRISE_WS_RE = re.compile(
    r"(?:/Projects/|/workspaces/|antigravity-web-hub|enterprise-workspace|/mnt/data/projects)",
    re.IGNORECASE,
)
_ENTERPRISE_DOMAIN_RE = re.compile(
    r"\b(?:bigquery|vertex\s*ai|cloud\s*run|terraform|iap|six\s*hats|finops|focus\s*billing|"
    r"migration\s*center|architecture\s*diagram|google\s*docs|google\s*slides|knowledge\s*graph)\b",
    re.IGNORECASE,
)
_PROACTIVE_AGENT_NAMES = frozenset({
    "proactive-chat",
    "proactive_chat",
    "proactive_swarm_coordinator",
    "proactive_briefing_gen",
    "proactive_internal_scan",
    "proactive_work_ahead",
})

SWE_KERNEL_BANNER = (
    "⚡ [UNIVERSAL SWE SANDBOX KERNEL v5.1] Isolated coding sandbox detected: "
    "run direct file inspection, apply minimal surgical edits, execute local unit tests "
    "(`NL-4` Fast-Path verified), and skip portfolio governance overhead."
)


def strip_harness_wrappers(text: str) -> str:
    """Strips harness XML wrappers using cross-tag backreferences and unwraps <USER_REQUEST>."""
    if not text:
        return ""
    cleaned = _WRAPPER_BLOCK_RE.sub("", text)
    m = _USER_REQ_RE.search(cleaned)
    if m:
        cleaned = m.group(1)
    return cleaned.strip()


def is_compact_turn_text(text: str) -> bool:
    """Returns True when user input is a `/compact` checkpoint command."""
    cleaned = strip_harness_wrappers(text).strip()
    return bool(re.match(r"^/compact(?:\s|$)", cleaned, re.IGNORECASE))


def is_proactive_cascade_payload(payload: Dict[str, Any]) -> bool:
    """Fast check for unattended Native Proactive cascades."""
    if not isinstance(payload, dict):
        return False
    aname = str(payload.get("agentName") or payload.get("agent_name") or "").strip().lower()
    cctx = str(payload.get("callerContext") or payload.get("caller_context") or "").strip().lower()
    if aname in _PROACTIVE_AGENT_NAMES or cctx.startswith("proactive"):
        return True
    paths: List[str] = []
    wps = payload.get("workspacePaths") or payload.get("workspace_paths") or []
    if isinstance(wps, list):
        paths.extend(str(p) for p in wps if p)
    cwd = str(payload.get("cwd") or "")
    if cwd:
        paths.append(cwd)
    for p in paths:
        pn = p.replace("\\", "/").rstrip("/")
        if pn.endswith("/proactive_prep") or "/proactive_prep/" in pn or "/plugin_data/proactive" in pn:
            return True
    return False


def classify_execution_mode_v51(
    prompt_text: str,
    cwd: str = "",
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Classifies a session into SWE_BENCHMARK_MODE or PORTFOLIO_MODE (v5.1 Gate-3 hardened)."""
    env_map = env if env is not None else os.environ
    clean_prompt = strip_harness_wrappers(prompt_text or "")
    norm_cwd = (cwd or "").replace("\\", "/").strip()

    explicit_mode = str(env_map.get("AGW_EXECUTION_MODE") or "").strip().upper()
    if explicit_mode == "SWE_BENCHMARK_MODE" or env_map.get("AGW_BENCHMARK_MODE") == "1":
        return {
            "mode": "SWE_BENCHMARK_MODE",
            "reason": "explicit_env",
            "min_stop_seconds": 3,
            "kernel_banner": SWE_KERNEL_BANNER,
        }
    if explicit_mode == "PORTFOLIO_MODE":
        return {
            "mode": "PORTFOLIO_MODE",
            "reason": "explicit_env",
            "min_stop_seconds": 9,
            "kernel_banner": "",
        }

    # Precedence 1: Explicit enterprise workspace path overrides incidental /tmp references in prompt
    if norm_cwd and _ENTERPRISE_WS_RE.search(norm_cwd):
        return {
            "mode": "PORTFOLIO_MODE",
            "reason": "enterprise_workspace_precedence",
            "min_stop_seconds": 9,
            "kernel_banner": "",
        }

    # Precedence 2: Strict SWE sandbox working directory boundary (/testbed, /workspace, /tmp/<dir>, /dev/shm/<dir>)
    if norm_cwd and _SWE_CWD_RE.match(norm_cwd):
        if not _ENTERPRISE_DOMAIN_RE.search(clean_prompt):
            return {
                "mode": "SWE_BENCHMARK_MODE",
                "reason": "isolated_sandbox_cwd",
                "min_stop_seconds": 3,
                "kernel_banner": SWE_KERNEL_BANNER,
            }

    return {
        "mode": "PORTFOLIO_MODE",
        "reason": "default_enterprise",
        "min_stop_seconds": 9,
        "kernel_banner": "",
    }
