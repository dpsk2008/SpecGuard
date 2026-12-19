"""Cross-module AST call graph and contract break analyzer using NetworkX."""

from __future__ import annotations

import ast
import builtins
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import networkx as nx

from specguard.models import (
    BlastRadiusCaller,
    BlastRadiusReport,
    ContractBreak,
    FunctionDiff,
    FunctionVerificationResult,
)

_BUILTIN_NAMES = set(dir(builtins))
_IGNORED_DIRS = {".venv", "venv", ".git", "__pycache__", "node_modules", "build", "dist", ".pytest_cache"}
_ENTRYPOINT_DECORATOR_HINTS = {"route", "get", "post", "put", "delete", "patch", "task", "shared_task", "command"}
_EXCEPTION_PARENTS = {
    "DivisionByZero": {"DivisionByZero", "ArithmeticError", "ZeroDivisionError", "Exception", "BaseException"},
    "ZeroDivisionError": {"ZeroDivisionError", "ArithmeticError", "Exception", "BaseException"},
    "KeyError": {"KeyError", "LookupError", "Exception", "BaseException"},
    "IndexError": {"IndexError", "LookupError", "Exception", "BaseException"},
    "ValueError": {"ValueError", "Exception", "BaseException"},
    "TypeError": {"TypeError", "Exception", "BaseException"},
}


def _is_ignored(path: Path) -> bool:
    return any(part in _IGNORED_DIRS or part.endswith(".egg-info") for part in path.parts)


def _file_to_module(rel_path: Path) -> str:
    parts = list(rel_path.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _decorator_is_entrypoint(decorator: ast.AST) -> bool:
    name = ""
    if isinstance(decorator, ast.Call):
        decorator = decorator.func
    if isinstance(decorator, ast.Attribute):
        name = decorator.attr.lower()
    elif isinstance(decorator, ast.Name):
        name = decorator.id.lower()
    return name in _ENTRYPOINT_DECORATOR_HINTS


def _extract_caught_names(handlers: List[ast.ExceptHandler]) -> Set[str]:
    caught: Set[str] = set()
    for handler in handlers:
        if handler.type is None:
            caught.add("BaseException")
        elif isinstance(handler.type, ast.Name):
            caught.add(handler.type.id)
        elif isinstance(handler.type, ast.Attribute):
            caught.add(handler.type.attr)
        elif isinstance(handler.type, ast.Tuple):
            for elt in handler.type.elts:
                if isinstance(elt, ast.Name):
                    caught.add(elt.id)
                elif isinstance(elt, ast.Attribute):
                    caught.add(elt.attr)
    return caught


class _FunctionCallVisitor(ast.NodeVisitor):
    """Collects call expressions inside a function along with enclosing try/except handlers."""

    def __init__(self) -> None:
        self.calls: List[Tuple[ast.Call, Set[str]]] = []
        self._caught_stack: List[Set[str]] = []

    def visit_Try(self, node: ast.Try) -> None:
        caught = _extract_caught_names(node.handlers)
        self._caught_stack.append(caught)
        for stmt in node.body:
            self.visit(stmt)
        self._caught_stack.pop()
        for handler in node.handlers:
            self.visit(handler)
        for stmt in node.orelse:
            self.visit(stmt)
        for stmt in node.finalbody:
            self.visit(stmt)

    def visit_Call(self, node: ast.Call) -> None:
        active_caught: Set[str] = set()
        for c in self._caught_stack:
            active_caught.update(c)
        self.calls.append((node, active_caught))
        self.generic_visit(node)


class RepoCallGraph:
    """Directed cross-module call graph for a Python repository."""

    def __init__(self, graph: nx.DiGraph, calls_total: int = 0, calls_resolved: int = 0) -> None:
        self.nx_graph = graph
        self.calls_total = calls_total
        self.calls_resolved = calls_resolved

    @property
    def coverage_pct(self) -> int:
        if self.calls_total == 0:
            return 100
        return round((self.calls_resolved / self.calls_total) * 100)

    @classmethod
    def from_repo(cls, repo_path: str | Path) -> "RepoCallGraph":
        root = Path(repo_path).resolve()
        py_files: List[Path] = []
        for path in root.rglob("*.py"):
            rel = path.relative_to(root)
            if not _is_ignored(rel):
                py_files.append(path)

        module_to_rel: Dict[str, str] = {}
        parsed_trees: Dict[str, ast.Module] = {}
        defined_nodes: Dict[str, Dict[str, str]] = {}  # rel_path -> {qualname: node_id}

        graph = nx.DiGraph()

        for path in py_files:
            rel = path.relative_to(root)
            rel_str = rel.as_posix()
            mod_name = _file_to_module(rel)
            if mod_name:
                module_to_rel[mod_name] = rel_str
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue

            parsed_trees[rel_str] = tree
            defined_nodes[rel_str] = {}

            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    node_id = f"{rel_str}::{node.name}"
                    defined_nodes[rel_str][node.name] = node_id
                    is_entry = node.name == "main" or any(_decorator_is_entrypoint(d) for d in node.decorator_list)
                    graph.add_node(node_id, file_path=rel_str, qualname=node.name, is_entrypoint=is_entry)
                elif isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            qual = f"{node.name}.{item.name}"
                            node_id = f"{rel_str}::{qual}"
                            defined_nodes[rel_str][qual] = node_id
                            is_entry = any(_decorator_is_entrypoint(d) for d in item.decorator_list)
                            graph.add_node(node_id, file_path=rel_str, qualname=qual, is_entrypoint=is_entry)

        # Build unique method-name index for low-confidence obj.method() resolution
        method_name_counts: Dict[str, List[str]] = {}
        for nid, data in graph.nodes(data=True):
            qname = str(data.get("qualname", ""))
            if "." in qname:
                mname = qname.split(".", 1)[1]
                method_name_counts.setdefault(mname, []).append(nid)
        unique_methods = {m: nids[0] for m, nids in method_name_counts.items() if len(nids) == 1}

        calls_total = 0
        calls_resolved = 0

        # Second pass: resolve imports and call sites
        for rel_str, tree in parsed_trees.items():
            cur_mod = _file_to_module(Path(rel_str))
            symbol_imports: Dict[str, str] = {}  # local_alias -> target_node_id
            module_imports: Dict[str, str] = {}  # local_alias -> target_rel_path

            for stmt in tree.body:
                if isinstance(stmt, ast.Import):
                    for alias in stmt.names:
                        local = alias.asname or alias.name.split(".")[0]
                        if alias.name in module_to_rel:
                            module_imports[local] = module_to_rel[alias.name]
                elif isinstance(stmt, ast.ImportFrom):
                    base_mod = stmt.module or ""
                    if stmt.level > 0 and cur_mod:
                        parts = cur_mod.split(".")
                        prefix = parts[: max(0, len(parts) - stmt.level)]
                        base_mod = ".".join(prefix + ([base_mod] if base_mod else []))
                    target_rel = module_to_rel.get(base_mod)
                    for alias in stmt.names:
                        local = alias.asname or alias.name
                        if target_rel and alias.name in defined_nodes.get(target_rel, {}):
                            symbol_imports[local] = defined_nodes[target_rel][alias.name]
                        else:
                            sub_mod = f"{base_mod}.{alias.name}" if base_mod else alias.name
                            if sub_mod in module_to_rel:
                                module_imports[local] = module_to_rel[sub_mod]

            def _resolve_call(
                call_node: ast.Call,
                cur_class: Optional[str],
            ) -> Tuple[Optional[str], str, bool]:
                """Return (callee_id, confidence, is_builtin)."""
                func = call_node.func
                if isinstance(func, ast.Name):
                    if func.id in _BUILTIN_NAMES:
                        return None, "high", True
                    if cur_class and f"{cur_class}.{func.id}" in defined_nodes[rel_str]:
                        return defined_nodes[rel_str][f"{cur_class}.{func.id}"], "high", False
                    if func.id in defined_nodes[rel_str]:
                        return defined_nodes[rel_str][func.id], "high", False
                    if func.id in symbol_imports:
                        return symbol_imports[func.id], "high", False
                    return None, "high", False
                elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                    base_name = func.value.id
                    if base_name == "self" and cur_class:
                        target = f"{cur_class}.{func.attr}"
                        if target in defined_nodes[rel_str]:
                            return defined_nodes[rel_str][target], "high", False
                    if base_name in module_imports:
                        target_rel = module_imports[base_name]
                        if func.attr in defined_nodes.get(target_rel, {}):
                            return defined_nodes[target_rel][func.attr], "high", False
                    if func.attr in unique_methods:
                        return unique_methods[func.attr], "low", False
                return None, "high", False

            def _visit_func(func_node: ast.AST, qualname: str, cur_class: Optional[str]) -> None:
                nonlocal calls_total, calls_resolved
                caller_id = f"{rel_str}::{qualname}"
                visitor = _FunctionCallVisitor()
                visitor.visit(func_node)
                for call_node, caught in visitor.calls:
                    callee_id, conf, is_builtin = _resolve_call(call_node, cur_class)
                    if not is_builtin:
                        calls_total += 1
                    if callee_id and callee_id != caller_id:
                        calls_resolved += 1
                        existing = graph.get_edge_data(caller_id, callee_id)
                        if existing:
                            existing["caught_exceptions"].update(caught)
                            if conf == "high":
                                existing["confidence"] = "high"
                        else:
                            graph.add_edge(caller_id, callee_id, caught_exceptions=set(caught), confidence=conf)

            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _visit_func(node, node.name, None)
                elif isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            _visit_func(item, f"{node.name}.{item.name}", node.name)

        return cls(graph, calls_total=calls_total, calls_resolved=calls_resolved)


def _check_static_contract_breaks(
    diff: FunctionDiff,
    target_id: str,
    caller_ids: List[str],
) -> List[ContractBreak]:
    """Detect signature and return-annotation contract breaks between old and new AST."""
    breaks: List[ContractBreak] = []
    old_fn = ast.parse(diff.old_source).body[0]
    new_fn = ast.parse(diff.new_source).body[0]
    if not isinstance(old_fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not isinstance(
        new_fn, (ast.FunctionDef, ast.AsyncFunctionDef)
    ):
        return breaks

    old_args = [a.arg for a in old_fn.args.args if a.arg not in ("self", "cls")]
    new_args = [a.arg for a in new_fn.args.args if a.arg not in ("self", "cls")]
    num_required_new = len(new_args) - len(new_fn.args.defaults)
    required_new = set(new_args[: max(0, num_required_new)])

    added_required = sorted(required_new - set(old_args))
    removed_params = sorted(set(old_args) - set(new_args))

    if added_required:
        breaks.append(
            ContractBreak(
                kind="signature_break",
                function_id=target_id,
                detail=f"Added required parameter(s) {added_required} without defaults",
                affected_callers=caller_ids,
            )
        )
    if removed_params:
        breaks.append(
            ContractBreak(
                kind="signature_break",
                function_id=target_id,
                detail=f"Removed parameter(s) {removed_params} that callers may pass",
                affected_callers=caller_ids,
            )
        )

    old_ret = ast.unparse(old_fn.returns) if old_fn.returns else None
    new_ret = ast.unparse(new_fn.returns) if new_fn.returns else None
    if old_ret and new_ret and old_ret != new_ret:
        breaks.append(
            ContractBreak(
                kind="return_type_shift",
                function_id=target_id,
                detail=f"Return annotation changed from '{old_ret}' to '{new_ret}'",
                affected_callers=caller_ids,
            )
        )
    return breaks


def _edge_catches_exception(caught: Set[str], exc_type: Optional[str]) -> bool:
    if not exc_type:
        return False
    accepted = _EXCEPTION_PARENTS.get(exc_type, {exc_type, "Exception", "BaseException"})
    return bool(caught & accepted)


def analyze_blast_radius(
    call_graph: RepoCallGraph,
    diff: FunctionDiff,
    verification_result: Optional[FunctionVerificationResult] = None,
) -> BlastRadiusReport:
    """Compute transitive callers, exception handling, and contract breaks for a FunctionDiff."""
    target_id = f"{diff.file_path}::{diff.qualname}"
    g = call_graph.nx_graph

    if target_id not in g:
        return BlastRadiusReport(target_id=target_id, total_callers=0)

    ancestors = nx.ancestors(g, target_id)
    regressed_exc: Optional[str] = None
    if verification_result and verification_result.counterexample:
        cx = verification_result.counterexample
        if cx.mismatch_kind == "exception_regression":
            regressed_exc = cx.new_outcome.exception_type

    callers: List[BlastRadiusCaller] = []
    affected_modules: Set[str] = set()

    for caller_id in ancestors:
        path = nx.shortest_path(g, source=caller_id, target=target_id)
        hops = len(path) - 1

        # Check if any edge along the call path catches the regressed exception, and track confidence
        handles_exc = False
        path_confidence = "high"
        for u, v in zip(path, path[1:]):
            edge = g.get_edge_data(u, v, default={})
            if edge.get("confidence", "high") == "low":
                path_confidence = "low"
            if regressed_exc:
                caught = edge.get("caught_exceptions", set())
                if _edge_catches_exception(caught, regressed_exc):
                    handles_exc = True

        node_data = g.nodes[caller_id]
        is_entry = bool(node_data.get("is_entrypoint", False))
        file_path = str(node_data.get("file_path", ""))
        qualname = str(node_data.get("qualname", caller_id))
        affected_modules.add(file_path)

        if regressed_exc and not handles_exc:
            risk = "HIGH"
        elif is_entry or hops == 1:
            risk = "MEDIUM"
        else:
            risk = "LOW"

        callers.append(
            BlastRadiusCaller(
                caller_id=caller_id,
                file_path=file_path,
                qualname=qualname,
                hop_distance=hops,
                handles_exception=handles_exc,
                is_entrypoint=is_entry,
                risk_level=risk,
                confidence=path_confidence,
            )
        )

    callers.sort(key=lambda c: (c.hop_distance, c.caller_id))
    caller_ids = [c.caller_id for c in callers]

    contract_breaks = _check_static_contract_breaks(diff, target_id, caller_ids)

    if verification_result and verification_result.counterexample:
        cx = verification_result.counterexample
        if cx.mismatch_kind == "exception_regression":
            unhandled = [c.caller_id for c in callers if not c.handles_exception]
            if unhandled:
                contract_breaks.append(
                    ContractBreak(
                        kind="uncaught_exception",
                        function_id=target_id,
                        detail=f"Newly raised {cx.new_outcome.exception_type} is uncaught in {len(unhandled)} caller(s)",
                        affected_callers=unhandled,
                    )
                )
        elif (
            cx.mismatch_kind == "return_divergence"
            and cx.old_outcome.return_type != cx.new_outcome.return_type
        ):
            contract_breaks.append(
                ContractBreak(
                    kind="return_type_shift",
                    function_id=target_id,
                    detail=(
                        f"Runtime return type shifted from {cx.old_outcome.return_type} "
                        f"to {cx.new_outcome.return_type}"
                    ),
                    affected_callers=caller_ids,
                )
            )

    return BlastRadiusReport(
        target_id=target_id,
        total_callers=len(callers),
        affected_modules=sorted(affected_modules),
        callers=callers,
        contract_breaks=contract_breaks,
    )
