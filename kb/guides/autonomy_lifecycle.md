---
okf_version: "0.3"
id: autonomy-lifecycle-governance
title: "Autonomous Governance, Dual-Mode Harness, 2-Stage Goldfish-Judge Gate & 20 PD-Q Skills"
summary: "Self-documentation for the 5 lifecycle hooks (PreInvocation, PostInvocation, PreToolUse, PostToolUse, Stop), 14 Wave-12 clean-room kernels (AGW-W12-01..14), P0/P1 circuit-breakers, 20 PD-Q skills, 5 core + 1 opt-in subagents, and turnkey A/B benchmark runner."
type: guide
status: stable
confidence: 0.99
last_verified: "2026-12-20"
tags: [black-hat, goldfish, judge, pre-invocation, post-tool-use, sentinel, dreaming, okf, pd-q, benchmark]
aliases: [black-hat-gate, goldfish-judge, dreaming-engine, p0-engine, p1-engine, sentinel-dispatch, dual-mode-classifier]
related_concepts: [antigravity-web-hub-architecture, gemini-models-and-vertex-api, antigravity-cli-and-sdk, google-adk-and-a2a-protocol]
sources:
  - id: src-pre-hook
    type: code_repo
    title: "src/hooks/kg_pre_invocation_hook.py — Dual-Mode Classifier, Turn-0 KV Guard & OKF v0.3 Grounding"
    resource: "src/hooks/kg_pre_invocation_hook.py"
    fetched_at: "2026-12-20"
  - id: src-sentinel
    type: code_repo
    title: "src/hooks/sentinel_dispatch.py — PreToolUse Sentinel & Heredoc/VCS Guards"
    resource: "src/hooks/sentinel_dispatch.py"
    fetched_at: "2026-12-20"
  - id: src-post-tool
    type: code_repo
    title: "src/hooks/post_edit_sanity_guard.py — PostToolUse Zero-.pyc Sanity & Opt-In Output Reducer"
    resource: "src/hooks/post_edit_sanity_guard.py"
    fetched_at: "2026-12-20"
  - id: src-stop-gate
    type: code_repo
    title: "src/hooks/agent_stop_black_hat_gate.py — 2-Stage Goldfish -> Judge Stop Gate v4.21"
    resource: "src/hooks/agent_stop_black_hat_gate.py"
    fetched_at: "2026-12-20"
---

# Autonomous Governance, Dual-Mode Harness, 2-Stage Goldfish-Judge Gate & 20 PD-Q Skills

## 1. Five Deterministic Lifecycle Hooks (`hooks.json` + `run_hook_safe.sh`)

Antigravity Web Hub (`v3.12.0`) governs every agent turn through five deterministic lifecycle hook surfaces (`PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse`, `Stop`) wrapped by `src/hooks/run_hook_safe.sh` [^src-pre-hook] [^src-sentinel] [^src-post-tool] [^src-stop-gate]:

1. **`PreInvocation` (`src/hooks/kg_pre_invocation_hook.py`)**:
   - **Dual-Mode Execution Classifier (`classify_execution_mode`, `AGW-W12-01`)**: Automatically detects `SWE_BENCHMARK_MODE` (`/testbed`, `/workspace`, `/swebench`, `/harbor`, `AGW_EXECUTION_MODE=SWE_BENCHMARK_MODE`) vs `PORTFOLIO_MODE`, injecting the compact 4-rule `UNIVERSAL_SWE_KERNEL` during coding benchmarks so prose formatting rules never interfere with repository test graders [^src-pre-hook].
   - **Turn-0 Frozen KV-Cache Guard (`should_inject_turn0_kernel`, `AGW-W12-02`) & Strict `protojson` Schema Sanitizer (`enforce_strict_pre_invocation_schema`, `AGW-W12-03`)**: Preserves prompt prefix KV-cache hit rates across multi-turn trajectories and emits strictly `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` (`HookSystemMessage`) [^src-pre-hook].
   - **Sub-Millisecond IDF & 2-Hop OKF `v0.3` KG Grounding (`resolve_hybrid_entities_idf`, `AGW-W12-09`)**: Strips `<CONTEXT_SUMMARY>` and `<SYSTEM_MESSAGE>` noise and resolves canonical entities + Top-3 `okf:*` dossiers from `/dev/shm/agw_kg_warm_cache.json` [^src-pre-hook].
2. **`PostInvocation` (`src/hooks/black_hat_in_progress_ux_hook.py`)**:
   - Renders zero-LLM-token verification progress banners and holds back user-facing artifact cards while Goldfish/Judge waves execute.
3. **`PreToolUse` (`src/hooks/sentinel_dispatch.py`)**:
   - Enforces modular safety rules (`r31_hook_integrity_guard.py`, `destructive_commands.py`, `deprecated_models.py`, `file_bounds.py`, `rule_11_anonymization.py`, `zero_latex.py`) plus `rewrite_inline_python_c_to_heredoc` (`AGW-W12-05`), `check_sandbox_and_own_cid_boundary` (`AGW-W12-06`), `check_reactive_wakeup_polling_guard` (`AGW-W12-07`), and `enforce_non_interactive_vcs_flags` (`AGW-W12-14`) [^src-sentinel].
4. **`PostToolUse` (`src/hooks/post_edit_sanity_guard.py` + opt-in `posttool_output_reducer.py`)**:
   - Performs zero-`.pyc` in-memory Python AST validation after file edits and optionally reduces oversized (`>= 4096 B`) shell/tool outputs via anchor-pinned lossless spooling when `AGY_DECISION_MODE != off` [^src-post-tool].
5. **`Stop` (`src/hooks/agent_stop_black_hat_gate.py` `v4.21` + opt-in `proactive_session_auditor.py`)**:
   - Enforces the risk-tiered (`T0–T4`, `NL-4` fast-path) **2-Stage Stateless Goldfish (`black-hat-goldfish`) $\rightarrow$ Isolated Judge (`black-hat-judge`)** verification gate whenever files are mutated, plus zero-`.pyc` in-memory `compile()` validation (`AGW-W12-08`) and post-mutation local test proof (`AGW-W12-13`) [^src-stop-gate].

## 2. 20 Clean-Room `PD-Q` Skills, 5 Core + 1 Opt-In Subagents & Turnkey A/B Benchmark Runner

* **20 `PD-Q` Skills (`skills/manifest.json`)**: `antigravity-web-builder`, `black-hat-analysis`, `diagram-renderer`, `finops-focus-auditor`, `first-principles-brainstormer`, `golden-ab-testing`, `idea-evaluator`, `issue-tracker-manager`, `migration-center-architect`, `open-deep-researcher`, `p0-quality-first-engine`, `p1-quality-first-engine`, `parallel-task-orchestrator`, `playwright-agent-browser`, `self-grill`, `six-hats-evaluator`, `universal-solution-architect`, `universal-task-sync`, `workspace-docs-publisher`, and `workspace-slides-generator`.
* **5 Core Subagents (`agents/`) + 1 Opt-In (`plugins/agy-proactive/`)**: `black-hat-goldfish`, `black-hat-judge`, `black-hat-critic`, `dreaming-improvement-reasoner`, `workspace-housekeeper`, plus opt-in `proactive-chat`.
* **Turnkey Paired A/B Benchmark Runner (`scripts/run_ab_benchmark.py`)**: Evaluates Vanilla Antigravity (Arm A, `:9080`) vs Customized Antigravity (Arm B, `:9081`) under ceteris-paribus controls (`python3 -B scripts/run_ab_benchmark.py --self-test`, `--mode dual-daemon`, `--mode harbor`).

[^src-pre-hook]: Verified in `src/hooks/kg_pre_invocation_hook.py` (`v3.12.0`).
[^src-sentinel]: Verified in `src/hooks/sentinel_dispatch.py` (`v3.12.0`).
[^src-post-tool]: Verified in `src/hooks/post_edit_sanity_guard.py` (`v3.12.0`).
[^src-stop-gate]: Verified in `src/hooks/agent_stop_black_hat_gate.py` (`v4.21`).
