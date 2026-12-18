"""Interactive 3-panel web dashboard for inspecting SpecGuard verification runs."""

from __future__ import annotations

import json
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from specguard.storage import HistoryStore

_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SpecGuard — Verification Dashboard</title>
  <style>
    :root {
      --bg: #0b0f17;
      --panel: #121826;
      --panel-alt: #182133;
      --border: #263147;
      --text: #e6edf7;
      --muted: #8b9bb4;
      --red: #f87171;
      --red-bg: rgba(248, 113, 113, 0.14);
      --green: #34d399;
      --green-bg: rgba(52, 211, 153, 0.14);
      --amber: #fbbf24;
      --amber-bg: rgba(251, 191, 36, 0.14);
      --blue: #60a5fa;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg); color: var(--text); line-height: 1.5;
    }
    header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 14px 24px; border-bottom: 1px solid var(--border); background: var(--panel);
    }
    .brand { display: flex; align-items: center; gap: 12px; font-weight: 700; font-size: 1.05rem; letter-spacing: 0.02em; }
    .controls { display: flex; align-items: center; gap: 12px; }
    select {
      background: var(--panel-alt); color: var(--text); border: 1px solid var(--border);
      padding: 6px 12px; border-radius: 6px; font-size: 0.9rem;
    }
    .badge {
      padding: 4px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700; letter-spacing: 0.04em;
    }
    .badge.passed { background: var(--green-bg); color: var(--green); border: 1px solid rgba(52, 211, 153, 0.35); }
    .badge.blocked { background: var(--red-bg); color: var(--red); border: 1px solid rgba(248, 113, 113, 0.35); }
    .container { max-width: 1440px; margin: 0 auto; padding: 20px 24px; }
    .ai-banner {
      background: var(--panel); border: 1px solid var(--border); border-left: 4px solid var(--blue);
      border-radius: 8px; padding: 14px 18px; margin-bottom: 20px; white-space: pre-wrap; font-size: 0.92rem;
    }
    .ai-banner h3 { margin: 0 0 6px 0; font-size: 0.85rem; text-transform: uppercase; color: var(--blue); letter-spacing: 0.05em; }
    .grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }
    @media (max-width: 1080px) { .grid { grid-template-columns: 1fr; } }
    .panel {
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
      padding: 16px; display: flex; flex-direction: column; gap: 12px; min-height: 420px;
    }
    .panel-title {
      font-size: 0.82rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted);
      border-bottom: 1px solid var(--border); padding-bottom: 8px; margin: 0; font-weight: 700;
    }
    .card {
      background: var(--panel-alt); border: 1px solid var(--border); border-radius: 8px; padding: 12px;
      font-size: 0.88rem;
    }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.84rem; }
    .split { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .old-box { border-left: 3px solid var(--green); }
    .new-box { border-left: 3px solid var(--red); }
    .bar-row { display: flex; flex-direction: column; gap: 4px; margin-top: 8px; }
    .bar-track { background: #0c1220; border-radius: 4px; height: 14px; overflow: hidden; }
    .bar-fill-small { background: var(--green); height: 100%; }
    .bar-fill-large { background: var(--red); height: 100%; }
    svg { width: 100%; height: 260px; background: #0d1321; border-radius: 8px; border: 1px solid var(--border); }
    .empty { color: var(--muted); text-align: center; padding: 48px 20px; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span>🛡️ SPECGUARD</span>
      <span style="color: var(--muted); font-weight: 400; font-size: 0.88rem;">Verification Dashboard</span>
    </div>
    <div class="controls">
      <select id="runSelect"></select>
      <span id="statusBadge" class="badge passed">LOADING</span>
    </div>
  </header>

  <div class="container">
    <div id="aiBanner" class="ai-banner" style="display:none;">
      <h3>AI Root-Cause &amp; Patch Summary</h3>
      <div id="aiText"></div>
    </div>

    <div id="emptyState" class="empty" style="display:none;">
      No verification runs recorded yet. Run <code class="mono">specguard verify --repo .</code> to populate history.
    </div>

    <div id="grid" class="grid">
      <section class="panel">
        <h2 class="panel-title">1. Blast-Radius Graph</h2>
        <svg id="graphSvg" viewBox="0 0 420 260"></svg>
        <div id="callerList"></div>
      </section>

      <section class="panel">
        <h2 class="panel-title">2. Bug Replay (Before / Now)</h2>
        <div id="replayList"></div>
      </section>

      <section class="panel">
        <h2 class="panel-title">3. SQL Scale-Cliff Simulator</h2>
        <div id="sqlList"></div>
      </section>
    </div>
  </div>

  <script>
    let runs = [];

    function esc(s) {
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }

    function renderGraph(results) {
      const svg = document.getElementById("graphSvg");
      const list = document.getElementById("callerList");
      svg.innerHTML = "";
      list.innerHTML = "";

      const firstWithBr = results.find(r => r.blast_radius) || results[0];
      if (!firstWithBr) {
        list.innerHTML = '<div class="card">No modified functions in this run.</div>';
        return;
      }

      const targetLabel = firstWithBr.qualname;
      const callers = (firstWithBr.blast_radius && firstWithBr.blast_radius.callers) || [];
      const cx = 210, cy = 48;

      let svgHtml = '';
      const count = Math.min(callers.length, 5);
      callers.slice(0, 5).forEach((c, i) => {
        const x = count === 1 ? 210 : 55 + (i * (310 / Math.max(1, count - 1)));
        const y = 185;
        const color = c.risk_level === "HIGH" ? "#f87171" : (c.handles_exception ? "#34d399" : "#fbbf24");
        svgHtml += `<line x1="${cx}" y1="${cy + 18}" x2="${x}" y2="${y - 18}" stroke="${color}" stroke-width="2" stroke-dasharray="4 3" />`;
        svgHtml += `<rect x="${x - 52}" y="${y - 18}" width="104" height="36" rx="6" fill="#182133" stroke="${color}" stroke-width="1.5" />`;
        svgHtml += `<text x="${x}" y="${y + 4}" fill="#e6edf7" font-size="10" text-anchor="middle">${esc(c.qualname.slice(0, 16))}</text>`;
      });

      const rootColor = firstWithBr.passed ? "#34d399" : "#f87171";
      svgHtml += `<rect x="${cx - 75}" y="${cy - 18}" width="150" height="36" rx="6" fill="#182133" stroke="${rootColor}" stroke-width="2" />`;
      svgHtml += `<text x="${cx}" y="${cy + 4}" fill="#e6edf7" font-size="11" font-weight="bold" text-anchor="middle">${esc(targetLabel.slice(0, 22))}</text>`;
      svg.innerHTML = svgHtml;

      if (!callers.length) {
        list.innerHTML = '<div class="card">0 downstream callers detected.</div>';
        return;
      }
      callers.forEach(c => {
        list.innerHTML += `<div class="card" style="margin-bottom:8px;">
          <div class="mono"><strong>${esc(c.file_path)}</strong> :: ${esc(c.qualname)}</div>
          <div style="color:var(--muted); font-size:0.8rem; margin-top:4px;">
            Hop ${c.hop_distance} • Risk: <strong>${esc(c.risk_level)}</strong> ${c.handles_exception ? "• Caught" : ""} ${c.is_entrypoint ? "• Entrypoint" : ""}
          </div>
        </div>`;
      });
    }

    function renderReplay(results) {
      const el = document.getElementById("replayList");
      el.innerHTML = "";
      if (!results.length) {
        el.innerHTML = '<div class="card">No function diffs tested.</div>';
        return;
      }
      results.forEach(r => {
        if (r.passed) {
          el.innerHTML += `<div class="card" style="border-left:3px solid var(--green); margin-bottom:10px;">
            <div class="mono">✓ ${esc(r.file_path)} :: ${esc(r.qualname)}</div>
            <div style="color:var(--muted); font-size:0.82rem;">Passed ${r.inputs_tested} fuzzed inputs (${r.duration_ms}ms)</div>
          </div>`;
        } else {
          const cx = r.counterexample;
          const args = cx ? Object.entries(cx.inputs).map(([k, v]) => `${k}=${v}`).join(", ") : "";
          const oldTxt = cx && cx.old_outcome.ok ? `returns ${cx.old_outcome.return_repr}` : `raises ${cx?.old_outcome?.exception_type}`;
          const newTxt = cx && cx.new_outcome.ok ? `returns ${cx.new_outcome.return_repr}` : `raises ${cx?.new_outcome?.exception_type}`;
          el.innerHTML += `<div class="card" style="margin-bottom:10px;">
            <div class="mono" style="color:var(--red);">✗ ${esc(r.file_path)} :: ${esc(r.qualname)}</div>
            <div class="mono" style="margin:8px 0; padding:6px 8px; background:#0b0f17; border-radius:4px;">Input: ${esc(args)}</div>
            <div class="split">
              <div class="card old-box"><div style="color:var(--muted);font-size:0.75rem;">OLD</div><div class="mono">${esc(oldTxt)}</div></div>
              <div class="card new-box"><div style="color:var(--muted);font-size:0.75rem;">NEW</div><div class="mono">${esc(newTxt)}</div></div>
            </div>
          </div>`;
        }
      });
    }

    function renderSql(findings) {
      const el = document.getElementById("sqlList");
      el.innerHTML = "";
      if (!findings || !findings.length) {
        el.innerHTML = '<div class="card">No SQL queries modified in this diff.</div>';
        return;
      }
      findings.forEach(f => {
        const ratio = Math.min(100, Math.max(6, Math.round((f.small_ms / Math.max(f.large_ms, 0.001)) * 100)));
        el.innerHTML += `<div class="card" style="margin-bottom:10px;">
          <div class="mono"><strong>${esc(f.function_name)}()</strong> — ${esc(f.severity)}</div>
          <div style="color:var(--muted); font-size:0.82rem; margin-top:4px;">Plan: <span class="mono">${esc(f.plan_summary)}</span></div>
          <div class="bar-row">
            <div style="font-size:0.78rem;">${f.small_rows} rows: ${f.small_ms} ms</div>
            <div class="bar-track"><div class="bar-fill-small" style="width:${ratio}%"></div></div>
            <div style="font-size:0.78rem;">${f.large_rows.toLocaleString()} rows: ${f.large_ms} ms (${f.slowdown_factor}x)</div>
            <div class="bar-track"><div class="bar-fill-large" style="width:100%"></div></div>
          </div>
          ${f.suggested_index ? `<div class="mono" style="margin-top:8px; color:var(--amber);">Fix: ${esc(f.suggested_index)}</div>` : ""}
        </div>`;
      });
    }

    function renderRun(idx) {
      const run = runs[idx];
      if (!run) return;
      const rep = run.report;
      const badge = document.getElementById("statusBadge");
      badge.textContent = rep.passed ? "PASSED" : `BLOCKED (${rep.failure_count})`;
      badge.className = "badge " + (rep.passed ? "passed" : "blocked");

      const banner = document.getElementById("aiBanner");
      if (rep.ai_summary) {
        banner.style.display = "block";
        document.getElementById("aiText").textContent = rep.ai_summary;
      } else {
        banner.style.display = "none";
      }

      renderGraph(rep.results || []);
      renderReplay(rep.results || []);
      renderSql(rep.sql_findings || []);
    }

    async function init() {
      const res = await fetch("/api/runs");
      const data = await res.json();
      runs = data.runs || [];
      const select = document.getElementById("runSelect");
      if (!runs.length) {
        document.getElementById("emptyState").style.display = "block";
        document.getElementById("grid").style.display = "none";
        document.getElementById("statusBadge").textContent = "EMPTY";
        return;
      }
      runs.forEach((r, i) => {
        const opt = document.createElement("option");
        opt.value = i;
        opt.textContent = `Run #${r.id} (${r.base_ref} -> ${r.head_ref}) — ${r.passed ? "PASSED" : "BLOCKED"}`;
        select.appendChild(opt);
      });
      select.addEventListener("change", e => renderRun(Number(e.target.value)));
      renderRun(0);
    }
    init();
  </script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the SpecGuard dashboard UI and /api/runs JSON."""

    def __init__(self, *args: Any, store: HistoryStore, **kwargs: Any) -> None:
        self.store = store
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path == "/api/runs":
            payload = json.dumps({"runs": self.store.list_runs(limit=25)}).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path in ("/", "/index.html"):
            body = _DASHBOARD_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not Found")


def create_dashboard_server(repo_path: str | Path, host: str = "127.0.0.1", port: int = 3000) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to the repo's .specguard/history.db."""
    db_path = Path(repo_path).resolve() / ".specguard" / "history.db"
    store = HistoryStore(db_path)
    handler_cls = partial(DashboardHandler, store=store)
    return ThreadingHTTPServer((host, port), handler_cls)
