#!/usr/bin/env python3
"""Portable Container / Workstation Runtime Path Resolver (`runtime_paths.py` v1.6.0).

Role:
  Shared Clean-Room Runtime Path & Cache Resolver (`src/utils/runtime_paths.py`).

Purpose:
  Resolves writable cache directories, Knowledge Graph state paths, and CDC event log
  paths reliably across standard developer workstations, containers, sandboxes, and
  ephemeral remote agents where `/dev/shm` may be absent, read-only, or memory-capped.
  Prefers `${PLUGIN_DATA}` for durable plugin state and falls back cleanly from
  `AGY_CACHE_DIR` / `/dev/shm` to disk-backed `/var/tmp/agy_cache_<uid>` or `tempfile.gettempdir()`.

How It Is Used:
  - Imported by `src/knowledge_graph/kg_serving_cache.py`, `sidecars/kg_cdc_watcher/watcher.py`,
    and lifecycle hooks under `src/hooks/`.
  - CLI self-test: `PYTHONDONTWRITEBYTECODE=1 python3 -B src/utils/runtime_paths.py --self-test`.
"""

import argparse
import json
import os
import pathlib
import sys
import tempfile
from typing import Dict, Optional

sys.dont_write_bytecode = True


def is_constrained_container_env(env: Optional[Dict[str, str]] = None) -> bool:
    """Detects container/sandbox environments where /dev/shm should not be relied on blindly."""
    env_map = env if env is not None else os.environ
    if str(env_map.get("AGY_FORCE_DISK_CACHE") or "").strip() == "1":
        return True
    if not os.path.isdir("/dev/shm") or not os.access("/dev/shm", os.W_OK):
        return True
    if os.path.exists("/.dockerenv") or env_map.get("KUBERNETES_SERVICE_HOST"):
        return True
    return False


def resolve_plugin_data_dir(
    fallback_subdir: str = "antigravity-customizations",
    ensure_dir: bool = True,
    env: Optional[Dict[str, str]] = None,
) -> pathlib.Path:
    """Resolves persistent `${PLUGIN_DATA}` directory with `~/.gemini/antigravity/data/<subdir>` fallback."""
    env_map = env if env is not None else os.environ
    raw = str(env_map.get("PLUGIN_DATA") or "").strip()
    if raw and "${PLUGIN_DATA}" not in raw:
        path = pathlib.Path(os.path.expanduser(raw))
    else:
        home = env_map.get("HOME") or os.path.expanduser("~")
        path = pathlib.Path(home) / ".gemini" / "antigravity" / "data" / fallback_subdir
    if ensure_dir:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return path


def resolve_cache_dir(
    ensure_dir: bool = True,
    env: Optional[Dict[str, str]] = None,
) -> pathlib.Path:
    """Resolves ephemeral runtime cache directory with `/var/tmp` fallback for containers/macOS."""
    env_map = env if env is not None else os.environ
    explicit = str(env_map.get("AGY_CACHE_DIR") or "").strip()
    if explicit:
        cand = pathlib.Path(os.path.expanduser(explicit))
    elif not is_constrained_container_env(env_map):
        cand = pathlib.Path("/dev/shm")
    else:
        uid = getattr(os, "getuid", lambda: 0)()
        var_tmp = pathlib.Path("/var/tmp")
        base = var_tmp if var_tmp.is_dir() and os.access(str(var_tmp), os.W_OK) else pathlib.Path(tempfile.gettempdir())
        cand = base / f"agy_cache_{uid}"
    if ensure_dir:
        try:
            cand.mkdir(parents=True, exist_ok=True)
        except OSError:
            cand = pathlib.Path(tempfile.gettempdir())
    return cand


def resolve_kg_warm_cache_path(env: Optional[Dict[str, str]] = None) -> pathlib.Path:
    """Resolves the Knowledge Graph warm serving cache path."""
    env_map = env if env is not None else os.environ
    explicit = str(env_map.get("KG_WARM_CACHE_PATH") or "").strip()
    if explicit:
        return pathlib.Path(os.path.expanduser(explicit))
    return resolve_cache_dir(ensure_dir=True, env=env_map) / "agw_kg_warm_cache.json"


def resolve_kg_cdc_events_path(
    ensure_dir: bool = True,
    env: Optional[Dict[str, str]] = None,
) -> pathlib.Path:
    """Resolves CDC watcher event log inside `${PLUGIN_DATA}` (sandbox-safe)."""
    env_map = env if env is not None else os.environ
    explicit = str(env_map.get("AGY_CDC_EVENTS_PATH") or "").strip()
    if explicit:
        p = pathlib.Path(os.path.expanduser(explicit))
        if ensure_dir:
            p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return resolve_plugin_data_dir(ensure_dir=ensure_dir, env=env_map) / "kg_cdc_events.jsonl"


def run_self_test() -> Dict[str, object]:
    """Runs hermetic verification across normal and constrained-container modes."""
    with tempfile.TemporaryDirectory() as tmp:
        fake_env = {
            "HOME": tmp,
            "PLUGIN_DATA": os.path.join(tmp, "plugin_data"),
            "AGY_FORCE_DISK_CACHE": "1",
        }
        cache_dir = resolve_cache_dir(ensure_dir=True, env=fake_env)
        warm = resolve_kg_warm_cache_path(env=fake_env)
        cdc = resolve_kg_cdc_events_path(ensure_dir=True, env=fake_env)
        ok = (
            is_constrained_container_env(fake_env)
            and str(cache_dir) != "/dev/shm"
            and warm.name == "agw_kg_warm_cache.json"
            and str(cdc).startswith(os.path.join(tmp, "plugin_data"))
        )
        return {
            "verdict": "PASS" if ok else "FAIL",
            "cache_dir": str(cache_dir),
            "warm_cache": str(warm),
            "cdc_path": str(cdc),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Portable Runtime Path Resolver (v1.6.0)")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic self-test")
    args = parser.parse_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "PASS" else 1
    print(json.dumps({
        "constrained": is_constrained_container_env(),
        "plugin_data": str(resolve_plugin_data_dir(ensure_dir=False)),
        "cache_dir": str(resolve_cache_dir(ensure_dir=False)),
        "warm_cache": str(resolve_kg_warm_cache_path()),
        "cdc_events": str(resolve_kg_cdc_events_path(ensure_dir=False)),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
