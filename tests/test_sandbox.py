"""Tests for the resource-capped subprocess sandbox."""

import unittest
from decimal import Decimal

from specguard.sandbox import SandboxRunner


class TestSandbox(unittest.TestCase):
    def test_evaluates_return_and_decimal_roundtrip(self) -> None:
        mod = (
            "from decimal import Decimal\n"
            "def add_tax(amount: Decimal) -> Decimal:\n"
            "    return amount * Decimal('1.10')\n"
        )
        runner = SandboxRunner(per_call_timeout_s=2)
        out = runner.evaluate_one(mod, "add_tax", {"amount": Decimal("10.00")})
        self.assertTrue(out.ok)
        self.assertEqual(out.return_type, "Decimal")
        self.assertIn("11.00", out.return_repr or "")

    def test_captures_exception(self) -> None:
        mod = "def div(a: int, b: int) -> float:\n    return a / b\n"
        runner = SandboxRunner(per_call_timeout_s=2)
        out = runner.evaluate_one(mod, "div", {"a": 10, "b": 0})
        self.assertFalse(out.ok)
        self.assertEqual(out.exception_type, "ZeroDivisionError")

    def test_enforces_timeout(self) -> None:
        mod = "def spin(x: int) -> int:\n    while True:\n        pass\n"
        runner = SandboxRunner(per_call_timeout_s=1)
        out = runner.evaluate_one(mod, "spin", {"x": 1})
        self.assertFalse(out.ok)
        self.assertTrue(out.timed_out)


if __name__ == "__main__":
    unittest.main()
