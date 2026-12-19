"""Provider-agnostic AI root-cause & patch explainer (Gemini, Groq, or deterministic fallback)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from specguard.models import VerificationReport


def _build_prompt(report: VerificationReport) -> str:
    lines: List[str] = [
        "You are SpecGuard's root-cause analyzer. Be concise (2-4 bullet points).",
        f"Comparing {report.base_ref} -> {report.head_ref}.",
    ]
    for r in report.results:
        if not r.passed and r.counterexample is not None:
            cx = r.counterexample
            lines.append(
                f"- Function {r.file_path}::{r.qualname} failed ({cx.mismatch_kind}) on inputs {cx.inputs!r}. "
                f"Old: ok={cx.old_outcome.ok}, ret={cx.old_outcome.return_repr}, exc={cx.old_outcome.exception_type}. "
                f"New: ok={cx.new_outcome.ok}, ret={cx.new_outcome.return_repr}, exc={cx.new_outcome.exception_type}."
            )
        if r.blast_radius and r.blast_radius.contract_breaks:
            for cb in r.blast_radius.contract_breaks:
                lines.append(f"- Contract break ({cb.kind}): {cb.detail}")
    for f in report.sql_findings:
        if f.severity != "OK":
            lines.append(
                f"- SQL {f.severity} in {f.file_path}::{f.function_name}: plan='{f.plan_summary}', "
                f"slowdown={f.slowdown_factor}x, suggested_index='{f.suggested_index}'."
            )
    lines.append("Provide: 1) Root Cause, 2) Exact Suggested Fix.")
    return "\n".join(lines)


def _call_gemini(prompt: str, api_key: str) -> str:
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()


def _call_groq(prompt: str, api_key: str) -> str:
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = json.dumps(
        {
            "model": "llama-3.3-70b-versatile",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "max_tokens": 300,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def _deterministic_fallback(report: VerificationReport) -> str:
    if report.passed:
        return "All differential checks, cross-module contracts, and SQL query plans passed."

    bullets: List[str] = []
    for r in report.results:
        if not r.passed and r.counterexample is not None:
            cx = r.counterexample
            args_str = ", ".join(f"{k}={v!r}" for k, v in cx.inputs.items())
            if cx.mismatch_kind == "exception_regression":
                bullets.append(
                    f"• Cause ({r.qualname}): Input ({args_str}) now raises {cx.new_outcome.exception_type} "
                    f"instead of returning {cx.old_outcome.return_repr}. Restore the missing guard clause for this edge case."
                )
            else:
                bullets.append(
                    f"• Cause ({r.qualname}): Behavioral divergence on ({args_str}) — "
                    f"old returned {cx.old_outcome.return_repr}, new returned {cx.new_outcome.return_repr}."
                )
    for f in report.sql_findings:
        if f.severity != "OK":
            fix = f" Apply: {f.suggested_index}" if f.suggested_index else ""
            bullets.append(
                f"• SQL Scale Cliff ({f.function_name}): '{f.plan_summary}' caused a {f.slowdown_factor}x slowdown "
                f"({f.small_rows} -> {f.large_rows:,} rows).{fix}"
            )
    return "\n".join(bullets)


def explain_report(report: VerificationReport, provider: str = "auto") -> str:
    """Generate a root-cause & patch summary using Gemini, Groq, or deterministic fallback."""
    if report.passed:
        return _deterministic_fallback(report)

    prompt = _build_prompt(report)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()

    try:
        if provider in ("auto", "gemini") and gemini_key:
            return _call_gemini(prompt, gemini_key)
        if provider in ("auto", "groq") and groq_key:
            return _call_groq(prompt, groq_key)
    except (urllib.error.URLError, KeyError, IndexError, TimeoutError, json.JSONDecodeError):
        pass

    return _deterministic_fallback(report)
