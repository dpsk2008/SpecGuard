"""Reproducible seeded-bug benchmark runner for SpecGuard (T5.1)."""

from __future__ import annotations

import time

from benchmarks.corpus import CORPUS_MODULES, PRESERVING_REFACTORS
from benchmarks.mutate import generate_mutants
from specguard.differ import diff_sources
from specguard.fuzzer import verify_function_diff


def main() -> None:
    mutants = generate_mutants(CORPUS_MODULES, target_count=30, seed=2026)
    detected = 0
    total_time = 0.0

    for file_path, qualname, old_src, new_src in mutants:
        diffs = diff_sources(old_src, new_src, file_path=file_path)
        if not diffs:
            continue
        t0 = time.perf_counter()
        res = verify_function_diff(diffs[0], max_examples=120)
        total_time += time.perf_counter() - t0
        if not res.passed and res.inconclusive_reason is None:
            detected += 1

    false_alarms = 0
    for file_path, old_src, new_src in PRESERVING_REFACTORS:
        diffs = diff_sources(old_src, new_src, file_path=file_path)
        if not diffs:
            continue
        t0 = time.perf_counter()
        res = verify_function_diff(diffs[0], max_examples=120)
        total_time += time.perf_counter() - t0
        if not res.passed and res.inconclusive_reason is None:
            false_alarms += 1

    total_funcs = len(mutants) + len(PRESERVING_REFACTORS)
    pct = round((detected / max(1, len(mutants))) * 100, 1)
    avg_s = round(total_time / max(1, total_funcs), 3)

    print(
        f"detected {detected} of {len(mutants)} injected regressions ({pct}%), "
        f"false alarms {false_alarms} of {len(PRESERVING_REFACTORS)}, "
        f"average {avg_s}s per function"
    )


if __name__ == "__main__":
    main()
