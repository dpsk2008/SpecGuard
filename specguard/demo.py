"""Built-in end-to-end demo generator for SpecGuard."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from specguard.call_graph import RepoCallGraph, analyze_blast_radius
from specguard.cli import _print_report, _report_to_dict
from specguard.dashboard import create_dashboard_server
from specguard.differ import diff_git_repo
from specguard.fuzzer import verify_function_diff
from specguard.models import VerificationReport
from specguard.sql_analyzer import analyze_diffs_for_sql
from specguard.ai_explainer import explain_report
from specguard.storage import HistoryStore


def setup_demo_repo(repo_dir: Path) -> None:
    """Create a realistic multi-module repo with both logic and SQL regressions."""
    (repo_dir / "billing").mkdir(parents=True, exist_ok=True)
    (repo_dir / "checkout").mkdir(parents=True, exist_ok=True)
    (repo_dir / "api" / "routes").mkdir(parents=True, exist_ok=True)

    for pkg in ("billing", "checkout", "api", "api/routes"):
        (repo_dir / pkg / "__init__.py").write_text("", encoding="utf-8")

    (repo_dir / "schema.sql").write_text(
        "CREATE TABLE invoices (\n"
        "    id INTEGER PRIMARY KEY,\n"
        "    user_id INTEGER NOT NULL,\n"
        "    status TEXT NOT NULL,\n"
        "    payload TEXT NOT NULL\n"
        ");\n",
        encoding="utf-8",
    )

    (repo_dir / "billing" / "pricing.py").write_text(
        "def calculate_discount(subtotal: float, item_count: int) -> float:\n"
        "    if subtotal <= 0 or item_count <= 0:\n"
        "        return 0.0\n"
        "    return subtotal / item_count\n",
        encoding="utf-8",
    )

    (repo_dir / "billing" / "queries.py").write_text(
        "def fetch_user_invoices(conn, user_id: int):\n"
        "    sql = 'SELECT id, payload FROM invoices WHERE id = ?'\n"
        "    return conn.execute(sql, (user_id,)).fetchall()\n",
        encoding="utf-8",
    )

    (repo_dir / "checkout" / "invoice.py").write_text(
        "from billing.pricing import calculate_discount\n"
        "def generate_receipt(subtotal: float, item_count: int) -> float:\n"
        "    return calculate_discount(subtotal, item_count)\n",
        encoding="utf-8",
    )

    (repo_dir / "api" / "routes" / "cart.py").write_text(
        "from checkout.invoice import generate_receipt\n"
        "def post(fn):\n"
        "    return fn\n"
        "@post\n"
        "def checkout_route(subtotal: float, item_count: int) -> float:\n"
        "    return generate_receipt(subtotal, item_count)\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "demo@specguard.dev"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "SpecGuard Demo"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "baseline"], cwd=repo_dir, check=True, capture_output=True)

    # Introduce a differential regression + an unindexed SQL scale cliff
    (repo_dir / "billing" / "pricing.py").write_text(
        "def calculate_discount(subtotal: float, item_count: int) -> float:\n"
        "    if subtotal <= 0:\n"
        "        return 0.0\n"
        "    return subtotal / item_count\n",
        encoding="utf-8",
    )

    (repo_dir / "billing" / "queries.py").write_text(
        "def fetch_user_invoices(conn, user_id: int):\n"
        "    sql = 'SELECT id, payload FROM invoices WHERE user_id = ? AND status = ?'\n"
        "    return conn.execute(sql, (user_id, 'PENDING')).fetchall()\n",
        encoding="utf-8",
    )


def run_demo(serve_dashboard: bool = True, host: str = "127.0.0.1", port: int = 3000) -> VerificationReport:
    """Run SpecGuard end-to-end on a temporary demo repo and optionally launch the dashboard."""
    with tempfile.TemporaryDirectory(prefix="specguard_demo_") as tmpdir:
        repo = Path(tmpdir)
        setup_demo_repo(repo)

        diffs = diff_git_repo(repo, base_ref="HEAD", head_ref="WORKTREE")
        graph = RepoCallGraph.from_repo(repo)
        report = VerificationReport(base_ref="HEAD", head_ref="WORKTREE")

        for diff in diffs:
            res = verify_function_diff(diff, max_examples=60, seed=42)
            res.blast_radius = analyze_blast_radius(graph, diff, verification_result=res)
            report.results.append(res)

        report.sql_findings = analyze_diffs_for_sql(diffs, repo_path=repo, small_rows=100, large_rows=20_000)
        report.ai_summary = explain_report(report)

        store = HistoryStore(repo / ".specguard" / "history.db")
        store.save_run(report, _report_to_dict(report))

        _print_report(report)

        if serve_dashboard:
            server = create_dashboard_server(repo, host=host, port=port)
            print(f"\nSpecGuard Demo Dashboard running at http://{host}:{port} (Ctrl+C to stop)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()

        return report
