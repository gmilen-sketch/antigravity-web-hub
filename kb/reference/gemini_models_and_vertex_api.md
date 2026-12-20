---
okf_version: "0.3"
id: gemini-models-and-vertex-api
title: "Gemini & Vertex AI Model Catalog, Proto Enums & API Parameter Contracts"
summary: "Reference documentation for the 16-variant 6-family GA Gemini catalog (Gemini 4 Neon/Hydrogen/Argon/Carbon, Gemini 3.8 Flash, Gemini 3.5 Flash Lite), opt-in ENABLE_3P_MODELS Claude 5.5, global->us->eu REP failover, and sanitize_gemini_4_payload() API rules."
type: reference
status: stable
confidence: 0.99
last_verified: "2026-12-12"
tags: [gemini, vertex-ai, claude, models, thinking-config, embeddings, nano-banana, veo, gemma]
aliases: [gemini models, model catalog, vertex ai models, gemini-4-neon, gemini-4-hydrogen, gemini-4-argon, gemini-4-carbon, gemini-3.8-flash, claude-opus-5-5, sanitize_gemini_4_payload, thinkingLevel]
related_concepts: [antigravity-web-hub-architecture, google-adk-and-a2a-protocol, antigravity-cli-and-sdk]
sources:
  - id: src-model-router
    type: code_repo
    title: "src/ccpa_mock.py — GEMINI_MODEL_CATALOG, GEMINI_EFFORT_FAMILIES, map_model_name & sanitize_gemini_4_payload"
    resource: "src/ccpa_mock.py"
    fetched_at: "2026-12-12"
  - id: src-deprecated-guard
    type: code_repo
    title: "src/hooks/rules/deprecated_models.py — Active Model Tier Enforcement"
    resource: "src/hooks/rules/deprecated_models.py"
    fetched_at: "2026-12-12"
---

# Gemini & Vertex AI Model Catalog, Proto Enums & API Parameter Contracts

## 1. Active 6-Family (16-Variant) GA Gemini Catalog in Antigravity Web Hub (`src/ccpa_mock.py`)

Antigravity Web Hub exposes all **6 active GA 1P Gemini families (16 canonical Core `2.42.0` variants)** via Tier-3 `GET /v1beta/models` discovery and `CascadeModelConfigData.groupedModels` (`Low` / `Medium` / `High` Thinking effort submenu), backed by round-robin `global -> us -> eu` Vertex AI REP failover (`_MODEL_REGION_CACHE`, 180s TTL) [^src-model-router]. Retired 3.6 Flash (`HTTP 404`) is removed.

| Model Family | Canonical Core `2.42.0` Enums (`Low` / `Med` / `High`) | Vertex AI Model ID | Context / Max Output | Recommended Workload Tier |
| :--- | :---: | :--- | :---: | :--- |
| **`Gemini 4 Neon`** *(Default: `Medium`)* | `1465` / **`1466`** / `1467` | `gemini-4-neon` | `1,048,576` / `65,536` | Default GA agentic orchestrator and multimodal reasoning across `global`, `us`, `eu` REP |
| **`Gemini 4 Hydrogen`** | `1463` / `1462` / `1461` | `gemini-4-hydrogen` | `1,048,576` / `65,536` | High-efficiency everyday coding, tool execution, and fast multi-turn workflows |
| **`Gemini 4 Argon`** *(Legacy `354 -> 1418`)* | `1419` / `1418` / `1417` | `gemini-4-argon` | `1,048,576` / `131,072` | Flagship 1M-context long-horizon reasoning and deep architecture synthesis |
| **`Gemini 4 Carbon`** | `1438` / `1437` / `1427` | `gemini-4-carbon` | `1,048,576` / `65,536` | Frontier reasoning and complex verification workloads |
| **`Gemini 3.8 Flash`** *(Legacy `352 -> 1319`)* | `1320` / `1319` / `1318` | `gemini-3.8-flash` | `1,048,576` / `65,536` | Ultra-low-latency multimodal reasoning, agentic coding, and tool dispatch |
| **`Gemini 3.5 Flash Lite`** *(Legacy `330/1198 -> 1362`)* | `1362` (`MODEL_PLACEHOLDER_M362`, no effort) | `gemini-3.5-flash-lite` | `1,048,576` / `65,536` | High-throughput classification, routing, and sub-110ms extraction (`thinking_level=""`) |
| **`Claude Opus 5.5 / Sonnet 5.5 / Fable 5`** *(Opt-in `ENABLE_3P_MODELS=true`)* | `290` / `333` / `340` | `claude-{opus,sonnet}-5-5`, `claude-fable-5` | `200,000` / `16,384` | Optional 3P Anthropic Vertex AI models for paid GCP deployments (`streamRawPredict`) |

## 2. Specialized Media, Embedding & Open-Weight Model Identifiers

* **Embeddings**: `gemini-embedding-001` (text embeddings) and `gemini-embedding-2` (multimodal embeddings) [^src-deprecated-guard].
* **Image, Live Audio & Video Generation**: `gemini-nano-banana-3` / `gemini-nano-banana-2.1` (image generation), `gemini-omni-1.2-flash` / `gemini-3.8-live` (multimodal live audio), and `veo-3.1-lite-generate-001` (video generation) [^src-deprecated-guard].
* **Open-Weight Models**: `gemma-3` (`1B`, `4B`, `12B`, `27B`), `gemma-4-26b-a4b-it`, and `paligemma-2` [^src-deprecated-guard].
* **Active Model Tier Policy (`src/hooks/rules/deprecated_models.py`)**: All retired 1.x / 2.x Gemini checkpoints, retiring 3.6 Flash, legacy PaLM endpoints, and retired pre-5.x Claude identifiers are automatically blocked by the `PreToolUse` Sentinel hook in favor of the active `3.5+` and `4` Gemini and `5.5` Claude tiers [^src-deprecated-guard].

## 3. Gemini 4 Vertex AI Parameter Contract (`sanitize_gemini_4_payload`)

When calling `gemini-4-*` (`gemini-4-neon`, `gemini-4-hydrogen`, `gemini-4-argon`, `gemini-4-carbon`) on Vertex AI `generateContent` / `streamGenerateContent` [^src-model-router]:
1. **Forbidden Legacy Fields**: Strip `thinkingBudget` (both top-level `generationConfig.thinkingBudget` and nested `thinkingConfig.thinkingBudget`), `candidateCount`, `frequencyPenalty`, and `presencePenalty` to prevent HTTP `400 INVALID_ARGUMENT`.
2. **Thinking Level Normalization**: Use `generationConfig.thinkingConfig.thinkingLevel` with values `"LOW"`, `"MEDIUM"`, or `"HIGH"`. Normalize `"MINIMAL"` $\rightarrow$ `"MEDIUM"` and `"MAX"` / `"XHIGH"` $\rightarrow$ `"HIGH"`.

[^src-model-router]: Verified in `src/ccpa_mock.py` (`v3.12.0`).
[^src-deprecated-guard]: Verified in `src/hooks/rules/deprecated_models.py` (`v3.12.0`).
