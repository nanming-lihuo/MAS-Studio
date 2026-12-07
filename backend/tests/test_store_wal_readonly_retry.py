"""WAL can report SQLITE_READONLY transiently; only that message is retried."""

import sqlite3

import pytest

from mas.store import Store


class Flaky:
    def __init__(self, inner, failures, message="attempt to write a readonly database"):
        self.inner = inner
        self.failures = failures
        self.message = message
        self.closed = False

    def execute(self, sql, *args):
        if sql == "BEGIN IMMEDIATE" and self.failures > 0:
            self.failures -= 1
            raise sqlite3.OperationalError(self.message)
        return self.inner.execute(sql, *args)

    def close(self):
        self.closed = True
        self.inner.close()

    @property
    def row_factory(self):
        return self.inner.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self.inner.row_factory = value

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_transient_readonly_reconnects_and_commits(tmp_path, monkeypatch):
    store = Store(tmp_path / "store.sqlite3")
    real_take = store._connections.take

    def flaky_take():
        return Flaky(real_take(), 1)

    monkeypatch.setattr(store._connections, "take", flaky_take)
    with store.connect(transaction=True) as db:
        db.execute(
            "INSERT INTO objects(id,kind,data,version,created_at,updated_at) "
            "VALUES('probe','meta','{}',1,'now','now')"
        )
    with store.connect() as db:
        row = db.execute("SELECT id FROM objects WHERE id='probe'").fetchone()
    assert row is not None


@pytest.mark.parametrize("message", ["database is locked", "disk I/O error"])
def test_other_operational_errors_are_not_retried(tmp_path, monkeypatch, message):
    store = Store(tmp_path / "store.sqlite3")
    real_take = store._connections.take
    opened = []

    def flaky_take():
        opened.append(True)
        return Flaky(real_take(), 9, message)

    monkeypatch.setattr(store._connections, "take", flaky_take)
    with pytest.raises(sqlite3.OperationalError, match=message):
        with store.connect(transaction=True):
            pass
    assert opened == [True]


class InsertFlaky:
    def __init__(self, inner, state):
        self.inner = inner
        self.state = state

    def execute(self, sql, *args):
        if "INSERT INTO objects" in sql and self.state["failures"]:
            self.state["failures"] -= 1
            raise sqlite3.OperationalError("attempt to write a readonly database")
        return self.inner.execute(sql, *args)

    @property
    def row_factory(self):
        return self.inner.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self.inner.row_factory = value

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_create_retries_the_whole_write_and_succeeds(tmp_path, monkeypatch):
    store = Store(tmp_path / "store.sqlite3")
    real_take = store._connections.take
    state = {"failures": 1}

    monkeypatch.setattr(store._connections, "take", lambda: InsertFlaky(real_take(), state))
    record = store.create("meta", {"probe": True})
    assert record["data"] == {"probe": True}
    assert state["failures"] == 0


def test_write_repeats_only_readonly_and_respects_the_bound(tmp_path):
    store = Store(tmp_path / "store.sqlite3")
    calls = []

    def action():
        calls.append(True)
        if len(calls) < 3:
            raise sqlite3.OperationalError("attempt to write a readonly database")
        return "done"

    assert store._write(action) == "done"
    assert len(calls) == 3

    def locked():
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store._write(locked)

    attempts = []

    def always():
        attempts.append(True)
        raise sqlite3.OperationalError("attempt to write a readonly database")

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        store._write(always)
    assert len(attempts) == 4


def test_persistent_readonly_surfaces_after_the_bounded_attempts(tmp_path, monkeypatch):
    store = Store(tmp_path / "store.sqlite3")
    real_take = store._connections.take
    real_connect = sqlite3.connect

    def flaky_take():
        return Flaky(real_take(), 1)

    def always_readonly(*args, **kwargs):
        return Flaky(real_connect(*args, **kwargs), 1)

    monkeypatch.setattr(store._connections, "take", flaky_take)
    monkeypatch.setattr(sqlite3, "connect", always_readonly)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        with store.connect(transaction=True):
            pass
