#!/bin/bash
# Prevent Chromium shared memory crashes on Linux GCE VMs
export CHROMIUM_FLAGS="--no-sandbox --disable-dev-shm-usage --disable-gpu --headless=new"

# Force Go to use cgo system resolver to prevent local loopback resolution failures on GCE VM network configurations
export GODEBUG=netdns=cgo
export DBUS_SESSION_BUS_ADDRESS=""
# Default to Antigravity Core native automatic 512K compaction (opt-in override via AGY_CLI_AUTO_COMPACT_OVERRIDE)
if [ -n "${AGY_CLI_AUTO_COMPACT_OVERRIDE:-}" ]; then
    export AGY_CLI_AUTO_COMPACT_OVERRIDE
fi
export AGY_ALLOWED_DOMAINS="${AGY_ALLOWED_DOMAINS:-127.0.0.1,localhost}"
export JJ_PAGER="${JJ_PAGER:-cat}"

# Ensure isolated temp profile directory for language_server
LS_CHROME_DIR="/tmp/ls-chrome-data"
mkdir -p "$LS_CHROME_DIR"

# Clean any stale Chrome locks from LS and user paths to prevent Go launcher timeout aborts
rm -rf "$LS_CHROME_DIR"/*
rm -f "$HOME"/.config/chrome-data/Singleton*
rm -f "$HOME"/.config/chrome-data/DevToolsActivePort.lock

export HOME="${HOME}"
export ANTIGRAVITY_EXECUTABLE_DATA_DIR="$HOME/.gemini/antigravity"
export GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT}"
CSRF_TOKEN="${CSRF_TOKEN:-antigravity_secret_csrf_token_12345}"
export CSRF_TOKEN
export ANTIGRAVITY_PROJECT_ID="${GOOGLE_CLOUD_PROJECT}"

# If GOOGLE_APPLICATION_CREDENTIALS points to a placeholder/missing file, unset so GCE VM Metadata ADC works natively
if [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ] && [ ! -f "${GOOGLE_APPLICATION_CREDENTIALS}" ]; then
    unset GOOGLE_APPLICATION_CREDENTIALS
fi

# Enable native Hub Mode ADC login & route all LLM Gateway / AI Code traffic through local Vertex AI Gateway (:8083)
export AGY_ADC_AUTH="${AGY_ADC_AUTH:-true}"
export AGY_LLM_GATEWAY_URL="${AGY_LLM_GATEWAY_URL:-http://127.0.0.1:8083}"
export AICODE_ENDPOINT_URL="${AICODE_ENDPOINT_URL:-http://127.0.0.1:8083}"
export CLOUD_CODE_URL="${CLOUD_CODE_URL:-http://127.0.0.1:8083}"
export SSH_CONNECTION="${SSH_CONNECTION:-127.0.0.1 1 127.0.0.1 22}"

# All plugin MCP tool names are now strictly <= 64 chars (`mcp_antigravity_enterprise_autonomy_<server>_<tool>`),
# so native plugin mcp_config.json loads cleanly alongside top-level configuration.

BIN_DIR="$HOME/.gemini/antigravity/bin"

# 1. Initialize & Start Selectable Additional Modules
ENABLE_KNOWLEDGE_GRAPH="${ENABLE_KNOWLEDGE_GRAPH:-true}"
ENABLE_DIAGRAM_RENDERER="${ENABLE_DIAGRAM_RENDERER:-true}"
ENABLE_SIX_HATS="${ENABLE_SIX_HATS:-true}"
ENABLE_PLAYWRIGHT="${ENABLE_PLAYWRIGHT:-true}"

MODULE_PIDS=""

if [ "$ENABLE_KNOWLEDGE_GRAPH" = "true" ] && [ -f "$BIN_DIR/knowledge_graph/kg_mcp_server.py" ]; then
    echo "Starting Knowledge Graph Long-Term Memory FastMCP & Hydrating OKF v0.3 Serving Cache..."
    python3 "$BIN_DIR/knowledge_graph/init_knowledge_graph.py" 2>/dev/null || true
    if [ -f "$BIN_DIR/knowledge_graph/okf_knowledge_compiler.py" ] && [ -d "$HOME/kb" ]; then
        python3 "$BIN_DIR/knowledge_graph/okf_knowledge_compiler.py" --kb-root "$HOME/kb" > /dev/null 2>&1 || true
    fi
    python3 "$BIN_DIR/knowledge_graph/dreaming_engine.py" --hours 24 > /dev/null 2>&1 || true
    python3 "$BIN_DIR/knowledge_graph/kg_mcp_server.py" > /tmp/kg_mcp.log 2>&1 &
    MODULE_PIDS="$MODULE_PIDS $!"
fi

if [ "$ENABLE_DIAGRAM_RENDERER" = "true" ] && [ -f "$BIN_DIR/diagram_renderer/diagram_mcp_server.py" ]; then
    echo "Starting Diagram Renderer FastMCP..."
    python3 "$BIN_DIR/diagram_renderer/diagram_mcp_server.py" > /tmp/diagram_mcp.log 2>&1 &
    MODULE_PIDS="$MODULE_PIDS $!"
fi

if [ "$ENABLE_SIX_HATS" = "true" ] && [ -f "$BIN_DIR/six_hats_evaluator/six_hats_mcp_server.py" ]; then
    echo "Starting Six Thinking Hats Evaluator FastMCP..."
    python3 "$BIN_DIR/six_hats_evaluator/six_hats_mcp_server.py" > /tmp/six_hats_mcp.log 2>&1 &
    MODULE_PIDS="$MODULE_PIDS $!"
fi

if [ "$ENABLE_PLAYWRIGHT" = "true" ] && [ -f "$BIN_DIR/playwright_scraper/playwright_mcp_server.py" ]; then
    echo "Starting Playwright Web Scraper FastMCP..."
    python3 "$BIN_DIR/playwright_scraper/playwright_mcp_server.py" > /tmp/playwright_mcp.log 2>&1 &
    MODULE_PIDS="$MODULE_PIDS $!"
fi

# Release any orphaned listener on ports 8081 or 8083 before clean service boot
killall -9 language_server webm_encoder 2>/dev/null || true
fuser -k 8081/tcp 8083/tcp 2>/dev/null || true
sleep 1

# Truncate gateway log on clean service boot and supervise ccpa_mock.py (:8083)
# so accidental kills or crashes auto-recover without dropping language_server (:8081).
: > /tmp/ccpa_mock.log
MOCK_PID_FILE="/tmp/ccpa_mock.pid"

is_port_8083_listening() {
    if command -v ss >/dev/null 2>&1; then
        ss -H -tln 'sport = :8083' 2>/dev/null | grep -q ':8083'
    else
        (exec 3<>/dev/tcp/127.0.0.1/8083 && exec 3>&-) >/dev/null 2>&1
    fi
}

supervise_ccpa_mock() {
    local backoff=1
    local child_pid=""
    local stopping=0

    stop_mock() {
        stopping=1
        if [ -n "$child_pid" ]; then
            kill -TERM "$child_pid" 2>/dev/null || true
            wait "$child_pid" 2>/dev/null || true
        fi
        rm -f "$MOCK_PID_FILE"
        exit 0
    }
    trap stop_mock SIGTERM SIGINT

    while [ "$stopping" -eq 0 ]; do
        # Yield cleanly if an external process already bound :8083; resume supervision if it exits.
        if is_port_8083_listening; then
            sleep 2 &
            wait $! 2>/dev/null || true
            continue
        fi

        local start_ts
        start_ts=$(date +%s)
        python3 "$BIN_DIR/ccpa_mock.py" --seed-oauth-token 2>/dev/null || true
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [ccpa_mock watchdog] Starting Vertex AI Model Gateway Sidecar on 127.0.0.1:8083..." | tee -a /tmp/ccpa_mock.log
        python3 "$BIN_DIR/ccpa_mock.py" >> /tmp/ccpa_mock.log 2>&1 &
        child_pid=$!
        echo "$child_pid" > "$MOCK_PID_FILE"

        local rc=0
        wait "$child_pid" || rc=$?
        child_pid=""
        rm -f "$MOCK_PID_FILE"

        [ "$stopping" -eq 1 ] && break

        local elapsed=$(( $(date +%s) - start_ts ))
        if [ "$elapsed" -ge 30 ]; then
            backoff=1
        fi
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [ccpa_mock watchdog] ccpa_mock.py exited (rc=${rc}, uptime=${elapsed}s); re-checking :8083 in ${backoff}s..." | tee -a /tmp/ccpa_mock.log >&2
        sleep "$backoff" &
        wait $! 2>/dev/null || true
        if [ "$elapsed" -lt 30 ] && [ "$backoff" -lt 15 ]; then
            backoff=$(( backoff * 2 ))
            [ "$backoff" -gt 15 ] && backoff=15
        fi
    done
}

# Start the supervised Vertex AI Model Gateway Sidecar
echo "Starting Vertex AI Model Gateway Sidecar (supervised)..."
supervise_ccpa_mock &
MOCK_SUPERVISOR_PID=$!

# Wait up to 10s for port 8083 to bind before starting language_server
for _ in $(seq 1 20); do
    if is_port_8083_listening; then
        break
    fi
    sleep 0.5
done

# Run the Antigravity 2.0 language server with explicit version metadata & supported flags
echo "Starting Antigravity 2.0 language_server (${ANTIGRAVITY_VERSION:-2.42.0}) natively..."
"$BIN_DIR/language_server" \
    --subclient_type=hub \
    --override_ide_name="antigravity" \
    --override_ide_version="${ANTIGRAVITY_VERSION:-2.42.0}" \
    --http_server_port=8081 \
    --model_api_client_type=ccpa \
    --cloud_code_endpoint="http://127.0.0.1:8083" \
    --google_cloud_project="${GOOGLE_CLOUD_PROJECT}" \
    --override_oauth_client_id="${OAUTH_CLIENT_ID}" \
    --override_oauth_client_secret="${OAUTH_CLIENT_SECRET}" \
    -csrf_token="${CSRF_TOKEN}" \
    -disable_telemetry=true \
    --local_chrome_headless=true \
    --local_chrome_user_data_dir="$LS_CHROME_DIR" \
    --app_data_dir="antigravity" \
    --gemini_dir=".gemini" \
    -standalone &

LS_PID=$!

# Propagate terminate signals to children gracefully
cleanup() {
    trap - SIGINT SIGTERM EXIT
    echo "Stopping Antigravity Web Hub processes..."
    kill -TERM "$LS_PID" "$MOCK_SUPERVISOR_PID" $MODULE_PIDS 2>/dev/null || true
    if [ -f "$MOCK_PID_FILE" ]; then
        kill -TERM "$(cat "$MOCK_PID_FILE" 2>/dev/null)" 2>/dev/null || true
        rm -f "$MOCK_PID_FILE"
    fi
    wait "$LS_PID" 2>/dev/null || true
    wait "$MOCK_SUPERVISOR_PID" 2>/dev/null || true
    echo "Web Hub stopped successfully."
}
trap cleanup SIGINT SIGTERM EXIT

wait "$LS_PID"
