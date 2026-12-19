"""AST single-site mutator for generating seeded-bug benchmarks (T5.1)."""

from __future__ import annotations

import ast
import copy
import random
from typing import List, Tuple


def _mutate_tree(tree: ast.Module, rng: random.Random) -> List[str]:
    """Generate distinct mutated source variants from a module AST."""
    candidates: List[str] = []
    seen = {ast.unparse(tree)}

    # 1. Comparator flips
    comp_map = {
        ast.Lt: ast.LtE,
        ast.LtE: ast.Lt,
        ast.Gt: ast.GtE,
        ast.GtE: ast.Gt,
        ast.Eq: ast.NotEq,
        ast.NotEq: ast.Eq,
    }
    for idx, node in enumerate(ast.walk(tree)):
        if isinstance(node, ast.Compare):
            for op_idx, op in enumerate(node.ops):
                if type(op) in comp_map:
                    cloned = copy.deepcopy(tree)
                    target = [n for n in ast.walk(cloned) if isinstance(n, ast.Compare)][
                        sum(1 for n in list(ast.walk(tree))[: idx + 1] if isinstance(n, ast.Compare)) - 1
                    ]
                    target.ops[op_idx] = comp_map[type(op)]()
                    src = ast.unparse(cloned)
                    if src not in seen:
                        seen.add(src)
                        candidates.append(src)

    # 2. Arithmetic operator swaps (+ <-> -, * <-> //)
    bin_map = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv}
    bin_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.BinOp) and type(n.op) in bin_map]
    for b_idx, b_node in enumerate(bin_nodes):
        cloned = copy.deepcopy(tree)
        cloned_bins = [n for n in ast.walk(cloned) if isinstance(n, ast.BinOp) and type(n.op) in bin_map]
        cloned_bins[b_idx].op = bin_map[type(b_node.op)]()
        src = ast.unparse(cloned)
        if src not in seen:
            seen.add(src)
            candidates.append(src)

    # 3. Constant tweaks (ints -> +1, bools -> flipped)
    const_nodes = [
        n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, (int, bool))
    ]
    for c_idx, c_node in enumerate(const_nodes):
        cloned = copy.deepcopy(tree)
        cloned_consts = [
            n for n in ast.walk(cloned) if isinstance(n, ast.Constant) and isinstance(n.value, (int, bool))
        ]
        val = c_node.value
        if isinstance(val, bool):
            cloned_consts[c_idx].value = not val
        elif isinstance(val, int):
            cloned_consts[c_idx].value = val + 1
        src = ast.unparse(cloned)
        if src not in seen:
            seen.add(src)
            candidates.append(src)

    # 4. Guard clause deletion (remove first `if ...: return ...`)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and len(node.body) > 1:
            for stmt_idx, stmt in enumerate(node.body):
                if isinstance(stmt, ast.If) and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Return):
                    cloned = copy.deepcopy(tree)
                    for cnode in ast.walk(cloned):
                        if isinstance(cnode, (ast.FunctionDef, ast.AsyncFunctionDef)) and cnode.name == node.name:
                            del cnode.body[stmt_idx]
                            break
                    src = ast.unparse(cloned)
                    if src not in seen:
                        seen.add(src)
                        candidates.append(src)

    rng.shuffle(candidates)
    return candidates


def generate_mutants(corpus: List[Tuple[str, str, str]], target_count: int = 30, seed: int = 2026) -> List[Tuple[str, str, str, str]]:
    """Return [(file_path, qualname, old_src, mutated_src), ...] of length up to target_count."""
    rng = random.Random(seed)
    per_module: List[List[Tuple[str, str, str, str]]] = []
    for file_path, qualname, old_src in corpus:
        tree = ast.parse(old_src)
        mutants = _mutate_tree(tree, rng)
        per_module.append([(file_path, qualname, old_src, m) for m in mutants])

    selected: List[Tuple[str, str, str, str]] = []
    idx = 0
    while len(selected) < target_count:
        added_any = False
        for mod_list in per_module:
            if idx < len(mod_list) and len(selected) < target_count:
                selected.append(mod_list[idx])
                added_any = True
        if not added_any:
            break
        idx += 1
    return selected
