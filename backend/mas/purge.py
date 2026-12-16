"""Permanent deletion of explicitly confirmed project families from the trash."""

import json
import os
import re
import shutil
import stat
from pathlib import Path

from .config import ROOT, DATA, DomainError
from .workspaces import family, ACTIVE
from .catalog import write_report_index


def is_redirect(path):
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(attrs.st_mode) or bool(
        getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def output_roots(projects, others):
    roots = []
    protected = [ROOT, DATA, Path.home()]
    for p in others:
        protected.append(Path(p["data"]["root"]).resolve())
        source = p["data"].get("source_directory")
        if source:
            protected.append(Path(source).resolve())
    for p in projects:
        raw = Path(p["data"]["root"]).absolute()
        root = raw.resolve()
        if (
            root == Path(root.anchor)
            or any(is_redirect(part) for part in (raw, *raw.parents))
            or any(path.is_relative_to(root) for path in protected)
            or any(
                root.is_relative_to(Path(p["data"]["root"]).resolve()) for p in others
            )
        ):
            raise DomainError("输出目录涉及系统、联接、其他项目或导入源，无法删除文件")
        if ROOT.is_relative_to(root) or (
            root.is_relative_to(ROOT) and not root.is_relative_to(DATA / "projects")
        ):
            raise DomainError("输出目录位于平台源码范围，无法删除文件")
        roots.append(root)
    return [
        p
        for p in dict.fromkeys(roots)
        if not any(p != other and p.is_relative_to(other) for other in roots)
    ]


def preview(store, id):
    group = family(store, id, include_deleted=True, include_archived=True)
    projects = group["revisions"]
    if not projects or any(not p["data"].get("deleted") for p in projects):
        raise DomainError("仅允许永久删除已在回收站的项目")
    ids = {p["id"] for p in projects}
    for kind in ("run", "assistant_job"):
        if any(
            r["data"].get("status") in ACTIVE
            for pid in ids
            for r in store.list(kind, project_id=pid, limit=10000)
        ):
            raise DomainError("项目有活动任务，不能永久删除", 409)
    others = [p for p in store.list("project", limit=10000) if p["id"] not in ids]
    # Attachments can share an original with a separate creation conversation.
    attachments = store.list("attachment", limit=10000)
    used_elsewhere = {
        r["data"]["path"] for r in attachments if r["project_id"] not in ids
    }
    shared_root = DATA / "attachments"
    exclusive = {
        Path(r["data"]["path"]).resolve()
        for r in attachments
        if r["project_id"] in ids
        and r["data"]["path"] not in used_elsewhere
        and Path(r["data"]["path"]).resolve().is_relative_to(shared_root)
    }
    blocked = ""
    try:
        roots = output_roots(projects, others)
    except DomainError as error:
        roots, blocked = [], str(error)
    return {
        "id": group["id"],
        "name": group["name"],
        "revisions": len(ids),
        "paths": [str(p) for p in roots],
        "attachment_paths": sorted(str(p) for p in exclusive),
        "files_blocked": blocked,
    }


def delete_confirmed_files(info):
    directories = [Path(p) for p in info["paths"]]
    attachments = [Path(p) for p in info["attachment_paths"]]
    for root in directories:
        for parent, dirs, files in os.walk(root, followlinks=False):
            if any(is_redirect(Path(parent) / name) for name in dirs + files):
                raise DomainError("输出目录含符号链接或联接，请先移除后重试")
    for path in attachments:
        if is_redirect(path) or any(is_redirect(p) for p in path.parents):
            raise DomainError("附件路径包含符号链接或联接，无法删除")
    try:
        for directory in directories:
            if directory.exists():
                shutil.rmtree(directory)
        for path in attachments:
            path.unlink(missing_ok=True)
    except (OSError, SystemExit):
        raise DomainError(
            "部分文件未能删除，平台记录仍保留。请关闭占用文件的程序后重试", 409
        ) from None


def execute(store, id, body):
    mode = body.get("mode")
    if mode not in ("records", "files"):
        raise DomainError("请选择仅删除记录或同时删除输出文件")
    with store.connect(transaction=True) as db:
        info = preview(store, id)
        if body.get("confirm") is not True or body.get("confirm_name") != info["name"]:
            raise DomainError("请核对项目名称并确认永久删除")
        members = {
            p["id"]
            for p in family(store, id, include_deleted=True, include_archived=True)[
                "revisions"
            ]
        }
        rows = list(db.execute("SELECT id,project_id,parent_id FROM objects"))
        doomed = set(members)
        while True:
            expanded = doomed | {
                r["id"]
                for r in rows
                if r["project_id"] in doomed or r["parent_id"] in doomed
            }
            if expanded == doomed:
                break
            doomed = expanded
        if any(
            r[0] in doomed
            for r in db.execute(
                "SELECT run_id FROM jobs WHERE state IN ('queued','running')"
            )
        ):
            raise DomainError("后台正在收尾，请稍后重试永久删除", 409)
        if mode == "files":
            if info["files_blocked"]:
                raise DomainError(info["files_blocked"])
            if any(
                body.get(key, []) != info[key] for key in ("paths", "attachment_paths")
            ):
                raise DomainError("文件清单已变化，请重新检查", 409)
            delete_confirmed_files(info)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_review_audit'").fetchone():
            for project_id in members:
                db.execute("DELETE FROM observation_review_audit WHERE project_id=?", (project_id,))
        for key in doomed:
            db.execute("DELETE FROM events WHERE run_id=?", (key,))
            db.execute("DELETE FROM jobs WHERE run_id=?", (key,))
            db.execute("DELETE FROM objects WHERE id=?", (key,))
    return {
        "deleted": info["id"],
        "files_deleted": mode == "files",
        "paths": info["paths"],
    }


def archived_run_target(store, db, run_id):
    run = store.check_run_removable(db, run_id)
    if not run["data"].get("archived_at"):
        raise DomainError("请先将该运行移入已移除列表", 409)
    project = store.get(run["project_id"], "project")
    project_root = Path(project["data"]["root"]).absolute()
    if not re.fullmatch(r"[a-f0-9]{16}", run_id):
        raise DomainError("无法核实该运行的目录", 409)
    raw = project_root / "runs" / run_id
    root = project_root.resolve()
    target = raw.resolve()
    snapshot_root = run["data"].get("project_snapshot", {}).get("root")
    if (
        (snapshot_root and Path(snapshot_root).resolve() != root)
        or any(is_redirect(part) for part in (raw, *raw.parents))
        or target.parent != root / "runs"
        or target.name != run_id
        or (target.exists() and not target.is_dir())
    ):
        raise DomainError("无法确认该目录由本次运行独占", 409)
    for other in store.list("project", limit=10000):
        for key in ("root", "source_directory"):
            path = other["data"].get(key)
            if path and Path(path).resolve().is_relative_to(target):
                raise DomainError("运行目录被项目或导入源引用，无法同时删除文件", 409)
    return project, target


def preview_run(store, run_id):
    with store.connect() as db:
        _, path = archived_run_target(store, db, run_id)
        return {"id": run_id, "path": str(path), "exists": path.exists()}


def execute_run(store, run_id, body):
    with store.connect(transaction=True) as db:
        project, path = archived_run_target(store, db, run_id)
        if body.get("confirm") is not True or body.get("path") != str(path):
            raise DomainError("请核对将删除的运行目录并确认", 409)
        delete_confirmed_files({"paths": [str(path)], "attachment_paths": []})
        db.execute(
            "WITH RECURSIVE related(id) AS (SELECT ? UNION "
            "SELECT o.id FROM objects o JOIN related r ON o.parent_id=r.id) "
            "DELETE FROM objects WHERE id IN (SELECT id FROM related)",
            (run_id,),
        )
        db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
        db.execute("DELETE FROM jobs WHERE run_id=?", (run_id,))
    index = Path(project["data"]["root"]) / "reports" / "index.md"
    if index.is_file() and not any(is_redirect(p) for p in (index, *index.parents)):
        try:
            write_report_index(store, project)
        except OSError:
            return {"deleted": run_id, "index_updated": False}
    return {"deleted": run_id, "index_updated": True}
