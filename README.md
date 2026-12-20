# Antigravity Web Hub (`v3.12.0` — Core `2.42.0` + CLI `1.6.1`, OKF `v0.3`, Strict `protojson` Hooks & Stop-Gate `v4.21`)

[![Release](https://img.shields.io/badge/Release-v3.12.0--Stable-brightgreen.svg)](CHANGELOG.md)
[![Antigravity Core](https://img.shields.io/badge/Antigravity_Core-v2.42.0_%7C_CLI_v1.6.1-8A2BE2.svg)](https://antigravity.google)
[![Models](https://img.shields.io/badge/Models-6_GA_Gemini_Families_(16_Effort_Variants)_%7C_Nano_Banana_3_%7C_Opt--In_Claude_5.5-orange.svg)](#1-dynamic-16-variant-ga-gemini-catalog--thinking-effort-routing)
[![Autonomy Engine](https://img.shields.io/badge/Autonomy_Engine-14_Pillars_%7C_20_Skills_%7C_8_Core_%2B_1_Opt--In_MCP-blue.svg)](#4-14-pillar-clean-room-autonomy-engine-20-pd-q-skills--5-subagents)
[![Security](https://img.shields.io/badge/Security-IAP_Zero--Trust_%26_Clean--Room_Certified-success.svg)](https://cloud.google.com/iap)

An enterprise-ready, headless Google Cloud VM deployment and clean-room autonomy architecture for **Google Antigravity 2.0 Web (`v2.42.0` Hub + `v1.6.1` CLI)** — featuring **6 active GA Gemini families (`16` canonical effort variants)** + **`gemini-nano-banana-3`** image tier, **`/connect-websocket` WebSocket Connect-RPC proxying**, **strict `protojson` lifecycle hooks + `<= 64`-char MCP tools across 8 core + 1 opt-in FastMCP servers**, **fail-closed `run_hook_safe.sh`**, **OKF `v0.3` Knowledge Graph**, **Stop-Gate `v4.21`**, **One-Screen Storybook + Adaptive Surfacing**, **BENTO Vector SVG compiler**, **4 public Cloud Architecture/FinOps calculators**, and **clean-room certification (`48/48` unit tests)**.

---

## 🌟 What's New in `v3.12.0`

- **Antigravity Core `2.42.0` + CLI `1.6.1` Runtime Compatibility**: Added `/connect-websocket` WebSocket Connect-RPC proxy block in `config/nginx.conf`, dynamic `.env` `CSRF_TOKEN` sync (`scripts/sync_csrf_token.py`), optional `webm_encoder` compatibility on Core `>= 2.42.0`, and pinned verified defaults to Hub **`2.42.0`** (`6194469217894400`) and CLI **`1.6.1`** (`5833254750781440`).
- **`antigravity-customizations` `v1.8.1` Parity & OKF `v0.3`**: Synced OKF `v0.3` compiler/validator (`validate_okf.py --kb-root kb --strict-v03`, `compute_trust_tier`, fail-closed `stale_after`, `realpath` bundle containment), opt-in `/v1beta/decisions` client + Surface-5 `PostToolUse` output reducer (`AGY_DECISION_MODE=off` default), `#T5e` compaction hardening, and opt-in `plugins/agy-proactive/` pack (`disabled: true` default).
- **Clean-Room Static Security Certification**: Replaced hex-escaped analyzer regexes with 95 one-way SHA-256 digests (`src/hooks/black_hat_analyzer.py`) and verified `48/48` unit tests + `0`-blocker 4-stage IP certification.

> For earlier release notes (`v2.1.0` through `v3.11.0`, including Cloud Run v2 Direct IAP, Supply-Chain Binary Pinning, Wave-12 Kernels, and 16-variant Gemini routing), see [CHANGELOG.md](CHANGELOG.md).

---

## 🚀 Quick Start & Verification

### 1. One-Command Bare-Metal Install (Debian 12 / Ubuntu GCE VM)

```bash
sudo bash scripts/install.sh
```

`scripts/install.sh` auto-discovers `GOOGLE_CLOUD_PROJECT` and `VM_NAME` from the GCE Metadata Server, verifies and installs Antigravity Core `2.42.0` + CLI `1.6.1` (`scripts/verify_binary_pins.py`), installs all 20 skills, 8 core MCP servers (+ opt-in `plugins/agy-proactive`), and fail-closed lifecycle hooks, starts `antigravity-web.service` + `nginx`, and verifies `/healthz` and `/api/version`.

### 2. Full Clean-Room Unit, OKF `v0.3` & Security Verification (`48/48` Tests)

```bash
python3 -B tests/test_autonomy_kg_hooks.py -v
python3 -B src/hooks/black_hat_analyzer.py --target .
python3 -B src/knowledge_graph/validate_okf.py --kb-root kb --strict-v03
```

### 3. Headless Chromium CDP End-to-End Verification

```bash
LB_IP="127.0.0.1:8080" E2E_SCREENSHOT_PATH="/tmp/antigravity_e2e_verified.png" \
  node scripts/verify_e2e.js
```

---

## 🏗️ High-Level Architecture (`v3.12.0`)

```text
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                                  1. Access Layer                                     │
│   User Browser ─[ HTTPS / Google Cloud IAP SSO ]─► Classic HTTPS LB OR Cloud Run IAP │
└──────────────────────────────────────────┬───────────────────────────────────────────┘
                                           │ HTTP/2 + WebSocket
                                           ▼
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                         2. Routing & Orchestration (Nginx :8080)                     │
│          ┌───────────────────────────── Nginx :8080 ──────────────────────────┐      │
│          │                                                                    │      │
│  /GetUserStatus, /StartCascade,                         Streaming RPCs, SPA & │      │
│  /api/sessions, /api/autonomy, /api/version             /connect-websocket    │      │
│          ▼                                                                    ▼      │
│   ccpa_mock.py (:8083, supervised)                          language_server (:8081)  │
│   (16-Variant Gemini Router, REP Failover & Autonomy GW)    (Antigravity 2.42.0 Go)  │
└──────────┬────────────────────────────────────────────────────────────────────┬──────┘
           │                                                                    │
┌──────────┼────────────────────────────────────────────────────────────────────┼──────┐
│          │              3. Models, OKF v0.3 KG & FastMCP Servers              │      │
│          ▼                                                                    ▼      │
│   Vertex AI API (ADC Bearer, global -> us -> eu REP)       8 Core + 1 Opt-In MCP     │
│   ├── Gemini 4 Neon (1465/1466/1467, default Med)          ├── knowledge_graph       │
│   ├── Gemini 4 Hydrogen / Argon / Carbon (Low/Med/High)    ├── autonomy_engine       │
│   ├── Gemini 3.8 Flash (Low/Med/High) & 3.5 Flash Lite     ├── diagram_renderer      │
│   ├── Gemini Nano Banana 3 (Image Generation)              ├── browser_cdp           │
│   └── Opt-in Claude 5.5 / Fable 5 (ENABLE_3P_MODELS=true)  ├── cloud_telemetry       │
│                                                            ├── workspace_docs        │
│                                                            ├── deep_research         │
│                                                            ├── google_workspace      │
│                                                            └── proactive_ctl (opt-in)│
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## ⚙️ Configuration & Ingress Reference

Copy `.env.example` to `.env` (or let `scripts/install.sh` auto-detect GCE metadata):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GOOGLE_CLOUD_PROJECT` | *(GCE metadata)* | Target GCP project for Vertex AI ADC calls and BigQuery telemetry |
| `INGRESS_MODE` | `classic_https_lb` | `classic_https_lb` (`86,400s` streaming timeout) or `cloud_run_direct_iap` (zero Custom OAuth Client setup) |
| `ENABLE_3P_MODELS` | `false` | Set `true` on paid GCP projects to expose Vertex AI Claude 5.5 / Fable 5 models |
| `AGY_DECISION_MODE` | `off` | Opt-in `/v1beta/decisions` semantic gates (`off` / `hybrid` / `live`; requires `GEMINI_API_KEY`) |
| `GEMINI_API_KEY` | *(unset)* | Public Gemini API key used only when `AGY_DECISION_MODE != off` |
| `AGW_BIND_HOST` | `127.0.0.1` | Bind address for internal `ccpa_mock.py` (`:8083`) gateway |
| `AGW_EXECUTION_MODE` | `auto` | Override `SWE_BENCHMARK_MODE` vs `PORTFOLIO_MODE` hook router |
| `AGW_EMPTY_KG` | `0` | Set `1` (`--empty`) to seed a 0-node graph for null-control A/B benchmarks |
| `KG_WARM_CACHE_PATH` | `/dev/shm/agw_kg_warm_cache.json` | Symlink-safe `flock` warm Knowledge Graph cache |
| `CSRF_TOKEN` | *(auto-synced)* | Synchronized dynamically by `scripts/sync_csrf_token.py` for dual CSRF headers |
| `LB_IP` | `127.0.0.1:8080` | Target endpoint for `scripts/verify_e2e.js` headless Chromium verification |

---

## Core Architecture Pillars

### 1. Dynamic 16-Variant GA Gemini Catalog & Thinking-Effort Routing

Switch seamlessly between all **6 General Availability (GA) Google Gemini families (`16` canonical Core `2.42.0` effort variants)** directly from the Antigravity Web UI selector and native `Thinking effort` (`Low` / `Medium` / `High`) submenu, backed by Tier-3 `GET /v1beta/models` discovery, `groupedModels`, and Vertex AI Application Default Credentials (ADC). Set `ENABLE_3P_MODELS=true` on paid GCP projects to additionally expose Vertex AI **Claude Opus 5.5**, **Claude Sonnet 5.5**, and **Claude Fable 5**.

| UI Model Family | Core Enums (`Low` / `Med` / `High`) | Vertex AI Model ID | Context / Output Cap | Key Capability & Regional Routing |
| :--- | :---: | :--- | :---: | :--- |
| **`Gemini 4 Neon`** *(Default: `Medium`)* | `1465` / **`1466`** / `1467` | `gemini-4-neon` | `1,048,576` / `65,536` | Default GA agentic orchestrator and multimodal reasoning across `global`, `us`, `eu` REP |
| **`Gemini 4 Hydrogen`** | `1463` / `1462` / `1461` | `gemini-4-hydrogen` | `1,048,576` / `65,536` | Fast, cost-efficient coding, tool dispatch, and iterative engineering workflows |
| **`Gemini 4 Argon`** *(Legacy `354 -> 1418`)* | `1419` / `1418` / `1417` | `gemini-4-argon` | `1,048,576` / `131,072` | Flagship 1M-context long-horizon reasoning with automatic `sanitize_gemini_4_payload()` guard |
| **`Gemini 4 Carbon`** | `1438` / `1437` / `1427` | `gemini-4-carbon` | `1,048,576` / `65,536` | High-rigor architectural verification and frontier analytical synthesis |
| **`Gemini 3.8 Flash`** *(Legacy `352 -> 1319`)* | `1320` / `1319` / `1318` | `gemini-3.8-flash` | `1,048,576` / `65,536` | Ultra-low-latency multimodal reasoning, agentic coding, and tool dispatch |
| **`Gemini 3.5 Flash Lite`** *(Legacy `330/1198 -> 1362`)* | `1362` (`MODEL_PLACEHOLDER_M362`) | `gemini-3.5-flash-lite` | `1,048,576` / `65,536` | High-throughput extraction and classification (`thinking_level=""`, no effort submenu) |
| **`Claude Opus 5.5 (Vertex AI)`** *(Opt-in `ENABLE_3P_MODELS=true`)* | `290` | `claude-opus-5-5` | `200,000` / `16,384` | Frontier multi-step architectural synthesis on paid Vertex AI billing |
| **`Claude Sonnet 5.5 (Vertex AI)`** *(Opt-in `ENABLE_3P_MODELS=true`)* | `333` | `claude-sonnet-5-5` | `200,000` / `16,384` | High-precision code generation, debugging, and diff review on paid Vertex AI billing |
| **`Claude Fable 5 (Next-Gen)`** *(Opt-in `ENABLE_3P_MODELS=true`)* | `340` | `claude-fable-5` | `200,000` / `16,384` | Fast, low-latency next-gen subagent execution on paid Vertex AI billing |

- **Strict Gemini 4 GA Parameter Sanitizer (`sanitize_gemini_4_payload`)**: Strips legacy `thinkingBudget`, `candidateCount`, `frequencyPenalty`, and `presencePenalty` fields and normalizes `thinkingLevel="MINIMAL"` $\rightarrow$ `"MEDIUM"` and `"MAX"` $\rightarrow$ `"HIGH"` before forwarding to Vertex AI.
- **Zero-Key ADC Streaming & `global -> us -> eu` REP Failover**: Translates Connect-RPC / gRPC-Web streams to Vertex AI (`streamGenerateContent` & Anthropic `streamRawPredict`) using VM service account / ADC tokens with round-robin `global -> us -> eu` failover (`180s` healthy-region cache, `max_retries=3`, clean `HTTP 429` JSON) and supervised `:8083` watchdog restarts.

### 2. Persistent Cross-Browser Multi-Model Sidebar Sessions

- **Server-Side Session Store (`GET` & `POST /api/sessions`)**: Atomically persists browser and Connect-RPC conversations to `/mnt/data/projects/persistent_ui_sessions.json` with monotonic step-count protection (`len(new_steps) >= len(existing_steps)`).
- **Live Sidebar Hydration & Binary-Protobuf UUID Extraction (`src/bootstrap.js`)**: Hydrates `appState.sidebarSections[0].conversations`, extracts session UUIDs from `application/connect+proto` frames (`resolvePrewarmedCid`), and passively syncs active model changes via `MutationObserver` to `/api/active-model`.

### 3. Verified Antigravity Core `2.42.0` + CLI `1.6.1` Supply-Chain Installer

- **Pinned Release Verification (`scripts/verify_binary_pins.py`, `scripts/install.sh`)**: Queries the public Antigravity release feed (`https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/releases`), enforces strict HTTPS host allowlists (`storage.googleapis.com`), verifies pre-extract SHA-512 manifests for CLI **`1.6.1`** and GCS `x-goog-hash` MD5/SHA-256 digests for Hub **`2.42.0`**, supports optional `webm_encoder`, and provides atomic `.prev` binary rollback on failure.
- **Least-Privilege Infrastructure (`terraform/main.tf`, `scripts/gcp_setup_vm.sh`, `scripts/gcp_setup_cloudrun_iap.sh`)**: Deploys Shielded VMs with zero external IPs, a dedicated `${NAME_PREFIX}-runtime` SA (`roles/aiplatform.user`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, `roles/bigquery.jobUser`), Private Google Access DNS (`199.36.153.8/30`), optional Cloud Run v2 Direct IAP ingress, and preflight zone quota / idle auto-stop cost governance.

### 4. 14-Pillar Clean-Room Autonomy Engine, 20 `PD-Q` Skills & 5 Subagents

- **Deterministic Lifecycle Hooks (`hooks.json`, `src/hooks/run_hook_safe.sh`, `agents/*/hooks.json`)**:
  - `PreInvocation` (`kg_pre_invocation_hook.py`): Sub-millisecond `/dev/shm/agw_kg_warm_cache.json` grounding over OKF `v0.3` `kb/` dossiers (`18` reference nodes, `32` edges), `HookSystemMessage` `protojson` schema, and `execution_mode_router.py` `v5.1`.
  - `PostInvocation` (`black_hat_in_progress_ux_hook.py`): Zero-token verification progress banner and artifact card holdback during Goldfish/Judge runs.
  - `PreToolUse` (`sentinel_dispatch.py`): Modular `force_ask` hook-integrity & destructive-command guards, `deprecated_models.py` residency checks, `GOLDFISH-RO-1` sandbox, `IML-V2` 2 MiB memory cap, and `#T5e` / `IMP-01` / `IMP-02` / `IMP-07` guards.
  - `PostToolUse` (`post_edit_sanity_guard.py` + opt-in `posttool_output_reducer.py`): Zero-`.pyc` AST validation plus optional anchor-pinned output reduction (`>= 4096 B`).
  - `Stop` (`agent_stop_black_hat_gate.py` `v4.21` + opt-in `proactive_session_auditor.py`): Diff-aware risk-tiered (`T0–T4`, `NL-4` fast-path) Dual-Goldfish $\rightarrow$ Holistic Judge completion gate with `C15c v1.2` visual cognitive-load checks.
- **5 Core Subagents (`agents/`) + 1 Opt-In (`plugins/agy-proactive/`)**: `black-hat-goldfish`, `black-hat-judge`, `black-hat-critic`, `dreaming-improvement-reasoner`, `workspace-housekeeper`, plus opt-in `proactive-chat`.
- **20 Clean-Room `PD-Q` Skills (`skills/manifest.json`)** and **Turnkey Paired Harness A/B Benchmark Orchestrator (`scripts/run_ab_benchmark.py`)**.

### 5. 8 Core + 1 Opt-In Standard FastMCP Servers (`mcp_config.json`)

All MCP tools conform to `<= 64`-character names over STDIO JSON-RPC (`transport="stdio"`):

1. **`knowledge_graph`** (`src/knowledge_graph/kg_mcp_server.py`): Bitemporal OKF `v0.3` graph search, concept upsertion, 2-hop traversal, and `/dev/shm` warm cache hydration.
2. **`autonomy_engine`** (`src/autonomy_engine/mcp_autonomy_hub.py`): AAAK lossless compression, 6-field BM25F + Graph-RAG retrieval, P0/P1 circuit breakers, and 14-mode evaluation routing.
3. **`diagram_renderer`** (`src/diagram_renderer/diagram_mcp_server.py`): Clean-room BENTO orthogonal SVG compiler (`render_bento_svg.py`) and Mermaid sanitizer.
4. **`browser_cdp`** (`src/mcp_servers/browser_cdp_mcp.py`): Headless Chromium CDP (`:9222`) automation and multi-loop DOM/SVG geometry auditing (`audit_web_ui_geometry.py`).
5. **`cloud_telemetry`** (`src/mcp_servers/cloud_telemetry_mcp.py`): Cloud Monitoring P99 latency SLAs and BigQuery FOCUS billing / CUD commitment audits.
6. **`workspace_docs`** (`src/mcp_servers/workspace_docs_mcp.py`): 3-Tab Inverted-Pyramid docs formatter, 4-card Cloudstyle slide builder, and 3-Row Staging Diff generator.
7. **`deep_research`** (`src/mcp_deep_research.py`): Multi-turn agentic deep research loop with live search and citation synthesis.
8. **`google_workspace`** (`src/mcp_google_workspace/index.js`): Headless operations across Gmail (including `gmail_thread` and reversible `gmail_draft`), Calendar, Drive, and Sheets.
9. **`proactive_ctl`** *(opt-in via `plugins/agy-proactive/`)* (`src/mcp_servers/proactive_ctl_mcp.py`): Controls opt-in session completeness auditing and action-only Gmail triage.

---

## 📖 Documentation

- **[SETUP.md](SETUP.md)** — Terraform, Cloud Run Direct IAP, workstation, and manual VM deployment guide
- **[ARCHITECTURE.md](ARCHITECTURE.md)** — Component topology, binary manifest, and Connect-RPC / gRPC-Web routing details
- **[CHANGELOG.md](CHANGELOG.md)** — Complete release history (`v2.1.0` $\rightarrow$ `v3.12.0`)
- **[ENTERPRISE_TRIAL_POC_PLAYBOOK.md](ENTERPRISE_TRIAL_POC_PLAYBOOK.md)** — Customer POC deployment checklist and operational validation guide
- **[docs/request-flow.md](docs/request-flow.md)** — Byte-level walkthrough of a multi-model turn (`Gemini 4` & opt-in `Claude 5.5`)
- **[docs/mcp.md](docs/mcp.md)** — Guide to the built-in FastMCP servers and adding custom MCP tools
- **[docs/troubleshooting.md](docs/troubleshooting.md)** — Diagnostics for IAP, WebSocket Connect-RPC, CSRF sync, and Vertex AI quotas

---

## 📄 Contributing & License

Contributions are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the MIT License — see [LICENSE](LICENSE).
