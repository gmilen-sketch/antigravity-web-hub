# Model Context Protocol (MCP) Integration

Google Antigravity's Go `language_server` has **native** support for the Model Context Protocol (MCP). MCP servers are registered directly in the native `mcp_config.json` manifest over STDIO JSON-RPC (`transport="stdio"`), and all exposed tool names conform to the `<= 64`-character Antigravity Core `2.42.0` limit.

This eliminates custom proxy-level tool shims or interceptors, surfacing tools natively in chat.

---

## Registered MCP Servers (8 Core + 1 Opt-In)

On the Web Hub VM, the 8 core MCP servers are templated from `mcp_config.json` into `~/.gemini/antigravity/mcp_config.json`, and an optional 9th server (`proactive_ctl`) ships inside `plugins/agy-proactive/mcp_config.json` (`disabled: true` by default):

### 1. Knowledge Graph MCP (`knowledge_graph` — `src/knowledge_graph/kg_mcp_server.py`)
Bitemporal OKF `v0.3` Knowledge Graph (`t_valid`, `t_invalid`, `t_tx`) with 6-Field BM25F (`k1=1.2`, `b=0.75`), 2-hop traversal, and `/dev/shm/agw_kg_warm_cache.json` warm cache hydration.

### 2. Autonomy Engine MCP (`autonomy_engine` — `src/autonomy_engine/mcp_autonomy_hub.py`)
Exposes the 14 Clean-Room Autonomy Pillars: AAAK lossless compression, Bayesian Self-Grill (`C0..C3`), Six Thinking Hats Delphi Router, `P0`/`P1` Quality-First Circuit-Breakers (`P1-CB-8` PICC Firewall), UI Geometry Auditor, and 14-mode evaluation routing.

### 3. Diagram Renderer MCP (`diagram_renderer` — `src/diagram_renderer/diagram_mcp_server.py`)
Compiles clean-room BENTO orthogonal SVG diagrams (`src/diagram_renderer/render_bento_svg.py`) and sanitized Mermaid graphs (`src/diagram_renderer/render_mermaid.py`).

### 4. Headless Browser CDP MCP (`browser_cdp` — `src/mcp_servers/browser_cdp_mcp.py`)
Headless Chromium CDP (`:9222`) navigation, DOM/SVG bounding-box inspection (`audit_web_ui_geometry.py`), and screenshot capture.

### 5. Cloud Telemetry MCP (`cloud_telemetry` — `src/mcp_servers/cloud_telemetry_mcp.py`)
Live BigQuery billing discovery & SQL analytics, Cloud Monitoring time-series queries, and FinOps commitment utilization checks.

### 6. Workspace Docs MCP (`workspace_docs` — `src/mcp_servers/workspace_docs_mcp.py`)
3-Tab Inverted-Pyramid (`Arm E`) report generation, `AGENT-SSOT-v1` pointer maps, and 3-Row Staging Diffs (`Baseline` / `Planned` / `Delta`).

### 7. Deep Research MCP (`deep_research` — `src/mcp_deep_research.py`)
Python FastMCP server executing multi-turn research loops against active GA Gemini models and live web search.

### 8. Google Workspace MCP (`google_workspace` — `src/mcp_google_workspace/index.js`)
Zero-dependency Node.js MCP server interacting with Google Calendar, Gmail (including `gmail_thread` and reversible `gmail_draft`), Drive, Docs, and Sheets APIs.

### 9. Proactive Inbox Control MCP — Opt-In (`proactive_ctl` — `src/mcp_servers/proactive_ctl_mcp.py`)
Registered in `plugins/agy-proactive/mcp_config.json` (`disabled: true` by default); manages observational `Stop` session completeness auditing and opt-in action-only Gmail triage.

---

## Adding Your Own MCP Server

1. **Implement your MCP server:** Write a STDIO server using FastMCP, the Node MCP SDK, or Go MCP SDK with tool names `<= 64` characters.
2. **Place the executable on the VM:** Save the server under the home directory or `/mnt/data/antigravity/bin/`.
3. **Register in `mcp_config.json`:** Add an entry inside `mcpServers` in `~/.gemini/antigravity/mcp_config.json`:
   ```json
   "my_custom_tool": {
     "command": "python3",
     "args": ["/mnt/data/antigravity/bin/my_mcp_server.py"]
   }
   ```
4. **Restart the Service:**
   ```bash
   sudo systemctl restart antigravity-web.service
   ```
