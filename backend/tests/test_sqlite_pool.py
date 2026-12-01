from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

import pytest

from mas.config import DomainError
from mas.store import Store


def test_sequential_operations_reuse_one_physical_connection(tmp_path, monkeypatch):
    real_connect = sqlite3.connect
    opened = []

    def tracked(*args, **kwargs):
        db = real_connect(*args, **kwargs)
        opened.append(db)
        return db

    monkeypatch.setattr(sqlite3, 'connect', tracked)
    store = Store(tmp_path / 'pool.sqlite3', pool_size=2)
    record = store.create('fixture', {'value': 1})
    for _ in range(50):
        assert store.get(record['id'])['data'] == {'value': 1}
    assert len(opened) == 1
    store.close()
    with pytest.raises(sqlite3.ProgrammingError): opened[0].execute('SELECT 1')
    with pytest.raises(RuntimeError, match='closed'): store.get(record['id'])


def test_rollback_discards_connection_and_preserves_original_exception(tmp_path):
    store = Store(tmp_path / 'rollback.sqlite3', pool_size=1)
    record = store.create('fixture', {'value': 1})
    original = None
    try:
        with pytest.raises(KeyboardInterrupt, match='cancelled'):
            with store.connect(transaction=True) as db:
                original = db
                db.execute("UPDATE objects SET data='{}' WHERE id=?", (record['id'],))
                raise KeyboardInterrupt('cancelled')
        with pytest.raises(sqlite3.ProgrammingError): original.execute('SELECT 1')
        assert store.get(record['id'])['data'] == {'value': 1}
        with store.connect() as db:
            assert not db.in_transaction
            assert db.execute('PRAGMA foreign_keys').fetchone()[0] == 1
            assert db.execute('PRAGMA busy_timeout').fetchone()[0] == 20000
        # A caller closing its checkout must not obscure the initial database error.
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            with store.connect() as db:
                db.close()
                db.execute('SELECT 1')
        assert store.get(record['id'])['data']['value'] == 1
    finally:
        store.close()


def test_threaded_checkouts_are_exclusive_and_committed_writes_are_visible(tmp_path):
    store = Store(tmp_path / 'threads.sqlite3', pool_size=2)
    record = store.create('fixture', {'value': 0})
    ready = Barrier(8, timeout=10)

    def increment(_):
        with store.connect() as db:
            connection_id = id(db)
            ready.wait()
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE objects SET data=json_set(data,'$.value',json_extract(data,'$.value')+1),version=version+1 WHERE id=?", (record['id'],))
            return connection_id

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            ids = list(executor.map(increment, range(8)))
        assert len(set(ids)) == 8
        assert len(store._connections.idle) == 2
        result = store.get(record['id'])
        assert result['version'] == 9 and result['data']['value'] == 8
        assert Store(store.path).get(record['id']) == result
    finally:
        store.close()


def test_nested_checkout_never_waits_for_its_own_connection(tmp_path):
    store = Store(tmp_path / 'nested.sqlite3', pool_size=1)
    try:
        with store.connect() as outer:
            with store.connect() as inner:
                assert outer is not inner
                assert outer.execute('SELECT 1').fetchone()[0] == inner.execute('SELECT 1').fetchone()[0]
        assert len(store._connections.idle) == 1
    finally:
        store.close()


def test_close_drains_idle_and_closes_in_flight_connection_after_release(tmp_path):
    store = Store(tmp_path / 'closing.sqlite3', pool_size=2)
    with store.connect() as first:
        with store.connect() as second:
            pass
        store.close()
        with pytest.raises(sqlite3.ProgrammingError): second.execute('SELECT 1')
        assert first.execute('SELECT 1').fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError): first.execute('SELECT 1')
    assert not store._connections.idle
    store.close()


def test_default_store_does_not_keep_file_handles_and_invalid_limit_fails(tmp_path):
    store = Store(tmp_path / 'ordinary.sqlite3')
    with store.connect() as db:
        pass
    with pytest.raises(sqlite3.ProgrammingError): db.execute('SELECT 1')
    assert not store._connections.idle
    for invalid in [-1, 17, True, 2.5]:
        with pytest.raises(ValueError, match='limit'): Store(tmp_path / 'invalid.sqlite3', pool_size=invalid)


def test_failed_schema_initialization_releases_pooled_handle(tmp_path, monkeypatch):
    path = tmp_path / 'future.sqlite3'
    Store(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    db.close()
    real_connect = sqlite3.connect
    opened = []

    def tracked(*args, **kwargs):
        result = real_connect(*args, **kwargs)
        opened.append(result)
        return result

    monkeypatch.setattr(sqlite3, 'connect', tracked)
    with pytest.raises(DomainError, match='降级'): Store(path, pool_size=2)
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError): opened[0].execute('SELECT 1')
