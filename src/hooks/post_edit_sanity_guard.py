#!/usr/bin/env python3
"""PostToolUse Python Syntax, Missing-Typing-Import, AST-Delta & LOC-Budget Guard (v1.6.0).

Role:
  Fail-Open PostToolUse Advisory Sensor (`src/hooks/post_edit_sanity_guard.py`).

Purpose:
  Runs in-process (<3ms) from `sentinel_dispatch.py` (`evaluate_post_tool_call`) on
  `edit_file`, `write_file`, `write_to_file`, and `replace_file_content` calls
  targeting `.py` files. Never blocks or raises; emits fail-open advisories via
  `overwriteResult` for:
    (a) `compile(src, path, 'exec')` syntax errors (`PYTHON_SYNTAX_ERROR`);
    (b) AST-detected unimported `typing` symbols (`Set`, `List`, `Dict`, `Optional`,
        `Tuple`, `Any`, `Callable`, `Sequence`, `Union`, `Iterable`, `Mapping`)
        (`MISSING_TYPING_IMPORT`);
    (c) Net-new git-delta AST anti-patterns vs `git HEAD` (`DUPLICATE_DEF_SHADOW`,
        `MUTABLE_DEFAULT_ARG`, `SILENT_EXCEPT_PASS`, `DYNAMIC_SHELL_TRUE`),
        honoring `# noqa: ast-guard`;
    (d) O(1) `LOC_BUDGET_WARNING` when a `.py` file crosses 2,000 LOC (80% of 2,500).

How It Is Used:
  - Invoked by `src/hooks/sentinel_dispatch.py` on `PostToolUse` events.
  - Direct audit helper: `audit_python_file(path)` -> list of warning dicts.
"""

from __future__ import annotations

import ast
from collections import Counter
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True

EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "Write",
    "Edit",
    "MultiEdit",
})
COMMON_TYPING_SYMBOLS = frozenset({
    "Set", "List", "Dict", "Optional", "Tuple", "Any",
    "Callable", "Sequence", "Union", "Iterable", "Mapping",
})
LOC_WARN_THRESHOLD = 2000
LOC_HARD_LIMIT = 2500


def _find_missing_typing_imports(tree: ast.AST) -> List[str]:
    """Returns sorted common `typing` names referenced without import or local definition."""
    defined: Set[str] = set()
    has_typing_star = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*" and node.module in ("typing", "typing_extensions"):
                    has_typing_star = True
                elif alias.name != "*":
                    defined.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                for arg in (
                    list(a.posonlyargs)
                    + list(a.args)
                    + list(a.kwonlyargs)
                    + [x for x in (a.vararg, a.kwarg) if x]
                ):
                    defined.add(arg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
    if has_typing_star:
        return []
    return sorted({
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in COMMON_TYPING_SYMBOLS
        and node.id not in defined
    })


def _resolve_git_prior_src(file_path: str) -> Optional[str]:
    """Resolves committed baseline source from `git HEAD` (<1.5s), returning None outside git."""
    fdir = os.path.dirname(os.path.realpath(file_path))
    if not fdir or not os.path.isdir(fdir):
        return None
    try:
        top = subprocess.run(
            ["git", "-C", fdir, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if top.returncode != 0 or not top.stdout.strip():
            return None
        rel = os.path.relpath(
            os.path.realpath(file_path), os.path.realpath(top.stdout.strip())
        ).replace("\\", "/")
        show = subprocess.run(
            ["git", "-C", top.stdout.strip(), "show", f"HEAD:{rel}"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        return show.stdout if show.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _collect_ast_anti_patterns(src: str) -> Counter[Tuple[str, str]]:
    """Collects scope-keyed multiset findings `(code, msg)` honoring `# noqa: ast-guard`."""
    counts: Counter[Tuple[str, str]] = Counter()
    if not src.strip():
        return counts
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return counts
    lines = src.splitlines()

    def _noqa(ln: int) -> bool:
        return 1 <= ln <= len(lines) and "noqa: ast-guard" in lines[ln - 1]

    def _is_legit_overloaded_def(fn_node: ast.AST) -> bool:
        if getattr(fn_node, "name", "") == "_":
            return True
        for raw_dec in getattr(fn_node, "decorator_list", ()):
            dec = raw_dec.func if isinstance(raw_dec, ast.Call) else raw_dec
            if isinstance(dec, ast.Name) and dec.id in ("property", "overload", "singledispatch"):
                return True
            if isinstance(dec, ast.Attribute) and dec.attr in ("setter", "deleter", "getter", "overload", "register"):
                return True
        return False

    scopes: List[Tuple[str, ast.AST]] = [("<module>", tree)] + [
        (n.name, n) for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
    ]
    for sname, scope in scopes:
        seen_defs: Set[str] = set()
        for node in getattr(scope, "body", ()):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _is_legit_overloaded_def(node):
                    continue
                if node.name in seen_defs and not _noqa(node.lineno):
                    counts[("DUPLICATE_DEF_SHADOW", f"duplicate definition `{sname}.{node.name}`")] += 1
                seen_defs.add(node.name)

    def _walk_scope(node: ast.AST, scope_label: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            cur_label = f"{scope_label}.{node.name}" if scope_label != "<module>" else node.name
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not _noqa(node.lineno):
                for df in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                    if isinstance(df, (ast.List, ast.Dict, ast.Set)) or (
                        isinstance(df, ast.Call)
                        and isinstance(df.func, ast.Name)
                        and df.func.id in ("list", "dict", "set")
                    ):
                        counts[("MUTABLE_DEFAULT_ARG", f"mutable default arg in `{cur_label}`")] += 1
        else:
            cur_label = scope_label
        if isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and not _noqa(node.lineno):
            is_broad = node.type is None or (
                isinstance(node.type, ast.Name) and node.type.id in ("Exception", "BaseException")
            )
            stmt = node.body[0]
            silent = isinstance(stmt, ast.Pass) or (
                isinstance(stmt, ast.Return)
                and isinstance(stmt.value, ast.Constant)
                and stmt.value.value is True
            )
            if is_broad and silent and not _noqa(getattr(stmt, "lineno", node.lineno)):
                counts[("SILENT_EXCEPT_PASS", f"silent broad `except` in `{cur_label}`")] += 1
        elif isinstance(node, ast.Call) and not _noqa(node.lineno):
            fn_attr = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if fn_attr in ("Popen", "run", "call", "check_output", "check_call"):
                shell_kw = next((k for k in node.keywords if k.arg == "shell"), None)
                if shell_kw and isinstance(shell_kw.value, ast.Constant) and shell_kw.value.value is True:
                    cmd_arg = (
                        node.args[0]
                        if node.args
                        else next((k.value for k in node.keywords if k.arg == "args"), None)
                    )
                    if cmd_arg is not None and not isinstance(cmd_arg, ast.Constant):
                        counts[(
                            "DYNAMIC_SHELL_TRUE",
                            f"`{fn_attr}(..., shell=True)` with dynamic cmd in `{cur_label}`",
                        )] += 1
        for child in ast.iter_child_nodes(node):
            _walk_scope(child, cur_label)

    _walk_scope(tree, "<module>")
    return counts


def audit_python_ast_delta(
    file_path: str,
    new_src: str,
    prior_src: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Flags net-new AST anti-patterns vs `prior_src` (or `git HEAD`), fail-open outside git."""
    baseline = _resolve_git_prior_src(file_path) if prior_src is None else prior_src
    if baseline is None:
        return []
    delta = _collect_ast_anti_patterns(new_src) - _collect_ast_anti_patterns(baseline)
    return [{"code": code, "message": msg} for (code, msg), n in sorted(delta.items()) if n > 0]


def audit_python_file(py_path: str, prior_src: Optional[str] = None) -> List[Dict[str, str]]:
    """Runs fail-open syntax, missing-typing-import, AST-delta, and LOC-budget checks on `py_path`."""
    warnings: List[Dict[str, str]] = []
    if not py_path or not py_path.endswith(".py") or not os.path.isfile(py_path):
        return warnings
    try:
        if os.path.getsize(py_path) > 2_097_152:
            return warnings
        with open(py_path, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read()
    except OSError:
        return warnings

    bn = os.path.basename(py_path)
    try:
        compile(src, py_path, "exec")
    except SyntaxError as exc:
        warnings.append({
            "code": "PYTHON_SYNTAX_ERROR",
            "message": f"`{bn}` has a SyntaxError at line {exc.lineno or 0}: {(exc.msg or 'invalid syntax').strip()}",
        })
    else:
        try:
            missing = _find_missing_typing_imports(ast.parse(src, filename=py_path))
            if missing:
                warnings.append({
                    "code": "MISSING_TYPING_IMPORT",
                    "message": f"`{bn}` references typing symbol(s) without import: {', '.join(missing)}",
                })
            warnings.extend(audit_python_ast_delta(py_path, src, prior_src=prior_src))
        except Exception as exc:
            _ = exc  # fail-open on AST analysis edge cases

    loc = src.count("\n") + (0 if (not src or src.endswith("\n")) else 1)
    if loc >= LOC_WARN_THRESHOLD:
        status = (
            f"exceeding the {LOC_HARD_LIMIT}-LOC ratchet limit"
            if loc > LOC_HARD_LIMIT
            else f">= 80% of the {LOC_HARD_LIMIT}-LOC ratchet limit"
        )
        warnings.append({
            "code": "LOC_BUDGET_WARNING",
            "message": f"`{bn}` is {loc} LOC ({status}) — extract helpers into a sibling module.",
        })
    return warnings


def check_post_edit_payload(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Returns `{"overwriteResult": ...}` or `{}` for edit tools, `None` for non-edit tools."""
    if not isinstance(payload, dict):
        return None
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tname = str(tc.get("name") or payload.get("toolName") or payload.get("tool_name") or "").strip()
    if tname not in EDIT_TOOLS:
        return None
    tc_args = (
        tc.get("args")
        if isinstance(tc.get("args"), dict)
        else (
            payload.get("toolArgs")
            if isinstance(payload.get("toolArgs"), dict)
            else (payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {})
        )
    )
    target_path = str(
        tc_args.get("Path")
        or tc_args.get("TargetFile")
        or tc_args.get("AbsolutePath")
        or tc_args.get("file_path")
        or tc_args.get("path")
        or ""
    ).strip()
    if not target_path or not target_path.endswith(".py"):
        return {}
    warnings = audit_python_file(os.path.expanduser(target_path))
    if not warnings:
        return {}
    advisory = "\n".join(
        ["[POST-EDIT PYTHON SANITY ADVISORY (fail-open)]"]
        + [f"- {w['code']}: {w['message']}" for w in warnings]
    )
    raw_res = str(payload.get("result") or "")
    return {
        "overwriteResult": f"{raw_res.rstrip()}\n\n{advisory}" if raw_res.strip() else advisory
    }
