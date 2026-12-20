#!/bin/sh
# Role: Resilient Fail-Closed Lifecycle Hook Wrapper for Antigravity Web Hub (v3.12.0).
# Purpose: Single-process `exec python3 -S` launcher with isolated `.pyc` bytecode
#   caching (`PYTHONPYCACHEPREFIX` -> `/dev/shm/agw_pyc` with `/tmp/agw_pyc_<user>`
#   fallback, zero `__pycache__` inside repo checkouts), buffered `io.StringIO()`
#   stdout so crashes never emit partial JSON, <1ms Native Proactive cascade bypass,
#   fail-open `{}` on PreInvocation/PostInvocation/PostToolUse crashes, fail-closed
#   `decision: continue` on Stop crashes, and strict read-only allowlist fallback
#   (`force_ask` for mutating or unknown tools) on PreToolUse crashes.
# How It Is Used: Invoked by `hooks.json`, `config/hooks.json`, and `agents/*/hooks.json`:
#   `/bin/sh ./src/hooks/run_hook_safe.sh [allow|pre_inv|stop] <script> [args...]`

_script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
_pyc_dir="${AGW_PYCACHE_PREFIX:-/dev/shm/agw_pyc}"
if [ ! -d "$_pyc_dir" ] || [ ! -w "$_pyc_dir" ]; then
  mkdir -p "$_pyc_dir" 2>/dev/null || true
  if [ ! -d "$_pyc_dir" ] || [ ! -w "$_pyc_dir" ]; then
    _pyc_dir="/tmp/agw_pyc_${USER:-agent}"
    mkdir -p "$_pyc_dir" 2>/dev/null || true
  fi
fi
unset PYTHONDONTWRITEBYTECODE
export PYTHONPYCACHEPREFIX="$_pyc_dir"
export AGW_HOOK_SCRIPT_DIR="$_script_dir"

exec python3 -S -c '
def _run():
  import io as _io, json as _json, os as _os, sys as _sys
  _builtins = __builtins__
  _SystemExit = SystemExit
  _Exception = Exception
  _ImportError = ImportError
  _isinstance = isinstance
  _dict = dict
  _str = str
  _open = open
  _compile = compile
  _exec = exec

  _raw_args = _sys.argv[1:]
  if not _raw_args:
    _sys.stdout.write("{}\n")
    _sys.stdout.flush()
    _sys.exit(0)

  if _raw_args[0] in ("allow", "pre_inv", "stop"):
    _mode = _raw_args[0]
    _target = _raw_args[1] if len(_raw_args) > 1 else ""
    _rest = _raw_args[2:]
  else:
    _target = _raw_args[0]
    _rest = _raw_args[1:]
    _tb = _os.path.basename(_target).lower()
    if "stop" in _tb:
      _mode = "stop"
    elif "pre_invocation" in _tb or "in_progress_ux" in _tb or "bootstrap" in _tb or "--post-tool" in _rest:
      _mode = "pre_inv"
    else:
      _mode = "allow"

  _sdir = _os.environ.get("AGW_HOOK_SCRIPT_DIR", "")
  _home = _os.path.expanduser("~")
  _resolved = ""
  for _cand in (
      _target,
      _os.path.join(_sdir, _target) if _sdir else "",
      _os.path.join(_sdir, _os.path.basename(_target)) if _sdir else "",
      _os.path.join(_home, ".gemini", "antigravity", "bin", "hooks", _os.path.basename(_target)),
  ):
    if _cand and _os.path.isfile(_cand):
      _resolved = _os.path.abspath(_cand)
      break

  if not _resolved:
    _sys.stdout.write("{}\n")
    _sys.stdout.flush()
    _sys.exit(0)

  _sys.argv = [_resolved] + _rest
  _is_selftest = any(a == "--self-test" or a.endswith("-self-test") for a in _rest)
  _payload = "" if (_is_selftest or _sys.stdin.isatty()) else _sys.stdin.read()
  _sys.stdin = _io.StringIO(_payload)

  # Native Proactive fast-path bypass (<1ms, zero false positives):
  # Avoid slowing or blocking unattended background Proactive cascades.
  if _payload and _os.environ.get("AGW_DISABLE_PROACTIVE_BYPASS", "") != "1":
    try:
      _pd = _json.loads(_payload)
      if _isinstance(_pd, _dict):
        _is_proactive = False
        _PROACTIVE_AGENTS = {
            "proactive-chat", "proactive_chat",
            "proactive_swarm_coordinator", "proactive_briefing_gen",
            "proactive_internal_scan", "proactive_work_ahead",
        }
        _PROACTIVE_TAGS = {
            "proactive_swarm_coordinator", "proactive_internal_scan",
            "proactive_work_ahead", "proactive_briefing_gen",
        }
        _PROACTIVE_MARKERS = (
            "# Proactive Forever Swarm Coordinator",
            "Proactive Forever Swarm",
            "plugin_data/proactive/signals",
            "plugin_data/proactive/knowledge",
            "plugin_data/proactive/swarm_hooks",
            "proactive_swarm_coordinator",
            "proactive_internal_scan",
            "proactive_work_ahead",
            "proactive_briefing_gen",
        )
        _aname = _str(_pd.get("agentName") or _pd.get("agent_name") or "").strip().lower()
        _cctx = _str(_pd.get("callerContext") or _pd.get("caller_context") or "").strip().lower()
        if _aname in _PROACTIVE_AGENTS or _cctx.startswith("proactive"):
          _is_proactive = True
        if not _is_proactive:
          _paths = []
          _wps = _pd.get("workspacePaths") or _pd.get("workspace_paths") or []
          if _isinstance(_wps, list):
            _paths.extend(_str(x) for x in _wps if x)
          _cwd_v = _str(_pd.get("cwd") or "")
          if _cwd_v:
            _paths.append(_cwd_v)
          for _p in _paths:
            _pn = _p.replace("\\", "/").rstrip("/")
            if (
                _pn.endswith("/proactive_prep")
                or "/proactive_prep/" in _pn
                or _pn.endswith("/plugin_data/proactive")
                or "/plugin_data/proactive/" in _pn
            ):
              _is_proactive = True
              break
        if not _is_proactive:
          for _tk in ("tags", "conversationTags", "trajectoryTags"):
            _tv = _pd.get(_tk)
            if _isinstance(_tv, list):
              _tset = {_str(x).strip().lower() for x in _tv if x}
              if _tset & _PROACTIVE_TAGS:
                _is_proactive = True
                break
              _sm = _pd.get("sourceMetadata") or _pd.get("source_metadata")
              if _isinstance(_sm, _dict) and _sm.get("hideFromConversationList") and "proactive" in _tset:
                _is_proactive = True
                break
        if not _is_proactive:
          _tsrc = _str(_pd.get("trajectorySource") or _pd.get("trajectory_source") or "").strip()
          if _tsrc == "CORTEX_TRAJECTORY_SOURCE_AGENT_API":
            _probe = _str(_pd.get("lastUserInput") or _pd.get("last_user_input") or "")
            if any(_m in _probe for _m in _PROACTIVE_MARKERS):
              _is_proactive = True
            else:
              _tp = _str(_pd.get("transcriptPath") or _pd.get("transcript_path") or "").strip()
              if _tp and _os.path.isfile(_tp):
                try:
                  with _open(_tp, "r", encoding="utf-8", errors="ignore") as _tfh:
                    _head = _tfh.read(8192)
                  if any(_m in _head for _m in _PROACTIVE_MARKERS):
                    _is_proactive = True
                except _Exception:
                  pass
        if _is_proactive:
          if _mode == "pre_inv":
            _sys.stdout.write("{}\n")
          else:
            _sys.stdout.write("{\"decision\":\"allow\"}\n")
          _sys.stdout.flush()
          _sys.exit(0)
    except _Exception:
      pass

  _orig_stdout = _sys.stdout
  _buf = _io.StringIO()
  _sys.stdout = _buf

  _failed = False
  try:
    _sd = _os.path.dirname(_resolved)
    _parent = _os.path.dirname(_sd)
    for _p in (_parent, _sd):
      if _p and _p not in _sys.path:
        _sys.path.insert(0, _p)
    _ext = _sys.modules.get("_frozen_importlib_external")
    if _ext is not None and hasattr(_ext, "SourceFileLoader"):
      _code = _ext.SourceFileLoader("__agw_hook_main__", _resolved).get_code("__agw_hook_main__")
    else:
      with _open(_resolved, "rb") as _fh:
        _code = _compile(_fh.read(), _resolved, "exec")
    if _code is None:
      raise _ImportError("Hook source could not be compiled")
    _main_mod = _sys.modules.get("__main__")
    _ns_vals = {
        "__name__": "__main__",
        "__file__": _resolved,
        "__package__": None,
        "__builtins__": _builtins,
        "__spec__": None,
    }
    if _main_mod is not None:
      _main_ns = _main_mod.__dict__
      _main_ns.clear()
      _main_ns.update(_ns_vals)
    else:
      _main_ns = _ns_vals
    _exec(_code, _main_ns)
  except _SystemExit as _se:
    if _se.code not in (None, 0):
      _failed = True
  except _Exception:
    _failed = True
  finally:
    _sys.stdout = _orig_stdout

  if not _failed:
    _out = _buf.getvalue()
    if _out:
      _orig_stdout.write(_out)
      _orig_stdout.flush()
    _sys.exit(0)

  if _mode == "pre_inv":
    _orig_stdout.write("{}\n")
    _orig_stdout.flush()
    _sys.exit(0)
  if _mode == "stop":
    _orig_stdout.write("{\"decision\":\"continue\",\"reason\":\"Black-Hat Stop hook crashed (BS-8 fail-closed guard).\"}\n")
    _orig_stdout.flush()
    _sys.exit(0)

  # BS-8 fail-closed crash fallback for PreToolUse: strict read-only allowlist.
  tool_name = "__PARSE_ERROR__"
  mcp_tool = ""
  try:
    d = _json.loads(_payload or "{}")
    if not _isinstance(d, _dict):
      d = {}
    tc = d.get("toolCall") if _isinstance(d.get("toolCall"), _dict) else {}
    tool_name = _str(tc.get("name") or d.get("tool_name") or d.get("toolName") or "").strip()
    args = tc.get("args") if _isinstance(tc.get("args"), _dict) else (
        d.get("toolInput") if _isinstance(d.get("toolInput"), _dict) else {}
    )
    mcp_tool = _str(args.get("ToolName") or args.get("tool_name") or "").strip() if tool_name == "call_mcp_tool" else ""
  except _Exception:
    tool_name = "__PARSE_ERROR__"

  _READONLY_TOOLS = {
      "read_file", "view_file", "multimodal_view_file",
      "view_file_outline", "view_code_item",
      "list_dir", "find_by_name", "grep_search", "glob", "code_search",
      "search_web", "skill_search", "search_marketplace",
      "read_url_content", "read_resource", "list_resources",
      "update_focus", "update_steps", "ask_question",
  }
  _READONLY_MCP_EXACT = {"execute_sql_readonly", "execute_query_readonly", "search"}
  _READONLY_MCP_PREFIXES = ("get_", "list_", "read_", "search_", "query_", "render_", "find_", "audit_")
  if tool_name in _READONLY_TOOLS:
    _orig_stdout.write("{\"decision\":\"allow\"}\n")
  elif tool_name == "call_mcp_tool":
    if mcp_tool and (mcp_tool in _READONLY_MCP_EXACT or mcp_tool.startswith(_READONLY_MCP_PREFIXES)):
      _orig_stdout.write("{\"decision\":\"allow\"}\n")
    else:
      _orig_stdout.write("{\"decision\":\"force_ask\",\"reason\":\"Sentinel hook crashed on non-readonly MCP tool (BS-8 fail-closed guard).\"}\n")
  else:
    _orig_stdout.write("{\"decision\":\"force_ask\",\"reason\":\"Sentinel hook crashed on mutating or unknown tool (BS-8 fail-closed guard).\"}\n")
  _orig_stdout.flush()
  _sys.exit(0)

_run()
' "$@"
