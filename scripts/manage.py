"""Start/stop only this installation's API and worker.

Works out of a fresh clone: the interpreter defaults to the one running this
script, or to the project's agreed conda environment when it exists on this
machine. Override with MAS_PYTHON / MAS_PORT / MAS_DATA_DIR if needed.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen
import psutil

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("MAS_DATA_DIR", ROOT / "data")).resolve()
BACKEND = ROOT / "backend"
PORT = int(os.environ.get("MAS_PORT", "8877"))
URL = f"http://127.0.0.1:{PORT}"


def pick_python():
    explicit = os.environ.get("MAS_PYTHON")
    if explicit:
        candidate = Path(explicit)
        if not candidate.is_file():
            raise RuntimeError("MAS_PYTHON was not found: " + str(candidate))
        return candidate
    agreed = Path(
        r"E:\pipInstallingCollection\conda-env-environment\ml_learning\python.exe"
    )
    if agreed.is_file():
        return agreed
    if not sys.executable:
        raise RuntimeError("No Python interpreter found; set MAS_PYTHON.")
    return Path(sys.executable)


PYTHON = pick_python()


def owned(pid, module):
    try:
        p = psutil.Process(int(pid))
        return (
            p
            if module in p.cmdline() and Path(p.cwd()).resolve() == BACKEND.resolve()
            else None
        )
    except (psutil.Error, ValueError):
        return None


def running():
    try:
        with urlopen(URL + "/api/health", timeout=2) as r:
            return json.load(r).get("version") == "1.0.0"
    except Exception:
        return False


def start():
    DATA.mkdir(parents=True, exist_ok=True)
    if running():
        print("MAS Studio is already running: " + URL)
        return
    if not PYTHON.is_file():
        raise RuntimeError("Python was not found: " + str(PYTHON))
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        raise RuntimeError(
            "Build frontend first: cd frontend && npm ci && npm run build"
        )
    env = {**os.environ, "MAS_PORT": str(PORT), "MAS_DATA_DIR": str(DATA)}
    with (DATA / "api.log").open("ab", buffering=0) as log:
        process = subprocess.Popen(
            [
                str(PYTHON),
                "-m",
                "uvicorn",
                "mas.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(PORT),
            ],
            cwd=BACKEND,
            env=env,
            stdout=log,
            stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    (DATA / "api.pid").write_text(str(process.pid))
    for _ in range(40):
        if running():
            print(
                "MAS Studio ready: "
                + URL
                + "\nPython: "
                + str(PYTHON)
                + "\nLogs: "
                + str(DATA / "api.log")
            )
            return
        if process.poll() is not None:
            break
        time.sleep(0.25)
    raise RuntimeError("Startup failed. Read " + str(DATA / "api.log"))


def stop():
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "worker.stop").touch()
    worker = None
    if (DATA / "worker.pid").exists():
        worker = owned((DATA / "worker.pid").read_text(), "mas.worker")
    if worker:
        try:
            worker.wait(timeout=12)
        except psutil.TimeoutExpired:
            raise RuntimeError(
                "Worker has not stopped; inspect its log. API is left running."
            )
    if (DATA / "api.pid").exists():
        process = owned((DATA / "api.pid").read_text(), "mas.api:app")
        if process:
            process.terminate()
            process.wait(timeout=8)
    print("This installation has stopped. Committed artifacts are retained.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop"])
    args = parser.parse_args()
    try:
        start() if args.action == "start" else stop()
    except Exception as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(1)
