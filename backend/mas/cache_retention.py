"""Conservative, reviewable removal of rebuildable project bytecode caches."""

import hashlib
import json
import os
from pathlib import Path

from .config import DomainError
from .purge import is_redirect


def _idle(store, project_id, root):
    with store.connect() as db:
        active = db.execute(
            "SELECT 1 FROM objects WHERE project_id=? AND kind IN ('run','assistant_job') "
            "AND json_extract(data,'$.status') IN ('queued','running','paused') LIMIT 1",
            (project_id,),
        ).fetchone()
    if active:
        raise DomainError("项目有活动任务，暂不能清理缓存", 409)
    try:
        import psutil
        for process in psutil.process_iter():
            if process.pid == os.getpid():
                continue
            try:
                cwd = process.cwd()
                command = process.cmdline()
                uses_project = any(
                    Path(arg).is_absolute() and Path(arg).resolve().is_relative_to(root)
                    for arg in command[1:]
                )
                if (cwd and Path(cwd).resolve().is_relative_to(root)) or uses_project:
                    raise DomainError("项目目录仍被外部进程使用，暂不能清理缓存", 409)
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
    except ImportError:
        raise DomainError("无法检查外部进程，暂不能清理缓存", 409) from None


def _root(project):
    raw = Path(project["data"]["root"]).absolute()
    root = raw.resolve()
    if not root.is_dir() or any(is_redirect(p) for p in (raw, *raw.parents)):
        raise DomainError("项目根目录无效或含联接，不能清理缓存", 409)
    return root


def _hash(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def preview(store, project):
    root = _root(project)
    _idle(store, project["id"], root)
    workspace = root / "workspace"
    files, skipped = [], []
    if workspace.exists():
        if is_redirect(workspace):
            raise DomainError("工作区包含联接，不能清理缓存", 409)
        for parent, dirs, names in os.walk(workspace, followlinks=False):
            base = Path(parent)
            if is_redirect(base):
                raise DomainError("工作区包含联接，不能清理缓存", 409)
            if any(is_redirect(base / name) for name in dirs + names):
                raise DomainError("工作区包含联接，不能清理缓存", 409)
            if base.name != "__pycache__":
                continue
            dirs[:] = []
            if not names or any(not name.endswith(".pyc") for name in names):
                skipped.append({"path": base.relative_to(root).as_posix(), "reason": "含非字节码文件或为空"})
                continue
            for name in names:
                path = base / name
                if not path.resolve().is_relative_to(workspace.resolve()):
                    raise DomainError("缓存路径越过工作区边界", 409)
                st = path.stat()
                files.append({"path": path.relative_to(root).as_posix(), "size": st.st_size,
                              "mtime_ns": st.st_mtime_ns, "sha256": _hash(path)})
    files.sort(key=lambda item: item["path"])
    payload = {"project_id": project["id"], "files": files, "skipped": skipped}
    token = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {**payload, "token": token, "file_count": len(files),
            "bytes": sum(item["size"] for item in files)}


def execute(store, project, token, *, trigger="manual"):
    if not isinstance(token, str) or len(token) != 64:
        raise DomainError("请先获取清理预览")
    current = preview(store, project)
    if current["token"] != token:
        raise DomainError("清理预览已变化，请重新预览", 409)
    root = _root(project)
    removed, freed, failures = 0, 0, []
    for item in current["files"]:
        path = root / item["path"]
        try:
            _idle(store, project["id"], root)
            if is_redirect(path) or is_redirect(path.parent) or not path.resolve().is_relative_to(root / "workspace"):
                raise OSError("路径已变为联接或越界")
            st = path.stat()
            if (st.st_size != item["size"] or st.st_mtime_ns != item["mtime_ns"]
                    or _hash(path) != item["sha256"]):
                raise OSError("文件已变化")
            path.unlink()
            removed += 1
            freed += st.st_size
            try:
                path.parent.rmdir()
            except OSError:
                pass
        except (OSError, DomainError) as error:
            failures.append({"path": item["path"], "reason": str(error)})
            if isinstance(error, DomainError):
                break
    receipt = {"removed": removed, "freed_bytes": freed, "failures": failures,
               "trigger": trigger,
               "skipped": current["skipped"], "preview_token": token}
    store.create("cleanup_receipt", receipt, project_id=project["id"])
    return receipt


def after_run(store, run_id):
    """Worker-side cleanup; preview and execution use the same checks as manual cleanup."""
    run = store.get(run_id, "run")
    if run["data"].get("status") in {"queued", "running", "paused"}:
        return None
    project = store.get(run["project_id"], "project")
    if project["data"].get("deleted"):
        return None
    try:
        current = preview(store, project)
        if current["file_count"]:
            return execute(store, project, current["token"], trigger="run_finish")
    except DomainError as error:
        store.create("cleanup_receipt", {
            "trigger": "run_finish", "removed": 0, "freed_bytes": 0,
            "skipped": [{"reason": str(error)}], "failures": [],
        }, project_id=project["id"])
    return None
