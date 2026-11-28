"""Run-scoped, durable status and byte-cursor logs for experiment attempts."""

import codecs
import re
from pathlib import Path

from .config import DomainError
from .store import now, uid


def save(store, run_id, job, **updates):
    jobs = store.get(run_id, "run")["data"].get("experiment_jobs", {})
    store.patch(run_id, {**updates, "experiment_jobs": {**jobs, job["id"]: job}})


def begin(runner, node, batch):
    job = {
        "id": uid(),
        "node_id": node["id"],
        "batch": batch,
        "status": "prepared",
        "created_at": now(),
        "exit_codes": [],
    }
    save(runner.store, runner.id, job)
    return job


def log_path(run_root, id):
    if not isinstance(id, str) or not re.fullmatch(r"[0-9a-f]{16}", id):
        raise DomainError("实验任务不存在", 404)
    root = Path(run_root).resolve()
    path = root / ".experiment-logs" / (id + ".txt")
    if not path.resolve().is_relative_to(root):
        raise DomainError("实验日志超出当前运行目录", 409)
    return path


def read(run, run_root, id, offset):
    path = log_path(run_root, id)
    job = run["data"].get("experiment_jobs", {}).get(id)
    if not job:
        raise DomainError("实验任务不属于当前运行", 404)
    if type(offset) is not int or offset < 0:
        raise DomainError("日志游标须为非负整数")
    try:
        with path.open("rb") as log:
            size = path.stat().st_size
            if offset > size:
                raise DomainError("日志游标超出范围")
            log.seek(offset)
            chunk = log.read(12000)
    except FileNotFoundError:
        if offset:
            raise DomainError("日志游标超出范围") from None
        size, chunk = 0, b""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(chunk, final=offset + len(chunk) >= size)
    unread, _ = decoder.getstate()
    return {
        "job": job,
        "text": text,
        "next_offset": offset + len(chunk) - len(unread),
        "size": size,
    }
