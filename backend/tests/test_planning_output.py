import json
import pytest

from mas import api as module
from mas.graph import template
from test_api import client


def _project(client):
    return client.post('/api/projects', json={
        'name': 'planning acceptance', 'task': 'Generate a small verified experiment.',
        'profile': 'direct', 'provider_id': 'fixture',
    }).raise_for_status().json()


def test_planning_recovers_complete_graph_before_extra_closing_brace(client, monkeypatch):
    project = _project(client)
    graph = template('direct')
    async def generate(*args, **kwargs):
        return {'text': json.dumps({'graph': graph}) + ',"summary":"trailing explanation"}',
                'call_id': 'saved-model-output'}
    monkeypatch.setattr(module.providers, 'generate', generate)
    response = client.post(f'/api/projects/{project["id"]}/plan', json={'action': 'design'}).raise_for_status()
    proposal = response.json()['data']
    assert proposal['check']['valid'] and proposal['output_recovered']
    assert proposal['call_id'] == 'saved-model-output'
    for actual, expected in zip(proposal['value']['graph']['nodes'], graph['nodes'], strict=True):
        assert all(actual[key] == value for key, value in expected.items())
    assert not client.get(f'/api/projects/{project["id"]}/graph').json()['data']['approved']


def test_planning_still_rejects_truncated_graph(client, monkeypatch):
    project = _project(client)
    calls = []
    async def generate(*args, **kwargs):
        calls.append(1)
        return {'text': '{"graph":{"nodes":[', 'call_id': 'truncated'}
    monkeypatch.setattr(module.providers, 'generate', generate)
    response = client.post(f'/api/projects/{project["id"]}/plan', json={'action': 'design'})
    assert response.status_code == 422
    assert not module.store.list('proposal', project_id=project['id'])
    assert len(calls) == 2


def test_planning_rejects_test_ownership_that_execution_would_forbid(client, monkeypatch):
    project = _project(client)
    graph = template('direct')
    tests = next(node for node in graph['nodes'] if node['kind'] == 'tests')
    tests['owned_files'] = ['test_gradient_descent.py']
    async def generate(*args, **kwargs):
        return {'text': json.dumps({'graph': graph}), 'call_id': 'bad-ownership'}
    monkeypatch.setattr(module.providers, 'generate', generate)
    response = client.post(f'/api/projects/{project["id"]}/plan', json={'action': 'design'}).raise_for_status()
    proposal = response.json()['data']
    assert not proposal['check']['valid']
    assert any('测试节点' in error for error in proposal['check']['errors'])


@pytest.mark.parametrize('problem', ['syntax', 'ownership'])
def test_planning_checks_errors_then_allows_one_same_model_correction(client, monkeypatch, problem):
    project = _project(client)
    graph = template('direct')
    bad = json.loads(json.dumps(graph))
    next(node for node in bad['nodes'] if node['kind'] == 'tests')['owned_files'] = ['wrong_test.py']
    responses = iter([
        {'text': '{"graph":' if problem == 'syntax' else json.dumps({'graph': bad}),
         'call_id': 'original', 'provider_id': 'fixture', 'model': 'fixture'},
        {'text': json.dumps({'graph': graph, 'summary': 'Checked corrected proposal'}),
         'call_id': 'corrected', 'provider_id': 'fixture', 'model': 'fixture'},
    ])
    requests = []
    async def generate(*args, **kwargs):
        requests.append((args, kwargs))
        return next(responses)
    monkeypatch.setattr(module.providers, 'generate', generate)
    data = client.post(f'/api/projects/{project["id"]}/plan', json={'action': 'design'}).raise_for_status().json()['data']
    assert len(requests) == 2 and data['check']['valid']
    assert data['self_review']['repair_succeeded']
    assert data['self_review']['original_call_id'] == 'original'
    assert data['self_review']['repair_call_id'] == 'corrected'
    assert requests[1][0][:2] == ('fixture', 'fixture')
    assert requests[1][1]['allow_fallback'] is False
    assert 'validation_errors' in requests[1][0][3]
    assert project['data']['task'] in requests[1][0][3]
    assert not client.get(f'/api/projects/{project["id"]}/graph').json()['data']['approved']


def test_valid_planning_does_not_repeat_provider_call(client, monkeypatch):
    project = _project(client)
    calls = []
    async def generate(*args, **kwargs):
        calls.append(1)
        return {'text': json.dumps({'graph': template('direct')}), 'call_id': 'valid'}
    monkeypatch.setattr(module.providers, 'generate', generate)
    data = client.post(f'/api/projects/{project["id"]}/plan', json={'action': 'design'}).raise_for_status().json()['data']
    assert len(calls) == 1 and data['self_review'] == {'attempted': False}
