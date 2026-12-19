"""AST-based function diffing from git revisions or source files."""

from __future__ import annotations

import ast
import atexit
import copy
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from specguard.models import FunctionDiff
from specguard.type_inference import infer_function_params


_FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _extract_functions(source: str) -> Dict[str, Tuple[ast.AST, str]]:
    """Parse Python source into a mapping of qualname -> (FunctionDef|AsyncFunctionDef, normalized_source)."""
    tree = ast.parse(source)
    lines = source.splitlines()
    functions: Dict[str, Tuple[ast.AST, str]] = {}

    for node in tree.body:
        if isinstance(node, _FUNC_NODES):
            segment = ast.get_source_segment(source, node)
            if segment is None:
                segment = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            functions[node.name] = (node, segment)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, _FUNC_NODES):
                    qualname = f"{node.name}.{item.name}"
                    segment = ast.get_source_segment(source, item)
                    if segment is None:
                        segment = "\n".join(lines[item.lineno - 1 : item.end_lineno])
                    functions[qualname] = (item, segment)

    return functions


def _strip_docstring(node: ast.AST) -> ast.AST:
    n = copy.deepcopy(node)
    b = getattr(n, "body", None)
    if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) and isinstance(b[0].value.value, str):
        n.body = b[1:] or [ast.Pass()]  # type: ignore[attr-defined]
    return n


def _ast_equivalent(node_a: ast.AST, node_b: ast.AST) -> bool:
    """Compare two FunctionDef ASTs ignoring whitespace and docstrings/comments."""
    return ast.unparse(_strip_docstring(node_a)) == ast.unparse(_strip_docstring(node_b))


def find_removed(old_source: str, new_source: str) -> List[str]:
    """Return qualnames of functions present in old_source but removed in new_source."""
    old_funcs = _extract_functions(old_source)
    new_funcs = _extract_functions(new_source)
    return sorted(q for q in old_funcs if q not in new_funcs)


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


def _export_tree(repo_dir: Path, ref: str) -> str:
    tmp = tempfile.mkdtemp(prefix="specguard_tree_")
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    if ref == "WORKTREE":
        shutil.copytree(
            repo_dir,
            tmp,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".git", ".venv", "venv", "node_modules", "__pycache__", ".specguard"),
        )
    else:
        data = subprocess.run(["git", "archive", ref], cwd=str(repo_dir), capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(tmp, filter="data")
            else:
                tf.extractall(tmp)
    # Ensure non-root container users (e.g. 65534:65534 in Docker) can read exported trees on Linux
    for root_dir, dirs, files in os.walk(tmp):
        os.chmod(root_dir, 0o755)
        for d in dirs:
            os.chmod(os.path.join(root_dir, d), 0o755)
        for f in files:
            os.chmod(os.path.join(root_dir, f), 0o644)
    return tmp


def diff_git_repo(repo_path: str | Path, base_ref: str = "HEAD", head_ref: str = "WORKTREE") -> List[FunctionDiff]:
    """Extract all modified Python function diffs between base_ref and head_ref."""
    repo_dir = Path(repo_path).resolve()

    if head_ref == "WORKTREE":
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref])
    else:
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref, head_ref])

    changed_py_files = [line.strip() for line in changed_raw.splitlines() if line.strip().endswith(".py")]
    if not changed_py_files:
        return []

    old_root = _export_tree(repo_dir, base_ref)
    new_root = _export_tree(repo_dir, head_ref)
    all_diffs: List[FunctionDiff] = []

    for rel_path in changed_py_files:
        old_src = _git_show_file(repo_dir, base_ref, rel_path)
        new_src = _git_show_file(repo_dir, head_ref, rel_path)
        if old_src is None or new_src is None:
            continue
        file_diffs = diff_sources(old_src, new_src, file_path=rel_path)
        all_diffs.extend(replace(d, old_root=old_root, new_root=new_root) for d in file_diffs)

    return all_diffs


def find_removed_in_git_repo(
    repo_path: str | Path,
    base_ref: str = "HEAD",
    head_ref: str = "WORKTREE",
) -> Tuple[List[Tuple[str, str]], Optional[str], Set[str]]:
    """Return ([(file_path, qualname), ...], old_root, changed_py_files) for removed functions."""
    repo_dir = Path(repo_path).resolve()
    if head_ref == "WORKTREE":
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref])
    else:
        changed_raw = _run_git(repo_dir, ["diff", "--name-only", base_ref, head_ref])

    changed_py_files = {line.strip() for line in changed_raw.splitlines() if line.strip().endswith(".py")}
    if not changed_py_files:
        return [], None, set()

    removed: List[Tuple[str, str]] = []
    for rel_path in sorted(changed_py_files):
        old_src = _git_show_file(repo_dir, base_ref, rel_path)
        new_src = _git_show_file(repo_dir, head_ref, rel_path)
        if old_src is None or new_src is None:
            continue
        for qualname in find_removed(old_src, new_src):
            removed.append((rel_path, qualname))

    old_root = _export_tree(repo_dir, base_ref) if removed else None
    return removed, old_root, changed_py_files
