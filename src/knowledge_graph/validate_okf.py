#!/usr/bin/env python3
"""Open Knowledge Format (OKF v0.3) Bundle Validator (`validate_okf.py`).

Role:
  Standards-compliant OKF v0.3 bundle validator (`src/knowledge_graph/validate_okf.py`) with §12.1
  v0.2 backward-compatible mode and `--strict-v03` enforcement.

Purpose:
  Validates an OKF `kb/` directory against the official Open Knowledge Format v0.3 specification
  (https://github.com/open-knowledge-format/open-knowledge-format):
  - Enforces §3.1/§8.1/§9 rules on reserved `index.md` and `log.md` files (never treated as concepts;
    bundle-root `index.md` holds bundle metadata only; `log.md` has no frontmatter and ISO date headings).
  - Enforces §3.2 non-concept `.md` skipping (files without frontmatter or without `type` do not fail
    conformance) and skips dot-prefixed paths and utility directories (`backups/`, `archive/`, `logs/`,
    `exports/`).
  - Enforces §4 YAML mapping parsing with duplicate-key rejection, §4.1/§11.2 unknown `type` and `x-*`
    extension preservation, and single-item list coercion without comma-splitting.
  - Enforces §5/§5.1/§5.2/§5.3/§5.4/§5.5/§7 provenance (`sources[].resource`), RFC 3339 timestamps,
    fail-closed `stale_after`, lifecycle `status` + `superseded_by`, and trust-tier freshness.
  - Enforces §6/§6.2/§12.1 path containment (`os.path.realpath`) and §10 Attested Computation rules.

How It Is Used:
  - CLI: `python3 -B src/knowledge_graph/validate_okf.py --kb-root kb [--strict-v03] [--allow-home-paths]`.
  - Imported by unit tests and release verification gates.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

sys.dont_write_bytecode = True

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
SRC_DIR = os.path.dirname(SCRIPT_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from knowledge_graph.okf_knowledge_compiler import (
    CONCEPT_ONLY_KEYS,
    DEFAULT_EXCLUDED_DIRS,
    OKF_SPEC_VERSION,
    RESERVED_FILENAMES,
    VALID_STATUSES,
    coerce_list,
    compute_freshness,
    compute_trust_tier,
    detect_bundle_version,
    extract_frontmatter_and_body,
    is_absent,
    locate_attested_computation,
    parse_rfc3339,
    resolve_bundle_path,
)

KEBAB_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LOG_H2_RE = re.compile(r"^##\s+(.+?)\s*$")
LOG_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\b")
LEAK_RE = re.compile(
    r"(?:(?:/[A-Za-z0-9_.-]+)*/home/[A-Za-z0-9_.-]+(?:/|$)|/Users/[A-Za-z0-9_.-]+(?:/|$))"
)


def _validate_reserved_index(
    md_file: Path,
    rel: str,
    is_bundle_root: bool,
    content: str,
    *,
    strict_v03: bool,
    errors: List[str],
    warnings: List[str],
) -> Optional[str]:
    meta, _, err = extract_frontmatter_and_body(content)
    if err:
        errors.append(f"{rel}: {err}")
        return None

    if not is_bundle_root:
        if meta is not None and meta:
            msg = f"{rel}: Subdirectory index.md MUST NOT contain frontmatter (OKF §8)"
            if strict_v03:
                errors.append(msg)
            else:
                warnings.append(msg)
        return None

    declared_ver: Optional[str] = None
    if meta is not None:
        raw_ver = meta.get("okf_version")
        if not is_absent(raw_ver):
            declared_ver = str(raw_ver).strip()
        elif strict_v03:
            errors.append(f"{rel}: Bundle-root index.md missing okf_version: '0.3' (OKF §8.1)")

        if strict_v03 and declared_ver is not None and declared_ver != OKF_SPEC_VERSION:
            errors.append(f"{rel}: Bundle-root okf_version must be '{OKF_SPEC_VERSION}', got '{declared_ver}'")

        forbidden = sorted(k for k in meta.keys() if k in CONCEPT_ONLY_KEYS)
        if forbidden:
            errors.append(
                f"{rel}: Reserved index.md MUST NOT declare concept keys {forbidden} (OKF §3.1/§8.1)"
            )
    elif strict_v03:
        errors.append(f"{rel}: Bundle-root index.md missing OKF v0.3 bundle metadata frontmatter (§8.1)")

    return declared_ver


def _validate_reserved_log(
    rel: str,
    content: str,
    *,
    strict_v03: bool,
    errors: List[str],
    warnings: List[str],
) -> None:
    meta, body, err = extract_frontmatter_and_body(content)
    if err:
        errors.append(f"{rel}: {err}")
        return
    if meta is not None:
        errors.append(f"{rel}: Reserved log.md MUST NOT contain frontmatter (OKF §9)")

    h2_headings = []
    for line in body.splitlines():
        m = LOG_H2_RE.match(line.strip())
        if m:
            h2_headings.append(m.group(1).strip())

    if not h2_headings:
        msg = f"{rel}: log.md should contain at least one '## YYYY-MM-DD' ISO 8601 date heading (OKF §9)"
        if strict_v03:
            errors.append(msg)
        else:
            warnings.append(msg)
        return

    for heading in h2_headings:
        if not LOG_ISO_DATE_RE.match(heading):
            errors.append(f"{rel}: log.md date heading must use ISO 8601 YYYY-MM-DD, got '## {heading}' (OKF §9)")


def _validate_concept(
    md_file: Path,
    rel: str,
    kb_path: Path,
    meta: Dict[str, Any],
    body: str,
    declared_ver: Optional[str],
    *,
    strict_v03: bool,
    errors: List[str],
    warnings: List[str],
) -> None:
    allow_v02 = not strict_v03

    # Optional `id` (kebab-case check if provided; OKF §4.1 only requires `type`)
    if not is_absent(meta.get("id")):
        doc_id = str(meta["id"]).strip()
        if not KEBAB_RE.match(doc_id):
            warnings.append(f"{rel}: Non-kebab-case 'id': '{doc_id}'")

    # Lifecycle `status` & `superseded_by` (§5.4)
    raw_status = meta.get("status")
    if not is_absent(raw_status):
        st_str = str(raw_status).strip()
        if st_str not in VALID_STATUSES:
            msg = f"{rel}: Non-v0.3 status '{st_str}' (allowed: {sorted(VALID_STATUSES)}, OKF §5.4)"
            if strict_v03:
                errors.append(msg)
            else:
                warnings.append(msg)

    if not is_absent(meta.get("superseded_by")):
        if str(raw_status or "").strip() != "deprecated":
            warnings.append(f"{rel}: 'superseded_by' only has meaning with status: deprecated (OKF §5.4)")
        sup_res = resolve_bundle_path(
            meta.get("superseded_by"),
            file_path=md_file,
            bundle_root=kb_path,
            declared_version=declared_ver,
            allow_v02_fallback=allow_v02,
        )
        if sup_res.get("escaped"):
            errors.append(f"{rel}: superseded_by escapes bundle root: {meta.get('superseded_by')!r} (OKF §6)")
        elif not sup_res.get("valid"):
            errors.append(f"{rel}: Invalid superseded_by path: {sup_res.get('error')}")

    # Top-level `resource` path containment (§6.2)
    if not is_absent(meta.get("resource")):
        r_res = resolve_bundle_path(
            meta.get("resource"),
            file_path=md_file,
            bundle_root=kb_path,
            declared_version=declared_ver,
            allow_v02_fallback=allow_v02,
        )
        if r_res.get("escaped"):
            errors.append(f"{rel}: resource path escapes bundle root: {meta.get('resource')!r} (OKF §6)")

    # Trust: `generated` & `verified` (§5.2, §5.3, §7)
    gen = meta.get("generated")
    if not is_absent(gen):
        if not isinstance(gen, dict):
            errors.append(f"{rel}: 'generated' must be a mapping (OKF §5.2)")
        else:
            if is_absent(gen.get("by")):
                warnings.append(f"{rel}: 'generated' missing required 'by' actor (OKF §5.2)")
            if not is_absent(gen.get("at")):
                try:
                    parse_rfc3339(gen.get("at"))
                except ValueError as exc:
                    errors.append(f"{rel}: Invalid generated.at timestamp: {exc} (OKF §5)")

    for idx, ev in enumerate(coerce_list(meta.get("verified"))):
        if not isinstance(ev, dict) or is_absent(ev.get("by")) or is_absent(ev.get("at")):
            warnings.append(f"{rel}: verified[{idx}] missing required 'by' or 'at' (ignored per OKF §5.2/§11.2)")
            continue
        try:
            parse_rfc3339(ev.get("at"))
        except ValueError as exc:
            errors.append(f"{rel}: Invalid verified[{idx}].at timestamp: {exc} (OKF §5)")

    trust = compute_trust_tier(meta)
    if trust["trust_tier"] == "unverified" and trust["historical_verifiers"]:
        warnings.append(f"{rel}: Verification event(s) predate generated.at; trust tier dropped to unverified (OKF §5.3)")

    # Freshness: `stale_after` (§5.5)
    fresh = compute_freshness(meta.get("stale_after"))
    if fresh["malformed"]:
        errors.append(f"{rel}: Malformed stale_after timestamp: {fresh.get('error')} (OKF §5.5)")

    # Provenance: `sources` & `usage_window` (§5.1)
    for idx, src in enumerate(coerce_list(meta.get("sources"))):
        if not isinstance(src, dict):
            warnings.append(f"{rel}: sources[{idx}] should be a mapping (OKF §5.1)")
            continue
        has_resource = not is_absent(src.get("resource"))
        has_legacy_uri = not is_absent(src.get("URI")) or not is_absent(src.get("uri"))
        if not has_resource:
            if has_legacy_uri and not strict_v03:
                warnings.append(f"{rel}: sources[{idx}] uses legacy 'URI' key instead of OKF v0.3 'resource' (§5.1)")
            else:
                msg = f"{rel}: sources[{idx}] missing required 'resource' field (OKF §5.1)"
                if strict_v03:
                    errors.append(msg)
                else:
                    warnings.append(msg)
        else:
            s_res = resolve_bundle_path(
                src.get("resource"),
                file_path=md_file,
                bundle_root=kb_path,
                declared_version=declared_ver,
                allow_v02_fallback=allow_v02,
                allow_scope_descriptor=True,
            )
            if s_res.get("escaped"):
                errors.append(f"{rel}: sources[{idx}].resource escapes bundle root: {src.get('resource')!r} (OKF §6)")

        if not is_absent(src.get("last_modified")):
            try:
                parse_rfc3339(src.get("last_modified"))
            except ValueError as exc:
                errors.append(f"{rel}: Invalid sources[{idx}].last_modified: {exc} (OKF §5)")

    uw = meta.get("usage_window")
    if isinstance(uw, dict):
        for bound in ("from", "to"):
            if not is_absent(uw.get(bound)):
                try:
                    parse_rfc3339(uw.get(bound))
                except ValueError as exc:
                    errors.append(f"{rel}: Invalid usage_window.{bound}: {exc} (OKF §5)")

    # Legacy `confidence` range check if present
    conf = meta.get("confidence")
    if not is_absent(conf):
        try:
            cval = float(conf)
            if not (0.0 <= cval <= 1.0):
                errors.append(f"{rel}: 'confidence' must be between 0.0 and 1.0, got '{conf}'")
        except (TypeError, ValueError):
            errors.append(f"{rel}: 'confidence' must be numeric, got '{conf}'")

    # Attested Computations (§10, §11.2)
    if str(meta.get("type")).strip() == "Attested Computation":
        comp = locate_attested_computation(
            meta,
            body,
            file_path=md_file,
            bundle_root=kb_path,
            declared_version=declared_ver,
        )
        for ce in comp["errors"]:
            errors.append(f"{rel}: {ce}")
        for cw in comp["warnings"]:
            if strict_v03 and not comp["computation_found"]:
                errors.append(f"{rel}: {cw}")
            else:
                warnings.append(f"{rel}: {cw}")


def validate_kb_bundle(
    kb_root: str,
    *,
    strict_v03: bool = False,
    allow_home_paths: bool = False,
    exclude_dirs: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Validates an OKF bundle under `kb_root` against OKF v0.3 rules."""
    kb_path = Path(kb_root)
    errors: List[str] = []
    warnings: List[str] = []
    files_checked = 0
    concepts_checked = 0
    non_concept_files: List[str] = []

    if not kb_path.exists():
        return {
            "valid": False,
            "okf_version": OKF_SPEC_VERSION,
            "files_checked": 0,
            "concepts_checked": 0,
            "errors": [f"KB root not found: {kb_root}"],
            "warnings": [],
        }

    skip = DEFAULT_EXCLUDED_DIRS if exclude_dirs is None else exclude_dirs
    declared_ver = detect_bundle_version(kb_path)

    has_index = (
        (kb_path / "index.md").exists()
        or (kb_path / "INDEX.md").exists()
        or (kb_path.parent / "INDEX.md").exists()
    )
    if not has_index:
        msg = "Missing recommended bundle entry point: kb/index.md (OKF §8.1)"
        if strict_v03:
            errors.append(msg)
        else:
            warnings.append(msg)

    root_real = os.path.realpath(str(kb_path))
    md_files: List[Path] = []
    for root, dirs, files in os.walk(kb_path, followlinks=False):
        kept_dirs = []
        for d in sorted(dirs):
            if d.startswith(".") or d in skip:
                continue
            d_path = os.path.join(root, d)
            if os.path.islink(d_path) and not os.path.realpath(d_path).startswith(root_real + os.sep):
                rel_d = Path(d_path).relative_to(kb_path).as_posix()
                errors.append(f"{rel_d}: Symlink directory escapes bundle root (OKF §3.2)")
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for fn in sorted(files):
            if fn.startswith(".") or not fn.endswith(".md"):
                continue
            cand = Path(root) / fn
            cand_real = os.path.realpath(str(cand))
            if cand_real != root_real and not cand_real.startswith(root_real + os.sep):
                rel_f = cand.relative_to(kb_path).as_posix()
                errors.append(f"{rel_f}: Symlink file escapes bundle root (OKF §3.2)")
                continue
            md_files.append(cand)

    for md_file in md_files:
        files_checked += 1
        rel = md_file.relative_to(kb_path).as_posix()
        content = md_file.read_text(encoding="utf-8", errors="ignore")

        if not allow_home_paths and LEAK_RE.search(content):
            errors.append(f"{rel}: Contains unanonymized workstation path leak")

        fname_low = md_file.name.lower()
        if fname_low == "index.md":
            ver_found = _validate_reserved_index(
                md_file,
                rel,
                md_file.parent == kb_path,
                content,
                strict_v03=strict_v03,
                errors=errors,
                warnings=warnings,
            )
            if ver_found and md_file.parent == kb_path:
                declared_ver = ver_found
            continue

        if fname_low == "log.md":
            _validate_reserved_log(rel, content, strict_v03=strict_v03, errors=errors, warnings=warnings)
            continue

        meta, body, err = extract_frontmatter_and_body(content)
        if err:
            errors.append(f"{rel}: {err}")
            continue

        if meta is None or is_absent(meta.get("type")):
            # OKF §3.2: `.md` without frontmatter or without `type` is not a concept (skip, warn only).
            non_concept_files.append(rel)
            warnings.append(f"{rel}: Skipped as non-concept Markdown (missing frontmatter or 'type', OKF §3.2)")
            continue

        concepts_checked += 1
        _validate_concept(
            md_file,
            rel,
            kb_path,
            meta,
            body,
            declared_ver,
            strict_v03=strict_v03,
            errors=errors,
            warnings=warnings,
        )

    return {
        "valid": len(errors) == 0,
        "okf_version": declared_ver or OKF_SPEC_VERSION,
        "files_checked": files_checked,
        "concepts_checked": concepts_checked,
        "non_concept_files": non_concept_files,
        "errors": errors,
        "warnings": warnings,
    }


def validate_captures_dual_sha256_and_shacl(
    kb_root: str,
    graph_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """v1.6.0: Validates `.captures/` containment & dual SHA-256 hashes plus KG SHACL conformance."""
    kb_path = Path(kb_root)
    captures_dir = kb_path / ".captures"
    errors: List[str] = []
    captures_checked = 0

    if captures_dir.is_dir():
        real_root = os.path.realpath(str(captures_dir))
        for cap in sorted(captures_dir.rglob("*")):
            if not cap.is_file() or cap.name.endswith(".sha256"):
                continue
            captures_checked += 1
            if not os.path.realpath(str(cap)).startswith(real_root + os.sep):
                errors.append(f"Capture path escapes `.captures/` containment: {cap.name}")
                continue
            sha_file = cap.with_name(cap.name + ".sha256")
            if sha_file.is_file():
                expected = sha_file.read_text(encoding="utf-8", errors="ignore").strip().split()[0]
                actual = hashlib.sha256(cap.read_bytes()).hexdigest()
                if expected and expected != actual:
                    errors.append(f"SHA-256 mismatch for capture {cap.name}")

    shacl_errors: List[str] = []
    if isinstance(graph_data, dict):
        nodes = graph_data.get("nodes") or []
        edges = graph_data.get("edges") or []
        node_ids = set()
        for n in nodes:
            if not isinstance(n, dict) or not n.get("id"):
                shacl_errors.append("SHACL: node missing required `id`")
                continue
            nid = str(n["id"])
            if nid in node_ids:
                shacl_errors.append(f"SHACL: duplicate node id `{nid}`")
            node_ids.add(nid)
        for e in edges:
            if not isinstance(e, dict):
                shacl_errors.append("SHACL: edge must be dict")
                continue
            s, t = str(e.get("source") or ""), str(e.get("target") or "")
            if s not in node_ids or t not in node_ids:
                shacl_errors.append(f"SHACL: dangling edge `{s}` -> `{t}`")

    return {
        "valid": len(errors) == 0 and len(shacl_errors) == 0,
        "captures_checked": captures_checked,
        "capture_errors": errors,
        "shacl_errors": shacl_errors,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Validate OKF v0.3 Knowledge Bundle")
    parser.add_argument("--kb-root", type=str, default=os.path.join(REPO_ROOT, "kb"))
    parser.add_argument("--strict-v03", action="store_true", help="Enforce strict OKF v0.3 rules")
    parser.add_argument("--allow-home-paths", action="store_true", help="Allow workstation home paths in local bundles")
    args = parser.parse_args()
    result = validate_kb_bundle(
        args.kb_root,
        strict_v03=args.strict_v03,
        allow_home_paths=args.allow_home_paths,
    )
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["valid"] else 1)
