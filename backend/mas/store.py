"""Transactional metadata, optimistic versions, durable events and a leased run queue."""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA, DomainError


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    return uuid.uuid4().hex[:16]


class Store:
    def __init__(self, path=None):
        self.path = Path(path or DATA / "studio.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS objects (
              id TEXT PRIMARY KEY, kind TEXT NOT NULL, project_id TEXT, parent_id TEXT,
              version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS objects_kind ON objects(kind,project_id,created_at);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,
              node_id TEXT,type TEXT NOT NULL,at TEXT NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS events_run ON events(run_id,seq);
            CREATE TABLE IF NOT EXISTS jobs(run_id TEXT PRIMARY KEY,state TEXT NOT NULL DEFAULT 'queued',owner TEXT,
              lease_until REAL NOT NULL DEFAULT 0,heartbeat REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            INSERT OR IGNORE INTO meta VALUES('schema_version','1');
            """)

    @contextmanager
    def connect(self, transaction=False):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=20000")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if transaction:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def decode(row):
        return {
            "id": row["id"],
            "kind": row["kind"],
            "project_id": row["project_id"],
            "parent_id": row["parent_id"],
            "version": row["version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "data": json.loads(row["data"]),
        }

    def create(self, kind, data, project_id=None, parent_id=None, id=None):
        id, at = id or uid(), now()
        with self.connect() as db:
            db.execute(
                "INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)",
                (
                    id,
                    kind,
                    project_id,
                    parent_id,
                    1,
                    at,
                    at,
                    json.dumps(data, ensure_ascii=False),
                ),
            )
        return self.get(id)

    def get(self, id, kind=None):
        with self.connect() as db:
            row = db.execute("SELECT * FROM objects WHERE id=?", (id,)).fetchone()
        if not row or (kind and row["kind"] != kind):
            raise DomainError("记录不存在", 404)
        return self.decode(row)

    def list(self, kind, project_id=None, parent_id=None, limit=200):
        sql, args = "SELECT * FROM objects WHERE kind=?", [kind]
        if project_id is not None:
            sql += " AND project_id=?"
            args.append(project_id)
        if parent_id is not None:
            sql += " AND parent_id=?"
            args.append(parent_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self.connect() as db:
            return [self.decode(r) for r in db.execute(sql, args).fetchall()]

    def update(self, id, data, version):
        with self.connect(transaction=True) as db:
            result = db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=? AND version=?",
                (json.dumps(data, ensure_ascii=False), now(), id, version),
            )
            if not result.rowcount:
                raise DomainError(
                    "内容已被其他操作更新，请刷新后合并，未覆盖新版本。", 409
                )
        return self.get(id)

    def patch(self, id, updates):
        with self.connect(transaction=True) as db:
            row = db.execute("SELECT data FROM objects WHERE id=?", (id,)).fetchone()
            if not row:
                raise DomainError("记录不存在", 404)
            data = json.loads(row[0])
            data.update(updates)
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), now(), id),
            )
        return self.get(id)

    def event(self, run_id, type, data, node_id=None):
        with self.connect() as db:
            seq = db.execute(
                "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)",
                (run_id, node_id, type, now(), json.dumps(data, ensure_ascii=False)),
            ).lastrowid
        return seq

    def events(self, run_id, after=0, limit=200):
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                (run_id, after, limit),
            ).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def enqueue(self, run_id):
        with self.connect() as db:
            db.execute(
                "INSERT INTO jobs(run_id,state) VALUES(?,'queued') ON CONFLICT(run_id) DO UPDATE SET state='queued',owner=NULL,lease_until=0",
                (run_id,),
            )

    def queue_verification(self, run_id, settings):
        return self.queue_run_job(run_id, {
            "acceptance_profile": settings,
            "verification_pending": True,
            "message": "等待复验冻结候选",
        })

    def queue_run_job(
        self, run_id, updates, expected_version=None, *, supplemental_delivery=False
    ):
        with self.connect(transaction=True) as db:
            run = self.check_run_removable(
                db, run_id, allow_delivered=supplemental_delivery
            )
            data = run["data"]
            if expected_version is not None and run["version"] != expected_version:
                raise DomainError("运行已变化，请刷新后重试", 409)
            if data.get("archived_at"):
                raise DomainError("请先将该运行恢复到列表", 409)
            if db.execute(
                "SELECT 1 FROM objects WHERE kind='run' AND project_id=? "
                "AND json_extract(data,'$.status') IN ('queued','running','paused')",
                (run["project_id"],),
            ).fetchone():
                raise DomainError("项目已有活动运行", 409)
            data.update(
                status="queued",
                cancel_requested=False,
                pause_requested=False,
            )
            data.update(updates)
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), now(), run_id),
            )
            db.execute(
                "INSERT INTO jobs(run_id,state) VALUES(?,'queued') "
                "ON CONFLICT(run_id) DO UPDATE SET state='queued',owner=NULL,lease_until=0",
                (run_id,),
            )
        return self.get(run_id)

    def create_run(self, project_id, data, request_id):
        id, at = uid(), now()
        with self.connect(transaction=True) as db:
            parent = db.execute(
                "SELECT data FROM objects WHERE id=? AND kind='project'", (project_id,)
            ).fetchone()
            if not parent or json.loads(parent[0]).get("deleted"):
                raise DomainError("项目不存在或已删除", 404)
            rows = db.execute(
                "SELECT * FROM objects WHERE kind='run' AND project_id=?", (project_id,)
            ).fetchall()
            for row in rows:
                old = json.loads(row["data"])
                if old.get("request_id") == request_id:
                    return self.decode(row)
                if old.get("status") in ("queued", "running", "paused"):
                    raise DomainError("本项目已有活动运行", 409)
            data = {**data, "request_id": request_id}
            db.execute(
                "INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)",
                (
                    id,
                    "run",
                    project_id,
                    None,
                    1,
                    at,
                    at,
                    json.dumps(data, ensure_ascii=False),
                ),
            )
            db.execute("INSERT INTO jobs(run_id,state) VALUES(?,'queued')", (id,))
        return self.get(id)

    def check_run_removable(self, db, run_id, *, allow_delivered=False):
        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)
        ).fetchone()
        if not row:
            raise DomainError("运行记录不存在", 404)
        data = json.loads(row["data"])
        job = db.execute("SELECT state FROM jobs WHERE run_id=?", (run_id,)).fetchone()
        if data.get("status") in {"queued", "running", "paused"} or (
            job and job["state"] in {"queued", "running"}
        ):
            raise DomainError("运行仍在执行、等待调度或暂停，暂不能移除", 409)
        delivered = db.execute(
            "SELECT 1 FROM objects WHERE kind='version' "
            "AND (parent_id=? OR json_extract(data,'$.run_id')=?)",
            (run_id, run_id),
        ).fetchone()
        if not allow_delivered and (delivered or data.get("status") == "passed"):
            raise DomainError("该运行是交付版本的依据，须保留", 409)
        return self.decode(row)

    def archive_run(self, run_id, archive):
        with self.connect(transaction=True) as db:
            if archive:
                data = self.check_run_removable(db, run_id)["data"]
                data.setdefault("archived_at", now())
            else:
                row = db.execute(
                    "SELECT data FROM objects WHERE id=? AND kind='run'", (run_id,)
                ).fetchone()
                if not row:
                    raise DomainError("运行记录不存在", 404)
                data = json.loads(row["data"])
                data.pop("archived_at", None)
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), now(), run_id),
            )
        return self.get(run_id, "run")

    def claim(self, owner, kind=None):
        with self.connect(transaction=True) as db:
            row = db.execute(
                "SELECT jobs.* FROM jobs JOIN objects ON objects.id=jobs.run_id WHERE jobs.state='queued' "
                + ("AND objects.kind=? " if kind else "")
                + "ORDER BY jobs.rowid LIMIT 1",
                [kind] if kind else [],
            ).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE jobs SET state='running',owner=?,lease_until=?,heartbeat=? WHERE run_id=?",
                (owner, time.time() + 30, time.time(), row["run_id"]),
            )
        return row["run_id"]

    def heartbeat(self, run_id, owner):
        with self.connect() as db:
            return db.execute(
                "UPDATE jobs SET lease_until=?,heartbeat=? WHERE run_id=? AND owner=? AND state='running'",
                (time.time() + 30, time.time(), run_id, owner),
            ).rowcount

    def finish(self, run_id, owner):
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET state='done',lease_until=0 WHERE run_id=? AND owner=?",
                (run_id, owner),
            )

    def recover(self):
        with self.connect(transaction=True) as db:
            rows = db.execute(
                "SELECT run_id FROM jobs WHERE state='running' AND lease_until<?",
                (time.time(),),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE jobs SET state='interrupted',owner=NULL WHERE run_id=?",
                    (row[0],),
                )
        for row in rows:
            run = self.get(row[0])
            jobs = run["data"].get("experiment_jobs", {})
            recovered_jobs = {
                key: (
                    {
                        **job,
                        "status": (
                            "unknown" if job["status"] == "running" else "cancelled"
                        ),
                        "ended_at": now(),
                    }
                    if job["status"] in {"running", "prepared"}
                    else job
                )
                for key, job in jobs.items()
            }
            if recovered_jobs != jobs:
                self.patch(row[0], {"experiment_jobs": recovered_jobs})
            checkpoint = run["data"].get("delivery_batches", {})
            if checkpoint.get("pending"):
                from .batch_recovery import reconcile

                recovered = reconcile(checkpoint)
                if recovered != checkpoint:
                    self.patch(row[0], {"delivery_batches": recovered})
            for node in self.list("node", parent_id=row[0], limit=1000):
                if node["data"].get("pending_context_compaction"):
                    from . import compaction

                    compaction.recover(self, node)
                if node["data"].get("pending_tool_step"):
                    from .tool_runtime import recover

                    recover(self, node)
                if node["data"].get("status") == "running":
                    self.patch(
                        node["id"],
                        {
                            "status": "interrupted",
                            "error": "工作进程租约到期，节点未提交完成",
                            "ended_at": now(),
                        },
                    )
            for call in self.list("call", parent_id=row[0], limit=1000):
                if call["data"].get("status") == "running":
                    self.patch(
                        call["id"],
                        {
                            "status": "interrupted",
                            "error": "工作进程中断，供应商用量未知",
                            "usage_known": False,
                            "ended_at": now(),
                        },
                    )
            self.patch(
                row[0],
                {
                    "status": "interrupted",
                    "message": "工作进程中断，已提交产物保留；请检查后继续。",
                    "ended_at": now(),
                },
            )
            self.event(row[0], "interrupted", {"message": "租约已过期，等待用户恢复"})

    def reserve_call(self, run_id, estimated_tokens):
        with self.connect(transaction=True) as db:
            row = db.execute(
                "SELECT data FROM objects WHERE id=?", (run_id,)
            ).fetchone()
            data = json.loads(row[0])
            budget = data["budget"]
            if (
                budget.get("max_calls") is not None
                and data.get("calls_reserved", 0) >= budget["max_calls"]
            ):
                raise DomainError("已达到模型调用预算上限")
            if (
                budget.get("max_tokens") is not None
                and data.get("tokens_charged", 0) + estimated_tokens
                > budget["max_tokens"]
            ):
                raise DomainError("剩余 token 预算不足以预留本次输入及输出")
            data["calls_reserved"] = data.get("calls_reserved", 0) + 1
            data["tokens_charged"] = data.get("tokens_charged", 0) + estimated_tokens
            db.execute(
                "UPDATE objects SET data=?,version=version+1 WHERE id=?",
                (json.dumps(data, ensure_ascii=False), run_id),
            )

    def settle_tokens(self, run_id, reservation, actual):
        with self.connect(transaction=True) as db:
            row = db.execute(
                "SELECT data FROM objects WHERE id=?", (run_id,)
            ).fetchone()
            data = json.loads(row[0])
            data["tokens_charged"] = max(
                0, data.get("tokens_charged", 0) - reservation + actual
            )
            db.execute(
                "UPDATE objects SET data=?,version=version+1 WHERE id=?",
                (json.dumps(data, ensure_ascii=False), run_id),
            )

    def backup(self, target):
        with self.connect() as source, sqlite3.connect(target) as dest:
            source.backup(dest)
