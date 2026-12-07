"""Project families group independently frozen development configurations without duplicating sidebar projects."""

import json
from .store import now
from .config import DomainError
from .telemetry import project_status

ACTIVE = {"queued", "running", "paused"}


def family_id(project, records):
    seen = set()
    current = project
    while current["id"] not in seen:
        seen.add(current["id"])
        parent = current["data"].get("family_id") or current["data"].get(
            "parent_project_id"
        )
        if not parent or parent == current["id"] or parent not in records:
            return current["id"]
        current = records[parent]
    return project["id"]


def family(store, id, include_deleted=False, include_archived=False):
    records = {p["id"]: p for p in store.iter_all("project")}
    if id not in records:
        raise DomainError("项目不存在", 404)
    root = family_id(records[id], records)
    members = sorted(
        (
            p
            for p in records.values()
            if family_id(p, records) == root
            and (include_deleted or not p["data"].get("deleted"))
            and (include_archived or not p["data"].get("revision_archived"))
        ),
        key=lambda p: p["created_at"],
    )
    return {
        "id": root,
        "name": records[root]["data"]["name"],
        "revisions": members,
        "preferred_revision": records[root]["data"].get("preferred_revision"),
    }


def revision_number(store, id):
    f = family(store, id, include_deleted=True, include_archived=True)
    return next(p["data"].get("replacement_number", i + 1)
                for i, p in enumerate(f["revisions"]) if p["id"] == id)


def grouped(store, deleted=False):
    records = {p["id"]: p for p in store.iter_all("project")}
    groups = {}
    for p in records.values():
        if bool(p["data"].get("deleted")) != deleted:
            continue
        if p["data"].get("revision_archived") and not deleted:
            continue
        root = family_id(p, records)
        groups.setdefault(root, []).append(p)
    result = []
    for root, members in groups.items():
        members.sort(key=lambda p: p["created_at"])
        preferred = records[root]["data"].get("preferred_revision")
        latest = next((p for p in members if p["id"] == preferred), members[-1])
        result.append(
            {
                **latest,
                "data": {
                    **latest["data"],
                    'status':project_status(store,latest),
                    "name": records.get(root, latest)["data"].get("name", "未命名项目"),
                    "family_id": root,
                    "revision_number": revision_number(store, latest["id"]),
                },
                "revisions": [
                    {
                        "id": p["id"],
                        "number": revision_number(store, p["id"]),
                        "status": project_status(store,p),
                        "created_at": p["created_at"],
                    }
                    for i, p in enumerate(members)
                ],
            }
        )
    return sorted(result, key=lambda p: p["updated_at"], reverse=True)


def delete_provider(store, id, version):
    with store.connect(transaction=True) as db:
        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='provider'", (id,)
        ).fetchone()
        if not row:
            raise DomainError("供应商不存在", 404)
        old = store.decode(row)
        if old["data"].get("deleted"):
            raise DomainError("供应商已删除", 404)
        if version != old["version"]:
            raise DomainError("配置已变化，请刷新后再删除", 409)
        for r in db.execute(
            "SELECT * FROM objects WHERE kind IN ('run','assistant_job','call')"
        ):
            data = json.loads(r["data"])
            if data.get("status") not in ACTIVE:
                continue
            used = data.get("provider_id") == id or any(
                n.get("provider_id") == id
                for n in data.get("graph", {}).get("nodes", [])
            )
            if used:
                raise DomainError(
                    "该供应商正被运行或助手调用使用，请等任务结束或中断后再删除", 409
                )
        remaining = []
        for r in db.execute(
            "SELECT * FROM objects WHERE kind='provider' AND id<>?", (id,)
        ):
            d = json.loads(r["data"])
            if d.get("deleted"):
                continue
            remaining.append((r["id"], d))
            if d.get("fallback_id") == id:
                d.pop("fallback_id", None)
                db.execute(
                    "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                    (json.dumps(d, ensure_ascii=False), now(), r["id"]),
                )
        default = next(
            (pid for pid, d in remaining if d.get("enabled", True) and d.get("secret")),
            remaining[0][0] if remaining else "",
        )
        settings = db.execute("SELECT data FROM objects WHERE id='settings'").fetchone()
        if settings:
            d = json.loads(settings[0])
            if d.get("default_provider") == id:
                d["default_provider"] = default
                db.execute(
                    "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id='settings'",
                    (json.dumps(d), now()),
                )
        tombstone = {
            "name": old["data"].get("name", id),
            "deleted": True,
            "enabled": False,
            "secret": "",
            "deleted_at": now(),
        }
        db.execute(
            "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
            (json.dumps(tombstone, ensure_ascii=False), now(), id),
        )
    return {"deleted": id, "default_provider": default}


def delete_family(store, id):
    f = family(store, id, include_archived=True)
    ids = {p["id"] for p in f["revisions"]}
    with store.connect(transaction=True) as db:
        for r in db.execute(
            "SELECT * FROM objects WHERE kind IN ('run','assistant_job')"
        ):
            if r["project_id"] in ids and json.loads(r["data"]).get("status") in ACTIVE:
                raise DomainError("项目仍有运行或助手任务，请先结束后再删除", 409)
        for p in f["revisions"]:
            data = json.loads(
                db.execute(
                    "SELECT data FROM objects WHERE id=?", (p["id"],)
                ).fetchone()[0]
            )
            data.update(deleted=True, deleted_at=now())
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), now(), p["id"]),
            )
    return {"deleted": f["id"], "revisions": len(ids), "files_retained": True}
