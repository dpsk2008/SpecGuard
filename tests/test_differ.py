"""Tests for AST-based function diffing."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from specguard.differ import diff_git_repo, diff_sources


class TestDiffer(unittest.TestCase):
    def test_ignores_whitespace_and_comment_only_changes(self) -> None:
        old = "def add(a: int, b: int) -> int:\n    return a + b\n"
        new = "def add(a: int, b: int) -> int:\n    # added comment\n    return a  +  b\n"
        self.assertEqual(diff_sources(old, new, "math.py"), [])

    def test_detects_modified_function_and_class_method(self) -> None:
        old = (
            "def f(x: int) -> int:\n"
            "    return x + 1\n\n"
            "class Calc:\n"
            "    def mul(self, a: int, b: int) -> int:\n"
            "        return a * b\n"
        )
        new = (
            "def f(x: int) -> int:\n"
            "    return x + 2\n\n"
            "class Calc:\n"
            "    def mul(self, a: int, b: int) -> int:\n"
            "        return a * b\n"
        )
        diffs = diff_sources(old, new, "calc.py")
        self.assertEqual(len(diffs), 1)
        self.assertEqual(diffs[0].qualname, "f")
        self.assertEqual(diffs[0].params[0].name, "x")
        self.assertEqual(diffs[0].params[0].inferred_type, "int")

    def test_diff_git_repo_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)

            target = repo / "pricing.py"
            target.write_text("def discount(x: int) -> int:\n    return max(0, x - 5)\n", encoding="utf-8")
            subprocess.run(["git", "add", "pricing.py"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            target.write_text("def discount(x: int) -> int:\n    return x - 5\n", encoding="utf-8")
            diffs = diff_git_repo(repo, base_ref="HEAD", head_ref="WORKTREE")
            self.assertEqual(len(diffs), 1)
            self.assertEqual(diffs[0].file_path, "pricing.py")
            self.assertEqual(diffs[0].function_name, "discount")


if __name__ == "__main__":
    unittest.main()
