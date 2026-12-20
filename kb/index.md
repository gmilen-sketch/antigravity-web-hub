---
okf_version: "0.3"
title: "Antigravity Web Hub v3.12.0 — Open Knowledge Format (OKF v0.3) Index"
description: "Root entry point for the Antigravity Web Hub v3.12.0 Open Knowledge Format (OKF v0.3) foundational documentation bundle covering Web Hub architecture, lifecycle hooks, Gemini/Vertex AI models, Google ADK, and Antigravity CLI/SDK."
license: MIT
---

# Antigravity Web Hub v3.12.0 — Open Knowledge Format (`OKF v0.3`) Bundle

This directory implements the public **Open Knowledge Format (`OKF v0.3`)** specification ([open-knowledge-format](https://github.com/open-knowledge-format/open-knowledge-format)) providing out-of-the-box, zero-secret self-documentation and developer reference dossiers for Antigravity Web Hub.

## Indexed Foundational Dossiers (`5` Stable `OKF v0.3` Dossiers)

1. **[Architecture: Antigravity Web Hub v3.12.0 Topology](architecture/antigravity_hub.md)** (`okf:antigravity-web-hub-architecture`) — 4-plane runtime topology (`:8080` Nginx with `/connect-websocket`, `:8081` Go `language_server` `v2.42.0`, `:8083` `ccpa_mock.py` 16-variant GA Gemini router, `:8084` FastMCP servers), `/api/sessions` persistence, and `/dev/shm/agw_kg_warm_cache.json`.
2. **[Guide: Autonomous Governance, Dual-Mode Harness & 20 PD-Q Skills](guides/autonomy_lifecycle.md)** (`okf:autonomy-lifecycle-governance`) — `PreInvocation` Dual-Mode Classifier (`SWE_BENCHMARK_MODE` vs `PORTFOLIO_MODE`), `PreToolUse` Sentinel, 2-Stage Stateless Goldfish to Isolated Judge `Stop` gate, opt-in `/v1beta/decisions` & `agy-proactive` pack, and `scripts/run_ab_benchmark.py`.
3. **[Reference: Gemini & Vertex AI Model Catalog & API Contracts](reference/gemini_models_and_vertex_api.md)** (`okf:gemini-models-and-vertex-api`) — 6-family GA Gemini catalog (16 canonical effort variants across `Gemini 4 Neon`, `Hydrogen`, `Argon`, `Carbon`, `3.8 Flash`, `3.5 Flash-Lite`, `Nano Banana 3`, plus opt-in Claude 5.5) and `sanitize_gemini_4_payload()` parameter rules.
4. **[Reference: Google Agent Development Kit (ADK / `google-adk`) & A2A Protocol](reference/google_adk_and_a2a_protocol.md)** (`okf:google-adk-and-a2a-protocol`) — `LlmAgent`, `SequentialAgent`, `ParallelAgent`, `LoopAgent`, `McpToolset`, `FunctionTool`, `adk web`/`run`/`api_server`, Vertex AI Agent Engine deployment, and A2A JSON-RPC schemas.
5. **[Reference: Antigravity CLI v1.6.1 (`agents-cli`) & Python SDK (`google-antigravity`)](reference/antigravity_cli_and_sdk.md)** (`okf:antigravity-cli-and-sdk`) — CLI flags, `LocalAgentConfig().eval()`, `ATIF-v1.7` trajectories, `hooks.json` & `plugin.json` contracts, and Harbor 3P benchmark flags.
