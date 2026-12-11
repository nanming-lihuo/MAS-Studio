import os
import sys
import tempfile
import threading
import time

os.environ["MAS_DATA_DIR"] = tempfile.mkdtemp(prefix="mas-test-session-")
os.environ["MAS_DISABLE_WORKER"] = "1"

_progress = {
    "total": 0, "done": 0, "seen": set(), "started": time.monotonic(),
    "current": None, "failed": 0, "skipped": 0,
}
_stop_heartbeat = threading.Event()


def _heartbeat():
    while not _stop_heartbeat.wait(60):
        label = _progress["current"]
        if not label:
            continue
        elapsed = time.monotonic() - _progress["started"]
        label = label.encode("ascii", "replace").decode()
        sys.stderr.write(f"[progress] still running {elapsed:5.0f}s {label[:96]}\n")
        sys.stderr.flush()


def pytest_sessionstart(session):
    threading.Thread(target=_heartbeat, daemon=True).start()


def pytest_sessionfinish(session, exitstatus):
    _stop_heartbeat.set()
    total = _progress["total"] or _progress["done"]
    elapsed = time.monotonic() - _progress["started"]
    sys.stderr.write(
        f"\n[progress] finished {_progress['done']}/{total} in {elapsed:.0f}s, "
        f"failed {_progress['failed']}, skipped {_progress['skipped']}\n"
    )
    sys.stderr.flush()


def pytest_runtest_logstart(nodeid, location):
    _progress["current"] = nodeid


def pytest_collection_finish(session):
    _progress["total"] = len(session.items)
    sys.stderr.write(f"[progress] collected {_progress['total']} tests\n")
    sys.stderr.flush()


def pytest_runtest_logreport(report):
    if report.when == "teardown":
        _progress["current"] = None
        return
    if report.when == "setup" and not (report.failed or report.skipped):
        return
    if report.when not in ("setup", "call"):
        return
    if report.nodeid in _progress["seen"]:
        return
    _progress["seen"].add(report.nodeid)
    _progress["done"] += 1
    if report.failed:
        _progress["failed"] += 1
    if report.skipped:
        _progress["skipped"] += 1
    done = _progress["done"]
    total = _progress["total"] or done
    tty = sys.stderr.isatty()
    # A failure is always worth a line of its own, even when output is piped.
    if not tty and not report.failed and done != total and done % 20:
        return
    percent = done * 100 // total
    width = 24
    filled = width * done // total
    label = report.nodeid.split("::")[-1].encode("ascii", "replace").decode()
    elapsed = time.monotonic() - _progress["started"]
    eta = elapsed / done * (total - done) if done else 0.0
    state = "FAIL" if report.failed else "skip" if report.skipped else "ok"
    sys.stderr.write(
        ("\r" if tty else "\n")
        + f"[{'#' * filled}{'-' * (width - filled)}] {percent:3d}% "
        f"{done}/{total} {elapsed:5.0f}s eta {eta:4.0f}s {state:4s} {label[:72]}"
        + ("" if tty and done != total else "\n")
    )
    sys.stderr.flush()

