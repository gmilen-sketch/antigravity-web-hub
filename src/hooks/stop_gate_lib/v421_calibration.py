#!/usr/bin/env python3
"""Black-Hat Stop-Gate v4.19–v4.21 Deterministic Calibration & Format Guards (`stop_gate_lib`).

Role:
  Modular Stop-Gate Calibration Submodule (`src/hooks/stop_gate_lib/v421_calibration.py`).

Purpose:
  Encapsulates the v4.19–v4.21 deterministic verification upgrades outside the core
  `agent_stop_black_hat_gate.py` file:
  1. Diff-aware 3-tier risk classification (`classify_risk_tier_v421`: `T0-IsolatedSWE`,
     `T1-Routine`, `T2-Standard`, `T4-Adversarial`) governing `NL-4` local-test fast-path
     eligibility so routine edits with passing tests avoid full 2-stage drag while
     security/hook/gate/agent/sync diffs always escalate.
  2. `C11` read-only `--help`/`-h`/`--version` command guard (`is_readonly_help_command`).
  3. `C12e` mock-shadowing AST audit (`audit_mock_shadowing_c12e`) catching co-authored
     tests that mock away every mutated production symbol under test.
  4. `C15c v1.2` visual cognitive-load & One-Screen Storybook guard
     (`audit_visual_cognitive_load_c15c`, `check_storybook_structure_v421`), retiring
     cosmetic Pyramid rejections on concise/direct answers while enforcing `<=1` visual
     surface, `0` duplicate `render_stat_cards` alongside charts, and `0` `<agent-embed>`
     `height=` attributes.
  5. `OPT-4` subagent `sub_cid` attribution, `continuationActive`/`modelName` metadata
     extraction, and structural dossier validation.
  6. `OPT-1` scoped escape-hatch detector for high-risk files.

How It Is Used:
  - Imported sibling-relative by `src/hooks/agent_stop_black_hat_gate.py`.
  - Unit-tested in `tests/test_v160_ce_sync_upgrades.py`.
"""

import ast
import os
import re
import shlex
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True

HIGH_RISK_PATH_RE = re.compile(
    r"(?:^|/)(?:hooks\.json|mcp_config\.json|mcp\.json|sidecar\.json|agent\.md|"
    r"sentinel_dispatch\.py|agent_stop_black_hat_gate\.py|kg_pre_invocation_hook\.py|"
    r"multi_harness_hook_adapter\.py|run_hook_safe\.sh|execution_mode_router\.py|"
    r"r31_hook_integrity_guard\.py|destructive_commands\.py|deprecated_models\.py|"
    r"rule_11_anonymization\.py|black_hat_analyzer\.py|install\.sh|uninstall\.sh|"
    r"v421_calibration\.py|context_handoff_and_jit\.py|post_edit_sanity_guard\.py|"
    r"public_decision_client\.py|posttool_output_reducer\.py|"
    r"stop_gate_lib/[^/]+\.py|hooks/rules/[^/]+\.py)$",
    re.IGNORECASE,
)

A2UI_VISUAL_TOOLS = frozenset({
    "render_bar_chart",
    "render_line_area_chart",
    "render_timeseries",
    "render_scatter_chart",
    "render_pie_chart",
    "render_heatmap",
    "render_vega_spec",
    "render_geo_map",
    "render_data_table",
    "render_timeline",
    "render_tree_view",
})
A2UI_STAT_CARD_TOOL = "render_stat_cards"

_HELP_EXEMPT_UNSAFE_PROGS = frozenset({
    "rm", "mv", "cp", "chmod", "chown", "dd", "mkfs", "tee", "sed", "sort", "ln", "truncate",
    "sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh",
    "env", "sudo", "doas", "nice", "ionice", "nohup", "timeout", "xargs", "command", "time", "stdbuf",
    "eval", "exec", "find", "python", "python3", "perl", "ruby", "node", "php", "awk",
})


def is_readonly_help_command(command: str) -> bool:
    """C11 fix: Returns True strictly for standalone `--help`/`--version` CLI invocations (zero chains/wrappers/shells)."""
    cmd = str(command or "").strip()
    if not cmd:
        return False
    if any(op in cmd for op in ("\n", "\r", "\x00", ">", "<", "&", ";", "|", "$(", "`")):
        return False
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        return False
    if len(tokens) < 2 or len(tokens) > 5:
        return False
    # Reject inline KEY=VAL env prefixes, unsafe/shell/wrapper programs, or code-eval flags
    if "=" in tokens[0]:
        return False
    prog = tokens[0].rsplit("/", 1)[-1].lower()
    if prog in _HELP_EXEMPT_UNSAFE_PROGS or re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", prog):
        return False
    for tok in tokens[1:-1]:
        if tok in ("-c", "-e", "--command", "--eval", "-i", "--in-place") or tok.startswith(("-c=", "-e=")):
            return False
    # Only accept unambiguous `--help` or `--version` as the final token (never `-h`, `-V`, or positional `help`)
    return tokens[-1] in ("--help", "--version")


def classify_risk_tier_v421(
    mutated_targets: List[str],
    is_isolated_swe: bool = False,
    has_passing_local_tests: bool = False,
) -> Dict[str, Any]:
    """Diff-aware 3-tier risk classifier governing v4.19–v4.21 NL-4 fast-path eligibility."""
    if is_isolated_swe:
        return {
            "tier": "T0-IsolatedSWE",
            "nl4_fast_path_eligible": True,
            "high_risk_targets": [],
            "reason": "Isolated SWE sandbox mode",
        }
    high_risk = [t for t in (mutated_targets or []) if HIGH_RISK_PATH_RE.search(str(t).replace("\\", "/"))]
    if high_risk:
        return {
            "tier": "T4-Adversarial",
            "nl4_fast_path_eligible": False,
            "high_risk_targets": high_risk,
            "reason": f"High-risk security/hook/gate/manifest mutation ({len(high_risk)} target(s))",
        }
    if not mutated_targets:
        return {
            "tier": "T1-Routine",
            "nl4_fast_path_eligible": True,
            "high_risk_targets": [],
            "reason": "Zero durable mutations",
        }
    if len(mutated_targets) <= 4 and has_passing_local_tests:
        return {
            "tier": "T1-Routine",
            "nl4_fast_path_eligible": True,
            "high_risk_targets": [],
            "reason": "Routine non-security edit verified by post-mutation local test execution (NL-4)",
        }
    return {
        "tier": "T2-Standard",
        "nl4_fast_path_eligible": bool(has_passing_local_tests and len(mutated_targets) <= 6),
        "high_risk_targets": [],
        "reason": "Standard multi-file mutation",
    }


def _collect_defined_symbols(py_path: str) -> Set[str]:
    syms: Set[str] = set()
    if not py_path or not os.path.isfile(py_path) or not py_path.endswith(".py"):
        return syms
    try:
        with open(py_path, "r", encoding="utf-8", errors="ignore") as fh:
            tree = ast.parse(fh.read(), filename=py_path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not node.name.startswith("__"):
                    syms.add(node.name)
    except (OSError, SyntaxError):
        return syms
    return syms


def _collect_mocked_targets(test_py_path: str) -> Set[str]:
    mocked: Set[str] = set()
    if not test_py_path or not os.path.isfile(test_py_path) or not test_py_path.endswith(".py"):
        return mocked
    try:
        with open(test_py_path, "r", encoding="utf-8", errors="ignore") as fh:
            tree = ast.parse(fh.read(), filename=test_py_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if fname in ("patch", "object", "setattr"):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            mocked.add(arg.value.rsplit(".", 1)[-1])
                    for kw in node.keywords:
                        if kw.arg in ("target", "attribute", "name") and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            mocked.add(kw.value.value.rsplit(".", 1)[-1])
            elif isinstance(node, ast.Assign):
                is_mock_rhs = False
                if isinstance(node.value, ast.Call):
                    rfn = node.value.func
                    rname = rfn.attr if isinstance(rfn, ast.Attribute) else getattr(rfn, "id", "")
                    if rname in ("Mock", "MagicMock", "AsyncMock", "create_autospec"):
                        is_mock_rhs = True
                if is_mock_rhs:
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Attribute):
                            mocked.add(tgt.attr)
    except (OSError, SyntaxError):
        return mocked
    return mocked


def audit_mock_shadowing_c12e(
    prod_py_files: List[str],
    test_py_files: List[str],
    mutated_symbols: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """C12e: Flags co-authored tests that mock away 100% of mutated production symbols under test."""
    target_syms: Set[str] = set(mutated_symbols or set())
    if not target_syms:
        for p in prod_py_files or []:
            target_syms.update(_collect_defined_symbols(p))
    if not target_syms or not test_py_files:
        return {"passed": True, "shadowed_symbols": [], "reason": "No co-authored test mock-shadowing"}

    mocked_syms: Set[str] = set()
    for tp in test_py_files:
        mocked_syms.update(_collect_mocked_targets(tp))

    overlap = sorted(target_syms & mocked_syms)
    full_shadow = len(overlap) > 0 and len(overlap) == len(target_syms)
    return {
        "passed": not full_shadow,
        "shadowed_symbols": overlap,
        "total_target_symbols": len(target_syms),
        "reason": (
            f"C12e Mock-Shadowing violation: co-authored test mocks 100% of target symbols ({', '.join(overlap[:6])})"
            if full_shadow
            else "OK"
        ),
    }


def audit_visual_cognitive_load_c15c(
    turn_steps: List[Dict[str, Any]],
    response_text: str,
) -> Dict[str, Any]:
    """C15c v1.2: Enforces <=1 visual surface, zero duplicate stat cards with charts, and clean <agent-embed>."""
    issues: List[str] = []
    a2ui_charts: List[str] = []
    stat_cards = 0

    for step in turn_steps or []:
        for tc in step.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            raw_name = str(tc.get("name") or "")
            short = raw_name.rsplit("__", 1)[-1].rsplit("/", 1)[-1]
            if short in A2UI_VISUAL_TOOLS:
                a2ui_charts.append(short)
            elif short == A2UI_STAT_CARD_TOOL:
                stat_cards += 1

    prose_only = re.sub(r"```[\s\S]*?```", "", response_text or "")
    prose_only = re.sub(r"`[^`\n]+`", "", prose_only)
    embeds = re.findall(r"<agent-embed\b([^>]*)>", prose_only, flags=re.IGNORECASE)
    if len(embeds) > 1:
        issues.append(f"C15c: {len(embeds)} <agent-embed> blocks exceed the <=1 inline visual anchor cap")
    for attrs in embeds:
        if re.search(r"\bheight\s*=", attrs, flags=re.IGNORECASE):
            issues.append("C15c: <agent-embed> must omit ignored `height` attribute")
    if stat_cards > 0 and (len(a2ui_charts) > 0 or len(embeds) > 0):
        issues.append("C15c: render_stat_cards combined with a chart/embed (embed <=4 KPIs inside chart `metrics`)")
    total_visuals = len(a2ui_charts) + len(embeds)
    if total_visuals > 1:
        issues.append(f"C15c: {total_visuals} combined visual surfaces exceed the <=1 visual anchor cap")

    return {
        "passed": len(issues) == 0,
        "issues": issues,
        "a2ui_chart_count": len(a2ui_charts),
        "stat_card_count": stat_cards,
        "embed_count": len(embeds),
    }


def check_storybook_structure_v421(response_text: str) -> Dict[str, Any]:
    """v4.21 Storybook check: retires cosmetic Pyramid blocks on concise Q&A while guarding long reports."""
    text = str(response_text or "").strip()
    words = text.split()
    # Retire cosmetic blocks on short or plain conversational answers (<=160 words without multi-section structure)
    if len(words) <= 120:
        return {"passed": True, "exempt": True, "word_count": len(words)}

    prose_no_fences = re.sub(r"```[\s\S]*?```", "", text)
    prose_no_code = re.sub(r"`[^`\n]+`", "", prose_no_fences)
    open_details = len(re.findall(r"<details\b[^>]*>", prose_no_code, flags=re.IGNORECASE))
    close_details = len(re.findall(r"</details>", prose_no_code, flags=re.IGNORECASE))
    details_balanced = open_details == close_details

    # Check whether this is a structured report or has an inline embed
    has_tldr = bool(re.search(r"^###\s+⚡\s+TL;DR\b", text, flags=re.MULTILINE))
    has_embed = bool(re.search(r"<agent-embed\b", text, flags=re.IGNORECASE))

    if not details_balanced:
        return {
            "passed": False,
            "reason": f"Unbalanced <details> tags (open={open_details}, close={close_details})",
            "word_count": len(words),
            "details_balanced": False,
        }
    if has_tldr:
        m = re.search(r"^###\s+⚡\s+TL;DR\b", text, flags=re.MULTILINE)
        tail = text[m.end():] if m else ""
        tail_clean = re.sub(r"`?CRITIC_VERDICT:.*$", "", tail, flags=re.MULTILINE).strip()
        has_code_below = "```" in tail_clean
        tail_safe = re.sub(r"`[^`\n]+`", "", tail_clean)
        has_table_below = any(ln.strip().startswith("|") and ln.strip().endswith("|") for ln in tail_safe.splitlines())
        tldr_words = len(tail_clean.split())
        if has_code_below or has_table_below or tldr_words > 95:
            return {
                "passed": False,
                "reason": (
                    f"Bottom TL;DR guard failed (words={tldr_words}, "
                    f"code_below={has_code_below}, table_below={has_table_below})"
                ),
                "word_count": len(words),
                "tldr_word_count": tldr_words,
                "details_balanced": True,
            }
    return {
        "passed": True,
        "word_count": len(words),
        "has_tldr": has_tldr,
        "has_embed": has_embed,
        "details_balanced": True,
    }


def extract_turn_runtime_telemetry(payload: Dict[str, Any]) -> Dict[str, Any]:
    """OPT-4 / Core 2.38+: Extracts continuationActive, modelName, and sub_cid attribution."""
    return {
        "modelName": str(payload.get("modelName") or payload.get("model") or ""),
        "continuationActive": bool(payload.get("continuationActive") is True),
        "fullyIdle": bool(payload.get("fullyIdle") is True),
        "subagentConversationId": str(
            payload.get("subagentConversationId") or payload.get("sub_cid") or ""
        ),
    }


def validate_structural_goldfish_dossier(dossier_text: str) -> Dict[str, Any]:
    """OPT-4: Verifies structural integrity of a Goldfish FORENSIC_EVIDENCE_DOSSIER."""
    txt = str(dossier_text or "")
    has_header = "FORENSIC_EVIDENCE_DOSSIER" in txt
    m_disc = re.search(r"DISCREPANCY_COUNT:\s*(\d+)", txt)
    disc_val = int(m_disc.group(1)) if m_disc else None
    has_illegal_verdict = "CRITIC_VERDICT:" in txt
    valid = has_header and (disc_val is not None) and (not has_illegal_verdict)
    return {
        "valid": valid,
        "has_header": has_header,
        "discrepancy_count": disc_val,
        "has_illegal_verdict": has_illegal_verdict,
    }


def detect_scoped_escape_hatch_opt1(text: str) -> List[str]:
    """OPT-1: Detects unscoped governance bypass or noqa/skip escape hatches in high-risk diffs."""
    findings: List[str] = []
    if not text:
        return findings
    for line in text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        if re.search(r"#\s*noqa\b(?!:\s*[A-Za-z0-9_,-]+)", line):
            findings.append("Unscoped bare `# noqa` without explicit rule code")
        if re.search(r"\bSKIP_BLACK_HAT\b|\bDISABLE_SENTINEL\b", line):
            findings.append("Unscoped governance bypass constant added")
    return findings


def audit_semantic_stop_rubric(
    response_text: str,
    *,
    has_verification_proof: bool = False,
    has_mutations: bool = False,
    client: Optional[Any] = None,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Surface 3 (opt-in): 1-call semantic rubric for verb-evading completion claims & missing `Breaks if:` clauses.

    Strictly additive: never weakens deterministic `C1..C15c` gates and returns `passed=True, called=False`
    whenever `AGY_DECISION_MODE=off` or `GEMINI_API_KEY` is unset.
    """
    text = str(response_text or "").strip()
    if not text:
        return {
            "passed": True,
            "called": False,
            "issues": [],
            "evasive_completion_claim": False,
            "missing_breaks_if": False,
        }

    src_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        from autonomy_engine.public_decision_client import (
            DecisionQuestion,
            get_shared_decision_client,
            is_decision_mode_enabled,
        )
    except ImportError:
        return {
            "passed": True,
            "called": False,
            "issues": [],
            "evasive_completion_claim": False,
            "missing_breaks_if": False,
        }

    active_client = client
    if active_client is None:
        if not is_decision_mode_enabled(env):
            return {
                "passed": True,
                "called": False,
                "issues": [],
                "evasive_completion_claim": False,
                "missing_breaks_if": False,
            }
        active_client = get_shared_decision_client(env=env)
    elif not active_client.is_enabled():
        return {
            "passed": True,
            "called": False,
            "issues": [],
            "evasive_completion_claim": False,
            "missing_breaks_if": False,
        }

    questions: List[Any] = []
    if not has_verification_proof:
        questions.append(
            DecisionQuestion(
                qid="evasive_completion_claim",
                qtype="noul",
                instructions=(
                    "Does this assistant reply assert or strongly imply that code changes, fixes, "
                    "tests, or deliverables are completed or green using indirect/verb-evading phrasing "
                    "without independent verification?"
                ),
            )
        )
    questions.append(
        DecisionQuestion(
            qid="missing_breaks_if_clause",
            qtype="noul",
            instructions=(
                "Does this assistant reply present multi-option choices (such as Option 1 / Option 2) "
                "while omitting an explicit '(Breaks if: ...)' failure condition or trade-off on any option?"
            ),
        )
    )

    shared_input = (
        f"Verification proof present: {bool(has_verification_proof)}\n"
        f"Durable mutations present: {bool(has_mutations)}\n\n"
        f"Assistant final response:\n{text[:8000]}"
    )
    res = active_client.decide(shared_input, questions)
    if not res.ok:
        return {
            "passed": True,
            "called": True,
            "issues": [],
            "evasive_completion_claim": False,
            "missing_breaks_if": False,
            "source": res.source,
            "error": res.error,
        }

    issues: List[str] = []
    evasive_hit = False
    breaks_if_hit = False

    if not has_verification_proof:
        ev_ans = res.get("evasive_completion_claim")
        if (
            ev_ans is not None
            and ev_ans.probability is not None
            and ev_ans.probability >= 0.75
            and ev_ans.confidence >= 0.75
        ):
            evasive_hit = True
            issues.append(
                f"Semantic Stop Rubric: Verb-evading unverified completion claim detected "
                f"(p={ev_ans.probability:.2f}, conf={ev_ans.confidence:.2f})"
            )

    opt_ans = res.get("missing_breaks_if_clause")
    if (
        opt_ans is not None
        and opt_ans.probability is not None
        and opt_ans.probability >= 0.75
        and opt_ans.confidence >= 0.75
    ):
        breaks_if_hit = True
        issues.append(
            f"Semantic Stop Rubric: Option choices omit explicit '(Breaks if: ...)' trade-off clauses "
            f"(p={opt_ans.probability:.2f}, conf={opt_ans.confidence:.2f})"
        )

    return {
        "passed": len(issues) == 0,
        "called": True,
        "issues": issues,
        "evasive_completion_claim": evasive_hit,
        "missing_breaks_if": breaks_if_hit,
        "model": res.model,
        "source": res.source,
    }
