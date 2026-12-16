import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from mas import api as module
from mas.config import DomainError
from mas.resume import resume_run
from mas.store import Store
from test_api import client


def stopped(store):
    run = store.create('run', {'status': 'interrupted', 'tokens_charged': 512, 'calls_reserved': 1}, project_id='p')
    store.enqueue(run['id'])
    store.claim('old-owner')
    store.finish(run['id'], 'old-owner')
    node = store.create('node', {'status': 'interrupted', 'error': 'old interruption',
                                 'interrupted_tool_step': {'id': 'unknown-tool'}}, parent_id=run['id'])
    return run, node


def test_resume_keeps_failed_expert_nodes_terminal(tmp_path):
    store = Store(tmp_path / 'experts.sqlite3')
    run = store.create('run', {'status': 'failed'}, project_id='p')
    owner = store.create('node', {'status': 'failed', 'stage_id': 'chief'}, parent_id=run['id'])
    expert = store.create('node', {
        'status': 'failed', 'stage_id': 'delegate_abc',
        'delegated_by': owner['id'],
        'coordination_source': {'trigger': 'on_demand_delegate'},
    }, parent_id=run['id'])
    resumed = resume_run(store, run, {}, '', [])
    assert resumed['data']['status'] == 'queued'
    assert store.get(owner['id'])['data']['status'] == 'pending'
    # Expert nodes run inside a delegate call, not in the stage schedule.
    # Re-pending them would leave them "waiting" on the canvas forever.
    assert store.get(expert['id'])['data']['status'] == 'failed'


def test_queue_failure_rolls_back_nodes_authorization_run_and_events(tmp_path):
    store = Store(tmp_path / 'rollback.sqlite3', pool_size=2)
    try:
        run, node = stopped(store)
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_resume BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT,'injected queue failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match='injected queue failure'):
            resume_run(store, run, {'instruction': 'retry'}, 'retry', ['unknown-tool'])
        assert store.get(run['id']) == run
        assert store.get(node['id']) == node
        assert store.events(run['id']) == []
        with store.connect() as db:
            assert db.execute('SELECT state FROM jobs').fetchone()[0] == 'done'
            db.execute('DROP TRIGGER reject_resume')
        resumed = resume_run(store, run, {'instruction': 'retry'}, 'retry', ['unknown-tool'])
        assert resumed['data']['status'] == 'queued'
        assert resumed['data']['tokens_charged'] == 512 and resumed['data']['calls_reserved'] == 1
        assert store.get(node['id'])['data']['interrupted_tool_step'] is None
        assert store.get(node['id'])['data']['status'] == 'pending'
        assert [event['type'] for event in store.events(run['id'])] == ['node.tool_retry_authorized', 'run.resume']
        assert store.claim('new-owner') == run['id']
    finally:
        store.close()


@pytest.mark.parametrize('queue_state', ['done', 'interrupted', None])
def test_explicit_resume_repairs_legacy_queued_record_without_runnable_queue(tmp_path, queue_state):
    store = Store(tmp_path / 'legacy.sqlite3')
    run, node = stopped(store)
    run = store.patch(run['id'], {'status': 'queued'})
    with store.connect() as db:
        if queue_state:
            db.execute('UPDATE jobs SET state=?', (queue_state,))
        else:
            db.execute('DELETE FROM jobs')
    resumed = resume_run(store, run, {'pause_requested': False}, '', [])
    assert resumed['data']['status'] == 'queued'
    # Requeue must not silently authorize the interrupted external tool.
    assert store.get(node['id'])['data']['interrupted_tool_step']['id'] == 'unknown-tool'
    assert store.claim('new-owner') == run['id']
    assert store.events(run['id'])[-1]['data']['queue_repaired']


def test_paused_active_lease_is_preserved_and_stale_version_is_rejected(tmp_path):
    store = Store(tmp_path / 'active.sqlite3')
    run = store.create('run', {'status': 'paused'}, project_id='p')
    store.enqueue(run['id'])
    store.claim('original-owner')
    with store.connect() as db: prior = dict(db.execute('SELECT * FROM jobs').fetchone())
    resumed = resume_run(store, run, {'pause_requested': False}, '', [])
    assert resumed['data']['status'] == 'running'
    with store.connect() as db: assert dict(db.execute('SELECT * FROM jobs').fetchone()) == prior
    with pytest.raises(DomainError, match='已变化'):
        resume_run(store, run, {}, '', [])
    assert len(store.events(run['id'])) == 1


def test_resume_cannot_steal_owner_still_finishing_a_stopped_run(tmp_path):
    store = Store(tmp_path / 'finishing.sqlite3')
    run, node = stopped(store)
    with store.connect() as db:
        db.execute("UPDATE jobs SET state='running',owner='still-finishing'")
    with pytest.raises(DomainError, match='仍持有'):
        resume_run(store, run, {}, '', [])
    assert store.get(run['id']) == run and store.get(node['id']) == node
    assert store.events(run['id']) == []


def test_stopped_run_with_existing_unclaimed_queue_can_resume(tmp_path):
    store = Store(tmp_path / 'already-queued.sqlite3')
    run, node = stopped(store)
    store.enqueue(run['id'])
    assert resume_run(store, run, {}, '', [])['data']['status'] == 'queued'
    assert store.get(node['id'])['data']['status'] == 'pending'
    assert store.claim('one-worker') == run['id']
    assert store.claim('another-worker') is None


def test_resume_rechecks_other_active_run_inside_transaction(tmp_path):
    store = Store(tmp_path / 'other.sqlite3')
    run, node = stopped(store)
    store.create('run', {'status': 'running'}, project_id='p')
    with pytest.raises(DomainError, match='其他活动运行'):
        resume_run(store, run, {}, '', [])
    assert store.get(run['id']) == run and store.get(node['id']) == node


def test_question_added_after_preflight_cannot_be_bypassed(tmp_path):
    store = Store(tmp_path / 'question.sqlite3')
    run, node = stopped(store)
    run = store.patch(run['id'], {'status': 'needs_input'})
    store.patch(node['id'], {'status': 'needs_input', 'decision_request': {'id': 'new-question'}})
    before = store.get(node['id'])
    with pytest.raises(DomainError, match='分别答复'):
        resume_run(store, run, {}, 'continue', [])
    assert store.get(run['id']) == run and store.get(node['id']) == before


def test_checked_unknown_tool_retry_needs_no_extra_text_but_cannot_skip_other_questions(
    client, monkeypatch,
):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    project = module.store.create('project', {'name': 'Fixture'})
    run = module.store.create('run', {'status': 'needs_input'}, project_id=project['id'])
    step = {'id': 'uncertain-run', 'effects': ['draft:run'], 'status': 'unknown'}
    node = module.store.create('node', {
        'status': 'needs_input',
        'error': '需要用户确认：有副作用的工具结果仍未知，请核对日志后明确允许重试，不能直接交付',
        'interrupted_tool_step': step,
    }, parent_id=run['id'])
    route = f'/api/runs/{run["id"]}/control'
    other = module.store.create('node', {
        'status': 'needs_input', 'error': '需要用户决定验收方案',
    }, parent_id=run['id'])
    blocked = client.post(route, json={
        'action': 'resume', 'retry_unknown_tools': [step['id']],
    })
    assert blocked.status_code == 409
    assert module.store.get(node['id'])['data']['interrupted_tool_step'] == step
    module.store.patch(other['id'], {'status': 'completed'})
    resumed = client.post(route, json={
        'action': 'resume', 'retry_unknown_tools': [step['id']],
    })
    resumed.raise_for_status()
    assert resumed.json()['data']['status'] == 'queued'
    assert module.store.get(node['id'])['data']['interrupted_tool_step'] is None
    assert any(event['type'] == 'node.tool_retry_authorized'
               for event in module.store.events(run['id']))


def test_retry_only_rechecks_waiting_nodes_inside_resume_transaction(tmp_path):
    store = Store(tmp_path / 'retry-only.sqlite3')
    run = store.create('run', {'status': 'needs_input'}, project_id='p')
    store.create('node', {
        'status': 'needs_input',
        'error': '需要用户确认：有副作用的工具结果仍未知，请核对日志后明确允许重试',
        'interrupted_tool_step': {'id': 'checked-tool', 'effects': ['draft:run']},
    }, parent_id=run['id'])
    added = store.create('node', {
        'status': 'needs_input', 'error': '还有独立的待确认问题',
    }, parent_id=run['id'])
    with pytest.raises(DomainError, match='待确认事项已变化'):
        resume_run(store, run, {}, '', ['checked-tool'], retry_only=True)
    assert store.get(run['id']) == run
    assert store.get(added['id'])['data']['status'] == 'needs_input'


def test_concurrent_resume_only_commits_one_queue_transition(tmp_path):
    store = Store(tmp_path / 'concurrent.sqlite3', pool_size=2)
    run, node = stopped(store)
    ready = Barrier(2, timeout=10)

    def resume(_):
        ready.wait()
        try:
            return resume_run(store, run, {}, '', [])['data']['status']
        except DomainError as error:
            return error.code

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(resume, range(2)))
        assert results.count('queued') == results.count(409) == 1
        assert len(store.events(run['id'])) == 1
        assert store.get(node['id'])['version'] == node['version'] + 1
        assert store.claim('one-worker') == run['id']
        assert store.claim('another-worker') is None
    finally:
        store.close()


@pytest.mark.parametrize(
    'budget,usage',
    [
        ({'max_calls': 2, 'max_tokens': 5000}, {'calls_reserved': 2, 'tokens_charged': 100}),
        ({'max_calls': 2, 'max_tokens': 5000}, {'calls_reserved': 1, 'tokens_charged': 5000}),
        ({'max_calls': 2, 'max_tokens': None}, {'calls_reserved': 2, 'tokens_charged': 9000}),
        ({'max_calls': None, 'max_tokens': 5000}, {'calls_reserved': 0, 'tokens_charged': 5000}),
    ],
)
def test_resume_refuses_exhausted_finite_allowance_without_writes(tmp_path, budget, usage):
    store = Store(tmp_path / 'exhausted.sqlite3')
    run, node = stopped(store)
    run = store.patch(run['id'], {'status': 'budget_exhausted', 'budget': budget, **usage})
    with pytest.raises(DomainError, match='预算已无余量'):
        resume_run(store, run, {}, '', [])
    assert store.get(run['id']) == run
    assert store.get(node['id'])['data']['status'] == 'interrupted'
    assert store.events(run['id']) == []


@pytest.mark.parametrize(
    'budget,usage',
    [
        ({'max_calls': None, 'max_tokens': None}, {'calls_reserved': 500, 'tokens_charged': 900000}),
        ({'max_calls': 3, 'max_tokens': 5000}, {'calls_reserved': 2, 'tokens_charged': 4999}),
        (None, {'calls_reserved': 5, 'tokens_charged': 99999}),
    ],
)
def test_resume_allows_runs_with_remaining_or_unlimited_allowance(tmp_path, budget, usage):
    store = Store(tmp_path / 'remaining.sqlite3')
    run, node = stopped(store)
    updates = {'status': 'failed', **usage}
    if budget is not None:
        updates['budget'] = budget
    run = store.patch(run['id'], updates)
    assert resume_run(store, run, {}, '', [])['data']['status'] == 'queued'


def test_resume_route_requires_budget_amendment_when_allowance_used(client, monkeypatch):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    project = client.post('/api/projects', json={
        'name': 'exhausted allowance', 'task': 'report', 'provider_id': 'fixture',
    }).json()
    run = module.store.create('run', {
        'status': 'budget_exhausted',
        'budget': {'max_calls': 2, 'max_tokens': 5000, 'max_rounds': 2},
        'calls_reserved': 2,
        'tokens_charged': 5000,
    }, project_id=project['id'])
    node = module.store.create('node', {'status': 'budget_exhausted'}, parent_id=run['id'])
    blocked = client.post(f'/api/runs/{run["id"]}/control', json={'action': 'resume'})
    assert blocked.status_code == 409
    assert '预算已无余量' in blocked.text
    assert module.store.get(run['id']) == run
    assert module.store.get(node['id'])['data']['status'] == 'budget_exhausted'
    assert module.store.events(run['id']) == []
    amended = client.post(f'/api/runs/{run["id"]}/budget', json={
        'confirm': True, 'max_calls': 4, 'max_tokens': 10000, 'resume': True,
    })
    amended.raise_for_status()
    assert amended.json()['data']['status'] == 'queued'
    assert module.store.get(node['id'])['data']['status'] == 'pending'


def test_resume_route_rolls_back_injected_queue_write_and_can_retry(client, monkeypatch):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    project = client.post('/api/projects', json={'name': 'atomic resume', 'task': 'report', 'provider_id': 'fixture'}).json()
    run = module.store.create('run', {'status': 'interrupted'}, project_id=project['id'])
    node = module.store.create('node', {'status': 'interrupted', 'error': 'preserve'}, parent_id=run['id'])
    with module.store.connect() as db:
        db.execute("CREATE TRIGGER reject_resume BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT,'injected queue failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='injected queue failure'):
        client.post(f'/api/runs/{run["id"]}/control', json={'action': 'resume'})
    assert module.store.get(run['id']) == run and module.store.get(node['id']) == node
    assert not module.store.events(run['id'])
    with module.store.connect() as db: db.execute('DROP TRIGGER reject_resume')
    response = client.post(f'/api/runs/{run["id"]}/control', json={'action': 'resume'})
    assert response.status_code == 200, response.text
    assert module.store.claim('fixture-owner') == run['id']
