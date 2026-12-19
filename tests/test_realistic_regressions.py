"""Realistic regression tests (T1.1) exposing silent PASS bugs and edge cases."""

import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

from specguard.call_graph import RepoCallGraph, analyze_blast_radius
from specguard.cli import main as cli_main
from specguard.differ import diff_git_repo
from specguard.fuzzer import verify_function_diff


def make_repo(base: dict, head: dict) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="sg_test_"))

    def write(files):
        for rel, text in files.items():
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text), encoding="utf-8")

    def run(*a):
        subprocess.run(a, cwd=tmp, check=True, capture_output=True)

    run("git", "init", "-q")
    run("git", "config", "user.email", "t@t.t")
    run("git", "config", "user.name", "t")
    write(base)
    run("git", "add", "-A")
    run("git", "commit", "-qm", "base")
    write(head)
    return tmp


class TestRealisticRegressions(unittest.TestCase):
    def tearDown(self) -> None:
        pass

    def test_a_sibling_import_regression(self) -> None:
        repo = make_repo(
            base={
                "app/__init__.py": "",
                "app/util.py": "def helper(n: int) -> int:\n    return n + 1\n",
                "app/core.py": "from app.util import helper\ndef compute(n: int) -> int:\n    return helper(n)\n",
            },
            head={
                "app/core.py": "from app.util import helper\ndef compute(n: int) -> int:\n    return helper(n) + 99\n",
            },
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
            assert res.counterexample is not None
            self.assertEqual(res.counterexample.inputs["n"], 0)
            self.assertEqual(res.counterexample.old_outcome.return_repr, "1")
            self.assertEqual(res.counterexample.new_outcome.return_repr, "100")
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_b_class_method_removed_guard(self) -> None:
        repo = make_repo(
            base={
                "svc.py": (
                    "class Svc:\n"
                    "    def total(self, qty: int) -> int:\n"
                    "        if qty < 0:\n"
                    "            return 0\n"
                    "        return qty * 10\n"
                )
            },
            head={
                "svc.py": (
                    "class Svc:\n"
                    "    def total(self, qty: int) -> int:\n"
                    "        return qty * 10\n"
                )
            },
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
            assert res.counterexample is not None
            self.assertEqual(res.counterexample.inputs["qty"], -1)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_c_narrow_literal_trigger(self) -> None:
        repo = make_repo(
            base={
                "pricing.py": (
                    "def price(code: str, qty: int) -> int:\n"
                    "    if code == 'VIP-9' and qty > 500:\n"
                    "        return qty * 8\n"
                    "    return qty * 10\n"
                )
            },
            head={
                "pricing.py": (
                    "def price(code: str, qty: int) -> int:\n"
                    "    if code == 'VIP-9' and qty > 500:\n"
                    "        return qty * 5\n"
                    "    return qty * 10\n"
                )
            },
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_d_async_function_regression(self) -> None:
        repo = make_repo(
            base={"api.py": "async def fetch(n: int) -> int:\n    return n + 1\n"},
            head={"api.py": "async def fetch(n: int) -> int:\n    return n + 2\n"},
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_e_deleted_function_with_caller(self) -> None:
        repo = make_repo(
            base={
                "lib.py": "def legacy_fn(x: int) -> int:\n    return x\n",
                "caller.py": "from lib import legacy_fn\ndef run(x: int) -> int:\n    return legacy_fn(x)\n",
            },
            head={
                "lib.py": "def other_fn(x: int) -> int:\n    return x\n",
            },
        )
        try:
            exit_code = cli_main(["verify", "--repo", str(repo), "--no-save", "--json"])
            self.assertEqual(exit_code, 1)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_f_docstring_only_change_ignored(self) -> None:
        repo = make_repo(
            base={"m.py": 'def f(x: int) -> int:\n    """Old doc."""\n    return x + 1\n'},
            head={"m.py": 'def f(x: int) -> int:\n    """Updated doc."""\n    return x + 1\n'},
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(diffs, [])
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_g_pure_refactor_passes(self) -> None:
        repo = make_repo(
            base={"m.py": "def f(x: int) -> int:\n    y = x + 1\n    return y\n"},
            head={"m.py": "def f(x: int) -> int:\n    return x + 1\n"},
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], seed=1)
            self.assertTrue(res.passed)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_h_missing_import_is_inconclusive_not_passed(self) -> None:
        repo = make_repo(
            base={"m.py": "import nonexistent_pkg_xyz\ndef f(x: int) -> int:\n    return x + 1\n"},
            head={"m.py": "import nonexistent_pkg_xyz\ndef f(x: int) -> int:\n    return x + 2\n"},
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            self.assertEqual(len(diffs), 1)
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
            self.assertIsNotNone(res.inconclusive_reason)
        finally:
            shutil.rmtree(repo, ignore_errors=True)

    def test_i_mined_integer_literal_trigger(self) -> None:
        repo = make_repo(
            base={
                "pricing.py": (
                    "def quote(n: int) -> int:\n"
                    "    if n == 37:\n"
                    "        return 100\n"
                    "    return n * 2\n"
                )
            },
            head={
                "pricing.py": (
                    "def quote(n: int) -> int:\n"
                    "    if n == 37:\n"
                    "        return -1\n"
                    "    return n * 2\n"
                )
            },
        )
        try:
            diffs = diff_git_repo(repo, "HEAD", "WORKTREE")
            res = verify_function_diff(diffs[0], seed=1)
            self.assertFalse(res.passed)
            assert res.counterexample is not None
            self.assertEqual(res.counterexample.inputs["n"], 37)
        finally:
            shutil.rmtree(repo, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
