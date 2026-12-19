"""Tests for Phase 4: call-graph coverage, low-confidence callers, and SQL regression diffing."""

import shutil
import tempfile
import unittest
from pathlib import Path

from specguard.call_graph import RepoCallGraph, analyze_blast_radius
from specguard.differ import diff_sources
from specguard.sql_analyzer import analyze_diffs_for_sql


class TestPhase4CallGraphAndSQL(unittest.TestCase):
    def test_call_graph_coverage_and_low_confidence_instance_call(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="sg_p4_cg_"))
        try:
            (tmp / "svc.py").write_text(
                "class Svc:\n"
                "    def compute_unique_total(self, x: int) -> int:\n"
                "        return x + 1\n",
                encoding="utf-8",
            )
            (tmp / "caller.py").write_text(
                "def run(svc):\n"
                "    return svc.compute_unique_total(5)\n",
                encoding="utf-8",
            )
            graph = RepoCallGraph.from_repo(tmp)
            self.assertGreaterEqual(graph.calls_total, 1)
            self.assertGreaterEqual(graph.calls_resolved, 1)

            diffs = diff_sources(
                "class Svc:\n    def compute_unique_total(self, x: int) -> int:\n        return x + 1\n",
                "class Svc:\n    def compute_unique_total(self, x: int) -> int:\n        return x + 2\n",
                file_path="svc.py",
            )
            br = analyze_blast_radius(graph, diffs[0])
            self.assertEqual(br.total_callers, 1)
            self.assertEqual(br.callers[0].caller_id, "caller.py::run")
            self.assertEqual(br.callers[0].confidence, "low")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_sql_skips_unchanged_query_and_caps_unknown_schema_at_warning(self) -> None:
        old_src = (
            "def f(conn, user_id: int, flag: bool):\n"
            "    q = 'SELECT id FROM orders WHERE user_id = ?'\n"
            "    return conn.execute(q, (user_id,)).fetchall()\n"
        )
        # Unchanged query -> 0 findings
        new_same_sql = (
            "def f(conn, user_id: int, flag: bool):\n"
            "    q = 'SELECT id FROM orders WHERE user_id = ?'\n"
            "    if flag:\n"
            "        return []\n"
            "    return conn.execute(q, (user_id,)).fetchall()\n"
        )
        diffs_same = diff_sources(old_src, new_same_sql, file_path="q.py")
        self.assertEqual(analyze_diffs_for_sql(diffs_same, repo_path=None), [])

        # New query without schema file -> WARNING (not CRITICAL)
        new_added_sql = (
            "def f(conn, user_id: int, flag: bool):\n"
            "    q = 'SELECT id FROM invoices WHERE user_id = ? AND status = ?'\n"
            "    return conn.execute(q, (user_id, 'PENDING')).fetchall()\n"
        )
        diffs_new = diff_sources(old_src, new_added_sql, file_path="q.py")
        findings_no_schema = analyze_diffs_for_sql(diffs_new, repo_path=None, small_rows=50, large_rows=500)
        self.assertEqual(len(findings_no_schema), 1)
        self.assertEqual(findings_no_schema[0].severity, "WARNING")
        self.assertIn("schema unknown", findings_no_schema[0].plan_summary)

        # Same new query WITH schema file -> CRITICAL
        tmp = Path(tempfile.mkdtemp(prefix="sg_p4_sql_"))
        try:
            (tmp / "schema.sql").write_text(
                "CREATE TABLE invoices (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL);\n",
                encoding="utf-8",
            )
            findings_with_schema = analyze_diffs_for_sql(diffs_new, repo_path=tmp, small_rows=50, large_rows=500)
            self.assertEqual(len(findings_with_schema), 1)
            self.assertEqual(findings_with_schema[0].severity, "CRITICAL")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
