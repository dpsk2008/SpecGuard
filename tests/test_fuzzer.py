"""End-to-end tests for differential fuzzing, shrinking, and CLI."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from specguard.cli import main as cli_main
from specguard.differ import diff_sources
from specguard.fuzzer import verify_function_diff


class TestFuzzerAndCLI(unittest.TestCase):
    def test_equivalent_refactor_passes(self) -> None:
        old = (
            "def clamp_positive(x: int) -> int:\n"
            "    if x < 0:\n"
            "        return 0\n"
            "    return x\n"
        )
        new = (
            "def clamp_positive(x: int) -> int:\n"
            "    return max(0, x)\n"
        )
        diffs = diff_sources(old, new, "clamp.py")
        self.assertEqual(len(diffs), 1)
        res = verify_function_diff(diffs[0], max_examples=60, seed=42)
        self.assertTrue(res.passed)
        self.assertIsNone(res.counterexample)

    def test_catches_zero_division_and_shrinks_counterexample(self) -> None:
        old = (
            "from decimal import Decimal\n"
            "def calculate_discount(subtotal: Decimal, item_count: int) -> Decimal:\n"
            "    if subtotal <= 0 or item_count <= 0:\n"
            "        return Decimal('0.00')\n"
            "    return subtotal / item_count\n"
        )
        new = (
            "from decimal import Decimal\n"
            "def calculate_discount(subtotal: Decimal, item_count: int) -> Decimal:\n"
            "    if subtotal <= 0:\n"
            "        return Decimal('0.00')\n"
            "    return subtotal / item_count\n"
        )
        diffs = diff_sources(old, new, "billing/pricing.py")
        res = verify_function_diff(diffs[0], max_examples=80, seed=123)
        self.assertFalse(res.passed)
        assert res.counterexample is not None
        self.assertEqual(res.counterexample.mismatch_kind, "exception_regression")
        self.assertEqual(res.counterexample.new_outcome.exception_type, "DivisionByZero")
        self.assertEqual(res.counterexample.inputs["item_count"], 0)

    def test_cli_verify_files_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            old_file = tmp / "old_pricing.py"
            new_file = tmp / "new_pricing.py"
            old_file.write_text("def avg(total: int, n: int) -> float:\n    return 0.0 if n == 0 else total / n\n")
            new_file.write_text("def avg(total: int, n: int) -> float:\n    return total / n\n")

            exit_code = cli_main(["verify-files", str(old_file), str(new_file), "--max-examples", "60", "--seed", "7"])
            self.assertEqual(exit_code, 1)


if __name__ == "__main__":
    unittest.main()
