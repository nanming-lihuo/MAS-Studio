from mas import api as module
from test_api import client
from pathlib import Path


def test_run_detail_keeps_recent_visible_events_and_compact_call_metadata(client):
    project = client.post('/api/projects', json={
        'name': 'payload', 'task': 'Measure a bounded run detail response.',
        'provider_id': 'fixture',
    }).raise_for_status().json()
    run = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    for index in range(40):
        module.store.event(run['id'], 'visible', {'message': str(index)})
        module.store.event(run['id'], 'test.output', {'message': 'x' * 10000})
    module.store.create('call', {
        'node_id': 'node', 'status': 'completed', 'model': 'fixture',
        'provider_id': 'fixture', 'output': 'y' * 10000,
        'messages': [{'content': 'z' * 10000}],
    }, project_id=project['id'], parent_id=run['id'])
    response = client.get('/api/runs/' + run['id']).raise_for_status()
    detail = response.json()
    assert len(detail['timeline']) == 24
    assert [e['data']['message'] for e in detail['timeline']] == [str(i) for i in range(16, 40)]
    assert detail['calls'][0]['data']['model'] == 'fixture'
    assert 'output' not in detail['calls'][0]['data']
    assert len(response.content) < 20000


def test_hashed_frontend_assets_can_be_cached(client):
    assets = Path(module.DIST / 'assets')
    script = next(assets.glob('index-*.js'))
    response = client.get('/assets/' + script.name)
    assert response.status_code == 200
    assert 'immutable' in response.headers['cache-control']
