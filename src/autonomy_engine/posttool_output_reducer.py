#!/usr/bin/env python3
"""Hybrid Anchor-Pinned + Lossless-Spool PostToolUse Output Reducer (`posttool_output_reducer.py` v1.7.0).

Role:
  Opt-In Surface-5 `PostToolUse` Context Reducer (`src/autonomy_engine/posttool_output_reducer.py`).

Purpose:
  Reduces verbose non-file-read/non-file-edit tool outputs (`>= AGY_POSTTOOL_MIN_BYTES`,
  default `4096` B) in a single packed `POST /v1beta/decisions` call (`gemini-decision-1`)
  when `AGY_DECISION_MODE` is `hybrid` or `live` and `GEMINI_API_KEY` is set.
  Preserves `100%` recall of critical diagnostics via Hybrid Anchor Pinning (Head `<= 20`
  lines, Tail `<= 20` lines, and deterministic Error/Traceback/Exception/FAIL/AssertionError/
  diff-hunk/exit-code anchors), packs up to `48` middle chunks as parallel `noul` questions,
  enforces recall-safe thresholds (`probability >= 0.30` OR `confidence < 0.70`), skips
  when byte savings are `< 15%`, and writes `100%` verbatim raw output to a lossless spool
  file under `<cache_dir>/posttool_spool/<sha256[:16]>.txt`.
  Strictly excludes file read/edit tools and verification subagents (`black-hat-goldfish`,
  `black-hat-judge`, `black-hat-critic`).

How It Is Used:
  - Invoked by `src/hooks/sentinel_dispatch.py` (`evaluate_post_tool_call`) and bridged by
    `src/hooks/multi_harness_hook_adapter.py` (`adapt_post_tool_use`).
  - Hermetic local self-test:
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/autonomy_engine/posttool_output_reducer.py --self-test`
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import math
import os
import pathlib
import re
import sys
import tempfile
import threading
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

sys.dont_write_bytecode = True

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from autonomy_engine.public_decision_client import (
    DecisionQuestion,
    PublicDecisionClient,
    get_shared_decision_client,
    is_decision_mode_enabled,
)

try:
    from utils.runtime_paths import resolve_cache_dir as _resolve_cache_dir
except ImportError:
    _resolve_cache_dir = None

DEFAULT_MIN_BYTES = 4096
DEFAULT_KEEP_THRESHOLD = 0.30
MIN_CONFIDENCE_TO_DROP = 0.70
MIN_SAVINGS_RATIO = 0.15
HEAD_PIN_LINES = 20
TAIL_PIN_LINES = 20
MAX_MIDDLE_CHUNKS = 48
MAX_DECISION_INPUT_CHARS = 100_000

EXCLUDED_TOOLS = frozenset({
    "read_file",
    "view_file",
    "Read",
    "edit_file",
    "write_file",
    "write_to_file",
    "create_file",
    "replace_file_content",
    "multi_replace_file_content",
    "Write",
    "Edit",
    "MultiEdit",
})
_EXCLUDED_TOOLS_LOWER = frozenset(t.lower() for t in EXCLUDED_TOOLS)

EXCLUDED_VERIFICATION_AGENTS = frozenset({
    "black-hat-goldfish",
    "black_hat_goldfish",
    "black-hat-judge",
    "black_hat_judge",
    "black-hat-critic",
    "black_hat_critic",
})

ANCHOR_LINE_RE = re.compile(
    r"(?:"
    r"\b(?:error|traceback|exception|fail(?:ed|ure)?|fatal|panic|critical)\b"
    r"|\b[a-z_][a-z0-9_]*(?:error|exception)\b"
    r"|@@\s*-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?\s*@@"
    r"|\bexit(?:ed[\s_]+with)?[\s_]*(?:code|status)[\s_]*[:=]?[\s_]*-?\d+"
    r"|\breturn[\s_]*code[\s_]*[:=]?[\s_]*-?\d+"
    r")",
    re.IGNORECASE,
)


def is_excluded_tool(tool_name: str) -> bool:
    name = str(tool_name or "").strip()
    return name in EXCLUDED_TOOLS or name.lower() in _EXCLUDED_TOOLS_LOWER


def is_excluded_agent(
    agent_name: str = "",
    payload: Optional[Mapping[str, Any]] = None,
) -> bool:
    candidates: List[str] = [str(agent_name or "").strip().lower()]
    if isinstance(payload, Mapping):
        for key in ("agentName", "agent_name", "agentType", "subagentType", "role"):
            val = str(payload.get(key) or "").strip().lower()
            if val:
                candidates.append(val)
    for cand in candidates:
        if not cand:
            continue
        cand_norm = re.sub(r"[\s_]+", "-", cand)
        if cand in EXCLUDED_VERIFICATION_AGENTS or cand_norm in EXCLUDED_VERIFICATION_AGENTS:
            return True
        if any(marker in cand_norm for marker in ("black-hat-goldfish", "black-hat-judge", "black-hat-critic")):
            return True
    return False


def is_anchor_line(line: str) -> bool:
    return bool(ANCHOR_LINE_RE.search(line or ""))


def _resolve_spool_dir(env: Optional[Mapping[str, str]] = None, cache_dir: Optional[str] = None) -> pathlib.Path:
    if cache_dir:
        base = pathlib.Path(os.path.expanduser(cache_dir))
    elif _resolve_cache_dir is not None:
        base = _resolve_cache_dir(ensure_dir=True, env=dict(env) if env is not None else None)
    else:
        base = pathlib.Path(tempfile.gettempdir())
    spool_dir = base / "posttool_spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    return spool_dir


def write_lossless_spool(
    raw_output: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    cache_dir: Optional[str] = None,
) -> pathlib.Path:
    """Persists 100% verbatim tool output under `<cache_dir>/posttool_spool/<sha256[:16]>.txt`."""
    digest = hashlib.sha256(raw_output.encode("utf-8", errors="replace")).hexdigest()[:16]
    spool_dir = _resolve_spool_dir(env=env, cache_dir=cache_dir)
    target = spool_dir / f"{digest}.txt"
    tmp = spool_dir / f".{digest}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(raw_output, encoding="utf-8", errors="replace")
    os.replace(tmp, target)
    return target


def _partition_middle_chunks(
    lines: Sequence[str],
    head_lines: int = HEAD_PIN_LINES,
    tail_lines: int = TAIL_PIN_LINES,
    max_chunks: int = MAX_MIDDLE_CHUNKS,
) -> Tuple[List[str], List[Tuple[int, int, List[str]]], List[str]]:
    """Splits lines into (head, middle_chunks[(start_idx, end_idx, lines)], tail) with K <= max_chunks."""
    n = len(lines)
    if n <= head_lines + tail_lines:
        return list(lines), [], []
    head = list(lines[:head_lines])
    tail = list(lines[n - tail_lines :])
    mid_start = head_lines
    mid_end = n - tail_lines
    mid_count = mid_end - mid_start
    if mid_count <= 0:
        return head, [], tail

    target_chunk_size = max(1, math.ceil(mid_count / max(1, max_chunks)))
    if mid_count > 16 and target_chunk_size < 4:
        target_chunk_size = min(8, math.ceil(mid_count / 4))
    chunks: List[Tuple[int, int, List[str]]] = []
    pos = mid_start
    while pos < mid_end:
        end = min(mid_end, pos + target_chunk_size)
        chunks.append((pos, end, list(lines[pos:end])))
        pos = end
    return head, chunks, tail


def _build_decision_input(
    user_request: str,
    tool_name: str,
    tool_args: Mapping[str, Any],
    chunks: Sequence[Tuple[int, int, List[str]]],
) -> str:
    args_preview = json.dumps(tool_args, sort_keys=True, default=str)[:800] if tool_args else "{}"
    header = (
        f"User request: {(user_request or '(unspecified)')[:600]}\n"
        f"Tool: {tool_name}\n"
        f"Tool args: {args_preview}\n"
        "Tool output middle chunks:\n"
    )
    budget = max(2048, MAX_DECISION_INPUT_CHARS - len(header))
    per_chunk_budget = max(120, budget // max(1, len(chunks)))
    parts: List[str] = [header]
    for idx, (s_ln, e_ln, clines) in enumerate(chunks):
        body = "\n".join(clines)
        if len(body) > per_chunk_budget:
            half = max(40, per_chunk_budget // 2 - 12)
            body = body[:half] + "\n...[truncated]...\n" + body[-half:]
        parts.append(f"[chunk_{idx} lines {s_ln + 1}-{e_ln}]\n{body}\n")
    return "".join(parts)


def reduce_tool_output(
    raw_output: str,
    *,
    tool_name: str,
    tool_args: Optional[Mapping[str, Any]] = None,
    user_request: str = "",
    agent_name: str = "",
    payload: Optional[Mapping[str, Any]] = None,
    client: Optional[PublicDecisionClient] = None,
    env: Optional[Mapping[str, str]] = None,
    cache_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Reduces verbose tool output using hybrid anchor pinning, 1-call chunk scoring, and lossless spooling."""
    env_map = env if env is not None else os.environ
    text = str(raw_output or "")
    raw_bytes = len(text.encode("utf-8", errors="replace"))

    if str(env_map.get("AGY_POSTTOOL_REDUCE") or "1").strip() == "0":
        return {"reduced": False, "reason": "posttool_reduce_disabled", "raw_bytes": raw_bytes}

    if is_excluded_tool(tool_name):
        return {"reduced": False, "reason": "excluded_tool", "raw_bytes": raw_bytes}

    if is_excluded_agent(agent_name, payload):
        return {"reduced": False, "reason": "excluded_verification_subagent", "raw_bytes": raw_bytes}

    try:
        min_bytes = max(256, int(env_map.get("AGY_POSTTOOL_MIN_BYTES", DEFAULT_MIN_BYTES)))
    except (TypeError, ValueError):
        min_bytes = DEFAULT_MIN_BYTES
    if raw_bytes < min_bytes:
        return {"reduced": False, "reason": "below_min_bytes", "raw_bytes": raw_bytes}

    active_client = client
    if active_client is None:
        if not is_decision_mode_enabled(env_map):
            return {"reduced": False, "reason": "decision_mode_off", "raw_bytes": raw_bytes}
        active_client = get_shared_decision_client(env=env_map, cache_dir=cache_dir)
    elif not active_client.is_enabled():
        return {"reduced": False, "reason": "decision_mode_off", "raw_bytes": raw_bytes}

    lines = text.splitlines()
    head, chunks, tail = _partition_middle_chunks(lines)
    if not chunks:
        return {"reduced": False, "reason": "no_middle_chunks", "raw_bytes": raw_bytes}

    try:
        keep_threshold = float(env_map.get("AGY_POSTTOOL_KEEP_THRESHOLD", DEFAULT_KEEP_THRESHOLD))
    except (TypeError, ValueError):
        keep_threshold = DEFAULT_KEEP_THRESHOLD

    questions = [
        DecisionQuestion(
            qid=f"chunk_{i}",
            qtype="noul",
            instructions=f"Is chunk_{i} needed to satisfy the user request and tool invocation?",
        )
        for i in range(len(chunks))
    ]
    shared_input = _build_decision_input(user_request, tool_name, tool_args or {}, chunks)
    decision = active_client.decide(shared_input, questions)
    if not decision.ok:
        return {
            "reduced": False,
            "reason": f"decision_failed_open:{decision.source}",
            "raw_bytes": raw_bytes,
            "error": decision.error,
        }

    kept_chunk_indices: Set[int] = set()
    for i in range(len(chunks)):
        ans = decision.get(f"chunk_{i}")
        if ans is None or ans.probability is None:
            kept_chunk_indices.add(i)
        elif ans.probability >= keep_threshold or ans.confidence < MIN_CONFIDENCE_TO_DROP:
            kept_chunk_indices.add(i)

    assembled: List[str] = list(head)
    omitted_run = 0
    pinned_middle_anchors = 0
    for i, (_s_ln, _e_ln, clines) in enumerate(chunks):
        if i in kept_chunk_indices:
            if omitted_run > 0:
                assembled.append(f"... [{omitted_run} low-relevance lines omitted] ...")
                omitted_run = 0
            assembled.extend(clines)
        else:
            for ln in clines:
                if is_anchor_line(ln):
                    if omitted_run > 0:
                        assembled.append(f"... [{omitted_run} low-relevance lines omitted] ...")
                        omitted_run = 0
                    assembled.append(ln)
                    pinned_middle_anchors += 1
                else:
                    omitted_run += 1
    if omitted_run > 0:
        assembled.append(f"... [{omitted_run} low-relevance lines omitted] ...")
    assembled.extend(tail)

    body_reduced = "\n".join(assembled)
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
    try:
        spool_dir = _resolve_spool_dir(env=env_map, cache_dir=cache_dir)
    except OSError as exc:
        return {"reduced": False, "reason": f"spool_dir_unavailable:{exc}", "raw_bytes": raw_bytes}
    planned_spool_path = spool_dir / f"{digest}.txt"

    provisional_footer = (
        f"\n[Reduced via {decision.model}: kept {len(kept_chunk_indices)}/{len(chunks)} middle chunks "
        f"+ pinned anchors (-0% bytes); full verbatim output saved at {planned_spool_path}]"
    )
    approx_bytes = len((body_reduced + provisional_footer).encode("utf-8", errors="replace"))
    savings_ratio = (raw_bytes - approx_bytes) / float(max(1, raw_bytes))
    if savings_ratio < MIN_SAVINGS_RATIO:
        return {
            "reduced": False,
            "reason": "savings_below_15pct",
            "raw_bytes": raw_bytes,
            "savings_ratio": round(savings_ratio, 4),
            "kept_chunks": len(kept_chunk_indices),
            "total_chunks": len(chunks),
        }

    try:
        spool_path = write_lossless_spool(text, env=env_map, cache_dir=cache_dir)
    except OSError as exc:
        return {"reduced": False, "reason": f"spool_write_failed:{exc}", "raw_bytes": raw_bytes}

    pct_saved = max(1, int(round(savings_ratio * 100)))
    footer = (
        f"[Reduced via {decision.model}: kept {len(kept_chunk_indices)}/{len(chunks)} middle chunks "
        f"+ pinned anchors (-{pct_saved}% bytes); full verbatim output saved at {spool_path}]"
    )
    final_output = f"{body_reduced}\n{footer}"
    reduced_bytes = len(final_output.encode("utf-8", errors="replace"))
    actual_savings = (raw_bytes - reduced_bytes) / float(max(1, raw_bytes))
    if actual_savings < MIN_SAVINGS_RATIO:
        return {
            "reduced": False,
            "reason": "savings_below_15pct_after_footer",
            "raw_bytes": raw_bytes,
            "reduced_bytes": reduced_bytes,
            "savings_ratio": round(actual_savings, 4),
        }

    return {
        "reduced": True,
        "overwriteResult": final_output,
        "spool_path": str(spool_path),
        "raw_bytes": raw_bytes,
        "reduced_bytes": reduced_bytes,
        "savings_pct": round(actual_savings * 100.0, 2),
        "kept_chunks": len(kept_chunk_indices),
        "total_chunks": len(chunks),
        "pinned_middle_anchors": pinned_middle_anchors,
        "model": decision.model,
        "source": decision.source,
    }


def reduce_posttool_payload(
    payload: Mapping[str, Any],
    *,
    client: Optional[PublicDecisionClient] = None,
    env: Optional[Mapping[str, str]] = None,
    cache_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """PostToolUse hook entrypoint returning `{"overwriteResult": ...}` when reduced, else `{}`."""
    if not isinstance(payload, Mapping):
        return {}
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), Mapping) else {}
    tool_name = str(tc.get("name") or payload.get("toolName") or payload.get("tool_name") or "").strip()
    tool_args = (
        tc.get("args")
        if isinstance(tc.get("args"), Mapping)
        else (
            payload.get("toolArgs")
            if isinstance(payload.get("toolArgs"), Mapping)
            else (payload.get("tool_input") if isinstance(payload.get("tool_input"), Mapping) else {})
        )
    )
    raw_result = (
        payload.get("result")
        if payload.get("result") is not None
        else (
            payload.get("toolResult")
            if payload.get("toolResult") is not None
            else (
                payload.get("tool_response")
                if payload.get("tool_response") is not None
                else payload.get("toolOutput")
            )
        )
    )
    if isinstance(raw_result, (dict, list)):
        result_text = json.dumps(raw_result, indent=2)
    else:
        result_text = str(raw_result or "")

    user_req = str(
        payload.get("userPrompt")
        or payload.get("lastUserInput")
        or payload.get("prompt")
        or payload.get("user_prompt")
        or ""
    )
    agent_name = str(payload.get("agentName") or payload.get("agent_name") or "")

    res = reduce_tool_output(
        result_text,
        tool_name=tool_name,
        tool_args=tool_args,
        user_request=user_req,
        agent_name=agent_name,
        payload=payload,
        client=client,
        env=env,
        cache_dir=cache_dir,
    )
    if res.get("reduced") and res.get("overwriteResult"):
        return {"overwriteResult": res["overwriteResult"]}
    return {}


def run_self_test() -> Dict[str, Any]:
    """Hermetic self-test validating anchor pinning, lossless spooling, exclusions, and overwriteResult."""
    class _MockReducerServer(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            answers = {}
            for idx, qid in enumerate((req.get("questions") or {}).keys()):
                if idx == 1:
                    answers[qid] = {"type": "noul", "probability": 0.92, "confidence": 0.96}
                else:
                    answers[qid] = {"type": "noul", "probability": 0.05, "confidence": 0.95}
            body = json.dumps({"answers": answers}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockReducerServer)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            lines = [f"HEAD line {i}: initializing runner" for i in range(20)]
            for i in range(140):
                if i == 75:
                    lines.append("AssertionError: expected status 200 got 500 in test_checkout")
                else:
                    lines.append(f"INFO verbose noisy telemetry line {i:03d} " + ("x" * 60))
            lines.extend([f"TAIL line {i}: summary exit code 1" for i in range(20)])
            big_output = "\n".join(lines)

            client = PublicDecisionClient(
                api_key="test-key",
                mode="live",
                base_url=f"http://127.0.0.1:{port}/v1beta/decisions",
                cache_dir=tmp,
            )
            res = reduce_tool_output(
                big_output,
                tool_name="run_command",
                tool_args={"CommandLine": "pytest -vv"},
                user_request="Fix failing checkout test",
                client=client,
                env={"AGY_DECISION_MODE": "live", "GEMINI_API_KEY": "test-key"},
                cache_dir=tmp,
            )
            ex_read = reduce_tool_output(big_output, tool_name="read_file", client=client, cache_dir=tmp)
            ex_gf = reduce_tool_output(big_output, tool_name="run_command", agent_name="black-hat-goldfish", client=client, cache_dir=tmp)
            spool_ok = bool(res.get("spool_path")) and pathlib.Path(res["spool_path"]).read_text(encoding="utf-8") == big_output
            ok = (
                res.get("reduced") is True
                and "AssertionError: expected status 200 got 500" in res.get("overwriteResult", "")
                and "HEAD line 0" in res.get("overwriteResult", "")
                and "TAIL line 19" in res.get("overwriteResult", "")
                and "Reduced via gemini-decision-1:" in res.get("overwriteResult", "")
                and spool_ok
                and ex_read.get("reduced") is False
                and ex_gf.get("reduced") is False
            )
            return {
                "verdict": "PASS" if ok else "FAIL",
                "savings_pct": res.get("savings_pct"),
                "kept_chunks": res.get("kept_chunks"),
                "total_chunks": res.get("total_chunks"),
                "spool_exact_match": spool_ok,
            }
    finally:
        server.shutdown()
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Hybrid PostToolUse Output Reducer (v1.7.0)")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic local self-test")
    args = parser.parse_args()
    if args.self_test:
        out = run_self_test()
        print(json.dumps(out, indent=2))
        return 0 if out["verdict"] == "PASS" else 1
    print(json.dumps({"enabled": is_decision_mode_enabled(), "min_bytes": DEFAULT_MIN_BYTES}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
