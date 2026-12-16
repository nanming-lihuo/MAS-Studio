"""Transactional metadata, optimistic versions, durable events and a leased run queue."""

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA, CallTokenBudgetExceeded, DomainError
from .loops import scope as loop_scope, LoopBudgetExceeded
from .schema import migrate
from . import pagination
from .sqlite_pool import Connections


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    return uuid.uuid4().hex[:16]


# Events that describe actually executed work, not model plans or raw stream
# deltas. Shared by the node-card latest marker and the live activity feed.
ACTIVITY_EVENT_TYPES = (
    "call.started", "call.completed", "call.failed", "call.budget_released",
    "node.started", "node.completed", "node.failed", "node.interrupted",
    "node.error", "node.tool_prepared", "node.tool_started", "node.tool_result",
    "node.resource_read",
    "test.command_started", "test.submission_command_started",
    "test.development_check", "test.submission_check",
    "test.paired_retest_passed", "files.written",
    "output.retry", "output.recovery_guard_cleared",
    "orchestration.delegate_started", "orchestration.delegated",
    "orchestration.delegate_failed", "orchestration.delegate_cancelled",
    "orchestration.delegate_retry",
)


def _clip_text(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


def _observation_summary(value):
    if isinstance(value, list):
        parts = []
        for item in value[:8]:
            if isinstance(item, dict):
                if "error" in item:
                    parts.append("错误：" + _clip_text(item["error"], 160))
                elif item:
                    key, nested = next(iter(item.items()))
                    parts.append(f"{key}: {_clip_text(nested, 140)}")
                else:
                    parts.append("空结果")
            else:
                parts.append(_clip_text(item, 160))
        summary = "；".join(parts)
        return summary + (f" 等 {len(value)} 项" if len(value) > 8 else "")
    if isinstance(value, dict):
        if "error" in value:
            return "错误：" + _clip_text(value["error"], 400)
        key, nested = next(iter(value.items()), ("结果", ""))
        return f"{key}: {_clip_text(nested, 240)}"
    return _clip_text(value, 600)


def _activity_event_data(data):
    """Keep the live log readable and bounded: tool observations can be huge."""
    value = dict(data)
    observations = value.pop("observations", None)
    if observations is not None:
        value["result"] = _clip_text(_observation_summary(observations), 800)
    if "parameters" in value:
        value["parameters"] = _clip_text(value["parameters"], 1200)
    for key in ("message", "error", "command"):
        if key in value:
            value[key] = _clip_text(value[key], 800)
    return value


def budget_loop(db, run, run_id, node_id):
    seen = set()
    while node_id and node_id not in seen and len(seen) < 32:
        seen.add(node_id)
        row = db.execute("SELECT data,parent_id FROM objects WHERE id=? AND kind='node'", (node_id,)).fetchone()
        if not row or row['parent_id'] != run_id:
            return None
        state = json.loads(row['data'])
        if loop := loop_scope(run.get('graph', {}), state):
            return loop
        node_id = state.get('member_of') or state.get('rework_of')
    return None


class Store:
    def __init__(self, path=None, *, pool_size=0):
        self.path = Path(path or DATA / "studio.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connections = Connections(self.path, pool_size)
        self._write_lock = threading.RLock()
        try:
            with self.connect() as db:
                migrate(db)
        except BaseException:
            self.close()
            raise

    def close(self):
        self._connections.close()

    def _configure(self, db):
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=20000")
        db.execute("PRAGMA foreign_keys=ON")

    def _begin_write(self, db, attempts=4):
        """Retry the one transient WAL error that a fresh connection clears.

        In WAL mode ``BEGIN IMMEDIATE`` can report SQLITE_READONLY while another
        connection re-initialises the shared-memory index. Re-opening at a later
        moment restores write access. Only that message is retried; every other
        error, and the last attempt, surface unchanged.
        """
        for attempt in range(attempts):
            try:
                db.execute("BEGIN IMMEDIATE")
                return db
            except sqlite3.OperationalError as error:
                if "readonly" not in str(error).lower() or attempt == attempts - 1:
                    raise
                db.close()
                time.sleep(0.01 * (attempt + 1))
                db = sqlite3.connect(self.path, timeout=20, check_same_thread=False)
                self._configure(db)
        return db

    @contextmanager
    def connect(self, transaction=False):
        db = self._connections.take()
        reusable = False
        locked = False
        try:
            self._configure(db)
            if transaction:
                # Writing connections are handed one at a time in this process,
                # so a WAL index rebuild cannot be observed halfway through.
                self._write_lock.acquire()
                locked = True
                db = self._begin_write(db)
            yield db
            db.commit()
            reusable = True
        except BaseException:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            if locked:
                self._write_lock.release()
            self._connections.release(db, reusable)

    def _write(self, action, attempts=4):
        """Repeat a whole write transaction only for the transient WAL state.

        SQLITE_READONLY can appear when a WAL shared-memory index is rebuilt by
        another connection; the rolled-back transaction leaves no partial
        write, so the action is safe to repeat. Every other error, and the last
        attempt, surface unchanged.
        """
        for attempt in range(attempts):
            try:
                return action()
            except sqlite3.OperationalError as error:
                if "readonly" not in str(error).lower() or attempt == attempts - 1:
                    raise
                time.sleep(0.01 * (attempt + 1))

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

        def insert():
            with self.connect(transaction=True) as db:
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

        self._write(insert)
        return self.get(id)

    def get(self, id, kind=None):
        with self.connect() as db:
            row = db.execute("SELECT * FROM objects WHERE id=?", (id,)).fetchone()
        if not row or (kind and row["kind"] != kind):
            raise DomainError("记录不存在", 404)
        return self.decode(row)

    def has_active_run(self, project_id, *, exclude_id=None):
        with self.connect() as db:
            return bool(db.execute(
                "SELECT 1 FROM objects WHERE kind='run' AND project_id=? "
                "AND json_extract(data,'$.status') IN ('queued','running','paused') "
                "AND id<>? LIMIT 1", (project_id, exclude_id or ''),
            ).fetchone())

    def first_call_started_at(self, run_id):
        with self.connect() as db:
            return db.execute(
                "SELECT MIN(NULLIF(json_extract(data,'$.started_at'),'')) FROM objects "
                "WHERE kind='call' AND parent_id=?", (run_id,),
            ).fetchone()[0]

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

    def page(self, kind, project_id=None, parent_id=None, *, limit=200, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise DomainError('每页记录数量须为 1–1000')
        if (not isinstance(kind, str) or not kind
                or any(value is not None and not isinstance(value, str) for value in (project_id, parent_id))):
            raise DomainError('分页查询范围无效')
        scope = [kind, project_id, parent_id]
        boundary = pagination.decode(cursor, scope)
        sql, args = 'SELECT * FROM objects WHERE kind=?', [kind]
        for field, value in [('project_id', project_id), ('parent_id', parent_id)]:
            if value is not None:
                sql += ' AND ' + field + '=?'
                args.append(value)
        if boundary:
            sql += ' AND (created_at,id)<(?,?)'
            args.extend(boundary)
        sql += ' ORDER BY created_at DESC,id DESC LIMIT ?'
        args.append(limit+1)
        with self.connect() as db:
            rows = db.execute(sql, args).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        return {'items': [self.decode(row) for row in rows], 'has_more': more,
                'next_cursor': pagination.encode(scope, rows[-1]) if more else None, 'limit': limit}

    def iter_all(self, kind, project_id=None, parent_id=None, *, page_size=200):
        cursor = None
        while True:
            page = self.page(kind, project_id, parent_id, limit=page_size, cursor=cursor)
            yield from page['items']
            cursor = page['next_cursor']
            if cursor is None:
                return

    def update(self, id, data, version):
        def write():
            with self.connect(transaction=True) as db:
                result = db.execute(
                    "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=? AND version=?",
                    (json.dumps(data, ensure_ascii=False), now(), id, version),
                )
                if not result.rowcount:
                    raise DomainError(
                        "内容已被其他操作更新，请刷新后合并，未覆盖新版本。", 409
                    )

        self._write(write)
        return self.get(id)

    def patch(self, id, updates):
        def write():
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

        self._write(write)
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

    def latest_node_activity(self, run_id, limit=600):
        """Latest visible activity event per node, for live node cards.

        Only platform-executed or explicit lifecycle events qualify; model
        plans, raw deltas and test output never count as executed activity.
        """
        types = ACTIVITY_EVENT_TYPES
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE run_id=? AND node_id IS NOT NULL "
                "AND type IN (" + ",".join("?" for _ in types) + ") "
                "ORDER BY seq DESC LIMIT ?",
                (run_id, *types, limit),
            ).fetchall()
        latest = {}
        for row in rows:
            if row["node_id"] in latest:
                continue
            latest[row["node_id"]] = {
                "type": row["type"], "at": row["at"],
                "data": _activity_event_data(json.loads(row["data"])),
            }
        return latest

    def node_activity_feed(self, run_id, limit=400):
        """Recent executed-activity events (newest first) for the live log."""
        types = ACTIVITY_EVENT_TYPES
        with self.connect() as db:
            rows = db.execute(
                "SELECT seq,node_id,type,at,data FROM events WHERE run_id=? "
                "AND node_id IS NOT NULL AND type IN ("
                + ",".join("?" for _ in types) + ") "
                "ORDER BY seq DESC LIMIT ?",
                (run_id, *types, limit),
            ).fetchall()
        return [
            {
                "seq": row["seq"], "node_id": row["node_id"],
                "type": row["type"], "at": row["at"],
                "data": _activity_event_data(json.loads(row["data"])),
            }
            for row in rows
        ]

    def recent_visible_events(self, run_id, limit=24):
        """Fetch the visible tail plus every compact delegation lifecycle event."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE run_id=? AND type NOT IN ('test.output','call.delta') "
                "ORDER BY seq DESC LIMIT ?", (run_id, limit),
            ).fetchall()
            delegation_rows = db.execute(
                "SELECT * FROM events WHERE run_id=? AND type IN "
                "('orchestration.delegate_started','orchestration.delegated',"
                "'orchestration.delegate_failed','orchestration.delegate_cancelled') "
                "ORDER BY seq", (run_id,),
            ).fetchall()
        by_seq = {row["seq"]: row for row in rows}
        by_seq.update({row["seq"]: row for row in delegation_rows})
        return [
            {**dict(row), "data": _activity_event_data(json.loads(row["data"]))}
            for row in sorted(by_seq.values(), key=lambda item: item["seq"])
        ]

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

    def poll_active(self, ids, owner):
        """Read cancellation and renew only this worker's running leases atomically."""
        ids = list(dict.fromkeys(ids))
        if not ids:
            return {}
        if len(ids) > 1000:
            raise DomainError('活动任务轮询一次最多 1000 条')
        marks = ','.join('?' for _ in ids)
        with self.connect(transaction=True) as db:
            rows = db.execute(
                "SELECT objects.id,objects.kind,json_extract(objects.data,'$.cancel_requested') AS cancelled,"
                "jobs.owner,jobs.state FROM objects LEFT JOIN jobs ON jobs.run_id=objects.id "
                f"WHERE objects.id IN ({marks})", ids,
            ).fetchall()
            result = {row['id']: {'kind': row['kind'], 'cancel_requested': bool(row['cancelled']),
                                 'lease_owned': row['owner'] == owner and row['state'] == 'running'}
                      for row in rows}
            owned = [id for id, state in result.items() if state['lease_owned']]
            if owned:
                at = time.time()
                db.execute(
                    f"UPDATE jobs SET lease_until=?,heartbeat=? WHERE run_id IN ({','.join('?' for _ in owned)}) "
                    "AND owner=? AND state='running'", [at + 30, at, *owned, owner],
                )
        return result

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
            # A worker killed outside the task lifecycle (for example by a host
            # guard raising SystemExit) finishes its job row but leaves the run
            # marked running; without this sweep such a run could never resume.
            orphaned = db.execute(
                "SELECT o.id FROM objects o LEFT JOIN jobs j ON j.run_id=o.id "
                "WHERE o.kind='run' AND json_extract(o.data,'$.status') IN ('running','queued') "
                "AND (j.run_id IS NULL OR j.state='done')"
            ).fetchall()
            for row in orphaned:
                db.execute(
                    "UPDATE jobs SET state='interrupted',owner=NULL WHERE run_id=?",
                    (row[0],),
                )
        seen = set()
        for row in [*rows, *orphaned]:
            if row[0] in seen:
                continue
            seen.add(row[0])
            self._interrupt_orphan(row[0])

    def _interrupt_orphan(self, run_id):
        run = self.get(run_id)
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
            self.patch(run_id, {"experiment_jobs": recovered_jobs})
        checkpoint = run["data"].get("delivery_batches", {})
        if checkpoint.get("pending"):
            from .batch_recovery import reconcile

            recovered = reconcile(checkpoint)
            if recovered != checkpoint:
                self.patch(run_id, {"delivery_batches": recovered})
        for node in self.iter_all("node", parent_id=run_id):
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
                        "error": "工作进程中断，节点未提交完成",
                        "ended_at": now(),
                    },
                )
        for call in self.iter_all("call", parent_id=run_id):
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
            run_id,
            {
                "status": "interrupted",
                "message": "工作进程中断，已提交产物保留；请检查后继续。",
                "ended_at": now(),
            },
        )
        self.event(
            run_id,
            "interrupted",
            {"message": "工作进程退出，运行已标记为中断，等待用户恢复"},
        )

    def reserve_call(self, run_id, estimated_tokens, node_id=None):
        with self.connect(transaction=True) as db:
            row = db.execute(
                "SELECT data FROM objects WHERE id=?", (run_id,)
            ).fetchone()
            data = json.loads(row[0])
            budget = data["budget"]
            loop = budget_loop(db, data, run_id, node_id)
            if loop and loop.get("max_tokens") is not None:
                charged = data.get("loop_tokens", {}).get(loop["id"], 0)
                if charged + estimated_tokens > loop["max_tokens"]:
                    raise LoopBudgetExceeded("循环 " + loop["id"] + " 的 token 预算不足以预留本次输入与输出；已停止且保留证据")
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
                raise CallTokenBudgetExceeded("剩余 token 预算不足以预留本次输入及输出")
            data["calls_reserved"] = data.get("calls_reserved", 0) + 1
            data["tokens_charged"] = data.get("tokens_charged", 0) + estimated_tokens
            if loop:
                data["loop_tokens"] = {**data.get("loop_tokens", {}), loop["id"]: data.get("loop_tokens", {}).get(loop["id"], 0) + estimated_tokens}
            db.execute(
                "UPDATE objects SET data=?,version=version+1 WHERE id=?",
                (json.dumps(data, ensure_ascii=False), run_id),
            )

    def settle_tokens(self, run_id, reservation, actual, node_id=None):
        with self.connect(transaction=True) as db:
            row = db.execute(
                "SELECT data FROM objects WHERE id=?", (run_id,)
            ).fetchone()
            data = json.loads(row[0])
            loop = budget_loop(db, data, run_id, node_id)
            if loop:
                data["loop_tokens"] = {**data.get("loop_tokens", {}), loop["id"]: max(0, data.get("loop_tokens", {}).get(loop["id"], 0) - reservation + actual)}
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
