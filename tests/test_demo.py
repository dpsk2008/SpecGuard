"""End-to-end test for the built-in `specguard demo` command."""

import unittest

from specguard.cli import main as cli_main
from specguard.demo import run_demo


class TestDemo(unittest.TestCase):
    def test_run_demo_populates_all_three_stages(self) -> None:
        report = run_demo(serve_dashboard=False)
        self.assertFalse(report.passed)
        self.assertGreaterEqual(len(report.results), 2)
        self.assertTrue(any(not r.passed for r in report.results))
        self.assertTrue(any(r.blast_radius and r.blast_radius.total_callers >= 2 for r in report.results))
        self.assertGreaterEqual(len(report.sql_findings), 1)
        self.assertEqual(report.sql_findings[0].severity, "CRITICAL")
        self.assertIsNotNone(report.ai_summary)

    def test_cli_demo_no_dashboard_exits_zero(self) -> None:
        code = cli_main(["demo", "--no-dashboard"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
