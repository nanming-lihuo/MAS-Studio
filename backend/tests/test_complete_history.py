import json

from mas import api as module
from mas.engine import Runner
from mas.store import Store
from test_api import client


def bulk(store, kind, count, *, project='p', parent='run', data=None):
    rows = []
    for i in range(count):
        value = data(i) if data else {'status': 'completed'}
        at = f'2026-01-01T00:00:00.{i:06}+00:00'
        rows.append((f'{kind}-{i:05}', kind, project, parent, 1, at, at, json.dumps(value)))
    with store.connect() as db:
        db.executemany('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)', rows)


def test_scheduler_keeps_stages_older_than_the_first_thousand_records(tmp_path):
    store = Store(tmp_path / 'history.sqlite3')
    store.create('run', {'graph': {}}, id='run')
    bulk(store, 'node', 1002, data=lambda i: {'status': 'completed', 'stage_id': f'stage-{i}'})
    runner = object.__new__(Runner)
    runner.store, runner.id = store, 'run'
    records = runner.records()
    assert len(records) == 1002
    assert [row['id'] for row in records] == [f'node-{i:05}' for i in range(1002)]
    assert 'stage-0' in runner.latest() and 'stage-1001' in runner.latest()


def test_expired_lease_recovers_old_nodes_and_calls_beyond_the_first_page(tmp_path):
    store = Store(tmp_path / 'recovery.sqlite3')
    store.create('run', {'status': 'running', 'tokens_charged': 512, 'calls_reserved': 1}, id='run')
    store.enqueue('run')
    store.claim('old-owner')
    bulk(store, 'node', 1002, data=lambda i: {'status': 'running' if i in [0, 1001] else 'completed'})
    bulk(store, 'call', 1002, data=lambda i: {'status': 'running' if i in [0, 1001] else 'completed', 'output': 'partial visible output'})
    with store.connect() as db:
        db.execute('UPDATE jobs SET lease_until=0')
    store.recover()
    for i in [0, 1001]:
        assert store.get(f'node-{i:05}')['data']['status'] == 'interrupted'
        call = store.get(f'call-{i:05}')['data']
        assert call['status'] == 'interrupted' and not call['usage_known']
        assert call['output'] == 'partial visible output'
    assert store.get('node-00001')['version'] == store.get('call-00001')['version'] == 1
    state = store.get('run')['data']
    assert state['status'] == 'interrupted' and state['tokens_charged'] == 512 and state['calls_reserved'] == 1
    assert store.claim('new-owner') is None


def test_earliest_call_time_is_aggregated_across_all_history(tmp_path):
    store = Store(tmp_path / 'started.sqlite3')
    bulk(store, 'call', 10002, data=lambda i: {'started_at': f'2026-01-01T00:00:00.{i:06}+00:00'})
    assert store.first_call_started_at('run') == '2026-01-01T00:00:00.000000+00:00'
    assert store.first_call_started_at('other') is None
    with store.connect() as db:
        db.execute("UPDATE objects SET data='{}' WHERE id='call-00000'")
        db.execute("UPDATE objects SET data=? WHERE id='call-00001'", (json.dumps({'started_at': ''}),))
    assert store.first_call_started_at('run') == '2026-01-01T00:00:00.000002+00:00'


def test_active_run_check_has_no_recent_history_limit_and_supports_exclusion(tmp_path):
    store = Store(tmp_path / 'active.sqlite3')
    bulk(store, 'run', 202, data=lambda i: {'status': 'paused' if i == 0 else 'passed'})
    assert store.has_active_run('p')
    assert not store.has_active_run('p', exclude_id='run-00000')
    assert not store.has_active_run('other')


def make_project(client):
    return client.post('/api/projects', json={'name': 'history guard', 'task': 'report', 'provider_id': 'fixture'}).raise_for_status().json()


def test_project_edit_rejects_an_old_active_run_beyond_two_hundred(client):
    project = make_project(client)
    bulk(module.store, 'run', 202, project=project['id'], data=lambda i: {'status': 'running' if i == 0 else 'passed'})
    before = module.store.get(project['id'])
    response = client.put('/api/projects/' + project['id'], json={**project['data'], 'name': 'must not change', 'version': project['version']})
    assert response.status_code == 409 and '项目运行中' in response.text
    assert module.store.get(project['id']) == before


def test_resume_rejects_other_old_active_run_beyond_two_hundred(client):
    project = make_project(client)
    bulk(module.store, 'run', 202, project=project['id'], data=lambda i: {'status': 'running' if i == 0 else 'failed'})
    before = module.store.get('run-00201')
    response = client.post('/api/runs/run-00201/control', json={'action': 'resume'})
    assert response.status_code == 409 and '其他活动运行' in response.text
    assert module.store.get('run-00201') == before


def test_resume_cannot_bypass_numbered_question_older_than_a_thousand_nodes(client):
    project = make_project(client)
    module.store.create('run', {'status': 'needs_input'}, id='run', project_id=project['id'])
    bulk(module.store, 'node', 1002, project=project['id'], data=lambda i:
         {'status': 'needs_input', 'decision_request': {'id': 'protected-question', 'question': 'Choose the contract'}}
         if i == 0 else {'status': 'completed'})
    before = module.store.get('run')
    response = client.post('/api/runs/run/control', json={'action': 'resume', 'instruction': 'continue'})
    assert response.status_code == 409 and '分别答复' in response.text
    assert module.store.get('run') == before


def test_resume_resets_old_interrupted_nodes_and_keeps_completed_history(client, monkeypatch):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    project = make_project(client)
    module.store.create('run', {'status': 'interrupted'}, id='run', project_id=project['id'])
    bulk(module.store, 'node', 1002, project=project['id'], data=lambda i:
         {'status': 'interrupted', 'error': 'old interruption'} if i == 0 else {'status': 'completed'})
    response = client.post('/api/runs/run/control', json={'action': 'resume'})
    assert response.status_code == 200, response.text
    assert module.store.get('run')['data']['status'] == 'queued'
    assert module.store.get('node-00000')['data'] == {'status': 'pending', 'error': '', 'interrupt_requested': False}
    assert module.store.get('node-00001')['version'] == 1


def test_start_request_replays_the_same_old_run_beyond_a_thousand_records(client):
    project = make_project(client)
    bulk(module.store, 'run', 1002, project=project['id'], data=lambda i:
         {'status': 'failed', 'request_id': 'old-request-key' if i == 0 else f'request-{i}'})
    response = client.post(f'/api/projects/{project["id"]}/runs', json={'request_id': 'old-request-key'})
    assert response.status_code == 200, response.text
    assert response.json()['id'] == 'run-00000'
    assert len(list(module.store.iter_all('run', project_id=project['id']))) == 1002
