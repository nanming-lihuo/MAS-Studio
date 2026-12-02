from mas import api as module
from test_api import client


def test_paged_run_and_node_endpoints_are_scoped_and_report_continuation(client, monkeypatch):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    projects = [client.post('/api/projects', json={'name': str(i), 'task': 'report', 'provider_id': 'fixture'}).json() for i in range(2)]
    pid, other = [project['id'] for project in projects]
    records = [module.store.create('run', {'status': 'failed'}, project_id=pid) for _ in range(3)]
    module.store.create('run', {'status': 'failed'}, project_id=other)
    route = f'/api/projects/{pid}/runs/page'
    first = client.get(route, params={'limit': 2}).raise_for_status().json()
    assert len(first['items']) == 2 and first['has_more']
    last = client.get(route, params={'limit': 2, 'cursor': first['next_cursor']}).raise_for_status().json()
    assert len(last['items']) == 1 and not last['has_more']
    assert {record['id'] for record in first['items'] + last['items']} == {record['id'] for record in records}
    assert client.get(f'/api/projects/{other}/runs/page', params={'cursor': first['next_cursor']}).status_code == 422
    for i in range(3): module.store.create('node', {'round': i}, project_id=pid, parent_id=records[0]['id'])
    nodes = client.get(f'/api/runs/{records[0]["id"]}/nodes/page', params={'limit': 2}).raise_for_status().json()
    assert nodes['has_more'] and len(nodes['items']) == 2
    assert client.get(route, params={'limit': 0}).status_code == 422


def test_legacy_project_detail_explicitly_marks_truncated_run_history(client, monkeypatch):
    monkeypatch.setattr(module, 'startup_worker', lambda: None)
    project = client.post('/api/projects', json={'name': 'history', 'task': 'report', 'provider_id': 'fixture'}).json()
    pid = project['id']
    import json
    with module.store.connect() as db:
        db.executemany('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)', [
            (f'run-{i:04}', 'run', pid, None, 1, f'2026-01-01T00:00:{i:04}', 'then', json.dumps({'status': 'failed'})) for i in range(1002)
        ])
    monkeypatch.setattr(module.telemetry, 'run_metrics', lambda *args, **kwargs: ({}, []))
    monkeypatch.setattr(module.telemetry, 'project_status', lambda *args: 'ready')
    monkeypatch.setattr(module, 'family_telemetry', lambda *args: {})
    monkeypatch.setattr(module, 'recommended_run', lambda *args: None)
    detail = client.get(f'/api/projects/{pid}').raise_for_status().json()
    assert len(detail['runs']) == 1000
    assert detail['runs_page']['has_more'] and detail['runs_page']['next_cursor']
    last = client.get(f'/api/projects/{pid}/runs/page', params={'cursor': detail['runs_page']['next_cursor']}).raise_for_status().json()
    assert len(last['items']) == 2 and not last['has_more']
