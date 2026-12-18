"""Tests for cross-module AST call graph, blast radius, and contract checks."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from specguard.call_graph import RepoCallGraph, analyze_blast_radius
from specguard.cli import main as cli_main
from specguard.differ import diff_git_repo
from specguard.fuzzer import verify_function_diff


def _create_sample_repo(root: Path) -> None:
    (root / "billing").mkdir()
    (root / "checkout").mkdir()
    (root / "api" / "routes").mkdir(parents=True)
    (root / "workers").mkdir()

    (root / "billing" / "__init__.py").write_text("", encoding="utf-8")
    (root / "checkout" / "__init__.py").write_text("", encoding="utf-8")
    (root / "api" / "__init__.py").write_text("", encoding="utf-8")
    (root / "api" / "routes" / "__init__.py").write_text("", encoding="utf-8")
    (root / "workers" / "__init__.py").write_text("", encoding="utf-8")

    (root / "billing" / "pricing.py").write_text(
        "from decimal import Decimal\n"
        "def calculate_discount(subtotal: Decimal, item_count: int) -> Decimal:\n"
        "    if subtotal <= 0 or item_count <= 0:\n"
        "        return Decimal('0.00')\n"
        "    return subtotal / item_count\n",
        encoding="utf-8",
    )
    (root / "checkout" / "invoice.py").write_text(
        "from billing.pricing import calculate_discount\n"
        "def generate_receipt(subtotal, item_count):\n"
        "    return calculate_discount(subtotal, item_count)\n",
        encoding="utf-8",
    )
    (root / "api" / "routes" / "cart.py").write_text(
        "from checkout.invoice import generate_receipt\n"
        "def post(fn):\n"
        "    return fn\n"
        "@post\n"
        "def checkout_route(subtotal, item_count):\n"
        "    return generate_receipt(subtotal, item_count)\n",
        encoding="utf-8",
    )
    (root / "workers" / "safe_batch.py").write_text(
        "from billing import pricing\n"
        "def run_safe_batch(subtotal, item_count):\n"
        "    try:\n"
        "        return pricing.calculate_discount(subtotal, item_count)\n"
        "    except ZeroDivisionError:\n"
        "        return None\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=root, check=True, capture_output=True)


class TestCallGraph(unittest.TestCase):
    def test_transitive_blast_radius_and_exception_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _create_sample_repo(repo)

            # Introduce DivisionByZero regression in billing/pricing.py
            (repo / "billing" / "pricing.py").write_text(
                "from decimal import Decimal\n"
                "def calculate_discount(subtotal: Decimal, item_count: int) -> Decimal:\n"
                "    if subtotal <= 0:\n"
                "        return Decimal('0.00')\n"
                "    return subtotal / item_count\n",
                encoding="utf-8",
            )

            diffs = diff_git_repo(repo, base_ref="HEAD", head_ref="WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], max_examples=80, seed=123)
            self.assertFalse(res.passed)

            graph = RepoCallGraph.from_repo(repo)
            br = analyze_blast_radius(graph, diffs[0], verification_result=res)

            self.assertEqual(br.total_callers, 3)
            self.assertEqual(
                set(br.affected_modules),
                {"api/routes/cart.py", "checkout/invoice.py", "workers/safe_batch.py"},
            )

            by_id = {c.caller_id: c for c in br.callers}
            self.assertEqual(by_id["checkout/invoice.py::generate_receipt"].hop_distance, 1)
            self.assertFalse(by_id["checkout/invoice.py::generate_receipt"].handles_exception)
            self.assertEqual(by_id["checkout/invoice.py::generate_receipt"].risk_level, "HIGH")

            self.assertEqual(by_id["api/routes/cart.py::checkout_route"].hop_distance, 2)
            self.assertTrue(by_id["api/routes/cart.py::checkout_route"].is_entrypoint)
            self.assertEqual(by_id["api/routes/cart.py::checkout_route"].risk_level, "HIGH")

            # workers/safe_batch.py catches ZeroDivisionError (which covers Decimal DivisionByZero)
            self.assertTrue(by_id["workers/safe_batch.py::run_safe_batch"].handles_exception)
            self.assertEqual(by_id["workers/safe_batch.py::run_safe_batch"].risk_level, "MEDIUM")

            # Should record uncaught_exception contract break for the 2 unhandled callers
            uncaught = [cb for cb in br.contract_breaks if cb.kind == "uncaught_exception"]
            self.assertEqual(len(uncaught), 1)
            self.assertEqual(len(uncaught[0].affected_callers), 2)

            # Full CLI verify should exit 1
            exit_code = cli_main(["verify", "--repo", str(repo), "--max-examples", "60", "--seed", "123"])
            self.assertEqual(exit_code, 1)

    def test_static_signature_and_return_type_breaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            _create_sample_repo(repo)

            (repo / "billing" / "pricing.py").write_text(
                "from decimal import Decimal\n"
                "from typing import Optional\n"
                "def calculate_discount(subtotal: Decimal, item_count: int, currency: str) -> Optional[Decimal]:\n"
                "    if subtotal <= 0 or item_count <= 0:\n"
                "        return Decimal('0.00')\n"
                "    return subtotal / item_count\n",
                encoding="utf-8",
            )

            diffs = diff_git_repo(repo, base_ref="HEAD", head_ref="WORKTREE")
            graph = RepoCallGraph.from_repo(repo)
            br = analyze_blast_radius(graph, diffs[0], verification_result=None)

            kinds = {cb.kind for cb in br.contract_breaks}
            self.assertIn("signature_break", kinds)
            self.assertIn("return_type_shift", kinds)


if __name__ == "__main__":
    unittest.main()
