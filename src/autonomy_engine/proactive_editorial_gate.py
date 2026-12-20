#!/usr/bin/env python3
"""Sessions + Opt-In Action-Only Gmail Proactive Editorial Gate (`proactive_editorial_gate.py` v1.8.1).

Role:
  Clean-Room Proactive Signal Correlator, Presence Gate, Action-Only Gmail Classifier
  & Session Completeness Editorial Filter (`src/autonomy_engine/proactive_editorial_gate.py`).

Purpose:
  Implements deterministic delta-fingerprinting, 4-hour presence idle-sleep gating,
  opt-in Gmail connector gating (`gmail_connector_enabled=False` by default — zero
  Gmail candidates unless explicitly enabled), strict `"informational"` vs
  `"action_required"` email classification (dropping FYI, newsletters, receipts,
  alerts, calendar notifications, status digests, and pure thank-yous), structured
  action extraction (`actionType`, `actionSummary`, optional `deadlineHint`),
  internal Antigravity session completeness auditing (`session_audits` ->
  `kind: "incomplete_task"` with `gaps`, `editedFiles`, and 1-click resume prompt,
  auto-retiring on `complete: true` or archived sessions), and optional packed
  `gemini-decision-1` (`PublicDecisionClient`) `noul` + `choice` refinement.

How It Is Used:
  - Imported by `src/mcp_servers/proactive_ctl_mcp.py` and
    `src/hooks/proactive_session_auditor.py`, and invoked by
    `plugins/agy-proactive/sidecars/proactive-engine/main.mjs` via `--evaluate-stdin`.
  - Hermetic self-test:
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/autonomy_engine/proactive_editorial_gate.py --self-test`
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

sys.dont_write_bytecode = True

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.dirname(_HERE)
for _p in (_HERE, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from autonomy_engine.public_decision_client import (  # noqa: E402
    DecisionQuestion,
    PublicDecisionClient,
    get_shared_decision_client,
)
from utils.runtime_paths import resolve_plugin_data_dir  # noqa: E402

MAX_EXPLICIT_RULES_CHARS = 4000
MAX_LEARNED_PREFS_CHARS = 2500
DEFAULT_IDLE_SLEEP_MS = 4 * 60 * 60 * 1000
DEFAULT_INACTIVITY_AUTO_PAUSE_MS = 7 * 24 * 60 * 60 * 1000
DEFAULT_SESSION_STALE_MIN_MS = 45 * 60 * 1000
DEFAULT_SURFACE_THRESHOLD = 70
DEFAULT_COLD_EMAIL_THRESHOLD = 75

EXPLICIT_HEADER = "## Explicit Rules"
LEARNED_HEADER = "## Learned Preferences"

VALID_ACTION_TYPES = ("approve", "reply", "review", "decide", "schedule", "task")

ACTION_TYPE_CRITERIA: Dict[str, str] = {
    "approve": "User must approve, authorize, or sign off on a request, budget, PR, or access grant.",
    "review": "User must review, evaluate, inspect, or provide feedback on a doc, code, or proposal.",
    "decide": "User must make a choice or decision between options or give a final yes/no call.",
    "schedule": "User must schedule, reschedule, or confirm availability for a meeting or call.",
    "task": "User is asked to perform a concrete task, deliver an artifact, fix an issue, or submit data.",
    "reply": "User must answer a direct question, confirm details, or send an expected reply.",
}

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "your", "have",
    "been", "will", "about", "into", "after", "before", "update", "re", "fwd",
    "session", "email", "mail", "thread", "please", "thanks", "hello", "hi",
})

_URGENCY_TERMS = frozenset({
    "urgent", "asap", "blocker", "blocked", "outage", "incident", "deadline",
    "today", "eod", "approval", "approve", "action required", "follow up",
    "follow-up", "waiting", "review", "confirm", "p0", "p1", "sev0", "sev1",
})

_NOISE_SENDERS = (
    "noreply@",
    "no-reply@",
    "donotreply@",
    "do-not-reply@",
    "notifications@",
    "mailer-daemon@",
    "newsletter@",
    "marketing@",
    "digest@",
    "automated@",
    "billing-noreply@",
    "calendar-notification@",
    "receipts@",
    "updates@",
    "alerts@",
    "news@",
)

_INFORMATIONAL_SUBJECT_OR_BODY_RE = re.compile(
    r"(?:"
    r"^\s*fyi\b[:\s-]*"
    r"|\bfor\s+your\s+information\b"
    r"|\bno\s+action\s+(?:needed|required|necessary)\b"
    r"|\bjust\s+(?:sharing|an\s+update|letting\s+you\s+know|a\s+heads[- ]?up)\b"
    r"|\b(?:weekly|daily|monthly|status)\s+(?:digest|summary|roundup|report|newsletter|bulletin)\b"
    r"|\bnewsletter\b|\bunsubscribe\b|\btop\s+stories\b"
    r"|\b(?:payment|order|shipping|delivery)\s+(?:receipt|confirmation|notification)\b"
    r"|\byour\s+(?:receipt|invoice\s+is\s+paid|statement\s+is\s+ready)\b"
    r"|\b(?:accepted|declined|tentative|updated\s+invitation|canceled\s+event)\s*:"
    r"|\bcalendar\s+notification\b"
    r"|\b(?:automatic\s+reply|out\s+of\s+office|auto[- ]?reply)\b"
    r"|\b(?:build\s+passed|deployment\s+succeeded|maintenance\s+completed|new\s+sign[- ]?in\s+detected)\b"
    r")",
    re.IGNORECASE,
)

_PURE_THANK_YOU_RE = re.compile(
    r"^\s*(?:thanks(?:\s+(?:a\s+lot|so\s+much|everyone|all|again))?|thank\s+you(?:\s+(?:so\s+much|all))?|"
    r"got\s+it|sounds\s+good|noted|acknowledged|awesome|great|cheers|np|no\s+problem|will\s+do|appreciate\s+it)"
    r"[!.,\s]*$",
    re.IGNORECASE,
)

_ACTION_TYPE_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("approve", re.compile(r"\b(?:approve|approval|sign[- ]?off|authorize|authorization|budget\s+sign|grant\s+access)\b", re.IGNORECASE)),
    ("decide", re.compile(r"\b(?:decide|decision|choose|pick\s+(?:an?\s+)?option|final\s+call|which\s+(?:option|approach|one)|do\s+we\s+go\s+with)\b", re.IGNORECASE)),
    ("schedule", re.compile(r"\b(?:schedule|reschedule|availability|time\s+slot|book\s+a\s+(?:call|meeting)|when\s+can\s+we\s+meet|sync\s+up\s+on)\b", re.IGNORECASE)),
    ("review", re.compile(r"\b(?:review|ptal|take\s+a\s+look|give\s+feedback|your\s+feedback|comment\s+on|proofread|audit\s+this)\b", re.IGNORECASE)),
    ("task", re.compile(
        r"\b(?:action\s+required|please\s+(?:send|share|update|complete|submit|fill|provide|upload|fix|deploy|create|add|prepare)|"
        r"need(?:s)?\s+you\s+to|assigned\s+to\s+you|can\s+you\s+(?:send|share|update|complete|submit|fill|provide|fix|deploy|prepare)|"
        r"could\s+you\s+(?:send|share|update|complete|submit|provide|fix))\b",
        re.IGNORECASE,
    )),
    ("reply", re.compile(
        r"\b(?:confirm|let\s+me\s+know|please\s+reply|please\s+respond|rsvp|waiting\s+(?:on|for)\s+(?:you|your)|"
        r"can\s+you|could\s+you|would\s+you|thoughts\?|eta\?|status\?)\b",
        re.IGNORECASE,
    )),
)

_DEADLINE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b((?:by|before|due)\s+(?:eod|cob|end\s+of\s+(?:day|week|month)|today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}(?::\d{2})?\s*(?:am|pm)(?:\s*[a-z]{2,4})?|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?|\d{4}-\d{2}-\d{2}))\b", re.IGNORECASE),
    re.compile(r"\b(due\s+(?:today|tomorrow|friday|eod|this\s+week))\b", re.IGNORECASE),
    re.compile(r"\b(by\s+end\s+of\s+day|today\s+before\s+\d{1,2}\s*(?:am|pm)|asap)\b", re.IGNORECASE),
)

_ACTION_VERB_LABELS = {
    "approve": "Approve",
    "reply": "Reply",
    "review": "Review",
    "decide": "Decide",
    "schedule": "Schedule",
    "task": "Complete",
}


def resolve_proactive_data_dir(
    ensure_dir: bool = True,
    env: Optional[Mapping[str, str]] = None,
) -> pathlib.Path:
    """Resolves isolated `${PLUGIN_DATA}/proactive` storage root."""
    base = resolve_plugin_data_dir(fallback_subdir="agy-proactive", ensure_dir=ensure_dir, env=dict(env) if env else None)
    pdir = base / "proactive"
    if ensure_dir:
        try:
            pdir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return pdir


def parse_preferences_markdown(raw_md: str) -> Dict[str, Any]:
    """Splits `preferences.md` into user-owned `explicit_rules` and swarm-owned `learned_preferences`."""
    text = str(raw_md or "")
    explicit_lines: List[str] = []
    learned_lines: List[str] = []
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.lower() == EXPLICIT_HEADER.lower():
            section = "explicit"
            continue
        if stripped.lower() == LEARNED_HEADER.lower():
            section = "learned"
            continue
        if stripped.startswith("## "):
            section = ""
            continue
        if section == "explicit":
            explicit_lines.append(line)
        elif section == "learned":
            learned_lines.append(line)

    explicit = "\n".join(explicit_lines).strip()[:MAX_EXPLICIT_RULES_CHARS]
    learned = "\n".join(learned_lines).strip()[:MAX_LEARNED_PREFS_CHARS]

    skip_terms: List[str] = []
    focus_terms: List[str] = []
    for block, allow_focus in ((explicit, True), (learned, False)):
        for line in block.splitlines():
            low = line.strip().lower().lstrip("-*• ").strip()
            if not low:
                continue
            m_skip = re.match(r"^(?:skip|ignore|mute|hide|avoid)\s*:?\s*(.+)$", low)
            if m_skip:
                term = m_skip.group(1).strip().strip("\"'")
                if len(term) >= 3:
                    skip_terms.append(term)
                continue
            if allow_focus:
                m_focus = re.match(r"^(?:focus|prioritize|watch|highlight)\s*:?\s*(.+)$", low)
                if m_focus:
                    term = m_focus.group(1).strip().strip("\"'")
                    if len(term) >= 3:
                        focus_terms.append(term)

    return {
        "explicit_rules": explicit,
        "learned_preferences": learned,
        "skip_terms": sorted(set(skip_terms)),
        "focus_terms": sorted(set(focus_terms)),
    }


def render_preferences_markdown(explicit_rules: str, learned_preferences: str) -> str:
    """Renders canonical `preferences.md` preserving explicit-vs-learned ownership caps."""
    exp = str(explicit_rules or "").strip()[:MAX_EXPLICIT_RULES_CHARS]
    lrn = str(learned_preferences or "").strip()[:MAX_LEARNED_PREFS_CHARS]
    return (
        "# Proactive Preferences (Sessions + Opt-In Gmail)\n\n"
        f"{EXPLICIT_HEADER}\n"
        f"{exp if exp else '- Focus: incomplete coding sessions and action-required emails'}\n\n"
        f"{LEARNED_HEADER}\n"
        f"{lrn if lrn else '- (No learned suppressions yet)'}\n"
    )


def _latest_audits_by_conversation(
    session_audits: Sequence[Mapping[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Reduces raw JSONL session audit stream to the latest audit per `conversationId`."""
    latest: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
    for idx, raw in enumerate(session_audits or []):
        if not isinstance(raw, Mapping):
            continue
        cid = str(raw.get("conversationId") or raw.get("conversation_id") or "").strip()
        if not cid:
            continue
        try:
            ts = int(raw.get("timestampMs") or raw.get("timestamp_ms") or 0)
        except (TypeError, ValueError):
            ts = 0
        prev = latest.get(cid)
        if prev is None or (ts, idx) >= (prev[0], prev[1]):
            latest[cid] = (ts, idx, dict(raw))
    return {cid: entry[2] for cid, entry in latest.items()}


def compute_signal_fingerprint(
    sessions: Sequence[Mapping[str, Any]],
    gmail_unread: Sequence[Mapping[str, Any]],
    gmail_sent: Sequence[Mapping[str, Any]] = (),
    session_audits: Sequence[Mapping[str, Any]] = (),
    gmail_connector_enabled: bool = False,
) -> str:
    """Computes deterministic SHA-256 fingerprint across sessions, audits, and opt-in Gmail deltas."""
    latest_audits = _latest_audits_by_conversation(session_audits)
    canon = {
        "gmail_connector_enabled": bool(gmail_connector_enabled),
        "sessions": sorted(
            [
                {
                    "id": str(s.get("id") or ""),
                    "runState": str(((s.get("state") or {}) if isinstance(s.get("state"), dict) else {}).get("runState") or s.get("runState") or ""),
                    "updateTime": str(((s.get("state") or {}) if isinstance(s.get("state"), dict) else {}).get("updateTime") or s.get("updateTime") or ""),
                    "archived": bool(((s.get("annotations") or {}) if isinstance(s.get("annotations"), dict) else {}).get("archived") or s.get("archived") or False),
                }
                for s in (sessions or [])
                if isinstance(s, Mapping)
            ],
            key=lambda x: x["id"],
        ),
        "session_audits": sorted(
            [
                {
                    "conversationId": cid,
                    "complete": bool(a.get("complete", True)),
                    "timestampMs": int(a.get("timestampMs") or 0),
                    "gaps": [str(g) for g in (a.get("gaps") or [])],
                }
                for cid, a in latest_audits.items()
            ],
            key=lambda x: x["conversationId"],
        ),
        "gmail_unread": sorted(
            [
                {
                    "id": str(m.get("id") or ""),
                    "threadId": str(m.get("threadId") or ""),
                    "date": str(m.get("date") or ""),
                }
                for m in (gmail_unread or [])
                if isinstance(m, Mapping)
            ],
            key=lambda x: (x["threadId"], x["id"]),
        ) if gmail_connector_enabled else [],
        "gmail_sent": sorted(
            [
                {
                    "id": str(m.get("id") or ""),
                    "threadId": str(m.get("threadId") or ""),
                }
                for m in (gmail_sent or [])
                if isinstance(m, Mapping)
            ],
            key=lambda x: (x["threadId"], x["id"]),
        ) if gmail_connector_enabled else [],
    }
    encoded = json.dumps(canon, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def evaluate_presence_sleep(
    last_human_activity_ms: Optional[float],
    now_ms: Optional[float] = None,
    idle_sleep_ms: int = DEFAULT_IDLE_SLEEP_MS,
    auto_pause_ms: int = DEFAULT_INACTIVITY_AUTO_PAUSE_MS,
) -> Dict[str, Any]:
    """Determines whether background scans should run, sleep (4h idle), or auto-pause (7d)."""
    now = float(now_ms if now_ms is not None else time.time() * 1000.0)
    if not last_human_activity_ms or last_human_activity_ms <= 0:
        return {"state": "active", "idle_ms": 0, "should_scan": True}
    idle_ms = max(0.0, now - float(last_human_activity_ms))
    if idle_ms >= auto_pause_ms:
        return {"state": "auto_paused_7d", "idle_ms": int(idle_ms), "should_scan": False}
    if idle_ms >= idle_sleep_ms:
        return {"state": "idle_sleep", "idle_ms": int(idle_ms), "should_scan": False}
    return {"state": "active", "idle_ms": int(idle_ms), "should_scan": True}


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9_-]{2,}", str(text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def _parse_iso_ms(raw: str) -> Optional[float]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        from datetime import datetime
        if txt.endswith("Z"):
            txt = txt[:-1] + "+00:00"
        return datetime.fromisoformat(txt).timestamp() * 1000.0
    except ValueError:
        return None


def _is_noise_sender(sender: str) -> bool:
    low = str(sender or "").lower()
    return any(tok in low for tok in _NOISE_SENDERS)


def _matches_any_term(haystack: str, terms: Sequence[str]) -> Optional[str]:
    low = str(haystack or "").lower()
    for term in terms:
        if term and term in low:
            return term
    return None


def _extract_deadline_hint(text: str) -> str:
    for pat in _DEADLINE_PATTERNS:
        m = pat.search(text)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def _build_action_summary(
    action_type: str,
    subject: str,
    snippet: str,
    sender: str,
    deadline_hint: str,
) -> str:
    verb = _ACTION_VERB_LABELS.get(action_type, "Handle")
    clean_subj = re.sub(r"^(?:(?:re|fwd|fw)\s*:\s*)+", "", str(subject or ""), flags=re.IGNORECASE).strip()
    clean_subj = re.sub(r"^(?:urgent|action\s+required|important)\s*[:\-]\s*", "", clean_subj, flags=re.IGNORECASE).strip()
    clean_snip = re.sub(r"\s+", " ", str(snippet or "")).strip()

    # Prefer the specific sentence containing a question or explicit ask in snippet
    focus_clause = ""
    if clean_snip:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_snip) if s.strip()]
        for sent in sentences:
            if "?" in sent or any(p.search(sent) for _, p in _ACTION_TYPE_PATTERNS):
                focus_clause = sent
                break
        if not focus_clause:
            focus_clause = sentences[0] if sentences else clean_snip

    sender_short = sender.split("<")[0].strip().strip('"') or sender
    if len(sender_short) > 32 and "@" in sender_short:
        sender_short = sender_short.split("@", 1)[0]

    if focus_clause and len(focus_clause) >= 12:
        summary = f"{verb} ({clean_subj or sender_short}): {focus_clause}"
    else:
        summary = f"{verb}: {clean_subj or 'unread message'}"
        if sender_short:
            summary += f" from {sender_short}"

    if deadline_hint and deadline_hint.lower() not in summary.lower():
        summary = f"{summary.rstrip('.')} ({deadline_hint})"
    return summary[:150]


def classify_gmail_actionability(
    msg: Mapping[str, Any],
    linked_session: Optional[Mapping[str, Any]],
    prefs: Mapping[str, Any],
) -> Dict[str, Any]:
    """Deterministically classifies unread Gmail into `informational` vs `action_required`."""
    sender = str(msg.get("from") or "").strip()
    subject = str(msg.get("subject") or "").strip()
    snippet = str(msg.get("snippet") or "").strip()
    combined = f"{sender} {subject} {snippet}"
    body_text = f"{subject}. {snippet}".strip()

    if _is_noise_sender(sender):
        return {
            "classification": "informational",
            "actionType": "",
            "actionSummary": "",
            "deadlineHint": "",
            "priority": 10,
            "confidence": 15,
            "reason": "automated_sender_dropped",
            "hard_drop": True,
        }

    skipped = _matches_any_term(combined, prefs.get("skip_terms") or ())
    if skipped:
        return {
            "classification": "informational",
            "actionType": "",
            "actionSummary": "",
            "deadlineHint": "",
            "priority": 10,
            "confidence": 15,
            "reason": f"suppressed_by_rule:{skipped}",
            "hard_drop": True,
        }

    if _PURE_THANK_YOU_RE.match(snippet) and "?" not in subject:
        return {
            "classification": "informational",
            "actionType": "",
            "actionSummary": "",
            "deadlineHint": "",
            "priority": 15,
            "confidence": 20,
            "reason": "informational_acknowledgment",
            "hard_drop": False,
        }

    matched_action_type = ""
    for atype, pat in _ACTION_TYPE_PATTERNS:
        if pat.search(body_text):
            matched_action_type = atype
            break
    if not matched_action_type and ("?" in subject or "?" in snippet):
        matched_action_type = "reply"

    info_hit = bool(_INFORMATIONAL_SUBJECT_OR_BODY_RE.search(body_text))
    explicit_no_action = bool(re.search(r"\bno\s+action\s+(?:needed|required|necessary)\b", body_text, re.IGNORECASE))

    if explicit_no_action or (info_hit and not matched_action_type):
        return {
            "classification": "informational",
            "actionType": "",
            "actionSummary": "",
            "deadlineHint": "",
            "priority": 18,
            "confidence": 22,
            "reason": "informational_fyi_or_digest",
            "hard_drop": False,
        }

    if not matched_action_type:
        return {
            "classification": "informational",
            "actionType": "",
            "actionSummary": "",
            "deadlineHint": "",
            "priority": 28,
            "confidence": 32,
            "reason": "informational_no_action_ask",
            "hard_drop": False,
        }

    deadline_hint = _extract_deadline_hint(body_text)
    priority = 66
    confidence = 78
    reasons: List[str] = [f"action_{matched_action_type}"]

    if linked_session:
        priority += 14
        confidence += 10
        reasons.append("linked_active_session")
    focus_hit = _matches_any_term(combined, prefs.get("focus_terms") or ())
    if focus_hit:
        priority += 12
        confidence += 8
        reasons.append(f"focus_match:{focus_hit}")
    if any(u in body_text.lower() for u in _URGENCY_TERMS):
        priority += 10
        confidence += 6
        reasons.append("urgent_signal")
    if deadline_hint:
        priority += 8
        confidence += 6
        reasons.append("explicit_deadline")
    if "?" in snippet or "?" in subject:
        priority += 4
        confidence += 4

    summary = _build_action_summary(matched_action_type, subject, snippet, sender, deadline_hint)
    return {
        "classification": "action_required",
        "actionType": matched_action_type,
        "actionSummary": summary,
        "deadlineHint": deadline_hint,
        "priority": min(100, priority),
        "confidence": min(100, confidence),
        "reason": ",".join(reasons),
        "hard_drop": False,
    }


def _deterministic_score_session(
    sess: Mapping[str, Any],
    now_ms: float,
    prefs: Mapping[str, Any],
) -> Tuple[int, int, str]:
    title = str(sess.get("title") or sess.get("summary") or "")
    run_state = str(sess.get("runState") or "RUN_STATE_IDLE")
    update_ms = _parse_iso_ms(str(sess.get("updateTime") or ""))
    age_ms = max(0.0, now_ms - update_ms) if update_ms else 0.0

    skipped = _matches_any_term(title, prefs.get("skip_terms") or ())
    if skipped:
        return 10, 20, f"suppressed_by_rule:{skipped}"
    if run_state == "RUN_STATE_RUNNING":
        return 30, 40, "currently_running"

    priority = 55
    confidence = 62
    reasons: List[str] = []

    tags = [str(t).lower() for t in (sess.get("tags") or [])]
    if "needs_review" in tags or "waiting" in tags:
        priority += 24
        confidence += 22
        reasons.append("tagged_needs_review")
    elif age_ms >= DEFAULT_SESSION_STALE_MIN_MS and age_ms <= 72 * 3600 * 1000:
        priority += 16
        confidence += 14
        reasons.append("idle_followup_window")
    focus_hit = _matches_any_term(title, prefs.get("focus_terms") or ())
    if focus_hit:
        priority += 15
        confidence += 12
        reasons.append(f"focus_match:{focus_hit}")

    return min(100, priority), min(100, confidence), ",".join(reasons) or "open_session"


def _apply_decision_editorial_gate(
    candidates: List[Dict[str, Any]],
    prefs: Mapping[str, Any],
    client: Optional[PublicDecisionClient],
) -> str:
    """Optionally refines action-required vs informational and `actionType` via packed `gemini-decision-1`."""
    if not candidates or client is None or not client.is_enabled():
        return "deterministic"

    lines = [
        f"Explicit Rules:\n{prefs.get('explicit_rules') or '(none)'}",
        f"Learned Suppressions:\n{prefs.get('learned_preferences') or '(none)'}",
        "Candidates:",
    ]
    questions: List[DecisionQuestion] = []
    for idx, c in enumerate(candidates[:20]):
        cid = f"c{idx}"
        if c["source"] == "gmail":
            lines.append(
                f"[{cid}] source=gmail from={c.get('from', '')!r} subject={c['title']!r} "
                f"snippet={c.get('snippet', c['subtitle'])!r} linked={bool(c.get('relatedConversationId'))}"
            )
            questions.append(
                DecisionQuestion(
                    qid=cid,
                    qtype="noul",
                    instructions=(
                        f"Does email [{cid}] require concrete action from the user (approve, reply, review, decide, "
                        "schedule, or complete a task)? Answer false for informational/FYI/digests/receipts/thank-yous."
                    ),
                )
            )
            questions.append(
                DecisionQuestion(
                    qid=f"{cid}_type",
                    qtype="choice",
                    instructions=f"What is the primary user action type required for email [{cid}]?",
                    criteria=ACTION_TYPE_CRITERIA,
                )
            )
        else:
            gaps_txt = "; ".join(c.get("gaps") or [])
            lines.append(
                f"[{cid}] source=session kind={c.get('kind', 'followup')} title={c['title']!r} "
                f"subtitle={c['subtitle']!r} gaps={gaps_txt!r}"
            )
            questions.append(
                DecisionQuestion(
                    qid=cid,
                    qtype="noul",
                    instructions=(
                        f"Should session candidate [{cid}] be surfaced to prompt the user back? "
                        "Answer true for unfinished coding tasks with concrete gaps or sessions waiting for review."
                    ),
                )
            )

    res = client.decide("\n".join(lines), questions)
    if not res.ok:
        return f"deterministic_fallback:{res.source}"

    for idx, c in enumerate(candidates[:20]):
        cid = f"c{idx}"
        ans = res.get(cid)
        if ans is not None and ans.probability is not None:
            prob_pct = int(round(ans.probability * 100.0))
            c["decision_probability"] = round(ans.probability, 4)
            c["editorial_source"] = f"decision_api:{res.source}"
            if c["source"] == "gmail":
                if ans.probability < 0.50:
                    c["classification"] = "informational"
                    c["confidence"] = min(40, prob_pct)
                    c["priority"] = min(35, prob_pct)
                else:
                    c["classification"] = "action_required"
                    c["confidence"] = int(round((max(c["confidence"], 65) * 0.35) + (prob_pct * 0.65)))
                    c["priority"] = int(round((max(c["priority"], 65) * 0.45) + (prob_pct * 0.55)))
                    type_ans = res.get(f"{cid}_type")
                    if type_ans and type_ans.selected in VALID_ACTION_TYPES:
                        c["actionType"] = type_ans.selected
                    elif not c.get("actionType"):
                        c["actionType"] = "reply"
                    c["actionSummary"] = _build_action_summary(
                        c["actionType"],
                        c["title"],
                        c.get("snippet") or "",
                        c.get("from") or "",
                        c.get("deadlineHint") or "",
                    )
            else:
                c["confidence"] = int(round((c["confidence"] * 0.4) + (prob_pct * 0.6)))
                c["priority"] = int(round((c["priority"] * 0.5) + (prob_pct * 0.5)))
    return f"decision_api:{res.source}"


def correlate_and_score_candidates(
    sessions: Sequence[Mapping[str, Any]],
    gmail_unread: Sequence[Mapping[str, Any]],
    gmail_sent: Sequence[Mapping[str, Any]] = (),
    preferences_md: str = "",
    *,
    gmail_connector_enabled: bool = False,
    session_audits: Sequence[Mapping[str, Any]] = (),
    allow_gmail_drafts: bool = True,
    max_items: int = 10,
    now_ms: Optional[float] = None,
    client: Optional[PublicDecisionClient] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Correlates Antigravity session audits + opt-in action-only Gmail and returns ranked items."""
    now = float(now_ms if now_ms is not None else time.time() * 1000.0)
    prefs = parse_preferences_markdown(preferences_md)
    latest_audits = _latest_audits_by_conversation(session_audits)

    sent_thread_ids = {
        str(m.get("threadId") or "").strip()
        for m in (gmail_sent or [])
        if isinstance(m, Mapping) and str(m.get("threadId") or "").strip()
    } if gmail_connector_enabled else set()

    normalized_sessions: Dict[str, Dict[str, Any]] = {}
    archived_session_ids: List[str] = []
    for raw in (sessions or []):
        if not isinstance(raw, Mapping):
            continue
        sid = str(raw.get("id") or "").strip()
        if not sid:
            continue
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), Mapping) else {}
        ann = raw.get("annotations") if isinstance(raw.get("annotations"), Mapping) else {}
        st = raw.get("state") if isinstance(raw.get("state"), Mapping) else {}
        tags = list(meta.get("tags") or []) + list(ann.get("tags") or []) + list(raw.get("tags") or [])
        tag_set = {str(t).strip().lower() for t in tags if str(t).strip()}
        if "proactive_bg" in tag_set or "proactive_internal_scan" in tag_set or "proactive_chat" in tag_set:
            continue
        archived = bool(ann.get("archived") or raw.get("archived"))
        if archived:
            archived_session_ids.append(sid)
            continue
        title = str(ann.get("title") or st.get("summary") or raw.get("title") or raw.get("summary") or f"Session {sid[:8]}").strip()
        normalized_sessions[sid] = {
            "id": sid,
            "title": title,
            "summary": str(st.get("summary") or raw.get("summary") or ""),
            "runState": str(st.get("runState") or raw.get("runState") or "RUN_STATE_IDLE"),
            "updateTime": str(st.get("updateTime") or raw.get("updateTime") or ""),
            "tags": sorted(tag_set),
            "tokens": _tokenize(title),
        }

    archived_set = set(archived_session_ids)
    auto_retired_threads: List[str] = []
    auto_retired_sessions: List[str] = list(archived_session_ids)
    informational_dropped = 0
    candidates: List[Dict[str, Any]] = []
    seen_threads: set[str] = set()

    active_client = client if client is not None else get_shared_decision_client(env=env)
    decision_enabled = active_client is not None and active_client.is_enabled()

    # 1. Opt-in Action-Only Gmail candidates (strictly skipped when gmail_connector_enabled is False)
    if gmail_connector_enabled:
        for msg in (gmail_unread or []):
            if not isinstance(msg, Mapping):
                continue
            mid = str(msg.get("id") or "").strip()
            tid = str(msg.get("threadId") or mid).strip()
            if not tid or tid in seen_threads:
                continue
            seen_threads.add(tid)
            if tid in sent_thread_ids:
                auto_retired_threads.append(tid)
                continue

            subject = str(msg.get("subject") or "(No subject)").strip()
            sender = str(msg.get("from") or "").strip()
            snippet = str(msg.get("snippet") or "").strip()
            msg_tokens = _tokenize(f"{subject} {snippet}")

            linked: Optional[Dict[str, Any]] = None
            best_overlap = 0
            for s in normalized_sessions.values():
                overlap = len(msg_tokens & s["tokens"])
                if overlap >= 2 and overlap > best_overlap:
                    best_overlap = overlap
                    linked = s

            cls = classify_gmail_actionability(msg, linked, prefs)
            if cls["hard_drop"]:
                informational_dropped += 1
                continue
            if cls["classification"] == "informational" and not decision_enabled:
                informational_dropped += 1
                continue

            action_type = cls["actionType"] or "reply"
            action_summary = cls["actionSummary"] or _build_action_summary(
                action_type, subject, snippet, sender, cls["deadlineHint"]
            )
            re_subj = subject if subject.lower().startswith("re:") else f"Re: {subject}"
            action_kind = "create_draft" if allow_gmail_drafts else "copy_reply"
            action_label = "Create Gmail Draft" if allow_gmail_drafts else "Draft Reply in Session"
            candidates.append({
                "id": f"gmail:{tid}",
                "source": "gmail",
                "kind": "action_required",
                "classification": cls["classification"],
                "actionType": action_type,
                "actionSummary": action_summary,
                "deadlineHint": cls["deadlineHint"],
                "title": subject[:110],
                "subtitle": f"From {sender}: {snippet[:140]}" if sender else snippet[:160],
                "snippet": snippet[:300],
                "from": sender,
                "gmailMessageId": mid,
                "gmailThreadId": tid,
                "relatedConversationId": linked["id"] if linked else "",
                "relatedConversationTitle": linked["title"] if linked else "",
                "priority": cls["priority"],
                "confidence": cls["confidence"],
                "reason": cls["reason"],
                "threshold": DEFAULT_SURFACE_THRESHOLD if linked else DEFAULT_COLD_EMAIL_THRESHOLD,
                "actionKind": action_kind,
                "actionLabel": action_label,
                "actionPrompt": (
                    f"Action required ({action_type}): {action_summary}. "
                    f"Review Gmail thread {tid} ({subject}) from {sender} and prepare a concise reply "
                    f"{'staged as a Gmail draft via gmail_draft (never auto-send)' if allow_gmail_drafts else 'for my review (do not send)'}."
                ),
                "draftPayload": {
                    "to": sender,
                    "subject": re_subj,
                    "body": f"Hi,\n\nThanks for reaching out regarding \"{subject}\". I am handling this ({action_type}) and will follow up shortly.\n",
                    "threadId": tid,
                    "inReplyTo": str(msg.get("messageId") or ""),
                },
                "status": "ready",
                "editorial_source": "deterministic",
            })

    # 2. Internal Antigravity Session Completeness Audits (join active sessions + standalone audits)
    seen_sids: set[str] = set()
    for cid, audit in latest_audits.items():
        if cid in archived_set:
            continue
        seen_sids.add(cid)
        if bool(audit.get("complete", True)):
            auto_retired_sessions.append(cid)
            continue

        sess = normalized_sessions.get(cid)
        title = (
            (sess["title"] if sess else "")
            or str(audit.get("title") or "").strip()
            or f"Session {cid[:8]}"
        )
        skipped = _matches_any_term(title, prefs.get("skip_terms") or ())
        if skipped:
            continue

        gaps = [str(g).strip() for g in (audit.get("gaps") or []) if str(g).strip()]
        if not gaps:
            auto_retired_sessions.append(cid)
            continue
        gap_kinds = [str(k) for k in (audit.get("gapKinds") or []) if str(k)]
        edited_files = [str(f) for f in (audit.get("editedFiles") or []) if str(f)]
        suggested_prompt = str(audit.get("suggestedPrompt") or "").strip() or (
            f"Resume \"{title}\" and resolve these remaining gaps: {'; '.join(gaps[:4])}."
        )
        focus_bonus = 8 if _matches_any_term(title, prefs.get("focus_terms") or ()) else 0
        candidates.append({
            "id": f"session:{cid}",
            "source": "session",
            "kind": "incomplete_task",
            "title": title[:110],
            "subtitle": f"Task incomplete · {len(gaps)} gap{'s' if len(gaps) != 1 else ''} detected",
            "gaps": gaps,
            "gapKinds": gap_kinds,
            "editedFiles": edited_files,
            "auditTimestampMs": int(audit.get("timestampMs") or 0),
            "from": "",
            "gmailMessageId": "",
            "gmailThreadId": "",
            "relatedConversationId": cid,
            "relatedConversationTitle": title,
            "priority": min(100, 84 + min(12, 4 * len(gaps)) + focus_bonus),
            "confidence": 94,
            "reason": "incomplete_task_audit:" + (",".join(gap_kinds) or "gaps"),
            "threshold": DEFAULT_SURFACE_THRESHOLD,
            "actionKind": "resume_incomplete",
            "actionLabel": "Prompt Session to Finish",
            "actionPrompt": suggested_prompt,
            "draftPayload": None,
            "status": "ready",
            "editorial_source": "deterministic",
        })

    # 3. Unaudited active sessions (only if tagged waiting/needs_review or stale follow-up)
    for sid, s in normalized_sessions.items():
        if sid in seen_sids:
            continue
        priority, confidence, reason = _deterministic_score_session(s, now, prefs)
        candidates.append({
            "id": f"session:{sid}",
            "source": "session",
            "kind": "followup",
            "title": s["title"][:110],
            "subtitle": f"{s['runState']} · Last updated {s['updateTime'] or 'recently'}",
            "gaps": [],
            "editedFiles": [],
            "from": "",
            "gmailMessageId": "",
            "gmailThreadId": "",
            "relatedConversationId": sid,
            "relatedConversationTitle": s["title"],
            "priority": priority,
            "confidence": confidence,
            "reason": reason,
            "threshold": DEFAULT_SURFACE_THRESHOLD,
            "actionKind": "open_session",
            "actionLabel": "Continue Session",
            "actionPrompt": f"Summarize current progress and next concrete action for session \"{s['title']}\".",
            "draftPayload": None,
            "status": "ready",
            "editorial_source": "deterministic",
        })

    gate_mode = _apply_decision_editorial_gate(candidates, prefs, active_client)

    ready: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for c in candidates:
        if c["source"] == "gmail" and c.get("classification") != "action_required":
            c["status"] = "dropped"
            dropped.append(c)
            informational_dropped += 1
            continue
        if c["confidence"] >= c["threshold"]:
            ready.append(c)
        else:
            c["status"] = "dropped"
            dropped.append(c)

    ready.sort(key=lambda x: (-int(x["priority"]), -int(x["confidence"]), x["id"]))
    capped = max(1, min(20, int(max_items)))
    return {
        "gate_mode": gate_mode,
        "gmail_connector_enabled": bool(gmail_connector_enabled),
        "fingerprint": compute_signal_fingerprint(
            sessions,
            gmail_unread,
            gmail_sent,
            session_audits=session_audits,
            gmail_connector_enabled=gmail_connector_enabled,
        ),
        "ready": ready[:capped],
        "held": ready[capped:],
        "dropped_count": len(dropped) + informational_dropped,
        "informational_dropped_count": informational_dropped,
        "auto_retired_threads": sorted(set(auto_retired_threads)),
        "auto_retired_sessions": sorted(set(auto_retired_sessions)),
        "archived_session_ids": sorted(set(archived_session_ids)),
    }


def run_self_test() -> Dict[str, Any]:
    """Runs hermetic self-test covering opt-in Gmail default-off, action-only filtering, and session completeness audits."""
    now = 1_765_000_000_000.0
    sessions = [
        {
            "id": "sess-billing-1",
            "annotations": {"title": "Cloud Billing Migration Plan", "archived": False},
            "state": {"runState": "RUN_STATE_IDLE", "updateTime": "2025-12-06T00:00:00Z"},
            "metadata": {"tags": []},
        },
        {
            "id": "sess-done-3",
            "annotations": {"title": "Auth Refactor", "archived": False},
            "state": {"runState": "RUN_STATE_IDLE", "updateTime": "2025-12-06T00:00:00Z"},
            "metadata": {"tags": ["needs_review"]},
        },
        {
            "id": "sess-old-2",
            "annotations": {"title": "Archived Thread", "archived": True},
        },
    ]
    session_audits = [
        {
            "conversationId": "sess-billing-1",
            "title": "Cloud Billing Migration Plan",
            "complete": False,
            "gaps": ["Unresolved failing command `pytest` (exit=1)", "Unresolved stubs introduced: mig.py (TODO)"],
            "gapKinds": ["failing_command", "unresolved_stubs"],
            "editedFiles": ["src/mig.py"],
            "suggestedPrompt": "Fix pytest failure and remove TODO stub in src/mig.py.",
            "timestampMs": 1000,
        },
        {
            "conversationId": "sess-done-3",
            "title": "Auth Refactor",
            "complete": False,
            "gaps": ["Unverified code edits"],
            "timestampMs": 1000,
        },
        {
            "conversationId": "sess-done-3",
            "title": "Auth Refactor",
            "complete": True,
            "gaps": [],
            "timestampMs": 2000,
        },
    ]
    gmail_unread = [
        {
            "id": "m1",
            "threadId": "t1",
            "from": "alice@example.com",
            "subject": "Cloud Billing Migration Plan approval needed",
            "snippet": "Please approve the Q4 migration timeline by Friday.",
        },
        {
            "id": "m2",
            "threadId": "t2",
            "from": "colleague@example.com",
            "subject": "FYI: Weekly engineering status digest",
            "snippet": "Just sharing notes from Monday, no action required.",
        },
        {
            "id": "m3",
            "threadId": "t3",
            "from": "bob@example.com",
            "subject": "Already answered thread",
            "snippet": "Can you confirm?",
        },
    ]
    gmail_sent = [{"id": "s3", "threadId": "t3"}]
    prefs_md = render_preferences_markdown("- Focus: billing migration", "")

    # 1. Default off: zero Gmail items emitted
    res_off = correlate_and_score_candidates(
        sessions,
        gmail_unread,
        gmail_sent,
        prefs_md,
        session_audits=session_audits,
        now_ms=now,
        env={"AGY_DECISION_MODE": "off"},
    )
    # 2. Opt-in enabled: informational email dropped, action-required email summarized
    res_on = correlate_and_score_candidates(
        sessions,
        gmail_unread,
        gmail_sent,
        prefs_md,
        gmail_connector_enabled=True,
        session_audits=session_audits,
        allow_gmail_drafts=True,
        now_ms=now,
        env={"AGY_DECISION_MODE": "off"},
    )

    off_ids = [i["id"] for i in res_off["ready"]]
    on_ids = [i["id"] for i in res_on["ready"]]
    gmail_item = next((i for i in res_on["ready"] if i["id"] == "gmail:t1"), None)
    sess_item = next((i for i in res_on["ready"] if i["id"] == "session:sess-billing-1"), None)
    pres_active = evaluate_presence_sleep(now - 60_000, now_ms=now)
    pres_sleep = evaluate_presence_sleep(now - 5 * 3600 * 1000, now_ms=now)

    ok = (
        not any(i.startswith("gmail:") for i in off_ids)
        and "session:sess-billing-1" in off_ids
        and "session:sess-done-3" not in off_ids
        and "sess-done-3" in res_off["auto_retired_sessions"]
        and "gmail:t1" in on_ids
        and "gmail:t2" not in on_ids
        and "gmail:t3" not in on_ids
        and gmail_item is not None
        and gmail_item["actionType"] == "approve"
        and bool(gmail_item["actionSummary"])
        and "friday" in gmail_item["deadlineHint"].lower()
        and gmail_item["relatedConversationId"] == "sess-billing-1"
        and sess_item is not None
        and sess_item["kind"] == "incomplete_task"
        and len(sess_item["gaps"]) == 2
        and sess_item["actionLabel"] == "Prompt Session to Finish"
        and "t3" in res_on["auto_retired_threads"]
        and "sess-old-2" in res_on["archived_session_ids"]
        and pres_active["should_scan"] is True
        and pres_sleep["should_scan"] is False
    )
    return {
        "verdict": "PASS" if ok else "FAIL",
        "off_ready_ids": off_ids,
        "on_ready_ids": on_ids,
        "gmail_action_type": gmail_item["actionType"] if gmail_item else "",
        "gmail_deadline": gmail_item["deadlineHint"] if gmail_item else "",
        "auto_retired_sessions": res_on["auto_retired_sessions"],
        "presence_sleep_state": pres_sleep["state"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sessions + Opt-In Action-Only Gmail Proactive Editorial Gate")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    parser.add_argument("--evaluate-stdin", action="store_true", help="Read JSON payload from stdin and emit scored items")
    args = parser.parse_args()

    if args.self_test:
        out = run_self_test()
        print(json.dumps(out, indent=2))
        return 0 if out["verdict"] == "PASS" else 1

    if args.evaluate_stdin:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        res = correlate_and_score_candidates(
            payload.get("sessions") or [],
            payload.get("gmail_unread") or [],
            payload.get("gmail_sent") or [],
            payload.get("preferences_md") or "",
            gmail_connector_enabled=bool(payload.get("gmail_connector_enabled", False)),
            session_audits=payload.get("session_audits") or [],
            allow_gmail_drafts=bool(payload.get("allow_gmail_drafts", True)),
            max_items=int(payload.get("max_items", 10)),
            now_ms=payload.get("now_ms"),
        )
        print(json.dumps(res))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
