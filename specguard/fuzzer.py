"""Differential fuzzer and minimal counterexample shrinker."""

from __future__ import annotations

import ast
import random
import time
import zlib
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import seed as h_seed
from hypothesis.errors import HypothesisException

from specguard.models import (
    Counterexample,
    ExecutionOutcome,
    FunctionDiff,
    FunctionVerificationResult,
)
from specguard.sandbox import SandboxRunner, make_sandbox
from specguard.type_inference import strategy_for_params


def _classify_mismatch(old_out: ExecutionOutcome, new_out: ExecutionOutcome) -> str:
    if new_out.timed_out and not old_out.timed_out:
        return "timeout_regression"
    if old_out.ok and not new_out.ok:
        return "exception_regression"
    return "return_divergence"


def _mine_literals(*sources: str):
    ints, floats, strs = set(), set(), set()
    for src in sources:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and not isinstance(n.value, bool) and n.value is not None:
                v = n.value
                if isinstance(v, int):
                    ints.update({v - 1, v, v + 1})
                elif isinstance(v, float):
                    floats.update({v - 1.0, v, v + 1.0})
                elif isinstance(v, str) and len(v) <= 24:
                    strs.add(v)
    return sorted(ints), sorted(floats), sorted(strs)


def _mined_inputs(diff: FunctionDiff, base_sample: Dict[str, Any], limit: int = 80, seed: int = 0) -> List[Dict[str, Any]]:
    ints, floats, strs = _mine_literals(diff.old_source, diff.new_source)
    rng = random.Random(seed)
    pools: Dict[str, List[Any]] = {}
    for p in diff.params:
        if p.inferred_type == "int":
            pools[p.name] = ints
        elif p.inferred_type == "float":
            pools[p.name] = floats + [float(i) for i in ints]
        elif p.inferred_type == "str":
            pools[p.name] = strs
    out: List[Dict[str, Any]] = []
    for _ in range(limit):
        cand = dict(base_sample)
        for name, pool in pools.items():
            if pool and rng.random() < 0.7:
                cand[name] = rng.choice(pool)
        out.append(cand)
    return out


def _generate_inputs(diff: FunctionDiff, max_examples: int, seed: Optional[int] = None) -> List[Dict[str, Any]]:
    """Use Hypothesis to sample adversarial inputs for the modified function."""
    strategy = strategy_for_params(diff.params)
    collected: List[Dict[str, Any]] = []
    seen_reprs = set()

    @settings(
        max_examples=max_examples,
        phases=[Phase.explicit, Phase.generate],
        suppress_health_check=list(HealthCheck),
        database=None,
        deadline=None,
    )
    def _collect(sample: Dict[str, Any]) -> None:
        key = repr(sample)
        if key not in seen_reprs:
            seen_reprs.add(key)
            collected.append(sample)

    try:
        test_fn = given(strategy)(_collect)
        if seed is not None:
            test_fn = h_seed(seed)(test_fn)
        test_fn()
    except HypothesisException:
        pass

    if collected:
        collected.extend(_mined_inputs(diff, collected[0], seed=seed or 0))
    return collected


def _shrink_value(val: Any) -> List[Any]:
    """Produce simpler candidate values for deterministic counterexample shrinking."""
    candidates: List[Any] = []
    if isinstance(val, bool):
        if val:
            candidates.append(False)
    elif isinstance(val, int):
        if val != 0:
            candidates.append(0)
        if abs(val) > 1:
            candidates.append(1 if val > 0 else -1)
            candidates.append(val // 2)
    elif isinstance(val, float):
        if val != 0.0:
            candidates.append(0.0)
        if abs(val) > 1.0:
            candidates.append(1.0 if val > 0 else -1.0)
    elif isinstance(val, Decimal):
        if val != Decimal("0.00"):
            candidates.append(Decimal("0.00"))
        if abs(val) > Decimal("1.00"):
            candidates.append(Decimal("1.00") if val > 0 else Decimal("-1.00"))
    elif isinstance(val, str):
        if val != "":
            candidates.append("")
        if len(val) > 1:
            candidates.append(val[:1])
            candidates.append(val[: len(val) // 2])
    elif isinstance(val, list):
        if len(val) > 0:
            candidates.append([])
        if len(val) > 1:
            candidates.append(val[:1])
            candidates.append(val[: len(val) // 2])
    elif isinstance(val, dict):
        if len(val) > 0:
            candidates.append({})
    return candidates


def _shrink_counterexample(
    diff: FunctionDiff,
    failing_input: Dict[str, Any],
    sandbox: Any,
    max_evals: int = 60,
) -> Tuple[Dict[str, Any], ExecutionOutcome, ExecutionOutcome]:
    """Shrink a failing input dict down to the smallest reproducing counterexample."""
    best_input = dict(failing_input)
    best_old = sandbox.evaluate_one(
        diff.old_module_source, diff.qualname, best_input, root=diff.old_root, rel_path=diff.file_path
    )
    best_new = sandbox.evaluate_one(
        diff.new_module_source, diff.qualname, best_input, root=diff.new_root, rel_path=diff.file_path
    )

    evals = 0
    improved = True
    while improved and evals < max_evals:
        improved = False
        for param_name, current_val in list(best_input.items()):
            for candidate_val in _shrink_value(current_val):
                if evals >= max_evals:
                    break
                evals += 1
                trial = dict(best_input)
                trial[param_name] = candidate_val
                trial_old = sandbox.evaluate_one(
                    diff.old_module_source, diff.qualname, trial, root=diff.old_root, rel_path=diff.file_path
                )
                trial_new = sandbox.evaluate_one(
                    diff.new_module_source, diff.qualname, trial, root=diff.new_root, rel_path=diff.file_path
                )
                if not trial_old.matches(trial_new):
                    best_input = trial
                    best_old = trial_old
                    best_new = trial_new
                    improved = True
                    break
            if improved:
                break

    return best_input, best_old, best_new


_INCONCLUSIVE_EXCEPTIONS = {
    "SandboxCrash",
    "Unsupported",
    "ModuleNotFoundError",
    "ImportError",
    "PermissionError",
    "FileNotFoundError",
}


def _check_inconclusive(outcomes: List[ExecutionOutcome]) -> Optional[str]:
    if outcomes and all(o.exception_type in _INCONCLUSIVE_EXCEPTIONS for o in outcomes):
        first = outcomes[0]
        msg = f": {first.exception_message}" if first.exception_message else ""
        return f"{first.exception_type}{msg}"
    return None


def verify_function_diff(
    diff: FunctionDiff,
    max_examples: int = 200,
    timeout_s: int = 2,
    seed: Optional[int] = None,
    sandbox_mode: str = "local",
    docker_image: str = "python:3.12-slim",
) -> FunctionVerificationResult:
    """Fuzz a single modified function and return its differential verification result."""
    start = time.perf_counter()
    sandbox, _ = make_sandbox(mode=sandbox_mode, per_call_timeout_s=timeout_s, image=docker_image)

    if seed is None:
        seed = zlib.crc32((diff.old_source + "\x00" + diff.new_source).encode("utf-8")) & 0xFFFFFFFF

    inputs = _generate_inputs(diff, max_examples=max_examples, seed=seed)
    if not inputs:
        inputs = [{}]

    old_outcomes = sandbox.evaluate_batch(
        diff.old_module_source, diff.qualname, inputs, root=diff.old_root, rel_path=diff.file_path
    )
    new_outcomes = sandbox.evaluate_batch(
        diff.new_module_source, diff.qualname, inputs, root=diff.new_root, rel_path=diff.file_path
    )

    inc_reason = _check_inconclusive(old_outcomes) or _check_inconclusive(new_outcomes)
    if inc_reason is not None:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return FunctionVerificationResult(
            file_path=diff.file_path,
            function_name=diff.function_name,
            qualname=diff.qualname,
            inputs_tested=0,
            duration_ms=round(elapsed_ms, 2),
            passed=False,
            inconclusive_reason=inc_reason,
            seed=seed,
        )

    for idx, (sample, old_out, new_out) in enumerate(zip(inputs, old_outcomes, new_outcomes), start=1):
        if not old_out.matches(new_out):
            min_input, min_old, min_new = _shrink_counterexample(diff, sample, sandbox)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return FunctionVerificationResult(
                file_path=diff.file_path,
                function_name=diff.function_name,
                qualname=diff.qualname,
                inputs_tested=idx,
                duration_ms=round(elapsed_ms, 2),
                passed=False,
                seed=seed,
                counterexample=Counterexample(
                    inputs=min_input,
                    old_outcome=min_old,
                    new_outcome=min_new,
                    mismatch_kind=_classify_mismatch(min_old, min_new),
                ),
            )

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return FunctionVerificationResult(
        file_path=diff.file_path,
        function_name=diff.function_name,
        qualname=diff.qualname,
        inputs_tested=len(inputs),
        duration_ms=round(elapsed_ms, 2),
        passed=True,
        seed=seed,
    )
