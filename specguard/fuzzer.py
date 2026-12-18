"""Differential fuzzer and minimal counterexample shrinker."""

from __future__ import annotations

import time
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
from specguard.sandbox import SandboxRunner
from specguard.type_inference import strategy_for_params


def _classify_mismatch(old_out: ExecutionOutcome, new_out: ExecutionOutcome) -> str:
    if new_out.timed_out and not old_out.timed_out:
        return "timeout_regression"
    if old_out.ok and not new_out.ok:
        return "exception_regression"
    return "return_divergence"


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
    sandbox: SandboxRunner,
) -> Tuple[Dict[str, Any], ExecutionOutcome, ExecutionOutcome]:
    """Shrink a failing input dict down to the smallest reproducing counterexample."""
    best_input = dict(failing_input)
    best_old = sandbox.evaluate_one(diff.old_module_source, diff.qualname, best_input)
    best_new = sandbox.evaluate_one(diff.new_module_source, diff.qualname, best_input)

    improved = True
    while improved:
        improved = False
        for param_name, current_val in list(best_input.items()):
            for candidate_val in _shrink_value(current_val):
                trial = dict(best_input)
                trial[param_name] = candidate_val
                trial_old = sandbox.evaluate_one(diff.old_module_source, diff.qualname, trial)
                trial_new = sandbox.evaluate_one(diff.new_module_source, diff.qualname, trial)
                if not trial_old.matches(trial_new):
                    best_input = trial
                    best_old = trial_old
                    best_new = trial_new
                    improved = True
                    break
            if improved:
                break

    return best_input, best_old, best_new


def verify_function_diff(
    diff: FunctionDiff,
    max_examples: int = 200,
    timeout_s: int = 2,
    seed: Optional[int] = None,
) -> FunctionVerificationResult:
    """Fuzz a single modified function and return its differential verification result."""
    start = time.perf_counter()
    sandbox = SandboxRunner(per_call_timeout_s=timeout_s)

    if any(p.name in ("self", "cls") for p in diff.params):
        pass

    inputs = _generate_inputs(diff, max_examples=max_examples, seed=seed)
    if not inputs:
        inputs = [{}]

    old_outcomes = sandbox.evaluate_batch(diff.old_module_source, diff.qualname, inputs)
    new_outcomes = sandbox.evaluate_batch(diff.new_module_source, diff.qualname, inputs)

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
    )
