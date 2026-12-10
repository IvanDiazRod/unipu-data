"""Readiness checks: is every service the API needs reachable? (NFR-15, NFR-10)

`/healthz` (liveness) never calls this: a database outage must not make the orchestrator restart the API.
`/readyz` runs the registered checks in parallel, each with its own timeout, and reports every one.
Failure details never leave the server: only the kind of error is reported, because exception text from
a database driver can contain the connection string.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    duration_ms: float
    error: str | None = None


@dataclass
class HealthReport:
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def http_status(self) -> int:
        return 200 if self.ok else 503

    def to_dict(self) -> dict:
        return {
            "status": "ok" if self.ok else "fail",
            "checks": {c.name: ({"status": "ok", "duration_ms": c.duration_ms} if c.ok
                                else {"status": "fail", "duration_ms": c.duration_ms, "error": c.error})
                       for c in self.checks},
        }


def run_checks(checks: Mapping[str, Callable[[], object]], timeout: float = 2.0) -> HealthReport:
    """Run every check (a function that raises when something is wrong) in parallel, each within `timeout`."""
    if not checks:
        return HealthReport([])

    started = {name: time.perf_counter() for name in checks}
    executor = ThreadPoolExecutor(max_workers=len(checks), thread_name_prefix="readiness")
    futures = {name: executor.submit(check) for name, check in checks.items()}
    deadline = time.perf_counter() + timeout
    results: list[CheckResult] = []
    try:
        for name, future in futures.items():
            remaining = max(0.0, deadline - time.perf_counter())
            try:
                future.result(timeout=remaining)
                error = None
            except FutureTimeout:
                error = f"timed out after {timeout:g}s"
            except Exception as exc:                                  # the kind of error only, never its text
                error = type(exc).__name__
            elapsed = round((time.perf_counter() - started[name]) * 1000, 1)
            results.append(CheckResult(name, error is None, elapsed, error))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)           # a hung check must not hang the probe
    return HealthReport(results)
