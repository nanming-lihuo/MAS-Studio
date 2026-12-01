"""Ordered, transactional SQLite upgrades that preserve objects and event history."""

import json
import sqlite3
import time
from datetime import datetime, timezone

from .config import DomainError

CURRENT_VERSION = 2


def version(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        return 0
    row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try:
        result = int(row[0]) if row else 0
    except (TypeError, ValueError) as error:
        raise DomainError('数据库版本标记无效，未执行升级') from error
    if result < 0 or result > CURRENT_VERSION:
        raise DomainError('数据库版本高于或不兼容当前平台，未执行降级')
    return result


def baseline(db):
    statements = [
        "CREATE TABLE IF NOT EXISTS objects (id TEXT PRIMARY KEY, kind TEXT NOT NULL, project_id TEXT, parent_id TEXT, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS objects_kind ON objects(kind,project_id,created_at)",
        "CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,node_id TEXT,type TEXT NOT NULL,at TEXT NOT NULL,data TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS events_run ON events(run_id,seq)",
        "CREATE TABLE IF NOT EXISTS jobs(run_id TEXT PRIMARY KEY,state TEXT NOT NULL DEFAULT 'queued',owner TEXT,lease_until REAL NOT NULL DEFAULT 0,heartbeat REAL NOT NULL DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)",
    ]
    for statement in statements:
        db.execute(statement)


def indexed_pages(db):
    required = {'objects': {'id', 'kind', 'project_id', 'parent_id', 'created_at', 'data'},
                'events': {'seq', 'run_id', 'type', 'node_id', 'data'},
                'jobs': {'run_id', 'state', 'lease_until'}}
    for table, columns in required.items():
        actual = {row[1] for row in db.execute('PRAGMA table_info(' + table + ')')}
        if not columns <= actual:
            raise DomainError('数据库基线结构不完整，未升级：' + table)
    for statement in [
        'CREATE INDEX IF NOT EXISTS objects_page ON objects(kind,created_at DESC,id DESC)',
        'CREATE INDEX IF NOT EXISTS objects_project_page ON objects(kind,project_id,created_at DESC,id DESC)',
        'CREATE INDEX IF NOT EXISTS objects_parent_page ON objects(kind,parent_id,created_at DESC,id DESC)',
        "CREATE INDEX IF NOT EXISTS events_session ON events(run_id,json_extract(data,'$.session_id'),seq) WHERE type='node.session_message'",
        'CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(state,lease_until)',
    ]:
        db.execute(statement)


MIGRATIONS = {1: baseline, 2: indexed_pages}


def migrate(db):
    if version(db) == CURRENT_VERSION:
        return
    deadline = time.monotonic() + 20
    while True:
        try:
            db.execute('PRAGMA journal_mode=WAL')
            break
        except sqlite3.OperationalError as error:
            if 'locked' not in str(error).lower() or time.monotonic() >= deadline:
                raise
            if version(db) == CURRENT_VERSION:
                return
            time.sleep(0.05)
    db.execute('BEGIN IMMEDIATE')
    current = version(db)  # Recheck after acquiring the cross-process lock.
    for target in range(current + 1, CURRENT_VERSION + 1):
        MIGRATIONS[target](db)
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(target),))
        receipt = {'from': target-1, 'to': target, 'at': datetime.now(timezone.utc).isoformat()}
        db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                   ('schema_migration:' + str(target), json.dumps(receipt)))
