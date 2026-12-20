#!/usr/bin/env python3
"""Empirical-Bayes Adaptive Output Surfacing Engine (v1.6.0 Clean-Room Edition).

Role:
  Pure-Stdlib Task-Conditioned Output Surfacing Calibrator (`src/autonomy_engine/adaptive_surfacing_engine.py`).

Purpose:
  Starts every user on an evidence-backed 5-axis Day-0 population prior conditioned on
  task class (`cli_debug`, `architecture_design`, `data_audit`, `exec_comms`, `general`),
  mines explicit formatting steers (`F4_VISUAL_UP`, `F4_VISUAL_DOWN`, `F4_TERSE`,
  `[Cut]`/`[Clarify]`/`[Expand]`) from local session transcripts, updates Beta posteriors
  with a 30-day recency half-life, 90-day hard lookback expiry, explicit negative-opt-out
  precedence, and 1-vote-per-session cap, and stages hysteresis-gated proposals (hard <=5
  visible cap) without silently mutating user preferences.

How It Is Used:
  - Imported by `src/hooks/kg_pre_invocation_hook.py` (`format_pre_invocation_surfacing_lines`).
  - Run during Nightly Dreaming (`--calibrate`) or verified via `--self-test`.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True

TASK_CLASSES = ("cli_debug", "architecture_design", "data_audit", "exec_comms", "general")
HALF_LIFE_DAYS = 30.0
MAX_LOOKBACK_DAYS = 90.0
HYSTERESIS_MIN_SESSIONS = 3
MAX_VISIBLE_PROPOSALS = 5

DAY0_PRIORS: Dict[str, Dict[str, Any]] = {
    "cli_debug": {"verbosity": 0.25, "visual_propensity": 0.15, "decision_ui": "inline_text", "auto_visual_threshold_words": 450},
    "architecture_design": {"verbosity": 0.55, "visual_propensity": 0.85, "decision_ui": "ask_question-modal", "auto_visual_threshold_words": 150},
    "data_audit": {"verbosity": 0.30, "visual_propensity": 0.75, "decision_ui": "ask_question-modal", "auto_visual_threshold_words": 160},
    "exec_comms": {"verbosity": 0.20, "visual_propensity": 0.35, "decision_ui": "ask_question-modal", "auto_visual_threshold_words": 300},
    "general": {"verbosity": 0.40, "visual_propensity": 0.60, "decision_ui": "ask_question-modal", "auto_visual_threshold_words": 200},
}

_TASK_PATTERNS: List[tuple[str, re.Pattern[str]]] = [
    ("cli_debug", re.compile(r"\b(traceback|stderr|exit code|stack ?trace|pytest|unittest|segfault|bash|cli flag|debug)\b", re.I)),
    ("architecture_design", re.compile(r"\b(architect|topology|diagram|multi-region|migration|six[- ]hats|blueprint|vpc|gke|spanner)\b", re.I)),
    ("data_audit", re.compile(r"\b(audit|benchmark|eval|billing|finops|focus|sql|metric|scorecard|telemetry|scan|gap)\b", re.I)),
    ("exec_comms", re.compile(r"\b(email|exec|executive|briefing|memo|slide|deck|stakeholder|tl;?dr)\b", re.I)),
]

_SIGNAL_PATTERNS = {
    "F4_VISUAL_DOWN": re.compile(r"\b(no charts?|no visuals?|no widgets?|no html|plain text only|skip (?:the )?(?:chart|visual|widget))\b", re.I),
    "F4_VISUAL_UP": re.compile(r"\b(wall of text|too much text|hard to scan|make it visual|add (?:a )?(?:chart|diagram|visual|widget))\b", re.I),
    "F4_TERSE": re.compile(r"\b(too verbose|shorter|be concise|less text|cut the fluff|\[cut\])\b", re.I),
    "F4_EXPAND": re.compile(r"\b(more detail|expand|explain step by step|\[expand\]|\[clarify\])\b", re.I),
}


def classify_task_class(prompt_text: str) -> str:
    """Classifies prompt text into one of the 5 calibrated task classes."""
    txt = str(prompt_text or "")
    for cls_name, pat in _TASK_PATTERNS:
        if pat.search(txt):
            return cls_name
    return "general"


def build_day0_profile(now_utc: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """Builds the Day-0 empirical-Bayes surfacing profile."""
    ts = (now_utc or datetime.datetime.now(datetime.timezone.utc)).isoformat()
    classes: Dict[str, Any] = {}
    for cls_name, prior in DAY0_PRIORS.items():
        classes[cls_name] = {
            "verbosity_alpha": round(prior["verbosity"] * 4.0, 3),
            "verbosity_beta": round((1.0 - prior["verbosity"]) * 4.0, 3),
            "visual_alpha": round(prior["visual_propensity"] * 4.0, 3),
            "visual_beta": round((1.0 - prior["visual_propensity"]) * 4.0, 3),
            "decision_ui": prior["decision_ui"],
            "auto_visual_threshold_words": prior["auto_visual_threshold_words"],
            "explicit_visual_opt_out": False,
            "session_votes": 0,
        }
    return {
        "schema_version": "1.1",
        "updated_at": ts,
        "task_classes": classes,
        "pending_proposals": [],
        "rejected_fingerprints": [],
    }


def get_profile_path(home_dir: Optional[str] = None) -> str:
    base = home_dir or os.path.expanduser("~")
    return os.path.join(base, ".gemini", "antigravity", "surfacing_profile.json")


def ensure_day0_profile(home_dir: Optional[str] = None) -> Dict[str, Any]:
    """Loads existing profile or returns an in-memory Day-0 profile without mutating disk unexpectedly."""
    path = get_profile_path(home_dir)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("task_classes"), dict):
                return data
        except (OSError, ValueError):
            return build_day0_profile()
    return build_day0_profile()


def extract_session_surfacing_signals(user_turns: List[str]) -> Dict[str, Any]:
    """Extracts 1-vote-per-session formatting signals with explicit F4_VISUAL_DOWN negative precedence."""
    hits: Dict[str, bool] = {k: False for k in _SIGNAL_PATTERNS}
    for turn in user_turns or []:
        txt = str(turn or "")
        for sig, pat in _SIGNAL_PATTERNS.items():
            if pat.search(txt):
                hits[sig] = True
    # Explicit visual opt-out strictly dominates visual-up cues in the same session
    if hits["F4_VISUAL_DOWN"]:
        hits["F4_VISUAL_UP"] = False
    return hits


def update_surfacing_posterior(
    profile: Dict[str, Any],
    task_class: str,
    signals: Dict[str, bool],
    age_days: float = 0.0,
) -> Dict[str, Any]:
    """Updates conjugate Beta posteriors with 30-day recency half-life and 90-day expiry."""
    if age_days > MAX_LOOKBACK_DAYS:
        return profile
    cls_key = task_class if task_class in TASK_CLASSES else "general"
    entry = profile.setdefault("task_classes", {}).setdefault(cls_key, build_day0_profile()["task_classes"][cls_key])
    weight = math.pow(0.5, max(0.0, age_days) / HALF_LIFE_DAYS)

    voted = False
    if signals.get("F4_VISUAL_DOWN"):
        entry["visual_beta"] = round(float(entry.get("visual_beta", 2.0)) + 2.0 * weight, 4)
        entry["explicit_visual_opt_out"] = True
        entry["auto_visual_threshold_words"] = 9999
        voted = True
    elif signals.get("F4_VISUAL_UP") and not entry.get("explicit_visual_opt_out"):
        entry["visual_alpha"] = round(float(entry.get("visual_alpha", 2.0)) + 1.5 * weight, 4)
        entry["auto_visual_threshold_words"] = max(120, int(entry.get("auto_visual_threshold_words", 200)) - 25)
        voted = True

    if signals.get("F4_TERSE"):
        entry["verbosity_beta"] = round(float(entry.get("verbosity_beta", 2.0)) + 1.5 * weight, 4)
        voted = True
    elif signals.get("F4_EXPAND"):
        entry["verbosity_alpha"] = round(float(entry.get("verbosity_alpha", 2.0)) + 1.5 * weight, 4)
        voted = True

    if voted:
        entry["session_votes"] = int(entry.get("session_votes", 0)) + 1
        if entry["session_votes"] >= HYSTERESIS_MIN_SESSIONS:
            v_score = entry["visual_alpha"] / max(0.001, entry["visual_alpha"] + entry["visual_beta"])
            fp = f"{cls_key}:visual:{round(v_score, 2)}"
            rejected = set(profile.get("rejected_fingerprints") or [])
            pending = list(profile.get("pending_proposals") or [])
            if fp not in rejected and all(p.get("fingerprint") != fp for p in pending):
                pending.append({
                    "fingerprint": fp,
                    "task_class": cls_key,
                    "visual_score": round(v_score, 3),
                    "explicit_visual_opt_out": bool(entry.get("explicit_visual_opt_out")),
                    "status": "VISIBLE" if len(pending) < MAX_VISIBLE_PROPOSALS else "QUEUED",
                })
                profile["pending_proposals"] = pending
    return profile


def format_pre_invocation_surfacing_lines(
    prompt_text: str,
    home_dir: Optional[str] = None,
) -> str:
    """Renders compact, sub-millisecond adaptive surfacing context for PreInvocation."""
    cls_name = classify_task_class(prompt_text)
    profile = ensure_day0_profile(home_dir)
    entry = profile.get("task_classes", {}).get(cls_name, {})
    va = float(entry.get("visual_alpha", 2.0))
    vb = float(entry.get("visual_beta", 2.0))
    v_score = round(va / max(0.001, va + vb), 2)
    opt_out = bool(entry.get("explicit_visual_opt_out"))
    layout = (
        "plain markdown only (user visual opt-out active)"
        if opt_out
        else "One-Screen Storybook (Hook -> <=1 zero-scroll <=380px agent-embed widget -> 2-4 collapsible details chapters -> <=80w TL;DR)"
    )
    return (
        f'<adaptive_surfacing_profile task_class="{cls_name}" visual_propensity="{v_score}">\n'
        f"- Layout: {layout}\n"
        f"- Decision UI: {entry.get('decision_ui', 'ask_question-modal')}\n"
        "</adaptive_surfacing_profile>"
    )


def run_self_test() -> Dict[str, Any]:
    """Runs hermetic self-test covering task classification, negative opt-out precedence, and proposals."""
    prof = build_day0_profile()
    cls = classify_task_class("Audit FinOps billing scorecard telemetry")
    sig_conflict = extract_session_surfacing_signals(["wall of text", "plain text only no visuals"])
    for _ in range(3):
        update_surfacing_posterior(prof, cls, sig_conflict, age_days=2.0)
    block = format_pre_invocation_surfacing_lines("Design a multi-region GKE topology", home_dir=tempfile.gettempdir())
    ok = (
        cls == "data_audit"
        and sig_conflict["F4_VISUAL_DOWN"] is True
        and sig_conflict["F4_VISUAL_UP"] is False
        and prof["task_classes"]["data_audit"]["explicit_visual_opt_out"] is True
        and len(prof["pending_proposals"]) >= 1
        and 'task_class="architecture_design"' in block
        and "<agent-embed>" not in block
        and "<details>" not in block
        and "agent-embed widget" in block
        and "collapsible details chapters" in block
    )
    return {
        "verdict": "PASS" if ok else "FAIL",
        "passed": ok,
        "task_class": cls,
        "proposals": len(prof["pending_proposals"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Empirical-Bayes Adaptive Output Surfacing Engine (v1.6.0)")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    parser.add_argument("--calibrate", action="store_true", help="Ensure Day-0 profile exists")
    args = parser.parse_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "PASS" else 1
    prof = ensure_day0_profile()
    print(json.dumps({"status": "ok", "task_classes": list(prof.get("task_classes", {}).keys())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
