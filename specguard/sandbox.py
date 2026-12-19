"""Resource-capped subprocess sandbox for isolated Python function execution."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from specguard.models import ExecutionOutcome

_WORKER_SCRIPT = textwrap.dedent(
    """
    import asyncio
    import importlib.util
    import inspect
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

    class _UnsupportedTarget(Exception):
        pass

    def _resolve_callable(module, qualname: str):
        parts = qualname.split(".")
        if len(parts) == 2:
            cls_name, method_name = parts
            cls = getattr(module, cls_name)
            try:
                instance = cls()
            except Exception as exc:
                raise _UnsupportedTarget(f"cannot construct {cls_name}(): {exc}") from exc
            return getattr(instance, method_name)
        target = module
        for part in parts:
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
        root = payload.get("root")

        if root:
            sys.path.insert(0, root)

        _apply_limits(memory_mb)

        try:
            spec = importlib.util.spec_from_file_location("_specguard_target", module_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            fn = _resolve_callable(module, qualname)
        except _UnsupportedTarget as exc:
            err = {
                "ok": False,
                "exception_type": "Unsupported",
                "exception_message": str(exc),
                "duration_ms": 0.0,
                "timed_out": False,
            }
            sys.stdout.write(json.dumps([err for _ in inputs_batch]))
            return
        except Exception as exc:
            err = {
                "ok": False,
                "exception_type": type(exc).__name__,
                "exception_message": str(exc),
                "duration_ms": 0.0,
                "timed_out": False,
            }
            sys.stdout.write(json.dumps([err for _ in inputs_batch]))
            return

        results = []
        signal.signal(signal.SIGALRM, _alarm_handler)

        for raw_kwargs in inputs_batch:
            kwargs = _decode_value(raw_kwargs)
            start = time.perf_counter()
            try:
                signal.alarm(per_call_timeout_s)
                ret = fn(**kwargs)
                if inspect.iscoroutine(ret):
                    ret = asyncio.run(ret)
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
        root: Optional[str] = None,
        rel_path: Optional[str] = None,
    ) -> List[ExecutionOutcome]:
        """Run a batch of kwargs dicts against a function in a fresh subprocess."""
        if not inputs_batch:
            return []

        with tempfile.TemporaryDirectory(prefix="specguard_sbx_") as tmpdir:
            tmp_path = Path(tmpdir)
            worker_file = tmp_path / "worker.py"
            worker_file.write_text(_WORKER_SCRIPT, encoding="utf-8")

            if root and rel_path:
                mod_file = Path(root) / rel_path
            else:
                mod_file = tmp_path / "target_mod.py"
                mod_file.write_text(module_source, encoding="utf-8")

            payload = {
                "module_path": str(mod_file),
                "qualname": qualname,
                "inputs_batch": [_encode_value(item) for item in inputs_batch],
                "per_call_timeout_s": self.per_call_timeout_s,
                "memory_mb": self.memory_mb,
                "root": root,
            }

            overall_timeout = max(5, self.per_call_timeout_s * len(inputs_batch) + 5)
            try:
                proc = subprocess.run(
                    [sys.executable, str(worker_file)],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    timeout=overall_timeout,
                    cwd=root if root else None,
                    env={"PATH": "/usr/bin:/bin", "PYTHONHASHSEED": "0", "HOME": str(tmp_path)},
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
        root: Optional[str] = None,
        rel_path: Optional[str] = None,
    ) -> ExecutionOutcome:
        """Convenience wrapper for running a single input in isolation."""
        return self.evaluate_batch(module_source, qualname, [kwargs], root=root, rel_path=rel_path)[0]


class DockerSandboxRunner:
    """Executes target Python functions inside a network-isolated, read-only Docker container."""

    def __init__(
        self,
        per_call_timeout_s: int = 2,
        memory_mb: int = 512,
        image: str = "python:3.12-slim",
    ) -> None:
        self.per_call_timeout_s = per_call_timeout_s
        self.memory_mb = memory_mb
        self.image = image

    def evaluate_batch(
        self,
        module_source: str,
        qualname: str,
        inputs_batch: List[Dict[str, Any]],
        root: Optional[str] = None,
        rel_path: Optional[str] = None,
    ) -> List[ExecutionOutcome]:
        if not inputs_batch:
            return []

        with tempfile.TemporaryDirectory(prefix="specguard_dkr_") as tmpdir:
            tmp_path = Path(tmpdir)
            os.chmod(tmp_path, 0o755)
            worker_file = tmp_path / "worker.py"
            worker_file.write_text(_WORKER_SCRIPT, encoding="utf-8")
            os.chmod(worker_file, 0o644)

            if root and rel_path:
                tree_dir = Path(root)
                target_rel = rel_path
            else:
                tree_dir = tmp_path / "tree"
                tree_dir.mkdir(parents=True, exist_ok=True)
                os.chmod(tree_dir, 0o755)
                target_rel = "target_mod.py"
                target_file = tree_dir / target_rel
                target_file.write_text(module_source, encoding="utf-8")
                os.chmod(target_file, 0o644)

            payload = {
                "module_path": f"/work/{target_rel}",
                "qualname": qualname,
                "inputs_batch": [_encode_value(item) for item in inputs_batch],
                "per_call_timeout_s": self.per_call_timeout_s,
                "memory_mb": self.memory_mb,
                "root": "/work",
            }

            cmd = [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "128",
                "--memory",
                f"{self.memory_mb}m",
                "--memory-swap",
                f"{self.memory_mb}m",
                "--cpus",
                "1",
                "--tmpfs",
                "/tmp:rw,size=64m",
                "--user",
                "65534:65534",
                "-e",
                "PYTHONHASHSEED=0",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-v",
                f"{tree_dir}:/work:ro",
                "-v",
                f"{worker_file}:/worker.py:ro",
                "-w",
                "/work",
                self.image,
                "python",
                "/worker.py",
            ]

            overall_timeout = max(10, self.per_call_timeout_s * len(inputs_batch) + 10)
            try:
                proc = subprocess.run(
                    cmd,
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
                        exception_message="Docker sandbox timed out",
                        timed_out=True,
                    )
                    for _ in inputs_batch
                ]

            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Docker sandbox crashed").strip().splitlines()[-1]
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
        root: Optional[str] = None,
        rel_path: Optional[str] = None,
    ) -> ExecutionOutcome:
        return self.evaluate_batch(module_source, qualname, [kwargs], root=root, rel_path=rel_path)[0]


def make_sandbox(mode: str = "auto", per_call_timeout_s: int = 2, memory_mb: int = 512, image: str = "python:3.12-slim"):
    """Select DockerSandboxRunner when requested/available, else local SandboxRunner."""
    has_docker = shutil.which("docker") is not None
    if mode == "docker" or (mode == "auto" and has_docker):
        if has_docker:
            return DockerSandboxRunner(per_call_timeout_s=per_call_timeout_s, memory_mb=memory_mb, image=image), "docker"
    return SandboxRunner(per_call_timeout_s=per_call_timeout_s, memory_mb=memory_mb), "local"
