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
      --bg: #070a12;
      --bg-glow: radial-gradient(circle at 18% 0%, rgba(59, 130, 246, 0.14), transparent 45%),
                 radial-gradient(circle at 85% 10%, rgba(248, 113, 113, 0.10), transparent 40%);
      --panel: rgba(15, 21, 35, 0.92);
      --panel-alt: #141d31;
      --border: rgba(148, 163, 184, 0.16);
      --border-strong: rgba(148, 163, 184, 0.28);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --red: #fb7185;
      --red-bg: rgba(251, 113, 133, 0.12);
      --green: #34d399;
      --green-bg: rgba(52, 211, 153, 0.12);
      --amber: #fbbf24;
      --amber-bg: rgba(251, 191, 36, 0.12);
      --blue: #60a5fa;
      --blue-bg: rgba(96, 165, 250, 0.12);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background-color: var(--bg);
      background-image: var(--bg-glow);
      color: var(--text);
      line-height: 1.5;
      min-height: 100vh;
    }
    header {
      position: sticky; top: 0; z-index: 20;
      backdrop-filter: blur(12px);
      display: flex; align-items: center; justify-content: space-between;
      padding: 14px 28px;
      border-bottom: 1px solid var(--border);
      background: rgba(9, 13, 24, 0.85);
    }
    .brand { display: flex; align-items: center; gap: 12px; font-weight: 700; font-size: 1.05rem; letter-spacing: 0.03em; }
    .brand-icon {
      width: 30px; height: 30px; border-radius: 8px;
      background: linear-gradient(135deg, #3b82f6, #6366f1);
      display: inline-flex; align-items: center; justify-content: center;
      font-size: 0.95rem; box-shadow: 0 0 18px rgba(99, 102, 241, 0.4);
    }
    .brand-sub { color: var(--muted); font-weight: 500; font-size: 0.86rem; }
    .controls { display: flex; align-items: center; gap: 12px; }
    select {
      background: var(--panel-alt); color: var(--text); border: 1px solid var(--border-strong);
      padding: 7px 14px; border-radius: 8px; font-size: 0.86rem; outline: none; cursor: pointer;
    }
    .badge {
      padding: 5px 12px; border-radius: 999px; font-size: 0.76rem; font-weight: 700; letter-spacing: 0.05em;
      display: inline-flex; align-items: center; gap: 6px;
    }
    .badge::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
    .badge.passed { background: var(--green-bg); color: var(--green); border: 1px solid rgba(52, 211, 153, 0.35); }
    .badge.blocked { background: var(--red-bg); color: var(--red); border: 1px solid rgba(251, 113, 133, 0.35); }

    .container { max-width: 1460px; margin: 0 auto; padding: 22px 28px 36px; }

    .kpi-grid {
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 18px;
    }
    @media (max-width: 900px) { .kpi-grid { grid-template-columns: repeat(2, 1fr); } }
    .kpi {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 14px 18px; display: flex; flex-direction: column; gap: 4px;
    }
    .kpi-label { font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); font-weight: 600; }
    .kpi-value { font-size: 1.35rem; font-weight: 700; letter-spacing: -0.01em; }
    .kpi-sub { font-size: 0.78rem; color: var(--muted); }

    .ai-banner {
      background: linear-gradient(135deg, rgba(30, 58, 138, 0.24), rgba(15, 23, 42, 0.92));
      border: 1px solid rgba(96, 165, 250, 0.32);
      border-radius: 12px; padding: 14px 18px; margin-bottom: 18px;
    }
    .ai-header {
      display: flex; align-items: center; gap: 8px;
      font-size: 0.78rem; text-transform: uppercase; color: var(--blue); letter-spacing: 0.06em; font-weight: 700;
      margin-bottom: 8px;
    }
    .ai-text { font-size: 0.9rem; color: #e2e8f0; white-space: pre-line; line-height: 1.6; }

    .grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }
    @media (max-width: 1120px) { .grid { grid-template-columns: 1fr; } }
    .panel {
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 18px; display: flex; flex-direction: column; gap: 14px; min-height: 440px;
      box-shadow: 0 12px 30px rgba(0, 0, 0, 0.28);
    }
    .panel-header {
      display: flex; align-items: center; justify-content: space-between;
      border-bottom: 1px solid var(--border); padding-bottom: 10px;
    }
    .panel-title {
      font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.07em; color: var(--muted);
      margin: 0; font-weight: 700;
    }
    .pill {
      font-size: 0.72rem; font-weight: 600; padding: 2px 8px; border-radius: 999px;
      background: var(--panel-alt); color: var(--muted); border: 1px solid var(--border);
    }
    .pill.high { background: var(--red-bg); color: var(--red); border-color: rgba(251, 113, 133, 0.3); }
    .pill.ok { background: var(--green-bg); color: var(--green); border-color: rgba(52, 211, 153, 0.3); }
    .pill.warn { background: var(--amber-bg); color: var(--amber); border-color: rgba(251, 191, 36, 0.3); }

    .card {
      background: var(--panel-alt); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
      font-size: 0.87rem; transition: border-color 0.15s ease;
    }
    .card:hover { border-color: var(--border-strong); }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, monospace; font-size: 0.82rem; }
    .split { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .old-box { border-left: 3px solid var(--green); background: rgba(52, 211, 153, 0.05); }
    .new-box { border-left: 3px solid var(--red); background: rgba(251, 113, 133, 0.06); }

    .bar-row { display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
    .bar-meta { display: flex; justify-content: space-between; font-size: 0.78rem; color: var(--muted); }
    .bar-track { background: #090e1a; border-radius: 6px; height: 10px; overflow: hidden; border: 1px solid var(--border); }
    .bar-fill-small { background: linear-gradient(90deg, #10b981, #34d399); height: 100%; border-radius: 6px; }
    .bar-fill-large { background: linear-gradient(90deg, #f43f5e, #fb7185); height: 100%; border-radius: 6px; }

    .fix-box {
      margin-top: 10px; padding: 10px 12px; border-radius: 8px;
      background: rgba(251, 191, 36, 0.08); border: 1px solid rgba(251, 191, 36, 0.25);
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
    }
    .copy-btn {
      background: rgba(251, 191, 36, 0.16); color: var(--amber); border: 1px solid rgba(251, 191, 36, 0.35);
      border-radius: 6px; padding: 4px 10px; font-size: 0.74rem; font-weight: 600; cursor: pointer; flex-shrink: 0;
    }
    .copy-btn:hover { background: rgba(251, 191, 36, 0.28); }

    svg { width: 100%; height: 245px; background: #090e1a; border-radius: 10px; border: 1px solid var(--border); }
    .empty { color: var(--muted); text-align: center; padding: 64px 20px; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span class="brand-icon">🛡️</span>
      <span>SPECGUARD</span>
      <span class="brand-sub">Verification Dashboard</span>
    </div>
    <div class="controls">
      <select id="runSelect"></select>
      <span id="statusBadge" class="badge passed">LOADING</span>
    </div>
  </header>

  <div class="container">
    <div id="kpiGrid" class="kpi-grid"></div>

    <div id="aiBanner" class="ai-banner" style="display:none;">
      <div class="ai-header">✦ AI Root-Cause &amp; Patch Summary</div>
      <div id="aiText" class="ai-text"></div>
    </div>

    <div id="emptyState" class="empty" style="display:none;">
      No verification runs recorded yet. Run <code class="mono">specguard demo</code> or <code class="mono">specguard verify --repo .</code>.
    </div>

    <div id="grid" class="grid">
      <section class="panel">
        <div class="panel-header">
          <h2 class="panel-title">1. Blast-Radius Graph</h2>
          <span id="graphPill" class="pill">0 callers</span>
        </div>
        <svg id="graphSvg" viewBox="0 0 420 245"></svg>
        <div id="callerList"></div>
      </section>

      <section class="panel">
        <div class="panel-header">
          <h2 class="panel-title">2. Bug Replay (Before / Now)</h2>
          <span id="replayPill" class="pill">0 diffs</span>
        </div>
        <div id="replayList"></div>
      </section>

      <section class="panel">
        <div class="panel-header">
          <h2 class="panel-title">3. SQL Scale-Cliff Simulator</h2>
          <span id="sqlPill" class="pill">0 queries</span>
        </div>
        <div id="sqlList"></div>
      </section>
    </div>
  </div>

  <script>
    let runs = [];

    function esc(s) {
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }

    function copySql(btn, text) {
      navigator.clipboard.writeText(text).then(() => {
        const orig = btn.textContent;
        btn.textContent = "Copied!";
        setTimeout(() => { btn.textContent = orig; }, 1400);
      });
    }

    function renderKpis(rep) {
      const results = rep.results || [];
      const sqls = rep.sql_findings || [];
      const totalInputs = results.reduce((acc, r) => acc + (r.inputs_tested || 0), 0);
      const totalMs = results.reduce((acc, r) => acc + (r.duration_ms || 0), 0);
      const totalCallers = results.reduce((acc, r) => acc + (r.blast_radius ? r.blast_radius.total_callers : 0), 0);
      const maxSlowdown = sqls.reduce((m, s) => Math.max(m, s.slowdown_factor || 0), 0);

      document.getElementById("kpiGrid").innerHTML = `
        <div class="kpi">
          <span class="kpi-label">Gate Verdict</span>
          <span class="kpi-value" style="color:${rep.passed ? 'var(--green)' : 'var(--red)'}">${rep.passed ? 'PASSED' : 'BLOCKED'}</span>
          <span class="kpi-sub">${rep.failure_count} critical failure(s)</span>
        </div>
        <div class="kpi">
          <span class="kpi-label">Fuzzing Coverage</span>
          <span class="kpi-value">${totalInputs} inputs</span>
          <span class="kpi-sub">across ${results.length} function(s) in ${(totalMs / 1000).toFixed(2)}s</span>
        </div>
        <div class="kpi">
          <span class="kpi-label">Cross-Module Blast Radius</span>
          <span class="kpi-value">${totalCallers} caller(s)</span>
          <span class="kpi-sub">transitive upstream impact</span>
        </div>
        <div class="kpi">
          <span class="kpi-label">Max SQL Slowdown</span>
          <span class="kpi-value" style="color:${maxSlowdown > 5 ? 'var(--amber)' : 'var(--text)'}">${maxSlowdown ? maxSlowdown + 'x' : '—'}</span>
          <span class="kpi-sub">${sqls.length} query plan(s) simulated</span>
        </div>
      `;
    }

    function renderGraph(results) {
      const svg = document.getElementById("graphSvg");
      const list = document.getElementById("callerList");
      const pill = document.getElementById("graphPill");
      svg.innerHTML = "";
      list.innerHTML = "";

      const primary = results.find(r => r.blast_radius && r.blast_radius.total_callers > 0) || results[0];
      if (!primary) {
        pill.textContent = "0 callers";
        list.innerHTML = '<div class="card">No modified functions in this run.</div>';
        return;
      }

      const br = primary.blast_radius || { callers: [], total_callers: 0 };
      const callers = br.callers || [];
      pill.textContent = `${br.total_callers} caller(s)`;
      pill.className = "pill " + (br.total_callers > 0 && !primary.passed ? "high" : "");

      const cx = 210, cy = 44;
      let svgHtml = `<defs>
        <marker id="arrow-red" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#fb7185" />
        </marker>
        <marker id="arrow-amber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
        </marker>
      </defs>`;

      const shown = callers.slice(0, 4);
      const count = shown.length;
      shown.forEach((c, i) => {
        const x = count === 1 ? 210 : 72 + (i * (276 / Math.max(1, count - 1)));
        const y = 186;
        const isHigh = c.risk_level === "HIGH";
        const color = isHigh ? "#fb7185" : (c.handles_exception ? "#34d399" : "#fbbf24");
        const marker = isHigh ? "url(#arrow-red)" : "url(#arrow-amber)";
        svgHtml += `<line x1="${cx}" y1="${cy + 20}" x2="${x}" y2="${y - 22}" stroke="${color}" stroke-width="2" stroke-dasharray="5 3" marker-end="${marker}" />`;
        svgHtml += `<rect x="${x - 62}" y="${y - 20}" width="124" height="40" rx="8" fill="#141d31" stroke="${color}" stroke-width="1.6" />`;
        svgHtml += `<text x="${x}" y="${y - 1}" fill="#f1f5f9" font-size="10.5" font-weight="600" text-anchor="middle">${esc(c.qualname.slice(0, 18))}</text>`;
        svgHtml += `<text x="${x}" y="${y + 13}" fill="#94a3b8" font-size="9" text-anchor="middle">hop ${c.hop_distance} • ${esc(c.risk_level)}</text>`;
      });

      const rootColor = primary.passed ? "#34d399" : "#fb7185";
      svgHtml += `<rect x="${cx - 86}" y="${cy - 20}" width="172" height="40" rx="8" fill="#162038" stroke="${rootColor}" stroke-width="2" />`;
      svgHtml += `<text x="${cx}" y="${cy + 4}" fill="#f8fafc" font-size="11.5" font-weight="700" text-anchor="middle">${esc(primary.qualname.slice(0, 22))}</text>`;
      svg.innerHTML = svgHtml;

      if (!callers.length) {
        list.innerHTML = '<div class="card">0 downstream callers detected.</div>';
        return;
      }
      callers.forEach(c => {
        const badgeCls = c.risk_level === "HIGH" ? "high" : (c.handles_exception ? "ok" : "warn");
        list.innerHTML += `<div class="card" style="margin-bottom:8px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
            <span class="mono"><strong>${esc(c.file_path)}</strong> :: ${esc(c.qualname)}</span>
            <span class="pill ${badgeCls}">${esc(c.risk_level)}</span>
          </div>
          <div style="color:var(--muted); font-size:0.78rem; margin-top:4px;">
            Hop ${c.hop_distance} ${c.handles_exception ? "• Exception Caught" : "• Unhandled"} ${c.is_entrypoint ? "• Entrypoint" : ""}
          </div>
        </div>`;
      });
    }

    function renderReplay(results) {
      const el = document.getElementById("replayList");
      const pill = document.getElementById("replayPill");
      el.innerHTML = "";
      pill.textContent = `${results.length} diff(s)`;
      if (!results.length) {
        el.innerHTML = '<div class="card">No function diffs tested.</div>';
        return;
      }
      results.forEach(r => {
        if (r.passed) {
          el.innerHTML += `<div class="card" style="border-left:3px solid var(--green); margin-bottom:10px;">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <span class="mono">✓ ${esc(r.file_path)} :: ${esc(r.qualname)}</span>
              <span class="pill ok">PASSED</span>
            </div>
            <div style="color:var(--muted); font-size:0.8rem; margin-top:4px;">Passed ${r.inputs_tested} fuzzed inputs (${r.duration_ms}ms)</div>
          </div>`;
        } else {
          const cx = r.counterexample;
          const args = cx ? Object.entries(cx.inputs).map(([k, v]) => `${k}=${v}`).join(", ") : "";
          const oldTxt = cx && cx.old_outcome.ok ? `returns ${cx.old_outcome.return_repr}` : `raises ${cx?.old_outcome?.exception_type}`;
          const newTxt = cx && cx.new_outcome.ok ? `returns ${cx.new_outcome.return_repr}` : `raises ${cx?.new_outcome?.exception_type}`;
          el.innerHTML += `<div class="card" style="margin-bottom:10px;">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <span class="mono" style="color:var(--red);">✗ ${esc(r.file_path)} :: ${esc(r.qualname)}</span>
              <span class="pill high">REGRESSION</span>
            </div>
            <div class="mono" style="margin:10px 0; padding:8px 10px; background:#090e1a; border:1px solid var(--border); border-radius:6px;">
              <span style="color:var(--muted);">Minimal Input:</span> ${esc(args)}
            </div>
            <div class="split">
              <div class="card old-box"><div style="color:var(--green);font-size:0.72rem;font-weight:700;margin-bottom:4px;">OLD (BASE)</div><div class="mono">${esc(oldTxt)}</div></div>
              <div class="card new-box"><div style="color:var(--red);font-size:0.72rem;font-weight:700;margin-bottom:4px;">NEW (HEAD)</div><div class="mono">${esc(newTxt)}</div></div>
            </div>
          </div>`;
        }
      });
    }

    function renderSql(findings) {
      const el = document.getElementById("sqlList");
      const pill = document.getElementById("sqlPill");
      el.innerHTML = "";
      pill.textContent = `${(findings || []).length} query(s)`;
      if (!findings || !findings.length) {
        el.innerHTML = '<div class="card">No SQL queries modified in this diff.</div>';
        return;
      }
      findings.forEach(f => {
        const ratio = Math.min(100, Math.max(5, Math.round((f.small_ms / Math.max(f.large_ms, 0.001)) * 100)));
        const sevCls = f.severity === "CRITICAL" ? "high" : (f.severity === "OK" ? "ok" : "warn");
        const fixId = "fix-" + Math.random().toString(36).slice(2, 8);
        el.innerHTML += `<div class="card" style="margin-bottom:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="mono"><strong>${esc(f.function_name)}()</strong></span>
            <span class="pill ${sevCls}">${esc(f.severity)}</span>
          </div>
          <div style="color:var(--muted); font-size:0.8rem; margin-top:6px;">Plan: <span class="mono" style="color:var(--text);">${esc(f.plan_summary)}</span></div>
          <div class="bar-row">
            <div class="bar-meta"><span>${f.small_rows.toLocaleString()} rows</span><span class="mono">${f.small_ms} ms</span></div>
            <div class="bar-track"><div class="bar-fill-small" style="width:${ratio}%"></div></div>
            <div class="bar-meta"><span>${f.large_rows.toLocaleString()} rows (${f.slowdown_factor}x slower)</span><span class="mono">${f.large_ms} ms</span></div>
            <div class="bar-track"><div class="bar-fill-large" style="width:100%"></div></div>
          </div>
          ${f.suggested_index ? `<div class="fix-box">
            <span class="mono" style="color:var(--amber); font-size:0.78rem; word-break:break-all;">${esc(f.suggested_index)}</span>
            <button id="${fixId}" class="copy-btn">Copy SQL</button>
          </div>` : ""}
        </div>`;
        if (f.suggested_index) {
          setTimeout(() => {
            const btn = document.getElementById(fixId);
            if (btn) btn.addEventListener("click", () => copySql(btn, f.suggested_index));
          }, 0);
        }
      });
    }

    function renderRun(idx) {
      const run = runs[idx];
      if (!run) return;
      const rep = run.report;
      const badge = document.getElementById("statusBadge");
      badge.textContent = rep.passed ? "PASSED" : `BLOCKED (${rep.failure_count})`;
      badge.className = "badge " + (rep.passed ? "passed" : "blocked");

      renderKpis(rep);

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
        document.getElementById("kpiGrid").style.display = "none";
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
