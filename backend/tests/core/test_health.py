"""Readiness checks: parallel, with timeouts, and without leaking failure details."""
import time

from app.core.health import run_checks


def ok():
    return None


def failing():
    raise ConnectionError("could not connect: password=hunter2 host=db.internal")


def test_no_checks_means_ready():
    report = run_checks({})
    assert report.ok and report.http_status == 200 and report.to_dict() == {"status": "ok", "checks": {}}


def test_all_checks_passing():
    report = run_checks({"database": ok, "valkey": ok})
    assert report.ok and report.http_status == 200
    body = report.to_dict()
    assert body["status"] == "ok" and set(body["checks"]) == {"database", "valkey"}
    assert all(c["status"] == "ok" and c["duration_ms"] >= 0 for c in body["checks"].values())


def test_one_failing_check_makes_the_service_unavailable_but_reports_the_others():
    report = run_checks({"database": ok, "valkey": failing, "storage": ok})
    assert not report.ok and report.http_status == 503
    body = report.to_dict()
    assert body["status"] == "fail"
    assert body["checks"]["valkey"]["status"] == "fail" and body["checks"]["database"]["status"] == "ok"


def test_failure_details_never_leave_the_server():
    body = run_checks({"database": failing}).to_dict()
    assert body["checks"]["database"]["error"] == "ConnectionError"
    assert "hunter2" not in str(body) and "db.internal" not in str(body)


def test_a_hung_check_times_out_and_does_not_hang_the_probe():
    started = time.perf_counter()
    report = run_checks({"fast": ok, "stuck": lambda: time.sleep(3)}, timeout=0.3)
    assert time.perf_counter() - started < 1.5
    body = report.to_dict()
    assert body["checks"]["stuck"]["error"].startswith("timed out") and body["checks"]["fast"]["status"] == "ok"
    assert report.http_status == 503


def test_checks_run_in_parallel():
    started = time.perf_counter()
    report = run_checks({name: (lambda: time.sleep(0.3)) for name in ("a", "b", "c", "d")}, timeout=2)
    assert report.ok and time.perf_counter() - started < 0.9              # four 0.3 s checks would take 1.2 s in a row


def test_the_order_of_the_checks_is_kept():
    report = run_checks({"z": ok, "a": ok, "m": ok})
    assert [c.name for c in report.checks] == ["z", "a", "m"]


def test_every_check_error_is_reported_separately():
    class Boom(Exception):
        pass

    def boom():
        raise Boom("x")

    body = run_checks({"one": failing, "two": boom, "three": ok}).to_dict()
    assert body["checks"]["one"]["error"] == "ConnectionError" and body["checks"]["two"]["error"] == "Boom"
