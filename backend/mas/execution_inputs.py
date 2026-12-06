"""Bind a confirmed data attachment to a single run's local executions."""

import json
import re
from pathlib import Path

from . import attachments, workspaces
from .config import DATA, DomainError
from .security import digest, safe_path
from .store import now


def bind(store, run, attachment_id, prefix, expected_sha256):
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,39}", prefix):
        raise DomainError("数据输入的环境变量前缀无效")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise DomainError("须提供原件的 SHA-256")
    if not isinstance(attachment_id, str) or not re.fullmatch(r"[0-9a-f]{16}", attachment_id):
        raise DomainError("附件标识无效")
    scope = workspaces.family(store, run["project_id"])["id"]
    attachment = attachments.resolve(store, [attachment_id], scope)[0]["data"]
    if Path(attachment["name"]).suffix.lower() != ".csv":
        raise DomainError("此入口只绑定 CSV 原件")
    binding = {"attachment_id": attachment_id, "name": attachment["name"],
               "sha256": expected_sha256, "prefix": prefix}
    input_bytes(attachment, binding)
    with store.connect(transaction=True) as db:
        row = db.execute("SELECT data,version FROM objects WHERE id=?", (run["id"],)).fetchone()
        if not row or row["version"] != run["version"]:
            raise DomainError("运行已变化，请刷新后再绑定", 409)
        data = json.loads(row["data"])
        if data.get("execution_input") == binding:
            return run
        if (
            data["status"] not in {"failed", "needs_input", "budget_exhausted", "waiting_provider", "interrupted"}
            or data.get("archived_at") or data.get("execution_input")
            or data.get("execution_mode") != "trusted_local"
            or db.execute("SELECT 1 FROM jobs WHERE run_id=? AND state IN ('queued','running')", (run["id"],)).fetchone()
        ):
            raise DomainError("仅可为已停止的可信本地运行首次绑定输入原件", 409)
        if not any(attachment_id in reply.get("attachment_ids", []) for reply in data.get("confirmed_decisions", [])):
            raise DomainError("原件须来自本运行已确认的答复附件", 409)
        at = now()
        data["execution_input"] = binding
        db.execute("UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                   (json.dumps(data, ensure_ascii=False), at, run["id"]))
        db.execute("INSERT INTO events(run_id,type,at,data) VALUES(?,?,?,?)",
                   (run["id"], "run.execution_input_bound", at, json.dumps(binding, ensure_ascii=False)))
    return store.get(run["id"])


def input_bytes(attachment, binding):
    target = safe_path(DATA / "attachments", binding["attachment_id"] + "/" + attachment["name"])
    if Path(attachment["path"]).resolve() != target:
        raise DomainError("输入原件的位置与附件记录不一致", 409)
    try:
        with target.open("rb") as stream:
            blob = stream.read(10_000_001)
    except OSError as exc:
        raise DomainError("无法读取已绑定的输入原件", 409) from exc
    if len(blob) != attachment["size"] or len(blob) > 10_000_000 or digest(blob) != binding["sha256"]:
        raise DomainError("绑定的输入原件与确认的 SHA-256 不一致", 409)
    return blob


def stage(store, data, scratch):
    if not (binding := data.get("execution_input")):
        return {}
    attachment = store.get(binding["attachment_id"], "attachment")["data"]
    root = safe_path(scratch, "mas-execution-input")
    if root.exists():
        raise DomainError("候选占用了平台数据输入目录", 409)
    blob = input_bytes(attachment, binding)
    target = safe_path(root, "input.csv")
    root.mkdir()
    target.write_bytes(blob)
    prefix = binding["prefix"]
    return {prefix + "_CSV": str(target), prefix + "_SHA256": binding["sha256"]}
