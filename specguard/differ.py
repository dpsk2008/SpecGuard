"""AST-based function diffing from git revisions or source files."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from specguard.models import FunctionDiff
from specguard.type_inference import infer_function_params


def _extract_functions(source: str) -> Dict[str, Tuple[ast.FunctionDef, str]]:
    """Parse Python source into a mapping of qualname -> (FunctionDef, normalized_source)."""
    tree = ast.parse(source)
    lines = source.splitlines()
    functions: Dict[str, Tuple[ast.FunctionDef, str]] = {}

    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            segment = ast.get_source_segment(source, node)
            if segment is None:
                segment = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            functions[node.name] = (node, segment)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    qualname = f"{node.name}.{item.name}"
                    segment = ast.get_source_segment(source, item)
                    if segment is None:
                        segment = "\n".join(lines[item.lineno - 1 : item.end_lineno])
                    functions[qualname] = (item, segment)

    return functions


def _ast_equivalent(node_a: ast.FunctionDef, node_b: ast.FunctionDef) -> bool:
    """Compare two FunctionDef ASTs ignoring whitespace and docstrings/comments."""
    return ast.unparse(node_a) == ast.unparse(node_b)


def diff_sources(old_source: str, new_source: str, file_path: str = "<memory>") -> List[FunctionDiff]:
    """Return FunctionDiffs for every top-level/class function modified between two sources."""
    old_funcs = _extract_functions(old_source)
    new_funcs = _extract_functions(new_source)

    diffs: List[FunctionDiff] = []
    for qualname, (new_node, new_src) in new_funcs.items():
        if qualname not in old_funcs:
            continue
        old_node, old_src = old_funcs[qualname]
        if _ast_equivalent(old_node, new_node):
            continue

        params = infer_function_params(new_node)
        diffs.append(
            FunctionDiff(
                file_path=file_path,
                function_name=new_node.name,
                qualname=qualname,
                old_source=old_src,
                new_source=new_src,
                old_module_source=old_source,
                new_module_source=new_source,
                params=params,
                old_lineno=old_node.lineno,
                new_lineno=new_node.lineno,
            )
        )
    return diffs


def _run_git(repo_dir: Path, args: List[str]) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def _git_show_file(repo_dir: Path, ref: str, rel_path: str) -> Optional[str]:
    if ref == "WORKTREE":
        target = repo_dir / rel_path
        return target.read_text(encoding="utf-8") if target.exists() else None
    proc = subprocess.run(
        ["git", "show", f"{ref}:{rel_path}"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def diff_git_repo(repo_path: str | Path, base_ref: str = "HEAD", head_ref: str = "WORKTREE") -> List[FunctionDiff]:
    """Extract all modified Python function diffs between base_ref and head_ref."""
    repo_dir = Path(repo_path).resolve()

    if head_ref == "WORKTREE":
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref])
    else:
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref, head_ref])

    changed_py_files = [line.strip() for line in changed_raw.splitlines() if line.strip().endswith(".py")]
    all_diffs: List[FunctionDiff] = []

    for rel_path in changed_py_files:
        old_src = _git_show_file(repo_dir, base_ref, rel_path)
        new_src = _git_show_file(repo_dir, head_ref, rel_path)
        if old_src is None or new_src is None:
            continue
        all_diffs.extend(diff_sources(old_src, new_src, file_path=rel_path))

    return all_diffs
