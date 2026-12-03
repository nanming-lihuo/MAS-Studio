from mas import api as module
from test_api import client


def test_node_questions_include_both_directions_but_not_other_nodes_or_internal_fields(client):
    project = client.post('/api/projects', json={'name': 'questions', 'task': 'Inspect internal questions',
                                                'provider_id': 'fixture'}).raise_for_status().json()
    store = module.store
    run = store.create('run', {'status': 'passed'}, project_id=project['id'])
    source = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    target = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    outside = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    store.create('clarification', {'node_id': source['id'], 'target_id': target['id'],
                                  'question': 'Unit?', 'status': 'answered',
                                  'request_key': 'internal-key',
                                  'answer': {'status': 'answered', 'answer': 'metres', 'source_refs': ['session:one:1']}},
                 project_id=project['id'], parent_id=run['id'])
    for node in (source, target):
        result = client.get(f"/api/runs/{run['id']}/nodes/{node['id']}/clarifications").raise_for_status().json()
        assert len(result['items']) == 1
        assert result['items'][0]['data']['answer']['answer'] == 'metres'
        assert 'request_key' not in result['items'][0]['data']
    assert not client.get(f"/api/runs/{run['id']}/nodes/{outside['id']}/clarifications").json()['items']
    other = store.create('run', {'status': 'passed'}, project_id=project['id'])
    assert client.get(f"/api/runs/{other['id']}/nodes/{source['id']}/clarifications").status_code == 404
