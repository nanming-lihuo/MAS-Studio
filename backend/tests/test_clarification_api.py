from mas import api as module
from mas.upstream_error_audit import scope_hash_state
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


def test_unknown_inspection_is_read_only_and_rejects_foreign_calls(client):
    store = module.store
    project = client.post('/api/projects', json={'name': 'inspection', 'task': 'Inspect unknown answer'}).raise_for_status().json()
    run = store.create('run', {'status': 'failed'}, project_id=project['id'])
    source = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    target = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    call = store.create('call', {'node_id': source['id'], 'status': 'interrupted', 'output': 'partial', 'usage_known': False, 'reservation_tokens': 123}, project_id=project['id'], parent_id=run['id'])
    question = store.create('clarification', {'node_id': source['id'], 'target_id': target['id'], 'status': 'unknown', 'call_ids': [call['id']]}, project_id=project['id'], parent_id=run['id'])
    before = store.get(question['id'])
    url = f"/api/runs/{run['id']}/nodes/{source['id']}/clarifications/{question['id']}/inspection"
    result = client.get(url).raise_for_status().json()
    assert result['calls'][0]['response'] == 'partial'
    assert result['calls'][0]['usage_known'] is False
    assert result['calls'][0]['reservation_tokens'] == 123
    assert store.get(question['id']) == before
    foreign = store.create('call', {'node_id': target['id'], 'status': 'completed'}, project_id=project['id'], parent_id=run['id'])
    store.patch(question['id'], {'call_ids': [foreign['id']]})
    assert client.get(url).status_code == 409


def test_unknown_inspection_response_states_and_node_isolation(client):
    store = module.store
    project = client.post('/api/projects', json={'name': 'states', 'task': 'Inspect response states'}).raise_for_status().json()
    run = store.create('run', {'status': 'failed'}, project_id=project['id'])
    source = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    target = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    outsider = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    calls = [store.create('call', {'node_id': source['id'], 'status': status, 'output': output}, project_id=project['id'], parent_id=run['id']) for status, output in [('completed', 'answer'), ('failed', 'partial'), ('failed', '')]]
    question = store.create('clarification', {'node_id': source['id'], 'target_id': target['id'], 'status': 'unknown', 'call_ids': [c['id'] for c in calls]}, project_id=project['id'], parent_id=run['id'])
    url = f"/api/runs/{run['id']}/nodes/{target['id']}/clarifications/{question['id']}/inspection"
    assert [c['response'] for c in client.get(url).raise_for_status().json()['calls']] == ['complete', 'partial', 'none']
    assert client.get(url.replace(target['id'], outsider['id'])).status_code == 404
    assert store.get(question['id'])['data']['status'] == 'unknown'


def test_node_questions_show_bound_independent_audit_without_exposing_internal_scope(client):
    store = module.store
    project = client.post('/api/projects', json={
        'name': 'audit-display', 'task': 'Check original result',
    }).raise_for_status().json()
    run = store.create('run', {'status': 'passed', 'candidate_version': 'candidate-v1',
                               'project_snapshot': project['data'], 'input_revision': 0},
                       project_id=project['id'])
    source = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    target = store.create('node', {}, project_id=project['id'], parent_id=run['id'])
    report = store.create('clarification', {
        'node_id': source['id'], 'target_id': target['id'], 'status': 'answered',
        'answer': {'status': 'upstream_error', 'answer': 'possible error', 'source_refs': []},
    }, project_id=project['id'], parent_id=run['id'])
    scope = scope_hash_state(run['data'], project['data'], report)
    audit = store.create('node', {'status': 'completed', 'audited_scope': scope},
                         project_id=project['id'], parent_id=run['id'])
    store.patch(run['id'], {'upstream_audits': {report['id']: {
        'classification': 'no_error', 'scope': scope, 'audit_node_id': audit['id'],
    }}})
    url = f"/api/runs/{run['id']}/nodes/{source['id']}/clarifications"
    item = client.get(url).raise_for_status().json()['items'][0]
    assert item['audit'] == {'classification': 'no_error', 'node_id': audit['id'], 'current': True}
    assert 'scope' not in item['data']
    store.patch(run['id'], {'input_revision': 1})
    assert client.get(url).raise_for_status().json()['items'][0]['audit']['current'] is False
