import asyncio
from contextlib import contextmanager

import pytest

from mas.config import DomainError
from mas.store import Store
from mas import worker


def queued(store, kind='run'):
    record = store.create(kind, {'status': 'running'})
    store.enqueue(record['id'])
    return record['id']


def test_batch_poll_uses_one_connection_and_preserves_foreign_or_terminal_leases(tmp_path, monkeypatch):
    store = Store(tmp_path / 'worker.sqlite3')
    ids = [queued(store, kind) for kind in ['run', 'assistant_job', 'run', 'assistant_job']]
    assert [store.claim('ours') for _ in range(3)] == ids[:3]
    assert store.claim('other') == ids[3]
    store.finish(ids[2], 'ours')
    store.patch(ids[1], {'cancel_requested': True})
    before = {id: store.get(id) for id in ids}
    with store.connect() as db:
        foreign = tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[3],)).fetchone())
        done = tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[2],)).fetchone())
        db.execute('UPDATE jobs SET lease_until=1 WHERE run_id IN (?,?)', ids[:2])
    original = store.connect
    connections = []

    @contextmanager
    def counted(*args, **kwargs):
        connections.append(1)
        with original(*args, **kwargs) as db:
            yield db

    monkeypatch.setattr(store, 'connect', counted)
    states = store.poll_active([*ids, ids[0], 'missing'], 'ours')
    assert len(connections) == 1
    assert set(states) == set(ids)
    assert states[ids[1]] == {'kind': 'assistant_job', 'cancel_requested': True, 'lease_owned': True}
    assert not states[ids[2]]['lease_owned'] and not states[ids[3]]['lease_owned']
    with store.connect() as db:
        assert tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[3],)).fetchone()) == foreign
        assert tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[2],)).fetchone()) == done
        assert all(row[0] > 1 for row in db.execute('SELECT lease_until FROM jobs WHERE run_id IN (?,?)', ids[:2]))
    assert {id: store.get(id) for id in ids} == before


def test_empty_poll_never_connects_and_oversized_poll_is_rejected(tmp_path, monkeypatch):
    store = Store(tmp_path / 'worker.sqlite3')
    monkeypatch.setattr(store, 'connect', lambda **kwargs: pytest.fail('unexpected database connection'))
    assert store.poll_active([], 'owner') == {}
    with pytest.raises(DomainError, match='1000'):
        store.poll_active([str(i) for i in range(1001)], 'owner')


def test_missing_object_or_queue_does_not_renew_or_crash_worker(tmp_path):
    store = Store(tmp_path / 'worker.sqlite3')
    ids = [queued(store) for _ in range(2)]
    for _ in ids: store.claim('owner')
    with store.connect() as db:
        db.execute('DELETE FROM objects WHERE id=?', (ids[0],))
        db.execute('DELETE FROM jobs WHERE run_id=?', (ids[1],))
        prior = tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[0],)).fetchone())
    states = store.poll_active(ids, 'owner')
    assert ids[0] not in states and not states[ids[1]]['lease_owned']
    with store.connect() as db:
        assert tuple(db.execute('SELECT * FROM jobs WHERE run_id=?', (ids[0],)).fetchone()) == prior

    async def check():
        active = {id: asyncio.create_task(asyncio.sleep(60)) for id in ids}
        worker.poll_active_tasks(store, active, 'owner')
        await asyncio.gather(*active.values(), return_exceptions=True)
        assert all(task.cancelled() for task in active.values())
        worker.poll_active_tasks(store, active, 'owner')
        assert not active
    asyncio.run(check())


def test_real_worker_ticks_keep_control_slots_cancel_and_respect_stolen_lease(tmp_path, monkeypatch):
    store = Store(tmp_path / 'worker.sqlite3')
    assistant_ids = [queued(store, 'assistant_job') for _ in range(3)]
    run_ids = [queued(store) for _ in range(3)]
    monkeypatch.setattr(worker, 'DATA', tmp_path)
    monkeypatch.setattr(worker, 'Store', lambda **kwargs: store)
    started, cancelled, active, maxima = [], set(), {'run': 0, 'assistant_job': 0}, {'run': 0, 'assistant_job': 0}

    class FakeTask:
        def __init__(self, db, id, owner=None):
            self.id = id
            self.kind = 'run' if id in run_ids else 'assistant_job'

        async def run(self):
            started.append(self.id)
            active[self.kind] += 1
            maxima[self.kind] = max(maxima[self.kind], active[self.kind])
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.add(self.id)
                raise
            finally:
                active[self.kind] -= 1

        run_job = run

    monkeypatch.setattr(worker, 'Runner', FakeTask)
    monkeypatch.setattr(worker, 'Assistant', FakeTask)
    monkeypatch.setattr(store, 'get', lambda *args, **kwargs: pytest.fail('per-task get in worker poll'))
    original_sleep = asyncio.sleep
    ticks = []

    async def tick(seconds):
        assert seconds == 0.5
        await original_sleep(0)
        ticks.append(1)
        if len(ticks) == 3:
            assert set(started) == set(assistant_ids[:2] + run_ids[:2])
            with store.connect() as db:
                db.execute("UPDATE objects SET data=json_set(data,'$.cancel_requested',json('true')) WHERE id=?", (assistant_ids[0],))
                db.execute("UPDATE jobs SET owner='new-owner' WHERE run_id=?", (run_ids[0],))
        if len(ticks) == 7:
            assert assistant_ids[0] in cancelled and run_ids[0] in cancelled
            assert assistant_ids[2] in started and run_ids[2] in started
            (tmp_path / 'worker.stop').touch()
        assert len(ticks) <= 7

    monkeypatch.setattr(worker.asyncio, 'sleep', tick)
    asyncio.run(worker.main())
    assert maxima == {'run': 2, 'assistant_job': 2}
    assert active == {'run': 0, 'assistant_job': 0}
    with Store(store.path).connect() as db:
        rows = {row['run_id']: dict(row) for row in db.execute('SELECT * FROM jobs')}
    assert rows[run_ids[0]]['owner'] == 'new-owner' and rows[run_ids[0]]['state'] == 'running'
    assert all(row['state'] == 'done' for id, row in rows.items() if id != run_ids[0])


def test_completed_failure_does_not_prevent_other_task_cleanup(tmp_path):
    store = Store(tmp_path / 'worker.sqlite3')
    ids = [queued(store) for _ in range(2)]
    for _ in ids: store.claim('owner')

    async def check():
        async def fail():
            raise RuntimeError('expected task failure')
        tasks = {ids[0]: asyncio.create_task(fail()), ids[1]: asyncio.create_task(asyncio.sleep(0))}
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        worker.poll_active_tasks(store, tasks, 'owner')
        assert not tasks
    asyncio.run(check())
    with store.connect() as db:
        assert all(row[0] == 'done' for row in db.execute('SELECT state FROM jobs'))


def test_successful_run_completion_queues_post_run_cleanup(tmp_path):
    store = Store(tmp_path / 'worker.sqlite3')
    run_id = queued(store)
    store.claim('owner')
    finished = []

    async def check():
        async def succeed():
            return None
        task = asyncio.create_task(succeed())
        await task
        active = {run_id: task}
        worker.poll_active_tasks(store, active, 'owner', finished.append)
        assert not active

    asyncio.run(check())
    assert finished == [run_id]
