#!/usr/bin/env python3
"""Shared Memory Serving Cache Hydrator (`kg_serving_cache.py` v3.12.0 Clean-Room Edition).

Role:
  Knowledge Graph Warm-Cache Hydrator & Bounded Ambient Shard Exporter
  (`src/knowledge_graph/kg_serving_cache.py`).

Purpose:
  Synchronizes the persistent Knowledge Graph JSON and OKF v0.2 (`kb/`) concept
  dossiers into the 0ms shared memory serving cache (`/dev/shm/agw_kg_warm_cache.json`)
  under symlink-safe `fcntl.flock` + `threading.RLock` locking (`FIX-CACHE`),
  filters out provisional or decayed `steer:*` preference nodes, and exports
  bounded `<= 32 KiB` `HIDDEN` ambient markdown shards (`IML-V2-03`).

How It Is Used:
  - Imported by `kg_engine.py`, `dreaming_engine.py`, and `kg_pre_invocation_hook.py`.
  - CLI entrypoint: `python3 -B src/knowledge_graph/kg_serving_cache.py`
"""
import fcntl
import json
import os
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List

sys.dont_write_bytecode = True

WARM_CACHE_PATH = os.environ.get(
    "KG_WARM_CACHE_PATH",
    "/dev/shm/agw_kg_warm_cache.json" if os.path.exists("/dev/shm") else "/tmp/agw_kg_warm_cache.json",
)
STEER_SERVING_CONFIDENCE_FLOOR = 0.15
HIDDEN_SHARD_MAX_BYTES = 32 * 1024  # 32 KiB IML-V2-03 shard ceiling
_CACHE_RLOCK = threading.RLock()


def filter_servable_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filters out provisional or decayed steer:* nodes before warming the serving cache."""
    servable: List[Dict[str, Any]] = []
    for n in nodes:
        nid = str(n.get("id", ""))
        if nid.startswith("steer:"):
            props = n.get("properties") or {}
            if props.get("status") == "PROVISIONAL" or props.get("active") is False:
                continue
            decayed = float(props.get("decayed_confidence", props.get("confidence", 1.0)))
            if decayed < STEER_SERVING_CONFIDENCE_FLOOR:
                continue
        servable.append(n)
    return servable


def _atomic_write_symlink_safe(target_path: str, payload_text: str) -> str:
    """FIX-CACHE: Resolves symlinks via realpath and writes atomically under flock + RLock."""
    real_target = os.path.realpath(target_path) if os.path.islink(target_path) else os.path.abspath(target_path)
    target_dir = os.path.dirname(real_target) or "."
    os.makedirs(target_dir, exist_ok=True)
    lock_path = f"{real_target}.lock"
    with _CACHE_RLOCK:
        with open(lock_path, "a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                with tempfile.NamedTemporaryFile("w", dir=target_dir, delete=False, encoding="utf-8") as tf:
                    tf.write(payload_text)
                    temp_name = tf.name
                os.replace(temp_name, real_target)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    return real_target


def export_bounded_hidden_ambient_shards(
    nodes: List[Dict[str, Any]],
    output_dir: str,
    max_bytes: int = HIDDEN_SHARD_MAX_BYTES,
) -> List[str]:
    """IML-V2-03: Shards ambient KG node index into <= 32 KiB HIDDEN markdown leaves."""
    os.makedirs(output_dir, exist_ok=True)
    header_tpl = (
        "---\n"
        "description: \"Bounded ambient Knowledge Graph index shard {idx}\"\n"
        "visibility: HIDDEN\n"
        "---\n\n"
    )
    shards: List[str] = []
    shard_idx = 1
    current_lines: List[str] = [header_tpl.format(idx=shard_idx)]
    current_bytes = len(current_lines[0].encode("utf-8"))

    def _flush() -> None:
        nonlocal shard_idx, current_lines, current_bytes
        if len(current_lines) <= 1:
            return
        out_path = os.path.join(output_dir, f"kg_index_shard_{shard_idx:02d}.md")
        _atomic_write_symlink_safe(out_path, "".join(current_lines))
        shards.append(out_path)
        shard_idx += 1
        hdr = header_tpl.format(idx=shard_idx)
        current_lines = [hdr]
        current_bytes = len(hdr.encode("utf-8"))

    for n in nodes:
        nid = str(n.get("id", "")).strip()
        label = str(n.get("label", nid)).strip()
        ntype = str(n.get("type", "entity")).strip()
        line = f"- `{nid}` ({ntype}): {label}\n"
        line_b = len(line.encode("utf-8"))
        if current_bytes + line_b > max_bytes and len(current_lines) > 1:
            _flush()
        current_lines.append(line)
        current_bytes += line_b
    _flush()
    return shards


def hydrate_serving_cache(graph_path: str, cache_path: str = WARM_CACHE_PATH) -> Dict[str, Any]:
    """Atomically writes the unified serving cache from graph_path with symlink-safe locking."""
    cache_path = cache_path or os.environ.get("KG_WARM_CACHE_PATH", WARM_CACHE_PATH)
    if not os.path.exists(graph_path):
        return {"status": "missing_source", "graph_path": graph_path}

    with open(graph_path, "r", encoding="utf-8") as f:
        graph = json.load(f)

    raw_nodes = graph.get("nodes", [])
    servable_nodes = filter_servable_nodes(raw_nodes)

    edges = graph.get("edges", [])
    warm_data = {
        "version": graph.get("version", "2.0-OKF-v0.2"),
        "okf_version": "0.2",
        "updated_at": time.time(),
        "warmed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "nodes_count": len(servable_nodes),
        "edges_count": len(edges),
        "nodes": servable_nodes,
        "edges": edges,
    }

    resolved_cache = _atomic_write_symlink_safe(cache_path, json.dumps(warm_data))
    return {
        "status": "ok",
        "cache_path": cache_path,
        "resolved_cache_path": resolved_cache,
        "nodes_count": len(warm_data["nodes"]),
        "filtered_out_count": len(raw_nodes) - len(servable_nodes),
        "edges_count": len(warm_data["edges"]),
    }


if __name__ == "__main__":
    from knowledge_graph.kg_decay_link_predictor import find_active_graph_path

    res = hydrate_serving_cache(find_active_graph_path())
    print(json.dumps(res, indent=2))
