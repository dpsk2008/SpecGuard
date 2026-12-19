"""CLI entry point for SpecGuard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from specguard.ai_explainer import explain_report
from specguard.call_graph import RepoCallGraph, analyze_blast_radius
from specguard.config import load_config
from specguard.dashboard import create_dashboard_server
from specguard.differ import diff_git_repo, diff_sources, find_removed_in_git_repo
from specguard.fuzzer import verify_function_diff
from specguard.intent import triage_report_dict
from specguard.models import ContractBreak, FunctionDiff, VerificationReport
from specguard.sql_analyzer import analyze_diffs_for_sql
from specguard.storage import HistoryStore


def _format_outcome(outcome_dict: Dict[str, Any]) -> str:
    if outcome_dict["timed_out"]:
        return f"TIMEOUT ({outcome_dict['exception_message']})"
    if outcome_dict["ok"]:
        return f"returns {outcome_dict['return_repr']}"
    return f"raises {outcome_dict['exception_type']}: {outcome_dict['exception_message']}"


def _report_to_dict(report: VerificationReport, call_graph: Optional[RepoCallGraph] = None) -> Dict[str, Any]:
    results = []
    for r in report.results:
        item: Dict[str, Any] = {
            "file_path": r.file_path,
            "function_name": r.function_name,
            "qualname": r.qualname,
            "inputs_tested": r.inputs_tested,
            "duration_ms": r.duration_ms,
            "passed": r.passed,
            "accepted": r.accepted,
            "inconclusive_reason": r.inconclusive_reason,
            "seed": r.seed,
        }
        if r.counterexample is not None:
            cx = r.counterexample
            item["counterexample"] = {
                "inputs": {k: repr(v) for k, v in cx.inputs.items()},
                "mismatch_kind": cx.mismatch_kind,
                "old_outcome": {
                    "ok": cx.old_outcome.ok,
                    "return_repr": cx.old_outcome.return_repr,
                    "exception_type": cx.old_outcome.exception_type,
                    "exception_message": cx.old_outcome.exception_message,
                    "timed_out": cx.old_outcome.timed_out,
                },
                "new_outcome": {
                    "ok": cx.new_outcome.ok,
                    "return_repr": cx.new_outcome.return_repr,
                    "exception_type": cx.new_outcome.exception_type,
                    "exception_message": cx.new_outcome.exception_message,
                    "timed_out": cx.new_outcome.timed_out,
                },
            }
        if r.blast_radius is not None:
            br = r.blast_radius
            item["blast_radius"] = {
                "target_id": br.target_id,
                "total_callers": br.total_callers,
                "affected_modules": br.affected_modules,
                "callers": [
                    {
                        "caller_id": c.caller_id,
                        "file_path": c.file_path,
                        "qualname": c.qualname,
                        "hop_distance": c.hop_distance,
                        "handles_exception": c.handles_exception,
                        "is_entrypoint": c.is_entrypoint,
                        "risk_level": c.risk_level,
                        "confidence": c.confidence,
                    }
                    for c in br.callers
                ],
                "contract_breaks": [
                    {
                        "kind": cb.kind,
                        "function_id": cb.function_id,
                        "detail": cb.detail,
                        "affected_callers": cb.affected_callers,
                    }
                    for cb in br.contract_breaks
                ],
            }
        results.append(item)
    return {
        "base_ref": report.base_ref,
        "head_ref": report.head_ref,
        "passed": report.passed,
        "failure_count": report.failure_count,
        "inconclusive_count": report.inconclusive_count,
        "call_graph_coverage": (
            {
                "resolved": call_graph.calls_resolved,
                "total": call_graph.calls_total,
                "coverage_pct": call_graph.coverage_pct,
            }
            if call_graph is not None
            else None
        ),
        "ai_summary": report.ai_summary,
        "results": results,
        "contract_breaks": [
            {
                "kind": cb.kind,
                "function_id": cb.function_id,
                "detail": cb.detail,
                "affected_callers": cb.affected_callers,
            }
            for cb in report.contract_breaks
        ],
        "sql_findings": [
            {
                "file_path": f.file_path,
                "function_name": f.function_name,
                "query_sql": f.query_sql,
                "table_name": f.table_name,
                "plan_summary": f.plan_summary,
                "is_full_scan": f.is_full_scan,
                "small_rows": f.small_rows,
                "small_ms": f.small_ms,
                "large_rows": f.large_rows,
                "large_ms": f.large_ms,
                "slowdown_factor": f.slowdown_factor,
                "suggested_index": f.suggested_index,
                "severity": f.severity,
            }
            for f in report.sql_findings
        ],
    }


def _print_report(report: VerificationReport, call_graph: Optional[RepoCallGraph] = None) -> None:
    if not report.results:
        print("SpecGuard: No modified Python functions detected.")
        print("VERDICT: PASSED (0 regressions) | Exit Code 0")
        return

    total_inputs = sum(r.inputs_tested for r in report.results)
    total_ms = sum(r.duration_ms for r in report.results)
    print(f"[1/1] Differential Sandbox Fuzzer ({total_inputs} inputs across {len(report.results)} function(s) in {total_ms / 1000:.2f}s)")

    for r in report.results:
        seed_info = f" seed={r.seed}" if r.seed is not None else ""
        if r.inconclusive_reason is not None:
            print(f"  ? INCONCLUSIVE {r.file_path} :: {r.qualname} ({r.inconclusive_reason}){seed_info}")
        elif r.accepted:
            print(f"  ✓ ACCEPTED {r.file_path} :: {r.qualname}{seed_info} (listed in .specguard.json)")
            if r.counterexample is not None:
                args_str = ", ".join(f"{k}={v!r}" for k, v in r.counterexample.inputs.items())
                print(f"    └─ Accepted Counterexample: {args_str}")
        elif r.passed:
            print(f"  ✓ PASSED {r.file_path} :: {r.qualname} ({r.inputs_tested} inputs, {r.duration_ms:.1f}ms){seed_info}")
        else:
            cx = r.counterexample
            print(f"  ✗ REGRESSION DETECTED in {r.file_path} :: {r.qualname}{seed_info}")
            if cx is not None:
                args_str = ", ".join(f"{k}={v!r}" for k, v in cx.inputs.items())
                print(f"    ├─ Minimal Counterexample: {args_str}")
                old_desc = (
                    f"returns {cx.old_outcome.return_repr}"
                    if cx.old_outcome.ok
                    else f"raises {cx.old_outcome.exception_type} ({cx.old_outcome.exception_message})"
                )
                new_desc = (
                    f"returns {cx.new_outcome.return_repr}"
                    if cx.new_outcome.ok
                    else f"raises {cx.new_outcome.exception_type} ({cx.new_outcome.exception_message})"
                )
                print(f"    ├─ Old Behavior ({report.base_ref}): {old_desc}")
                print(f"    └─ New Behavior ({report.head_ref}): {new_desc}")

    has_graph = any(r.blast_radius is not None for r in report.results)
    if has_graph:
        print("\n[2/2] Cross-Module Call Graph & Blast Radius")
        if call_graph is not None:
            print(
                f"  Call graph coverage: {call_graph.calls_resolved}/{call_graph.calls_total} "
                f"calls resolved ({call_graph.coverage_pct}%)"
            )
        for r in report.results:
            br = r.blast_radius
            if br is None:
                continue
            print(
                f"  • {br.target_id}: {br.total_callers} downstream caller(s) "
                f"across {len(br.affected_modules)} module(s)"
            )
            for caller in br.callers:
                tag = "HANDLED" if caller.handles_exception else caller.risk_level
                entry_note = " [ENTRYPOINT]" if caller.is_entrypoint else ""
                conf_note = " (possible)" if caller.confidence == "low" else ""
                print(
                    f"    ├─ {caller.file_path} :: {caller.qualname} "
                    f"(hop={caller.hop_distance}, {tag}{entry_note}){conf_note}"
                )
            for cb in br.contract_breaks:
                print(f"    ⚠ CONTRACT BREAK [{cb.kind}]: {cb.detail}")

    if report.contract_breaks:
        print("\n[Contract Breaks — Removed Functions]")
        for cb in report.contract_breaks:
            print(f"  ✗ {cb.kind}: {cb.function_id} — {cb.detail}")
            for caller in cb.affected_callers:
                print(f"    └─ broken caller: {caller}")

    if report.sql_findings:
        print("\n[3/3] SQL Scale-Cliff Simulator (SQLite only)")
        for f in report.sql_findings:
            icon = "✗ SCALE CLIFF DETECTED" if f.severity == "CRITICAL" else ("⚠ WARNING" if f.severity == "WARNING" else "✓ INDEXED QUERY")
            print(f"  {icon} in {f.file_path} :: {f.function_name}()")
            print(f"    ├─ Query Plan: {f.plan_summary}")
            print(f"    ├─ Latency @ {f.small_rows} rows:    {f.small_ms:.3f} ms")
            print(f"    ├─ Latency @ {f.large_rows:,} rows: {f.large_ms:.3f} ms ({f.slowdown_factor}x)")
            if f.suggested_index:
                print(f"    └─ Suggested Fix: {f.suggested_index}")

    if report.ai_summary and not report.passed:
        print("\n[AI Root-Cause & Patch Summary]")
        print(report.ai_summary)

    if report.passed:
        print("\nVERDICT: PASSED (0 failures) | Exit Code 0")
    else:
        print(f"\nVERDICT: BLOCKED ({report.failure_count} Critical Failure(s)) | Exit Code 1")


def _print_markdown(report: VerificationReport) -> None:
    verdict = "PASSED" if report.passed else f"BLOCKED ({report.failure_count} Critical Failure(s))"
    print(f"## SpecGuard Verification Report — {verdict}\n")
    print(f"Comparing `{report.base_ref}` -> `{report.head_ref}`\n")
    print("### Function Verification")
    print("| Function | Status | Inputs | Seed | Detail |")
    print("| --- | --- | --- | --- | --- |")
    for r in report.results:
        fn = f"`{r.file_path}::{r.qualname}`"
        if r.inconclusive_reason is not None:
            status = "INCONCLUSIVE"
            detail = r.inconclusive_reason
        elif r.accepted:
            status = "ACCEPTED"
            detail = "Accepted in `.specguard.json`"
        elif r.passed:
            status = "PASSED"
            detail = "No divergence"
        else:
            status = "FAILED"
            if r.counterexample is not None:
                args_str = ", ".join(f"{k}={v!r}" for k, v in r.counterexample.inputs.items())
                detail = f"`{args_str}` ({r.counterexample.mismatch_kind})"
            else:
                detail = "Regression"
        print(f"| {fn} | {status} | {r.inputs_tested} | {r.seed or ''} | {detail} |")

    br_rows = [r for r in report.results if r.blast_radius and r.blast_radius.callers]
    if br_rows:
        print("\n### Cross-Module Blast Radius")
        print("| Target | Caller | Hop | Risk |")
        print("| --- | --- | --- | --- |")
        for r in br_rows:
            assert r.blast_radius is not None
            for c in r.blast_radius.callers:
                print(f"| `{r.qualname}` | `{c.caller_id}` | {c.hop_distance} | {c.risk_level} |")

    if report.sql_findings:
        print("\n### SQL Scale-Cliff Simulator (SQLite only)")
        print("| Function | Table | Plan | Severity |")
        print("| --- | --- | --- | --- |")
        for f in report.sql_findings:
            print(f"| `{f.function_name}` | `{f.table_name}` | `{f.plan_summary}` | {f.severity} |")


def _run_diffs(
    diffs: List[FunctionDiff],
    base_ref: str,
    head_ref: str,
    max_examples: int,
    timeout_s: int,
    seed: Optional[int],
    as_json: bool,
    as_markdown: bool = False,
    call_graph: Optional[RepoCallGraph] = None,
    repo_path: Optional[Path] = None,
    save_history: bool = False,
    fail_on_inconclusive: bool = False,
    removed_breaks: Optional[List[ContractBreak]] = None,
    sandbox_mode: str = "auto",
    docker_image: str = "python:3.12-slim",
) -> int:
    from specguard.sandbox import make_sandbox

    _, actual_mode = make_sandbox(mode=sandbox_mode, per_call_timeout_s=timeout_s, image=docker_image)
    if diffs and actual_mode == "local" and not as_json and not as_markdown:
        print("WARNING: running PR code WITHOUT container isolation.")

    cfg = load_config(repo_path)
    report = VerificationReport(base_ref=base_ref, head_ref=head_ref)
    if removed_breaks:
        report.contract_breaks.extend(removed_breaks)
    for diff in diffs:
        result = verify_function_diff(
            diff,
            max_examples=max_examples,
            timeout_s=timeout_s,
            seed=seed,
            sandbox_mode=actual_mode,
            docker_image=docker_image,
        )
        target_id = f"{diff.file_path}::{diff.qualname}"
        if not result.passed and result.inconclusive_reason is None and target_id in cfg.accept:
            result.accepted = True
        if call_graph is not None:
            result.blast_radius = analyze_blast_radius(call_graph, diff, verification_result=result)
        report.results.append(result)

    report.sql_findings = analyze_diffs_for_sql(diffs, repo_path=repo_path)
    report.ai_summary = explain_report(report)

    if save_history and repo_path is not None:
        store = HistoryStore(repo_path / ".specguard" / "history.db")
        store.save_run(report, _report_to_dict(report, call_graph=call_graph))

    if as_json:
        print(json.dumps(_report_to_dict(report, call_graph=call_graph), indent=2))
    elif as_markdown:
        _print_markdown(report)
    else:
        _print_report(report, call_graph=call_graph)

    if not report.passed:
        return 1
    if fail_on_inconclusive and report.inconclusive_count > 0:
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="specguard", description="SpecGuard differential & invariant verification engine")
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Verify modified Python functions in a git repository")
    p_verify.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    p_verify.add_argument("--base", default="HEAD", help="Base git ref (default: HEAD)")
    p_verify.add_argument("--head", default="WORKTREE", help="Head git ref or WORKTREE (default: WORKTREE)")
    p_verify.add_argument("--max-examples", type=int, default=200, help="Max fuzzing inputs per function")
    p_verify.add_argument("--timeout", type=int, default=2, help="Per-call sandbox timeout in seconds")
    p_verify.add_argument("--seed", type=int, default=None, help="Optional Hypothesis random seed")
    p_verify.add_argument("--no-save", action="store_true", help="Do not persist run to .specguard/history.db")
    p_verify.add_argument("--fail-on-inconclusive", action="store_true", help="Exit 2 if any function is INCONCLUSIVE")
    p_verify.add_argument("--sandbox", choices=["auto", "docker", "local"], default="auto", help="Sandbox backend")
    p_verify.add_argument("--image", default="python:3.12-slim", help="Docker image for --sandbox docker")
    p_verify.add_argument("--markdown", action="store_true", help="Output Markdown report")
    p_verify.add_argument("--json", action="store_true", help="Output JSON report")

    p_files = sub.add_parser("verify-files", help="Compare two Python files directly")
    p_files.add_argument("old_file", help="Path to baseline Python file")
    p_files.add_argument("new_file", help="Path to modified Python file")
    p_files.add_argument("--max-examples", type=int, default=200, help="Max fuzzing inputs per function")
    p_files.add_argument("--timeout", type=int, default=2, help="Per-call sandbox timeout in seconds")
    p_files.add_argument("--seed", type=int, default=None, help="Optional Hypothesis random seed")
    p_files.add_argument("--fail-on-inconclusive", action="store_true", help="Exit 2 if any function is INCONCLUSIVE")
    p_files.add_argument("--json", action="store_true", help="Output JSON report")

    p_dash = sub.add_parser("dashboard", help="Launch the 3-panel interactive web dashboard")
    p_dash.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    p_dash.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_dash.add_argument("--port", type=int, default=3000, help="Port to serve dashboard (default: 3000)")

    p_demo = sub.add_parser("demo", help="Run an interactive end-to-end demo with all 3 verification stages")
    p_demo.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_demo.add_argument("--port", type=int, default=3000, help="Port to serve dashboard (default: 3000)")
    p_demo.add_argument("--no-dashboard", action="store_true", help="Print terminal report without starting HTTP server")

    p_explain = sub.add_parser("explain", help="Classify PR intent for failures in report.json")
    p_explain.add_argument("report_json", help="Path to report.json produced by specguard verify --json")
    p_explain.add_argument("--event", required=True, help="Path to GitHub event JSON containing pull_request")
    p_explain.add_argument("--trust-intent", action="store_true", help="Allow LLM 'intended' verdict to accept failures")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "verify":
        diffs = diff_git_repo(args.repo, base_ref=args.base, head_ref=args.head)
        removed, old_root, changed_files = find_removed_in_git_repo(args.repo, base_ref=args.base, head_ref=args.head)
        removed_breaks: List[ContractBreak] = []
        if removed and old_root:
            import networkx as nx

            old_graph = RepoCallGraph.from_repo(old_root)
            for rel_path, qualname in removed:
                target_id = f"{rel_path}::{qualname}"
                if target_id in old_graph.nx_graph:
                    callers = sorted(nx.ancestors(old_graph.nx_graph, target_id))
                    if callers:
                        has_external = any(c.split("::")[0] not in changed_files for c in callers)
                        sev = "HIGH" if has_external else "MEDIUM"
                        removed_breaks.append(
                            ContractBreak(
                                kind="function_removed",
                                function_id=target_id,
                                detail=f"Removed function still referenced by {len(callers)} caller(s) [{sev}]",
                                affected_callers=callers,
                            )
                        )
        call_graph = RepoCallGraph.from_repo(args.repo) if diffs else None
        return _run_diffs(
            diffs,
            base_ref=args.base,
            head_ref=args.head,
            max_examples=args.max_examples,
            timeout_s=args.timeout,
            seed=args.seed,
            as_json=args.json,
            as_markdown=args.markdown,
            call_graph=call_graph,
            repo_path=Path(args.repo).resolve(),
            save_history=not args.no_save,
            fail_on_inconclusive=args.fail_on_inconclusive,
            removed_breaks=removed_breaks,
            sandbox_mode=args.sandbox,
            docker_image=args.image,
        )

    if args.command == "verify-files":
        old_path = Path(args.old_file)
        new_path = Path(args.new_file)
        diffs = diff_sources(
            old_path.read_text(encoding="utf-8"),
            new_path.read_text(encoding="utf-8"),
            file_path=str(new_path),
        )
        return _run_diffs(
            diffs,
            base_ref=old_path.name,
            head_ref=new_path.name,
            max_examples=args.max_examples,
            timeout_s=args.timeout,
            seed=args.seed,
            as_json=args.json,
            fail_on_inconclusive=args.fail_on_inconclusive,
        )

    if args.command == "dashboard":
        server = create_dashboard_server(args.repo, host=args.host, port=args.port)
        print(f"SpecGuard Dashboard running at http://{args.host}:{args.port} (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.command == "demo":
        from specguard.demo import run_demo

        run_demo(serve_dashboard=not args.no_dashboard, host=args.host, port=args.port)
        return 0

    if args.command == "explain":
        rep = json.loads(Path(args.report_json).read_text(encoding="utf-8"))
        ev = json.loads(Path(args.event).read_text(encoding="utf-8"))
        pr = ev.get("pull_request", {})
        triaged = triage_report_dict(
            rep,
            pr_title=str(pr.get("title", "")),
            pr_body=str(pr.get("body", "")),
            trust_intent=args.trust_intent,
        )
        print("## SpecGuard Intent Triage\n")
        for r in triaged.get("results", []):
            if "intent_triage" in r:
                t = r["intent_triage"]
                print(f"- `{r['file_path']}::{r['qualname']}`: **{t['verdict']}** — {t['reason']}")
        return 0 if triaged.get("passed") else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
