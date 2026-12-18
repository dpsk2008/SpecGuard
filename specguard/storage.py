"""Persistent verification run history storage (SQLite)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from specguard.models import VerificationReport


class HistoryStore:
    """Stores and retrieves SpecGuard verification runs in SQLite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS verification_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    base_ref TEXT NOT NULL,
                    head_ref TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    failure_count INTEGER NOT NULL,
                    report_json TEXT NOT NULL
                );
                """
            )

    def save_run(self, report: VerificationReport, report_dict: Dict[str, Any]) -> int:
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO verification_runs (created_at, base_ref, head_ref, passed, failure_count, report_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    report.base_ref,
                    report.head_ref,
                    1 if report.passed else 0,
                    report.failure_count,
                    json.dumps(report_dict),
                ),
            )
            return int(cur.lastrowid)

    def list_runs(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, created_at, base_ref, head_ref, passed, failure_count, report_json "
                "FROM verification_runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        results: List[Dict[str, Any]] = []
        for row in rows:
            results.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "base_ref": row["base_ref"],
                    "head_ref": row["head_ref"],
                    "passed": bool(row["passed"]),
                    "failure_count": row["failure_count"],
                    "report": json.loads(row["report_json"]),
                }
            )
        return results
