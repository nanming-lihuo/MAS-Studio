from mas import api as module
from test_api import client


def test_formal_start_rejects_missing_png_before_creating_a_run(client):
    project = client.post('/api/projects', json={
        'name': 'PNG delivery gate', 'task': '生成PNG收敛图并正式交付。',
        'provider_id': 'fixture', 'profile': 'direct',
        'delivery_entry': 'run.py', 'delivery_outputs': ['results/chart.svg'],
    }).raise_for_status().json()
    pid = project['id']
    graph = client.get(f'/api/projects/{pid}/graph').raise_for_status().json()
    client.post(f'/api/projects/{pid}/graph/approve', json={'version': graph['version']}).raise_for_status()
    response = client.post(f'/api/projects/{pid}/runs', json={'request_id': 'missing-png-start'})
    assert response.status_code == 409
    assert 'PNG' in response.json()['detail']
    assert module.store.list('run', project_id=pid) == []
