import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from mas import schema
from mas.config import DomainError
from mas.store import Store


def old_database(path):
    with sqlite3.connect(path) as db:
        schema.baseline(db)
        db.execute("INSERT INTO meta VALUES('schema_version','1')")
        db.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)',
                   ('run', 'run', 'project', None, 7, 'created', 'updated', json.dumps({'tokens_charged': 123, 'status': 'interrupted'})))
        db.execute('INSERT INTO events(run_id,type,at,data) VALUES(?,?,?,?)',
                   ('run', 'node.session_message', 'then', json.dumps({'session_id': 'original', 'content': 'keep'})))
        db.execute("INSERT INTO jobs(run_id,state,owner,lease_until,heartbeat) VALUES('run','interrupted','old-owner',0,12)")


def test_upgrade_preserves_all_records_and_is_idempotent(tmp_path):
    path = tmp_path / 'old.sqlite3'
    old_database(path)
    upgraded = Store(path)
    assert upgraded.get('run')['version'] == 7
    assert upgraded.get('run')['data']['tokens_charged'] == 123
    assert upgraded.events('run')[0]['data']['content'] == 'keep'
    with upgraded.connect() as db:
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '2'
        receipt = db.execute("SELECT value FROM meta WHERE key='schema_migration:2'").fetchone()[0]
        assert db.execute('SELECT owner FROM jobs').fetchone()[0] == 'old-owner'
        plan = db.execute("EXPLAIN QUERY PLAN SELECT seq FROM events WHERE run_id=? AND type='node.session_message' AND json_extract(data,'$.session_id')=? ORDER BY seq", ('run', 'original')).fetchall()
        assert any('events_session' in row[3] for row in plan)
    Store(path)
    with upgraded.connect() as db:
        assert db.execute("SELECT value FROM meta WHERE key='schema_migration:2'").fetchone()[0] == receipt


def test_failed_upgrade_rolls_back_version_and_partial_indexes(tmp_path, monkeypatch):
    path = tmp_path / 'old.sqlite3'
    old_database(path)
    def fail(db):
        db.execute('CREATE INDEX must_rollback ON objects(parent_id)')
        raise RuntimeError('injected upgrade failure')
    monkeypatch.setitem(schema.MIGRATIONS, 2, fail)
    with pytest.raises(RuntimeError, match='injected'): Store(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '1'
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='must_rollback'").fetchone() is None
        assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == 1


def test_future_version_is_not_downgraded(tmp_path):
    path = tmp_path / 'future.sqlite3'
    old_database(path)
    with sqlite3.connect(path) as db: db.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(DomainError, match='未执行降级'): Store(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '99'
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='events_session'").fetchone() is None


def test_concurrent_startups_apply_one_upgrade(tmp_path):
    path = tmp_path / 'old.sqlite3'
    old_database(path)
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert all(pool.map(lambda _: Store(path).get('run')['version'] == 7, range(3)))
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM meta WHERE key='schema_migration:2'").fetchone()[0] == 1
