"""SQL Scale-Cliff Simulator and Query Plan Analyzer (SQLite local + optional PostgreSQL)."""

from __future__ import annotations

import ast
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from specguard.models import FunctionDiff, QueryFinding

_SQL_KEYWORD_RE = re.compile(r"\b(SELECT|UPDATE|DELETE)\b.*\b(FROM|SET)\b", re.IGNORECASE | re.DOTALL)
_FROM_TABLE_RE = re.compile(r"\bFROM\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)
_UPDATE_TABLE_RE = re.compile(r"\bUPDATE\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)
_WHERE_CLAUSE_RE = re.compile(
    r"\bWHERE\b(.*?)(?:\bORDER\s+BY\b|\bGROUP\s+BY\b|\bLIMIT\b|;|$)",
    re.IGNORECASE | re.DOTALL,
)
_WHERE_COL_RE = re.compile(
    r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:=|!=|<>|<|>|<=|>=|\bIN\b|\bLIKE\b)",
    re.IGNORECASE,
)
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\s*\([^;]+\)\s*;?",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?[a-zA-Z_][a-zA-Z0-9_]*\s+ON\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\([^;]+\)\s*;?",
    re.IGNORECASE | re.DOTALL,
)
_PLACEHOLDER_RE = re.compile(r"(%s|\$\d+|:[a-zA-Z_][a-zA-Z0-9_]*)")


def _extract_string_from_expr(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: List[str] = []
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
            elif isinstance(val, ast.FormattedValue):
                parts.append("?")
        return "".join(parts)
    return None


def extract_sql_queries(source: str, function_name: Optional[str] = None) -> List[str]:
    """Extract SQL query strings from Python source (optionally scoped to one function)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    target_nodes: List[ast.AST] = [tree]
    if function_name:
        target_nodes = []
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == function_name:
                target_nodes.append(node)

    queries: List[str] = []
    seen = set()
    for scope in target_nodes:
        for node in ast.walk(scope):
            text = _extract_string_from_expr(node)
            if text and _SQL_KEYWORD_RE.search(text):
                cleaned = " ".join(text.split())
                if cleaned not in seen:
                    seen.add(cleaned)
                    queries.append(cleaned)
    return queries


def _parse_sql_structure(sql: str) -> Tuple[Optional[str], List[str]]:
    table_match = _FROM_TABLE_RE.search(sql) or _UPDATE_TABLE_RE.search(sql)
    table_name = table_match.group(1) if table_match else None

    where_cols: List[str] = []
    where_match = _WHERE_CLAUSE_RE.search(sql)
    if where_match:
        clause = where_match.group(1)
        for col in _WHERE_COL_RE.findall(clause):
            if col.upper() not in {"AND", "OR", "NOT", "NULL", "TRUE", "FALSE"} and col not in where_cols:
                where_cols.append(col)

    return table_name, where_cols


def _normalize_for_sqlite(sql: str) -> Tuple[str, int]:
    """Convert %s / $1 / :param placeholders to '?' and count parameters."""
    normalized = _PLACEHOLDER_RE.sub("?", sql)
    return normalized, normalized.count("?")


def _collect_repo_ddl(repo_path: Optional[Path]) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Collect CREATE TABLE and CREATE INDEX statements from .sql files in repo_path."""
    tables: Dict[str, str] = {}
    indexes: Dict[str, List[str]] = {}
    if repo_path is None or not repo_path.exists():
        return tables, indexes

    for sql_file in repo_path.rglob("*.sql"):
        if any(p in {".venv", "venv", ".git", "node_modules"} for p in sql_file.parts):
            continue
        content = sql_file.read_text(encoding="utf-8", errors="ignore")
        for m in _CREATE_TABLE_RE.finditer(content):
            tables[m.group(1).lower()] = m.group(0)
        for m in _CREATE_INDEX_RE.finditer(content):
            tbl = m.group(1).lower()
            indexes.setdefault(tbl, []).append(m.group(0))
    return tables, indexes


def _infer_synthetic_ddl(table_name: str, where_cols: List[str]) -> Tuple[str, List[str]]:
    cols = ["id INTEGER PRIMARY KEY"]
    extra_cols = [c for c in where_cols if c.lower() != "id"]
    for c in extra_cols:
        if any(h in c.lower() for h in ("id", "count", "num", "qty", "age", "year")):
            cols.append(f"{c} INTEGER NOT NULL")
        else:
            cols.append(f"{c} TEXT NOT NULL")
    cols.append("payload TEXT NOT NULL")
    ddl = f"CREATE TABLE IF NOT EXISTS {table_name} ({', '.join(cols)});"
    return ddl, ["id"] + extra_cols + ["payload"]


def _populate_synthetic_rows(conn: sqlite3.Connection, table_name: str, col_names: List[str], num_rows: int) -> None:
    non_id_cols = [c for c in col_names if c.lower() != "id"]
    if not non_id_cols:
        conn.executemany(f"INSERT INTO {table_name} DEFAULT VALUES", [() for _ in range(num_rows)])
        conn.commit()
        return

    placeholders = ", ".join("?" for _ in non_id_cols)
    insert_sql = f"INSERT INTO {table_name} ({', '.join(non_id_cols)}) VALUES ({placeholders})"

    rows = []
    for i in range(1, num_rows + 1):
        row = []
        for c in non_id_cols:
            if any(h in c.lower() for h in ("id", "count", "num", "qty", "age", "year")):
                row.append((i % 250) + 1)
            elif "status" in c.lower():
                row.append("PENDING" if i % 10 == 0 else "PAID")
            elif c == "payload":
                row.append(f"row-payload-{i}")
            else:
                row.append(f"val-{i % 100}")
        rows.append(tuple(row))

    conn.executemany(insert_sql, rows)
    conn.commit()


def _benchmark_sqlite_query(
    conn: sqlite3.Connection,
    norm_sql: str,
    param_count: int,
    where_cols: List[str],
) -> Tuple[str, bool, float]:
    params: List[object] = []
    for idx in range(param_count):
        col = where_cols[idx] if idx < len(where_cols) else ""
        if any(h in col.lower() for h in ("id", "count", "num", "qty", "age", "year")):
            params.append(42)
        elif "status" in col.lower():
            params.append("PENDING")
        else:
            params.append("val-1")

    plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {norm_sql}", tuple(params)).fetchall()
    plan_text = " | ".join(str(r[-1]) for r in plan_rows) if plan_rows else "UNKNOWN"
    is_full_scan = any("SCAN " in str(r[-1]).upper() and "USING INDEX" not in str(r[-1]).upper() for r in plan_rows)

    start = time.perf_counter()
    for _ in range(5):
        conn.execute(norm_sql, tuple(params)).fetchall()
    elapsed_ms = ((time.perf_counter() - start) / 5.0) * 1000.0
    return plan_text, is_full_scan, round(elapsed_ms, 3)


def analyze_sql_query(
    query_sql: str,
    file_path: str,
    function_name: str,
    repo_path: Optional[Path] = None,
    small_rows: int = 100,
    large_rows: int = 20_000,
) -> Optional[QueryFinding]:
    """Simulate a SQL query against small vs. large synthetic tables and inspect EXPLAIN plan."""
    table_name, where_cols = _parse_sql_structure(query_sql)
    if not table_name:
        return None

    norm_sql, param_count = _normalize_for_sqlite(query_sql)
    repo_tables, repo_indexes = _collect_repo_ddl(repo_path)
    schema_known = table_name.lower() in repo_tables

    if schema_known:
        create_table_sql = repo_tables[table_name.lower()]
        # Extract column names from repo DDL or fallback to where_cols
        inner = create_table_sql[create_table_sql.index("(") + 1 : create_table_sql.rindex(")")]
        col_names = []
        for line in inner.split(","):
            token = line.strip().split()[0] if line.strip() else ""
            if token and token.upper() not in {"PRIMARY", "FOREIGN", "UNIQUE", "CONSTRAINT", "CHECK"}:
                col_names.append(token.strip('"`[]'))
    else:
        create_table_sql, col_names = _infer_synthetic_ddl(table_name, where_cols)

    index_ddls = repo_indexes.get(table_name.lower(), [])

    with tempfile.TemporaryDirectory(prefix="specguard_sql_") as tmpdir:
        db_small = Path(tmpdir) / "small.db"
        db_large = Path(tmpdir) / "large.db"

        for db_path, n_rows in ((db_small, small_rows), (db_large, large_rows)):
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(create_table_sql)
                for idx_sql in index_ddls:
                    conn.execute(idx_sql)
                _populate_synthetic_rows(conn, table_name, col_names, n_rows)
                plan_text, is_full_scan, latency_ms = _benchmark_sqlite_query(
                    conn, norm_sql, param_count, where_cols
                )
                if n_rows == small_rows:
                    small_ms = latency_ms
                else:
                    large_ms = latency_ms
                    large_plan = plan_text
                    large_full_scan = is_full_scan
            except sqlite3.Error:
                conn.close()
                return None
            conn.close()

    slowdown = round(large_ms / max(small_ms, 0.005), 1)
    suggested_index: Optional[str] = None
    severity = "OK"

    if large_full_scan and where_cols:
        cols_str = ", ".join(where_cols)
        idx_name = f"idx_{table_name}_{'_'.join(where_cols)}"
        if schema_known:
            severity = "CRITICAL"
            suggested_index = f"CREATE INDEX {idx_name} ON {table_name}({cols_str});"
        else:
            severity = "WARNING"
            large_plan = f"{large_plan} (schema unknown, cannot know existing indexes)"
            suggested_index = f"CREATE INDEX {idx_name} ON {table_name}({cols_str});"
    elif large_full_scan:
        severity = "WARNING"

    return QueryFinding(
        file_path=file_path,
        function_name=function_name,
        query_sql=query_sql,
        table_name=table_name,
        plan_summary=large_plan,
        is_full_scan=large_full_scan,
        small_rows=small_rows,
        small_ms=small_ms,
        large_rows=large_rows,
        large_ms=large_ms,
        slowdown_factor=slowdown,
        suggested_index=suggested_index,
        severity=severity,
    )


def analyze_diffs_for_sql(
    diffs: List[FunctionDiff],
    repo_path: Optional[Path] = None,
    small_rows: int = 100,
    large_rows: int = 20_000,
) -> List[QueryFinding]:
    """Scan modified functions for newly added or changed SQL queries (skipping unchanged ones)."""
    findings: List[QueryFinding] = []
    for diff in diffs:
        old_queries = set(extract_sql_queries(diff.old_module_source, function_name=diff.function_name))
        new_queries = extract_sql_queries(diff.new_module_source, function_name=diff.function_name)
        for q in new_queries:
            if q in old_queries:
                continue
            finding = analyze_sql_query(
                q,
                file_path=diff.file_path,
                function_name=diff.qualname,
                repo_path=repo_path,
                small_rows=small_rows,
                large_rows=large_rows,
            )
            if finding is not None:
                findings.append(finding)
    return findings
