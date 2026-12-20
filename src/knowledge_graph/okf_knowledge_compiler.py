#!/usr/bin/env python3
"""Open Knowledge Format (OKF v0.3) Knowledge Compiler (`okf_knowledge_compiler.py`).

Role:
  Canonical Open Knowledge Format (OKF v0.3) parser, trust/freshness/path/attestation evaluator,
  and Knowledge Graph synchronizer (`src/knowledge_graph/okf_knowledge_compiler.py`).

Purpose:
  Implements the public Open Knowledge Format (OKF v0.3) specification
  (https://github.com/open-knowledge-format/open-knowledge-format) with §12.1 v0.2 backward-compatible
  reading:
  - Parses YAML 1.2 frontmatter with duplicate-key rejection (§4) and stdlib fallback.
  - Computes OKF v0.3 trust tiers (`unverified` | `machine-confirmed` | `human-reviewed`) strictly from
    current verification events (`verified[].at >= generated.at`, `human:<id>` only, §5.2/§5.3/§7).
  - Enforces RFC 3339 timestamps (accepting `full-date` as UTC `00:00:00Z` and offset `date-time`,
    rejecting offset-less `date-time`, and failing closed on malformed `stale_after`, §5/§5.5/§13.2).
  - Resolves file-relative and `/`-root bundle paths with strict `realpath` containment and §12.1 v0.2
    bundle-root fallback (§6, §6.2, §12.1).
  - Locates and checks `Attested Computation` contracts and code blocks/files (§10, §11.2).
  - Synchronizes valid `kb/` concept dossiers into `knowledge_graph.json` (`SUPERSEDED_BY` +
    `RELATES_TO` edges) and hydrates the serving cache.

How It Is Used:
  - Imported by `validate_okf.py`, `kg_pre_invocation_hook.py`, `init_knowledge_graph.py`, and
    `dreaming_engine.py`.
  - Direct CLI: `python3 -B src/knowledge_graph/okf_knowledge_compiler.py --kb-root kb`.
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback handles environments without PyYAML
    yaml = None

sys.dont_write_bytecode = True

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
SRC_DIR = os.path.dirname(SCRIPT_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from knowledge_graph.kg_decay_link_predictor import find_active_graph_path
from knowledge_graph.kg_serving_cache import hydrate_serving_cache

OKF_SPEC_VERSION = "0.3"
DEFAULT_KB_ROOT = os.path.join(REPO_ROOT, "kb")
# Informational v0.2-era type set kept for backwards imports; OKF v0.3 accepts any non-empty type (§4.1).
VALID_TYPES = {"concept", "architecture", "guide", "reference", "troubleshooting", "overview"}
# Strict OKF v0.3 status vocabulary (§5.4).
VALID_STATUSES = {"draft", "stable", "deprecated"}
LEGACY_STATUS_ALIASES = {"verified": "stable"}
RESERVED_FILENAMES = frozenset({"index.md", "log.md"})
DEFAULT_EXCLUDED_DIRS = frozenset({"backups", "archive", "logs", "exports"})
BUNDLE_METADATA_KEYS = frozenset({"okf_version", "title", "description", "license"})
CONCEPT_ONLY_KEYS = frozenset({
    "id", "summary", "type", "status", "confidence", "last_verified",
    "generated", "verified", "stale_after", "sources", "usage_window",
    "superseded_by", "runtime", "parameters", "computation", "executor",
    "attester", "resource", "tags", "aliases", "related_concepts",
})

_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_RFC3339_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RFC3339_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$"
)
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")


class OKFFrontmatterError(ValueError):
    """Raised when OKF frontmatter is malformed, unterminated, non-mapping, or has duplicate keys."""


if yaml is not None:
    class _OKFNoDuplicateKeysLoader(yaml.SafeLoader):
        """YAML SafeLoader enforcing OKF §4 duplicate-key rejection."""

    def _construct_mapping_no_dupes(loader: Any, node: Any, deep: bool = False) -> Dict[Any, Any]:
        mapping: Dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                raise OKFFrontmatterError(f"Duplicate YAML frontmatter key: {key!r}")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _OKFNoDuplicateKeysLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping_no_dupes,
    )


def _stdlib_parse_yaml_mapping(raw_yaml: str) -> Dict[str, Any]:
    """Minimal fallback YAML mapping parser with top-level duplicate-key detection when PyYAML is absent."""
    meta: Dict[str, Any] = {}
    current_list_key: Optional[str] = None
    for line in raw_yaml.splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line.startswith("  - ") and current_list_key:
            val = line[4:].strip().strip('"').strip("'")
            meta.setdefault(current_list_key, []).append(val)
            continue
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            if k in meta:
                raise OKFFrontmatterError(f"Duplicate YAML frontmatter key: {k!r}")
            if not v:
                current_list_key = k
                meta[k] = []
            elif v.startswith("[") and v.endswith("]"):
                current_list_key = None
                items = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
                meta[k] = items
            else:
                current_list_key = None
                clean_v = v.strip('"').strip("'")
                if clean_v.replace(".", "", 1).isdigit() and k == "confidence":
                    meta[k] = float(clean_v)
                else:
                    meta[k] = clean_v
    return meta


def extract_frontmatter_and_body(md_text: str) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    """Splits a Markdown file into `(frontmatter_dict_or_None, body_text, error_or_None)` per OKF §4."""
    text = md_text.replace("\r\n", "\n")
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return None, text, None

    end_line = -1
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            end_line = idx
            break
    if end_line == -1:
        return None, text, "Unterminated YAML frontmatter block (missing closing '---')"

    raw_yaml = "\n".join(lines[1:end_line])
    body = "\n".join(lines[end_line + 1:])
    if not raw_yaml.strip():
        return {}, body, None

    try:
        if yaml is not None:
            parsed = yaml.load(raw_yaml, Loader=_OKFNoDuplicateKeysLoader)
        else:
            parsed = _stdlib_parse_yaml_mapping(raw_yaml)
    except OKFFrontmatterError as exc:
        return None, body, str(exc)
    except Exception as exc:
        return None, body, f"Malformed YAML frontmatter: {exc}"

    if parsed is None:
        return {}, body, None
    if not isinstance(parsed, dict):
        return None, body, f"Frontmatter must be a YAML mapping, got {type(parsed).__name__}"
    return parsed, body, None


def parse_frontmatter(md_text: str, *, strict: bool = False) -> Dict[str, Any]:
    """Parses OKF YAML frontmatter into a dict. Raises OKFFrontmatterError when strict=True on bad YAML."""
    meta, _, err = extract_frontmatter_and_body(md_text)
    if err:
        if strict:
            raise OKFFrontmatterError(err)
        return {}
    return meta if isinstance(meta, dict) else {}


def is_absent(value: Any) -> bool:
    """OKF §11.2 rule 1: null, empty string, and empty list are equivalent to an absent key."""
    return value is None or value == "" or value == []


def coerce_list(value: Any) -> List[Any]:
    """OKF §11.2 rule 2: accepts a single scalar or mapping as a 1-element list without comma-splitting."""
    if is_absent(value):
        return []
    if isinstance(value, list):
        return [item for item in value if not is_absent(item)]
    return [value]


def parse_rfc3339(value: Any) -> datetime.datetime:
    """Parses an OKF v0.3 RFC 3339 timestamp (`full-date` or offset `date-time`, string or YAML-native).

    Per §5 and §13.2:
    - Date-only values (`YYYY-MM-DD` or `datetime.date`) represent `00:00:00Z` on that UTC date.
    - Date-time values MUST include an explicit UTC offset (`Z` or `±HH:MM`); offset-less datetimes raise ValueError.
    """
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid RFC 3339 timestamp")
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"RFC 3339 date-time missing UTC offset: {value.isoformat()}")
        return value.astimezone(datetime.timezone.utc)
    if isinstance(value, datetime.date):
        return datetime.datetime(value.year, value.month, value.day, tzinfo=datetime.timezone.utc)
    if not isinstance(value, str):
        raise ValueError(f"Unsupported timestamp type: {type(value).__name__}")

    raw = value.strip()
    if not raw:
        raise ValueError("Empty timestamp string")
    if _RFC3339_DATE_RE.match(raw):
        d = datetime.date.fromisoformat(raw)
        return datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
    if _RFC3339_DATETIME_RE.match(raw):
        norm = raw[:-1] + "+00:00" if raw[-1] in ("Z", "z") else raw
        dt = datetime.datetime.fromisoformat(norm)
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError(f"RFC 3339 date-time missing UTC offset: {raw}")
        return dt.astimezone(datetime.timezone.utc)
    raise ValueError(f"Invalid RFC 3339 timestamp (date-only or date-time with UTC offset required): {raw!r}")


def compute_freshness(
    stale_after: Any,
    *,
    now: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Evaluates OKF §5.5 `stale_after` freshness, failing closed (`stale=True, malformed=True`) on parse error."""
    if is_absent(stale_after):
        return {
            "has_stale_after": False,
            "stale": False,
            "malformed": False,
            "stale_after": None,
            "summary": None,
        }
    now_utc = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(datetime.timezone.utc)
    try:
        dt_utc = parse_rfc3339(stale_after)
    except ValueError as exc:
        return {
            "has_stale_after": True,
            "stale": True,
            "malformed": True,
            "stale_after": str(stale_after),
            "error": str(exc),
            "summary": f"MALFORMED stale_after ({stale_after}) - treat as stale",
        }

    stale = now_utc >= dt_utc
    iso = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = (
        f"STALE since {iso[:10]} - re-verify before use"
        if stale
        else f"fresh until {iso[:10]}"
    )
    return {
        "has_stale_after": True,
        "stale": stale,
        "malformed": False,
        "stale_after": iso,
        "summary": summary,
    }


def is_human_actor(actor: Any) -> bool:
    """OKF §7: only `human:<id>` grants the `human-reviewed` trust tier (`team:`/`process:` do not)."""
    if not isinstance(actor, str):
        return False
    return actor.startswith("human:") and len(actor.split(":", 1)[1].strip()) > 0


def compute_trust_tier(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Calculates OKF v0.3 trust tier strictly from current verification events (`verified[].at >= generated.at`)."""
    gen = meta.get("generated")
    gen_at: Optional[datetime.datetime] = None
    gen_at_iso: Optional[str] = None
    gen_malformed = False
    if isinstance(gen, dict) and not is_absent(gen.get("at")):
        try:
            gen_at = parse_rfc3339(gen.get("at"))
            gen_at_iso = gen_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            gen_malformed = True

    raw_verified = coerce_list(meta.get("verified"))
    current_events: List[Dict[str, Any]] = []
    historical_events: List[Dict[str, Any]] = []
    ignored_events: List[Any] = []

    for ev in raw_verified:
        if not isinstance(ev, dict):
            ignored_events.append(ev)
            continue
        by_val = ev.get("by")
        at_val = ev.get("at")
        if not isinstance(by_val, str) or not by_val.strip() or is_absent(at_val):
            ignored_events.append(ev)
            continue
        try:
            ev_dt = parse_rfc3339(at_val)
        except ValueError:
            ignored_events.append(ev)
            continue
        rec = {
            "by": by_val.strip(),
            "at": ev_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "_dt": ev_dt,
        }
        if gen_malformed:
            # Fail safe: when generated.at is malformed, cannot prove event is current.
            historical_events.append(rec)
        elif gen_at is None or ev_dt >= gen_at:
            current_events.append(rec)
        else:
            historical_events.append(rec)

    current_events.sort(key=lambda r: r["_dt"])
    historical_events.sort(key=lambda r: r["_dt"])

    if not current_events:
        tier = "unverified"
    elif any(is_human_actor(r["by"]) for r in current_events):
        tier = "human-reviewed"
    else:
        tier = "machine-confirmed"

    return {
        "trust_tier": tier,
        "generated_at": gen_at_iso,
        "generated_malformed": gen_malformed,
        "current_verifiers": [{"by": r["by"], "at": r["at"]} for r in current_events],
        "historical_verifiers": [{"by": r["by"], "at": r["at"]} for r in historical_events],
        "ignored_events": ignored_events,
    }


def _is_within_root(candidate_real: str, root_real: str) -> bool:
    return candidate_real == root_real or candidate_real.startswith(root_real + os.sep)


def _looks_like_scope_descriptor(raw: str) -> bool:
    """Detects human-readable non-path `sources[].resource` descriptors (OKF §5.1)."""
    if not raw or raw.startswith(("/", "./", "../")) or ".." in raw.split("/"):
        return False
    # Unencoded spaces indicate a prose scope descriptor (RFC 3986 paths percent-encode spaces).
    return " " in raw


def resolve_bundle_path(
    raw_value: Any,
    *,
    file_path: Path,
    bundle_root: Path,
    declared_version: Optional[str] = None,
    allow_v02_fallback: bool = True,
    allow_scope_descriptor: bool = False,
) -> Dict[str, Any]:
    """Resolves OKF §6 / §6.2 path fields with strict `os.path.realpath` containment and §12.1 v0.2 fallback."""
    if is_absent(raw_value):
        return {"kind": "empty", "valid": True, "escaped": False, "exists": False}
    if not isinstance(raw_value, str):
        return {"kind": "invalid", "valid": False, "escaped": False, "exists": False, "error": "Path must be string"}

    raw = raw_value.strip()
    if _URI_SCHEME_RE.match(raw):
        return {"kind": "url", "valid": True, "escaped": False, "exists": False, "raw": raw}

    if allow_scope_descriptor and _looks_like_scope_descriptor(raw):
        return {"kind": "scope_descriptor", "valid": True, "escaped": False, "exists": False, "raw": raw}

    # Strip #fragment and ?query, decode RFC 3986 percent-encoding
    path_part = raw.split("#", 1)[0].split("?", 1)[0]
    decoded = urllib.parse.unquote(path_part)
    if not decoded:
        return {"kind": "fragment", "valid": True, "escaped": False, "exists": True, "resolved": os.path.realpath(str(file_path))}

    root_real = os.path.realpath(str(bundle_root))
    is_root_relative = decoded.startswith("/")
    if is_root_relative:
        rel_clean = decoded.lstrip("/")
        candidate = os.path.join(root_real, rel_clean)
    else:
        candidate = os.path.join(os.path.realpath(str(file_path.parent)), decoded)

    cand_real = os.path.realpath(candidate)
    if not _is_within_root(cand_real, root_real):
        return {
            "kind": "escape",
            "valid": False,
            "escaped": True,
            "exists": False,
            "raw": raw,
            "resolved": cand_real,
            "error": f"Path escapes bundle root: {raw!r}",
        }

    exists = os.path.exists(cand_real)
    used_v02_fallback = False

    # OKF §6.2 / §12.1: bare paths in <= 0.2 (or unversioned) bundles may fall back to bundle root.
    if (
        not exists
        and not is_root_relative
        and allow_v02_fallback
        and (declared_version is None or declared_version in ("0.1", "0.2"))
    ):
        fb_cand = os.path.join(root_real, decoded)
        fb_real = os.path.realpath(fb_cand)
        if _is_within_root(fb_real, root_real) and os.path.exists(fb_real):
            cand_real = fb_real
            exists = True
            used_v02_fallback = True

    rel_to_root = os.path.relpath(cand_real, root_real).replace(os.sep, "/")
    return {
        "kind": "bundle_path",
        "valid": True,
        "escaped": False,
        "exists": exists,
        "raw": raw,
        "resolved": cand_real,
        "rel_to_root": rel_to_root,
        "used_v02_fallback": used_v02_fallback,
    }


def _extract_inline_computation_block(body: str) -> Optional[Dict[str, str]]:
    """OKF §10.3: Finds the first fenced code block inside the ATX `# Computation` section."""
    lines = body.replace("\r\n", "\n").splitlines()
    section_level: Optional[int] = None
    in_fence_char = ""
    in_fence_len = 0
    fence_lang = ""
    fence_lines: List[str] = []

    for line in lines:
        if section_level is None:
            hm = _ATX_HEADING_RE.match(line)
            if hm and hm.group(2).strip().lower() == "computation":
                section_level = len(hm.group(1))
            continue

        if in_fence_char:
            close_re = re.compile(rf"^\s*{re.escape(in_fence_char)}{{{in_fence_len},}}\s*$")
            if close_re.match(line):
                return {"language": fence_lang, "code": "\n".join(fence_lines)}
            fence_lines.append(line)
            continue

        hm = _ATX_HEADING_RE.match(line)
        if hm and len(hm.group(1)) <= section_level:
            # Section ended before finding a fenced code block
            break

        fm = _FENCE_OPEN_RE.match(line)
        if fm:
            marker = fm.group(1)
            in_fence_char = marker[0]
            in_fence_len = len(marker)
            fence_lang = line[fm.end():].strip().split()[0] if line[fm.end():].strip() else ""
            fence_lines = []

    return None


def locate_attested_computation(
    meta: Dict[str, Any],
    body: str,
    *,
    file_path: Path,
    bundle_root: Path,
    declared_version: Optional[str] = None,
) -> Dict[str, Any]:
    """Validates and locates an OKF v0.3 `Attested Computation` (§10, §11.2)."""
    errors: List[str] = []
    warnings: List[str] = []

    runtime = meta.get("runtime")
    has_runtime = isinstance(runtime, str) and bool(runtime.strip())
    if not has_runtime:
        errors.append("Attested Computation requires non-empty 'runtime' (§10.2)")

    raw_params = coerce_list(meta.get("parameters"))
    valid_params: List[Dict[str, Any]] = []
    for idx, p in enumerate(raw_params):
        if not isinstance(p, dict) or is_absent(p.get("name")) or is_absent(p.get("type")):
            warnings.append(f"parameters[{idx}] missing required 'name' or 'type' (§10.2)")
            continue
        valid_params.append({
            "name": str(p["name"]),
            "type": str(p["type"]),
            "required": bool(p.get("required", False)),
        })

    escaped_any = False
    executor = meta.get("executor")
    executor_res: Optional[Dict[str, Any]] = None
    if isinstance(executor, dict) and not is_absent(executor.get("resource")):
        executor_res = resolve_bundle_path(
            executor.get("resource"),
            file_path=file_path,
            bundle_root=bundle_root,
            declared_version=declared_version,
        )
        if executor_res.get("escaped"):
            escaped_any = True
            errors.append(f"executor.resource escapes bundle root: {executor.get('resource')!r}")

    attester = meta.get("attester")
    has_attester = False
    attester_res: Optional[Dict[str, Any]] = None
    if isinstance(attester, dict) and attester:
        if not is_absent(attester.get("resource")):
            attester_res = resolve_bundle_path(
                attester.get("resource"),
                file_path=file_path,
                bundle_root=bundle_root,
                declared_version=declared_version,
            )
            if attester_res.get("escaped"):
                escaped_any = True
                errors.append(f"attester.resource escapes bundle root: {attester.get('resource')!r}")
            else:
                has_attester = True
        else:
            has_attester = True

    comp_field = meta.get("computation")
    comp_source = "missing"
    comp_found = False
    comp_detail: Any = None
    if not is_absent(comp_field):
        comp_path = resolve_bundle_path(
            comp_field,
            file_path=file_path,
            bundle_root=bundle_root,
            declared_version=declared_version,
        )
        comp_detail = comp_path
        if comp_path.get("escaped"):
            escaped_any = True
            errors.append(f"computation path escapes bundle root: {comp_field!r}")
        elif comp_path.get("kind") == "bundle_path" and comp_path.get("exists"):
            comp_source = "file"
            comp_found = True
        else:
            warnings.append(f"computation file not found: {comp_field!r} (§10.3)")
    else:
        block = _extract_inline_computation_block(body)
        if block is not None:
            comp_source = "inline"
            comp_found = True
            comp_detail = block
        else:
            warnings.append("Attested Computation missing 'computation' file and inline '# Computation' fenced block (§10.3)")

    # §10.2 + §10.3 + §11.2: MUST NOT treat as attestable without runtime, attester, and located computation.
    attestable = has_runtime and has_attester and comp_found and not escaped_any
    return {
        "runtime": runtime.strip() if has_runtime else None,
        "has_runtime": has_runtime,
        "has_attester": has_attester,
        "computation_source": comp_source,
        "computation_found": comp_found,
        "computation_detail": comp_detail,
        "parameters": valid_params,
        "executor_path": executor_res,
        "attester_path": attester_res,
        "attestable": attestable,
        "errors": errors,
        "warnings": warnings,
    }


def detect_bundle_version(kb_root: Path) -> Optional[str]:
    """Reads `okf_version` from bundle-root `index.md` (§8.1) if present."""
    root_index = kb_root / "index.md"
    if not root_index.is_file():
        return None
    meta = parse_frontmatter(root_index.read_text(encoding="utf-8", errors="ignore"))
    ver = meta.get("okf_version")
    return str(ver).strip() if not is_absent(ver) else None


def _derive_concept_slug(md_file: Path, kb_path: Path, meta: Dict[str, Any]) -> str:
    if not is_absent(meta.get("id")):
        return str(meta["id"]).strip()
    rel_no_ext = md_file.relative_to(kb_path).with_suffix("").as_posix()
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", rel_no_ext).strip("-").lower()
    return slug or md_file.stem.lower()


def _json_safe(obj: Any) -> Any:
    """Recursively converts YAML-native datetime/date objects into JSON-serializable ISO strings."""
    if isinstance(obj, datetime.datetime):
        if obj.tzinfo is not None and obj.utcoffset() is not None:
            return obj.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return obj.isoformat()
    if isinstance(obj, datetime.date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def _iter_bundle_md_files(kb_path: Path, excluded_dirs: Optional[Set[str]] = None) -> List[Path]:
    """Iterates `.md` files under `kb_path`, skipping dot-paths (§3.2), utility dirs, and external symlinks."""
    skip = DEFAULT_EXCLUDED_DIRS if excluded_dirs is None else excluded_dirs
    root_real = os.path.realpath(str(kb_path))
    out: List[Path] = []
    for root, dirs, files in os.walk(kb_path, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".")
            and d not in skip
            and _is_within_root(os.path.realpath(os.path.join(root, d)), root_real)
        )
        for fn in sorted(files):
            if fn.startswith(".") or not fn.endswith(".md"):
                continue
            cand = Path(root) / fn
            if not _is_within_root(os.path.realpath(str(cand)), root_real):
                continue
            out.append(cand)
    return out


def sync_kb_to_graph(kb_root: str = DEFAULT_KB_ROOT, graph_path: str = None, cache_path: str = None) -> Dict[str, Any]:
    """Reads all OKF v0.3/v0.2 concept dossiers under kb/ and upserts `okf:<slug>` nodes & edges into the KG."""
    active_graph = graph_path or find_active_graph_path()
    kb_path = Path(kb_root)
    if not kb_path.exists():
        return {"status": "kb_missing", "kb_root": str(kb_path), "synced_dossiers": 0}

    bundle_ver = detect_bundle_version(kb_path) or OKF_SPEC_VERSION
    gdata = {"version": f"2.0-OKF-v{OKF_SPEC_VERSION}", "okf_version": bundle_ver, "nodes": [], "edges": []}
    if os.path.exists(active_graph) and os.path.getsize(active_graph) > 0:
        try:
            with open(active_graph, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                gdata = loaded
        except Exception:
            pass

    gdata.setdefault("okf_version", bundle_ver)
    nodes_by_id = {n.get("id"): n for n in gdata.get("nodes", []) if isinstance(n, dict) and n.get("id")}
    edges_set = {
        (e.get("source"), e.get("target"), e.get("relation", "RELATES_TO"))
        for e in gdata.get("edges", [])
        if isinstance(e, dict)
    }

    md_files = _iter_bundle_md_files(kb_path)
    # Pre-index concept file realpath -> node_id for resolving `superseded_by` edges (§5.4 / §6.4).
    concepts_parsed: List[Tuple[Path, Dict[str, Any], str, str]] = []
    realpath_to_node_id: Dict[str, str] = {}

    for md_file in md_files:
        if md_file.name.lower() in RESERVED_FILENAMES:
            continue
        text = md_file.read_text(encoding="utf-8", errors="ignore")
        meta, body, err = extract_frontmatter_and_body(text)
        if err or not meta or is_absent(meta.get("type")):
            # OKF §3.2: non-concept `.md` files (no frontmatter or no `type`) are skipped cleanly.
            continue
        slug = _derive_concept_slug(md_file, kb_path, meta)
        node_id = f"okf:{slug}"
        concepts_parsed.append((md_file, meta, body, node_id))
        realpath_to_node_id[os.path.realpath(str(md_file))] = node_id

    synced = 0
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    for md_file, meta, body, node_id in concepts_parsed:
        body_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        summary = (
            str(meta.get("description") or meta.get("summary") or (body_lines[0] if body_lines else "")).strip()[:240]
        )
        rel_path = str(md_file.relative_to(kb_path.parent)) if kb_path.parent in md_file.parents else md_file.name

        raw_status = str(meta.get("status") or "stable").strip()
        norm_status = LEGACY_STATUS_ALIASES.get(raw_status, raw_status)
        trust = compute_trust_tier(meta)
        fresh = compute_freshness(meta.get("stale_after"))
        okf_type = str(meta.get("type")).strip()

        props: Dict[str, Any] = {
            "okf_version": str(meta.get("okf_version") or bundle_ver),
            "okf_type": okf_type,
            "status": norm_status,
            "okf_status": raw_status,
            "trust_tier": trust["trust_tier"],
            "confidence": float(meta.get("confidence", 0.98)) if isinstance(meta.get("confidence"), (int, float)) else 0.98,
            "last_verified": str(meta.get("last_verified") or (trust["current_verifiers"][-1]["at"][:10] if trust["current_verifiers"] else now_iso[:10])),
            "kb_path": rel_path,
            "tags": [str(t) for t in coerce_list(meta.get("tags"))],
        }
        if isinstance(meta.get("generated"), dict):
            props["generated"] = _json_safe(meta["generated"])
        if not is_absent(meta.get("verified")):
            props["verified"] = _json_safe(coerce_list(meta.get("verified")))
        if not is_absent(meta.get("sources")):
            props["sources"] = _json_safe(coerce_list(meta.get("sources")))
        if fresh["has_stale_after"]:
            props["stale_after"] = fresh["stale_after"]
            props["is_stale"] = fresh["stale"]
            props["stale_after_malformed"] = fresh["malformed"]
        if not is_absent(meta.get("resource")):
            props["resource"] = meta["resource"]
        if not is_absent(meta.get("superseded_by")):
            props["superseded_by"] = str(meta["superseded_by"])

        if okf_type == "Attested Computation":
            comp_info = locate_attested_computation(
                meta, body, file_path=md_file, bundle_root=kb_path, declared_version=bundle_ver
            )
            props["attestable"] = comp_info["attestable"]
            props["computation"] = {
                "runtime": comp_info["runtime"],
                "executor": (meta.get("executor") or {}).get("resource") if isinstance(meta.get("executor"), dict) else None,
                "attester": (meta.get("attester") or {}).get("resource") if isinstance(meta.get("attester"), dict) else None,
                "attestable": comp_info["attestable"],
                "source": comp_info["computation_source"],
            }

        node_obj = {
            "id": node_id,
            "label": str(meta.get("title") or md_file.stem),
            "type": f"OKF_{okf_type.replace(' ', '_').capitalize()}",
            "description": summary,
            "aliases": [str(a) for a in coerce_list(meta.get("aliases"))],
            "properties": props,
            "updated_at": now_iso,
        }
        nodes_by_id[node_id] = node_obj
        synced += 1

        for rel_concept in coerce_list(meta.get("related_concepts")):
            rc = str(rel_concept).strip()
            if not rc:
                continue
            target_id = rc if ":" in rc else f"okf:{rc}"
            edge_key = (node_id, target_id, "RELATES_TO")
            if edge_key not in edges_set:
                edges_set.add(edge_key)
                gdata.setdefault("edges", []).append({
                    "source": node_id,
                    "target": target_id,
                    "relation": "RELATES_TO",
                    "weight": 0.95,
                })

        # OKF §5.4: `superseded_by` on deprecated concepts emits a `SUPERSEDED_BY` edge.
        if norm_status == "deprecated" and not is_absent(meta.get("superseded_by")):
            sup_res = resolve_bundle_path(
                meta.get("superseded_by"),
                file_path=md_file,
                bundle_root=kb_path,
                declared_version=bundle_ver,
            )
            if sup_res.get("valid") and not sup_res.get("escaped") and sup_res.get("resolved"):
                target_id = realpath_to_node_id.get(sup_res["resolved"])
                if not target_id and sup_res.get("rel_to_root"):
                    t_slug = re.sub(r"[^a-zA-Z0-9]+", "-", Path(sup_res["rel_to_root"]).with_suffix("").as_posix()).strip("-").lower()
                    target_id = f"okf:{t_slug}"
                if target_id:
                    edge_key = (node_id, target_id, "SUPERSEDED_BY")
                    if edge_key not in edges_set:
                        edges_set.add(edge_key)
                        gdata.setdefault("edges", []).append({
                            "source": node_id,
                            "target": target_id,
                            "relation": "SUPERSEDED_BY",
                            "weight": 1.0,
                        })

    gdata["nodes"] = list(nodes_by_id.values())
    os.makedirs(os.path.dirname(active_graph), exist_ok=True)
    with open(active_graph, "w", encoding="utf-8") as f:
        json.dump(gdata, f, indent=2)

    cache_res = hydrate_serving_cache(active_graph, cache_path=cache_path) if cache_path else hydrate_serving_cache(active_graph)
    return {
        "status": "ok",
        "okf_version": bundle_ver,
        "kb_root": str(kb_path),
        "synced_dossiers": synced,
        "total_graph_nodes": len(gdata["nodes"]),
        "total_graph_edges": len(gdata.get("edges", [])),
        "serving_cache": cache_res,
    }


IML_V2_SHARD_MAX_BYTES = 32 * 1024  # 32 KiB per ambient HIDDEN leaf


def export_sharded_ambient_kg_index(
    nodes: List[Dict[str, Any]],
    out_dir: str,
    max_shard_bytes: int = IML_V2_SHARD_MAX_BYTES,
) -> Dict[str, Any]:
    """IML-V2-03: Shards oversized ambient KG exports into bounded <=32 KiB visibility: HIDDEN leaves."""
    os.makedirs(out_dir, exist_ok=True)
    header = (
        "---\n"
        "description: Bounded ambient Knowledge Graph entity shard (IML-V2-03)\n"
        "visibility: HIDDEN\n"
        "---\n\n"
    )
    header_bytes = len(header.encode("utf-8"))
    limit = max(header_bytes + 256, int(max_shard_bytes))
    shards: List[str] = []
    buf: List[str] = []
    cur_bytes = header_bytes

    def _flush() -> None:
        nonlocal buf, cur_bytes
        if not buf:
            return
        idx = len(shards) + 1
        sp = os.path.join(out_dir, f"kg_ambient_shard_{idx:03d}.md")
        with open(sp, "w", encoding="utf-8") as fh:
            fh.write(header + "".join(buf))
        shards.append(sp)
        buf = []
        cur_bytes = header_bytes

    for n in nodes or []:
        nid = str(n.get("id") or "")
        lbl = str(n.get("label") or nid)
        desc = str(n.get("description") or "")[:240].replace("\n", " ")
        line = f"- `{nid}` ({lbl}): {desc}\n"
        lb = len(line.encode("utf-8"))
        if buf and cur_bytes + lb > limit:
            _flush()
        buf.append(line)
        cur_bytes += lb
    _flush()
    return {"status": "ok", "shards": shards, "shard_count": len(shards), "max_shard_bytes": limit}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="OKF v0.3 Knowledge Compiler")
    parser.add_argument("--kb-root", type=str, default=DEFAULT_KB_ROOT, help="Path to kb/ bundle")
    parser.add_argument("--graph-path", type=str, default=None, help="Path to knowledge_graph.json")
    parser.add_argument("--cache-path", type=str, default=None, help="Optional warm cache output path")
    args = parser.parse_args()
    res = sync_kb_to_graph(kb_root=args.kb_root, graph_path=args.graph_path, cache_path=args.cache_path)
    print(json.dumps(res, indent=2))
