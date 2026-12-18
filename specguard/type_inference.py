"""AST parameter type inference and Hypothesis strategy generation."""

from __future__ import annotations

import ast
from decimal import Decimal
from typing import Any, Dict, List, Optional

from hypothesis import strategies as st

from specguard.models import ParamSpec

_INT_NAME_HINTS = ("count", "num", "idx", "index", "size", "len", "age", "year", "qty", "limit", "offset", "n")
_FLOAT_NAME_HINTS = ("rate", "ratio", "price", "cost", "amount", "total", "subtotal", "tax", "discount", "pct", "score", "weight")
_STR_NAME_HINTS = ("name", "tier", "coupon", "code", "key", "id", "status", "mode", "kind", "text", "msg", "label", "email")
_BOOL_NAME_HINTS = ("is_", "has_", "allow_", "enable_", "active", "flag", "force", "strict")
_LIST_NAME_HINTS = ("items", "rows", "values", "nums", "elements", "records", "entries", "tags")


def _annotation_to_str(node: Optional[ast.AST]) -> Optional[str]:
    if node is None:
        return None
    try:
        return ast.unparse(node).strip()
    except Exception:
        return None


def _infer_from_default(node: Optional[ast.AST]) -> Optional[str]:
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        val = node.value
        if isinstance(val, bool):
            return "bool"
        if isinstance(val, int):
            return "int"
        if isinstance(val, float):
            return "float"
        if isinstance(val, str):
            return "str"
        if val is None:
            return "Optional[Any]"
    if isinstance(node, ast.List):
        return "list[Any]"
    if isinstance(node, ast.Dict):
        return "dict[str, Any]"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Decimal":
        return "Decimal"
    return None


def _infer_from_ast_usage(param_name: str, func_node: ast.FunctionDef) -> Optional[str]:
    """Infer basic type hints from how a parameter is used inside the function body."""
    for node in ast.walk(func_node):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == param_name:
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                return "dict[str, Any]"
            return "list[Any]"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == param_name:
                if node.func.attr in ("lower", "upper", "strip", "split", "startswith", "endswith", "replace"):
                    return "str"
                if node.func.attr in ("append", "extend", "pop", "sort"):
                    return "list[Any]"
                if node.func.attr in ("get", "keys", "values", "items"):
                    return "dict[str, Any]"
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod, ast.Mult, ast.Sub)):
            if (isinstance(node.left, ast.Name) and node.left.id == param_name) or (
                isinstance(node.right, ast.Name) and node.right.id == param_name
            ):
                return "float"
    return None


def _infer_from_name(param_name: str) -> Optional[str]:
    lower = param_name.lower()
    if any(lower.startswith(h) or h in lower for h in _BOOL_NAME_HINTS):
        return "bool"
    if any(h in lower for h in _INT_NAME_HINTS):
        return "int"
    if any(h in lower for h in _FLOAT_NAME_HINTS):
        return "float"
    if any(h in lower for h in _STR_NAME_HINTS):
        return "str"
    if any(h in lower for h in _LIST_NAME_HINTS):
        return "list[int]"
    return None


def infer_function_params(func_node: ast.FunctionDef) -> List[ParamSpec]:
    """Extract and infer parameter specifications from an AST FunctionDef."""
    args = func_node.args
    positional = list(args.posonlyargs) + list(args.args)
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)

    specs: List[ParamSpec] = []
    for index, (arg, default_node) in enumerate(zip(positional, defaults)):
        if index == 0 and arg.arg in ("self", "cls"):
            continue

        ann = _annotation_to_str(arg.annotation)
        default_repr = _annotation_to_str(default_node)
        has_default = default_node is not None

        if ann:
            inferred = ann
            confidence = "annotation"
        else:
            from_default = _infer_from_default(default_node)
            if from_default:
                inferred = from_default
                confidence = "default"
            else:
                from_usage = _infer_from_ast_usage(arg.arg, func_node)
                if from_usage:
                    inferred = from_usage
                    confidence = "heuristic"
                else:
                    from_name = _infer_from_name(arg.arg)
                    if from_name:
                        inferred = from_name
                        confidence = "heuristic"
                    else:
                        inferred = "Any"
                        confidence = "fallback"

        specs.append(
            ParamSpec(
                name=arg.arg,
                inferred_type=inferred,
                has_default=has_default,
                default_repr=default_repr,
                confidence=confidence,
            )
        )
    return specs


def strategy_for_type(type_expr: str) -> st.SearchStrategy[Any]:
    """Build an adversarial Hypothesis strategy for a Python type expression string."""
    t = type_expr.strip()

    if t.startswith("Optional[") and t.endswith("]"):
        inner = t[len("Optional[") : -1].strip()
        return st.one_of(st.none(), strategy_for_type(inner))

    if t.startswith("Union[") and t.endswith("]"):
        inner = t[len("Union[") : -1]
        parts = [p.strip() for p in inner.split(",") if p.strip()]
        if parts:
            return st.one_of(*(strategy_for_type(p) for p in parts))

    if t in ("int", "builtins.int"):
        return st.one_of(
            st.sampled_from([0, -1, 1, 2, -100, 100]),
            st.integers(min_value=-10_000, max_value=10_000),
        )

    if t in ("float", "builtins.float"):
        return st.one_of(
            st.sampled_from([0.0, -0.0, 1.0, -1.0, 0.5, 100.0]),
            st.floats(min_value=-10_000.0, max_value=10_000.0, allow_nan=False, allow_infinity=False),
        )

    if t in ("Decimal", "decimal.Decimal"):
        return st.one_of(
            st.sampled_from([Decimal("0.00"), Decimal("-1.00"), Decimal("1.00"), Decimal("99.99")]),
            st.decimals(min_value=Decimal("-10000"), max_value=Decimal("10000"), allow_nan=False, allow_infinity=False, places=2),
        )

    if t in ("bool", "builtins.bool"):
        return st.booleans()

    if t in ("str", "builtins.str"):
        return st.one_of(
            st.sampled_from(["", "a", "NONE", "GOLD", "SILVER", "SAVE20", "0", "-1"]),
            st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=0, max_size=24),
        )

    if t in ("None", "NoneType"):
        return st.none()

    if t.startswith(("list[", "List[")) and t.endswith("]"):
        inner = t[t.index("[") + 1 : -1].strip()
        return st.lists(strategy_for_type(inner), min_size=0, max_size=8)

    if t in ("list", "List"):
        return st.lists(st.one_of(st.integers(-100, 100), st.text(max_size=8)), min_size=0, max_size=8)

    if t.startswith(("dict[", "Dict[")) and t.endswith("]"):
        inner = t[t.index("[") + 1 : -1]
        parts = [p.strip() for p in inner.split(",", 1)]
        if len(parts) == 2:
            return st.dictionaries(strategy_for_type(parts[0]), strategy_for_type(parts[1]), min_size=0, max_size=6)

    if t in ("dict", "Dict"):
        return st.dictionaries(st.text(min_size=1, max_size=8), st.integers(-100, 100), min_size=0, max_size=6)

    # Fallback ("Any" or unknown custom type): exercise common Python primitives & edge values
    return st.one_of(
        st.sampled_from([0, -1, 1, 0.0, "", "GOLD", None, True, False]),
        st.integers(-1000, 1000),
        st.floats(-1000.0, 1000.0, allow_nan=False, allow_infinity=False),
        st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=16),
    )


def strategy_for_params(params: List[ParamSpec]) -> st.SearchStrategy[Dict[str, Any]]:
    """Build a Hypothesis strategy producing kwargs dicts for a function's parameters."""
    if not params:
        return st.just({})
    field_strategies = {p.name: strategy_for_type(p.inferred_type) for p in params}
    return st.fixed_dictionaries(field_strategies)
