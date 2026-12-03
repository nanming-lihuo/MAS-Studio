"""Preview and remove only recorded, unreferenced orphan scratch directories."""

import hashlib
import json
import os
from pathlib import Path

from .cache_retention import _idle, _root, _hash
from .config import DomainError
from .purge import is_redirect

PREFIXES = {".development-", ".verification-"}
MAX_FILES = 5000
MAX_BYTES = 250_000_000


def _target(root, record, store):
    data = record["data"]
    run_id = data.get("run_id")
    prefix = data.get("purpose")
    if data.get("status") != "open" or prefix not in PREFIXES or not run_id:
        raise DomainError("目录没有可清理的来源记录", 409)
    run = store.get(run_id, "run")
    if run["project_id"] != record["project_id"] or record["parent_id"] != run_id:
        raise DomainError("临时目录与运行记录不匹配", 409)
    if run["data"].get("status") in {"queued", "running", "paused"}:
        raise DomainError("临时目录所属运行仍可执行", 409)
    raw = Path(data["path"]).absolute()
    expected_parent = root / "runs" / run_id
    if (raw.parent != expected_parent or not raw.name.startswith(prefix)
            or len(raw.name) <= len(prefix) or not raw.is_dir()
            or any(is_redirect(part) for part in (raw, *raw.parents))):
        raise DomainError("临时目录路径无效或包含联接", 409)
    path = raw.resolve()
    if path.parent != expected_parent.resolve() or not path.is_relative_to(root):
        raise DomainError("临时目录越过项目边界", 409)
    with store.connect() as db:
        referenced = db.execute(
            "SELECT 1 FROM objects WHERE id<>? AND instr(data,?)>0 LIMIT 1",
            (record["id"], path.name),
        ).fetchone() or db.execute(
            "SELECT 1 FROM events WHERE instr(data,?)>0 LIMIT 1", (path.name,),
        ).fetchone()
    if referenced:
        raise DomainError("临时目录仍被项目记录引用", 409)
    return path


def _contents(path):
    files, directories, total = [], [], 0
    def inaccessible(error):
        raise DomainError("临时目录存在无法检查的文件，不能删除", 409) from error
    for parent, dirs, names in os.walk(path, followlinks=False, onerror=inaccessible):
        base = Path(parent)
        if is_redirect(base) or any(is_redirect(base / name) for name in dirs + names):
            raise DomainError("临时目录内含联接，不能递归删除", 409)
        directories.extend((base / name).relative_to(path).as_posix() for name in dirs)
        for name in names:
            item = base / name
            if not item.is_file():
                raise DomainError("临时目录含特殊文件，不能删除", 409)
            st = item.stat()
            total += st.st_size
            if len(files) >= MAX_FILES or total > MAX_BYTES:
                raise DomainError("临时目录超出安全预览上限", 409)
            files.append({"path": item.relative_to(path).as_posix(), "size": st.st_size,
                          "mtime_ns": st.st_mtime_ns, "sha256": _hash(item)})
    return {"files": sorted(files, key=lambda item: item["path"]),
            "directories": sorted(directories), "bytes": total}


def preview(store, project):
    root = _root(project)
    _idle(store, project["id"], root)
    candidates, skipped = [], []
    for record in store.iter_all("temporary_directory", project_id=project["id"]):
        if record["data"].get("status") != "open":
            continue
        try:
            path = _target(root, record, store)
            contents = _contents(path)
            candidates.append({"record_id": record["id"], "version": record["version"],
                               "path": path.relative_to(root).as_posix(), **contents})
        except DomainError as error:
            skipped.append({"record_id": record["id"], "reason": str(error)})
    candidates.sort(key=lambda item: item["path"])
    payload = {"project_id": project["id"], "candidates": candidates, "skipped": skipped}
    token = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {**payload, "token": token, "directory_count": len(candidates),
            "file_count": sum(len(item["files"]) for item in candidates),
            "bytes": sum(item["bytes"] for item in candidates)}


def execute(store, project, token):
    if not isinstance(token, str) or len(token) != 64:
        raise DomainError("请先获取临时目录清理预览")
    current = preview(store, project)
    if current["token"] != token:
        raise DomainError("临时目录清理预览已变化，请重新预览", 409)
    root = _root(project)
    removed, freed, failures = 0, 0, []
    for item in current["candidates"]:
        try:
            _idle(store, project["id"], root)
            record = store.get(item["record_id"], "temporary_directory")
            path = _target(root, record, store)
            if record["version"] != item["version"] or _contents(path) != {
                key: item[key] for key in ("files", "directories", "bytes")
            }:
                raise DomainError("临时目录内容已变化", 409)
            # Delete only previewed files; newly created files must survive and block rmdir.
            for entry in item["files"]:
                target = path / entry["path"]
                if (not target.resolve().is_relative_to(path)
                        or any(is_redirect(part) for part in (target, *target.parents))):
                    raise DomainError("临时文件路径已变化", 409)
                if _hash(target) != entry["sha256"]:
                    raise DomainError("临时文件内容已变化", 409)
                target.unlink()
                freed += entry["size"]
            for directory in sorted(item["directories"], key=lambda name: len(Path(name).parts), reverse=True):
                target = path / directory
                if (not target.resolve().is_relative_to(path)
                        or any(is_redirect(part) for part in (target, *target.parents))):
                    raise DomainError("临时子目录路径已变化", 409)
                target.rmdir()
            path.rmdir()
            store.patch(record["id"], {"status": "cleaned"})
            removed += 1
        except (OSError, DomainError) as error:
            failures.append({"path": item["path"], "reason": str(error)})
            if isinstance(error, DomainError):
                break
    receipt = {"kind": "orphan_temporary_directory", "removed_directories": removed,
               "freed_bytes": freed, "failures": failures, "skipped": current["skipped"],
               "preview_token": token}
    store.create("cleanup_receipt", receipt, project_id=project["id"])
    return receipt
