from mas import api as module
from test_api import client
from pathlib import Path


def test_run_detail_keeps_recent_visible_events_and_compact_call_metadata(client):
    project = client.post('/api/projects', json={
        'name': 'payload', 'task': 'Measure a bounded run detail response.',
        'provider_id': 'fixture',
    }).raise_for_status().json()
    run = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    module.store.event(run['id'], 'orchestration.delegate_started', {
        'message': '开始调用只读专家：证据核查', 'expert_id': 'expert-1',
        'expert_role': 'evidence_expert', 'batch_id': 'batch-1',
    }, 'chief')
    module.store.event(run['id'], 'orchestration.delegated', {
        'message': '只读专家建议已返回', 'expert_id': 'expert-1',
        'expert_role': 'evidence_expert', 'batch_id': 'batch-1',
    }, 'chief')
    module.store.event(run['id'], 'node.tool_started', {
        'message': 'read', 'operations': ['read'],
    }, 'node-2')
    module.store.event(run['id'], 'node.tool_prepared', {
        'message': '工具参数已记录', 'id': 'step-large', 'operations': ['read'],
        'parameters': '{"read":[{"ref":"' + 'q' * 5000 + '"}]}',
    }, 'node-3')
    module.store.event(run['id'], 'node.tool_result', {
        'message': '工具已结算', 'id': 'step-large', 'operations': ['read'],
        'status': 'succeeded', 'started_at': '2026-01-01T00:00:00+00:00',
        'ended_at': '2026-01-01T00:00:02+00:00',
        'observations': [{'read': {'text': 'r' * 50000}}],
    }, 'node-3')
    module.store.event(run['id'], 'test.output', {
        'message': 'raw output must not count as activity',
    }, 'node-2')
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
    assert len(detail['timeline']) == 26
    assert [e['type'] for e in detail['timeline'][:2]] == [
        'orchestration.delegate_started', 'orchestration.delegated',
    ]
    assert detail['timeline'][0]['data']['expert_id'] == detail['timeline'][1]['data']['expert_id']
    assert [e['data']['message'] for e in detail['timeline'][2:]] == [str(i) for i in range(16, 40)]
    assert detail['calls'][0]['data']['model'] == 'fixture'
    assert 'output' not in detail['calls'][0]['data']
    assert detail['node_activity']['chief']['type'] == 'orchestration.delegated'
    assert detail['node_activity']['node-2']['type'] == 'node.tool_started'
    assert detail['node_activity']['node-2']['data']['operations'] == ['read']
    prepared = next(
        e for e in detail['activity_feed']
        if e['node_id'] == 'node-3' and e['type'] == 'node.tool_prepared'
    )
    assert len(prepared['data']['parameters']) <= 1201
    result = detail['node_activity']['node-3']
    assert result['type'] == 'node.tool_result'
    assert 'observations' not in result['data']
    assert result['data']['result'].startswith('read:')
    assert 'r' * 1000 not in response.text
    assert len(response.content) < 20000


def test_hashed_frontend_assets_can_be_cached(client):
    assets = Path(module.DIST / 'assets')
    script = next(assets.glob('index-*.js'))
    response = client.get('/assets/' + script.name)
    assert response.status_code == 200
    assert 'immutable' in response.headers['cache-control']
