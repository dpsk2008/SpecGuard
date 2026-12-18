"""Tests for the AI root-cause explainer and 3-panel interactive dashboard."""

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from specguard.ai_explainer import explain_report
from specguard.dashboard import create_dashboard_server
from specguard.models import (
    Counterexample,
    ExecutionOutcome,
    FunctionVerificationResult,
    QueryFinding,
    VerificationReport,
)
from specguard.storage import HistoryStore


def _sample_failed_report() -> VerificationReport:
    cx = Counterexample(
        inputs={"subtotal": 0, "item_count": 0},
        old_outcome=ExecutionOutcome(ok=True, return_repr="0.0", return_type="float"),
        new_outcome=ExecutionOutcome(
            ok=False,
            exception_type="ZeroDivisionError",
            exception_message="division by zero",
        ),
        mismatch_kind="exception_regression",
    )
    res = FunctionVerificationResult(
        file_path="billing/pricing.py",
        function_name="calculate_discount",
        qualname="calculate_discount",
        inputs_tested=12,
        duration_ms=42.5,
        passed=False,
        counterexample=cx,
    )
    sql = QueryFinding(
        file_path="billing/queries.py",
        function_name="fetch_user_invoices",
        query_sql="SELECT * FROM invoices WHERE user_id = ? AND status = ?",
        table_name="invoices",
        plan_summary="SCAN invoices",
        is_full_scan=True,
        small_rows=100,
        small_ms=0.015,
        large_rows=20000,
        large_ms=0.48,
        slowdown_factor=32.0,
        suggested_index="CREATE INDEX idx_invoices_user_id_status ON invoices(user_id, status);",
        severity="CRITICAL",
    )
    return VerificationReport(base_ref="main", head_ref="feat/promo", results=[res], sql_findings=[sql])


class TestAIAndDashboard(unittest.TestCase):
    def test_ai_explainer_deterministic_fallback(self) -> None:
        report = _sample_failed_report()
        with patch.dict(os.environ, {}, clear=True):
            summary = explain_report(report)
        self.assertIn("ZeroDivisionError", summary)
        self.assertIn("CREATE INDEX idx_invoices_user_id_status", summary)

    def test_ai_explainer_uses_gemini_when_key_present(self) -> None:
        report = _sample_failed_report()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=True):
            with patch("specguard.ai_explainer._call_gemini", return_value="Gemini Mock Fix") as mock_gem:
                summary = explain_report(report, provider="gemini")
        self.assertEqual(summary, "Gemini Mock Fix")
        mock_gem.assert_called_once()

    def test_dashboard_serves_html_and_api_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            report = _sample_failed_report()
            report.ai_summary = explain_report(report)

            store = HistoryStore(repo / ".specguard" / "history.db")
            store.save_run(
                report,
                {
                    "base_ref": report.base_ref,
                    "head_ref": report.head_ref,
                    "passed": report.passed,
                    "failure_count": report.failure_count,
                    "ai_summary": report.ai_summary,
                    "results": [],
                    "sql_findings": [],
                },
            )

            server = create_dashboard_server(repo, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("SPECGUARD", html)
                    self.assertIn("1. Blast-Radius Graph", html)

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(len(data["runs"]), 1)
                    self.assertFalse(data["runs"][0]["passed"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
