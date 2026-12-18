"""Tests for SQL Scale-Cliff Simulator and HistoryStore persistence."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from specguard.cli import main as cli_main
from specguard.sql_analyzer import analyze_sql_query, extract_sql_queries
from specguard.storage import HistoryStore


class TestSQLAnalyzer(unittest.TestCase):
    def test_extract_sql_queries_from_function(self) -> None:
        src = (
            "def fetch_user_invoices(cursor, user_id: int):\n"
            "    q = 'SELECT id, payload FROM invoices WHERE user_id = %s AND status = %s'\n"
            "    return cursor.execute(q, (user_id, 'PENDING')).fetchall()\n"
        )
        queries = extract_sql_queries(src, function_name="fetch_user_invoices")
        self.assertEqual(len(queries), 1)
        self.assertIn("FROM invoices", queries[0])

    def test_detects_scale_cliff_without_index_and_passes_with_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "schema.sql").write_text(
                "CREATE TABLE invoices (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL);\n",
                encoding="utf-8",
            )

            q = "SELECT id, payload FROM invoices WHERE user_id = %s AND status = %s"
            unindexed = analyze_sql_query(
                q,
                file_path="billing/queries.py",
                function_name="fetch_user_invoices",
                repo_path=repo,
                small_rows=100,
                large_rows=10_000,
            )
            assert unindexed is not None
            self.assertTrue(unindexed.is_full_scan)
            self.assertEqual(unindexed.severity, "CRITICAL")
            self.assertIn("CREATE INDEX", unindexed.suggested_index or "")

            # Now add the suggested index to schema.sql and verify it passes
            (repo / "schema.sql").write_text(
                "CREATE TABLE invoices (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL);\n"
                "CREATE INDEX idx_invoices_user_id_status ON invoices(user_id, status);\n",
                encoding="utf-8",
            )
            indexed = analyze_sql_query(
                q,
                file_path="billing/queries.py",
                function_name="fetch_user_invoices",
                repo_path=repo,
                small_rows=100,
                large_rows=10_000,
            )
            assert indexed is not None
            self.assertFalse(indexed.is_full_scan)
            self.assertEqual(indexed.severity, "OK")
            self.assertIn("USING INDEX", indexed.plan_summary.upper())

    def test_cli_verify_detects_sql_scale_cliff_and_saves_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            (repo / "queries.py").write_text(
                "def fetch_orders(conn, user_id: int):\n"
                "    return []\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            subprocess.run(["git", "add", "queries.py"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            # Modify query to introduce an unindexed WHERE scan
            (repo / "queries.py").write_text(
                "def fetch_orders(conn, user_id: int):\n"
                "    sql = 'SELECT id, payload FROM orders WHERE user_id = ? AND status = ?'\n"
                "    return conn.execute(sql, (user_id, 'PENDING')).fetchall()\n",
                encoding="utf-8",
            )

            exit_code = cli_main(["verify", "--repo", str(repo), "--max-examples", "10", "--seed", "1"])
            self.assertEqual(exit_code, 1)

            history_db = repo / ".specguard" / "history.db"
            self.assertTrue(history_db.exists())
            runs = HistoryStore(history_db).list_runs()
            self.assertEqual(len(runs), 1)
            self.assertFalse(runs[0]["passed"])
            self.assertEqual(len(runs[0]["report"]["sql_findings"]), 1)


if __name__ == "__main__":
    unittest.main()
