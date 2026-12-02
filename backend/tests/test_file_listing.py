from pathlib import Path

from mas import api as module
from test_api import client


def test_file_listing_keeps_workspace_first_and_reports_truncation(client):
    project = client.post('/api/projects', json={'name': 'large history', 'task': 'report', 'provider_id': 'fixture'}).json()
    root = Path(project['data']['root'])
    source = root / 'workspace/main.py'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('print("current source")', encoding='utf-8')
    history = root / 'runs/old/artifacts'
    history.mkdir(parents=True)
    for index in range(3001):
        (history / f'{index:04}.txt').write_text('history', encoding='utf-8')
    response = client.get(f'/api/projects/{project["id"]}/files').raise_for_status()
    rows = response.json()
    assert len(rows) == 3000
    assert rows[0]['path'] == 'workspace/main.py' and rows[0]['editable']
    assert int(response.headers['X-MAS-Files-Total']) >= 3002
    assert response.headers['X-MAS-Files-Truncated'] == 'true'
