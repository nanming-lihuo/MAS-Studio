from pathlib import Path
import os
import subprocess
import sys

from mas import api as module
from mas import cache_retention
from test_api import client


def _project(client):
    return client.post('/api/projects', json={
        'name': 'cleanup', 'task': 'Test safe cleanup of project cache files.', 'provider_id': 'fixture',
    }).raise_for_status().json()


def test_cleanup_requires_fresh_preview_and_preserves_unrelated_files(client):
    project = _project(client)
    root = Path(project['data']['root'])
    cache = root / 'workspace/pkg/__pycache__'
    cache.mkdir(parents=True)
    bytecode = cache / 'module.cpython-312.pyc'
    bytecode.write_bytes(b'cached')
    source = cache.parent / 'module.py'
    source.write_text('print(1)')
    url = f'/api/projects/{project["id"]}'
    old = client.get(url + '/cleanup-preview').raise_for_status().json()
    bytecode.write_bytes(b'changed')
    assert client.post(url + '/cleanup', json={'token': old['token']}).status_code == 409
    current = client.get(url + '/cleanup-preview').raise_for_status().json()
    receipt = client.post(url + '/cleanup', json={'token': current['token']}).raise_for_status().json()
    assert receipt['removed'] == 1 and receipt['freed_bytes'] == 7
    assert not bytecode.exists() and source.exists()
    assert module.store.list('cleanup_receipt', project_id=project['id'])


def test_cleanup_skips_mixed_cache_and_active_run(client):
    project = _project(client)
    root = Path(project['data']['root'])
    cache = root / 'workspace/__pycache__'
    cache.mkdir(parents=True)
    (cache / 'x.pyc').write_bytes(b'x')
    (cache / 'important.txt').write_text('keep')
    url = f'/api/projects/{project["id"]}/cleanup-preview'
    preview = client.get(url).raise_for_status().json()
    assert preview['file_count'] == 0 and preview['skipped']
    module.store.create('run', {'status': 'running'}, project_id=project['id'])
    assert client.get(url).status_code == 409


def test_run_finish_automatically_cleans_only_rebuildable_bytecode(client):
    project = _project(client)
    root = Path(project['data']['root'])
    cache = root / 'workspace/__pycache__'
    cache.mkdir(parents=True)
    bytecode = cache / 'module.pyc'
    bytecode.write_bytes(b'cache')
    source = root / 'workspace/module.py'
    source.write_text('print(1)')
    run = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    result = cache_retention.after_run(module.store, run['id'])
    assert result['removed'] == 1 and result['trigger'] == 'run_finish'
    assert not bytecode.exists() and source.exists()
    assert module.store.list('cleanup_receipt', project_id=project['id'])[0]['data']['trigger'] == 'run_finish'


def test_run_finish_skips_cache_when_another_run_is_active(client):
    project = _project(client)
    root = Path(project['data']['root'])
    cache = root / 'workspace/__pycache__'
    cache.mkdir(parents=True)
    bytecode = cache / 'module.pyc'
    bytecode.write_bytes(b'cache')
    finished = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    module.store.create('run', {'status': 'running'}, project_id=project['id'])
    assert cache_retention.after_run(module.store, finished['id']) is None
    assert bytecode.exists()
    receipt = module.store.list('cleanup_receipt', project_id=project['id'])[0]['data']
    assert receipt['removed'] == 0 and receipt['skipped']


def test_external_process_in_project_blocks_cleanup(client):
    project = _project(client)
    root = Path(project['data']['root'])
    process = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(30)'], cwd=root,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    )
    try:
        response = client.get(f'/api/projects/{project["id"]}/cleanup-preview')
        assert response.status_code == 409
        assert '外部进程' in response.json()['detail']
    finally:
        process.terminate()
        process.wait(timeout=10)
