"""Core data models for SpecGuard Milestone 1."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class ParamSpec:
    """Inferred parameter metadata for a Python function."""

    name: str
    inferred_type: str
    has_default: bool = False
    default_repr: Optional[str] = None
    confidence: str = "annotation"  # "annotation" | "default" | "heuristic" | "fallback"


@dataclass(frozen=True)
class FunctionDiff:
    """Represents a single modified Python function between base and head revisions."""

    file_path: str
    function_name: str
    qualname: str
    old_source: str
    new_source: str
    old_module_source: str
    new_module_source: str
    params: List[ParamSpec] = field(default_factory=list)
    old_lineno: int = 1
    new_lineno: int = 1
    old_root: Optional[str] = None
    new_root: Optional[str] = None


@dataclass(frozen=True)
class ExecutionOutcome:
    """Result of executing a function once inside the isolated sandbox."""

    ok: bool
    return_repr: Optional[str] = None
    return_type: Optional[str] = None
    exception_type: Optional[str] = None
    exception_message: Optional[str] = None
    traceback_tail: Optional[str] = None
    duration_ms: float = 0.0
    timed_out: bool = False

    def matches(self, other: "ExecutionOutcome") -> bool:
        """Return True if both outcomes represent equivalent observable behavior."""
        if self.timed_out != other.timed_out:
            return False
        if self.timed_out and other.timed_out:
            return True
        if self.ok != other.ok:
            return False
        if self.ok:
            return self.return_repr == other.return_repr and self.return_type == other.return_type
        return self.exception_type == other.exception_type


@dataclass(frozen=True)
class Counterexample:
    """Minimal reproducing input where old and new function behavior diverged."""

    inputs: Dict[str, Any]
    old_outcome: ExecutionOutcome
    new_outcome: ExecutionOutcome
    mismatch_kind: str  # "exception_regression" | "return_divergence" | "timeout_regression"


@dataclass(frozen=True)
class BlastRadiusCaller:
    """An upstream caller affected by a modified function."""

    caller_id: str
    file_path: str
    qualname: str
    hop_distance: int
    handles_exception: bool = False
    is_entrypoint: bool = False
    risk_level: str = "MEDIUM"  # "HIGH" | "MEDIUM" | "LOW"
    confidence: str = "high"  # "high" | "low"


@dataclass(frozen=True)
class ContractBreak:
    """A static or dynamic cross-module contract violation."""

    kind: str  # "signature_break" | "return_type_shift" | "uncaught_exception"
    function_id: str
    detail: str
    affected_callers: List[str] = field(default_factory=list)


@dataclass
class BlastRadiusReport:
    """Transitive impact and contract analysis for a modified function."""

    target_id: str
    total_callers: int
    affected_modules: List[str] = field(default_factory=list)
    callers: List[BlastRadiusCaller] = field(default_factory=list)
    contract_breaks: List[ContractBreak] = field(default_factory=list)


@dataclass
class FunctionVerificationResult:
    """Verification summary for one modified function."""

    file_path: str
    function_name: str
    qualname: str
    inputs_tested: int
    duration_ms: float
    passed: bool
    counterexample: Optional[Counterexample] = None
    blast_radius: Optional[BlastRadiusReport] = None
    error: Optional[str] = None
    inconclusive_reason: Optional[str] = None
    seed: Optional[int] = None
    accepted: bool = False


@dataclass(frozen=True)
class QueryFinding:
    """Result of simulating a SQL query across small vs. scaled synthetic tables."""

    file_path: str
    function_name: str
    query_sql: str
    table_name: str
    plan_summary: str
    is_full_scan: bool
    small_rows: int
    small_ms: float
    large_rows: int
    large_ms: float
    slowdown_factor: float
    suggested_index: Optional[str] = None
    severity: str = "OK"  # "CRITICAL" | "WARNING" | "OK"


@dataclass
class VerificationReport:
    """Aggregate report across all modified functions in a diff."""

    base_ref: str
    head_ref: str
    results: List[FunctionVerificationResult] = field(default_factory=list)
    sql_findings: List[QueryFinding] = field(default_factory=list)
    contract_breaks: List[ContractBreak] = field(default_factory=list)
    ai_summary: Optional[str] = None

    @property
    def passed(self) -> bool:
        funcs_ok = all(r.passed or r.inconclusive_reason is not None or r.accepted for r in self.results)
        sql_ok = all(f.severity != "CRITICAL" for f in self.sql_findings)
        return funcs_ok and sql_ok and not self.contract_breaks

    @property
    def failure_count(self) -> int:
        func_fails = sum(
            1 for r in self.results if not r.passed and r.inconclusive_reason is None and not r.accepted
        )
        sql_fails = sum(1 for f in self.sql_findings if f.severity == "CRITICAL")
        return func_fails + sql_fails + len(self.contract_breaks)

    @property
    def inconclusive_count(self) -> int:
        return sum(1 for r in self.results if r.inconclusive_reason is not None)
