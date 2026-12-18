"""Resource-capped subprocess sandbox for isolated Python function execution."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import textwrap
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

from specguard.models import ExecutionOutcome

_WORKER_SCRIPT = textwrap.dedent(
    """
    import importlib.util
    import json
    import resource
    import signal
    import sys
    import time
    import traceback
    from decimal import Decimal

    def _apply_limits(memory_mb: int) -> None:
        try:
            limit_bytes = memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_DATA, (limit_bytes, limit_bytes))
        except (ValueError, OSError):
            pass

    def _decode_value(obj):
        if isinstance(obj, dict) and "__specguard_decimal__" in obj:
            return Decimal(obj["__specguard_decimal__"])
        if isinstance(obj, list):
            return [_decode_value(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _decode_value(v) for k, v in obj.items()}
        return obj

    def _resolve_callable(module, qualname: str):
        target = module
        for part in qualname.split("."):
            target = getattr(target, part)
        return target

    class _CallTimeout(Exception):
        pass

    def _alarm_handler(signum, frame):
        raise _CallTimeout("Function execution exceeded per-input timeout")

    def main() -> None:
        payload = json.loads(sys.stdin.read())
        module_path = payload["module_path"]
        qualname = payload["qualname"]
        inputs_batch = payload["inputs_batch"]
        per_call_timeout_s = max(1, int(payload.get("per_call_timeout_s", 2)))
        memory_mb = int(payload.get("memory_mb", 512))

        _apply_limits(memory_mb)

        spec = importlib.util.spec_from_file_location("_specguard_target", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        fn = _resolve_callable(module, qualname)

        results = []
        signal.signal(signal.SIGALRM, _alarm_handler)

        for raw_kwargs in inputs_batch:
            kwargs = _decode_value(raw_kwargs)
            start = time.perf_counter()
            try:
                signal.alarm(per_call_timeout_s)
                ret = fn(**kwargs)
                signal.alarm(0)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                results.append({
                    "ok": True,
                    "return_repr": repr(ret),
                    "return_type": type(ret).__name__,
                    "duration_ms": round(elapsed_ms, 3),
                    "timed_out": False,
                })
            except _CallTimeout:
                signal.alarm(0)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                results.append({
                    "ok": False,
                    "exception_type": "TimeoutError",
                    "exception_message": f"Exceeded {per_call_timeout_s}s limit",
                    "duration_ms": round(elapsed_ms, 3),
                    "timed_out": True,
                })
            except Exception as exc:
                signal.alarm(0)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                tb_lines = traceback.format_exc().strip().splitlines()
                results.append({
                    "ok": False,
                    "exception_type": type(exc).__name__,
                    "exception_message": str(exc),
                    "traceback_tail": tb_lines[-1] if tb_lines else "",
                    "duration_ms": round(elapsed_ms, 3),
                    "timed_out": False,
                })

        sys.stdout.write(json.dumps(results))

    if __name__ == "__main__":
        main()
    """
).strip()


def _encode_value(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return {"__specguard_decimal__": str(obj)}
    if isinstance(obj, list):
        return [_encode_value(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _encode_value(v) for k, v in obj.items()}
    return obj


class SandboxRunner:
    """Executes target Python functions in an isolated, resource-capped subprocess."""

    def __init__(self, per_call_timeout_s: int = 2, memory_mb: int = 512) -> None:
        self.per_call_timeout_s = per_call_timeout_s
        self.memory_mb = memory_mb

    def evaluate_batch(
        self,
        module_source: str,
        qualname: str,
        inputs_batch: List[Dict[str, Any]],
    ) -> List[ExecutionOutcome]:
        """Run a batch of kwargs dicts against a function in a fresh subprocess."""
        if not inputs_batch:
            return []

        with tempfile.TemporaryDirectory(prefix="specguard_sbx_") as tmpdir:
            tmp_path = Path(tmpdir)
            mod_file = tmp_path / "target_mod.py"
            worker_file = tmp_path / "worker.py"
            mod_file.write_text(module_source, encoding="utf-8")
            worker_file.write_text(_WORKER_SCRIPT, encoding="utf-8")

            payload = {
                "module_path": str(mod_file),
                "qualname": qualname,
                "inputs_batch": [_encode_value(item) for item in inputs_batch],
                "per_call_timeout_s": self.per_call_timeout_s,
                "memory_mb": self.memory_mb,
            }

            overall_timeout = max(5, self.per_call_timeout_s * len(inputs_batch) + 5)
            try:
                proc = subprocess.run(
                    [sys.executable, str(worker_file)],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    timeout=overall_timeout,
                )
            except subprocess.TimeoutExpired:
                return [
                    ExecutionOutcome(
                        ok=False,
                        exception_type="TimeoutError",
                        exception_message="Sandbox subprocess timed out",
                        timed_out=True,
                    )
                    for _ in inputs_batch
                ]

            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Sandbox worker crashed").strip().splitlines()[-1]
                return [
                    ExecutionOutcome(
                        ok=False,
                        exception_type="SandboxCrash",
                        exception_message=err_msg,
                    )
                    for _ in inputs_batch
                ]

            raw_results = json.loads(proc.stdout)
            return [
                ExecutionOutcome(
                    ok=item["ok"],
                    return_repr=item.get("return_repr"),
                    return_type=item.get("return_type"),
                    exception_type=item.get("exception_type"),
                    exception_message=item.get("exception_message"),
                    traceback_tail=item.get("traceback_tail"),
                    duration_ms=item.get("duration_ms", 0.0),
                    timed_out=item.get("timed_out", False),
                )
                for item in raw_results
            ]

    def evaluate_one(
        self,
        module_source: str,
        qualname: str,
        kwargs: Dict[str, Any],
    ) -> ExecutionOutcome:
        """Convenience wrapper for running a single input in isolation."""
        return self.evaluate_batch(module_source, qualname, [kwargs])[0]
