from pathlib import Path
from io import BytesIO
from zipfile import ZipFile
from PIL import Image

from mas import api as module
from mas.files import file_entries
from test_api import client


def test_file_entries_keeps_nested_files_without_following_directory_links(tmp_path):
    root = tmp_path / 'source'
    for relative in ('main.py', 'chart.png', 'versions/old.py',
                     'nested/versions/kept.py', '.hidden/private.py'):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'data')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'private.py').write_bytes(b'data')
    try:
        (root / 'linked').symlink_to(outside, target_is_directory=True)
    except OSError:
        pass
    assert file_entries(root, include_images=True, omit_root_dirs=('versions',)) == {
        'chart.png': 4, 'main.py': 4, 'nested/versions/kept.py': 4,
    }
    assert file_entries(root, omit_root_dirs=('versions',)) == {
        'main.py': 4, 'nested/versions/kept.py': 4,
    }


def test_file_listing_keeps_workspace_first_and_reports_truncation(client):
    project = client.post('/api/projects', json={'name': 'large history', 'task': 'report', 'provider_id': 'fixture'}).json()
    root = Path(project['data']['root'])
    source = root / 'workspace/main.py'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('print("current source")', encoding='utf-8')
    history = root / 'runs/old/artifacts'
    history.mkdir(parents=True)
    deliverable = root / 'runs/old/artifacts/zz-delivery.svg'
    deliverable.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
    module.store.create('run', {
        'status': 'passed', 'delivery_check': {'outputs': [{
            'artifact': deliverable.relative_to(root).as_posix(), 'download': False,
        }]},
    }, project_id=project['id'])
    for index in range(3001):
        (history / f'{index:04}.txt').write_text('history', encoding='utf-8')
    quick = client.get(f'/api/projects/{project["id"]}/files?scope=workspace').raise_for_status()
    assert [item['path'] for item in quick.json()] == ['workspace/main.py']
    assert quick.headers['X-MAS-Files-Truncated'] == 'false'
    assert quick.headers['X-MAS-Workspace-Total'] == '1'
    response = client.get(f'/api/projects/{project["id"]}/files').raise_for_status()
    rows = response.json()
    assert len(rows) == 1000
    assert rows[0]['path'] == 'workspace/main.py' and rows[0]['editable']
    assert any(row['path'] == deliverable.relative_to(root).as_posix() for row in rows[:5])
    total = int(response.headers['X-MAS-Files-Total'])
    assert int(response.headers['X-MAS-Workspace-Total']) == 1
    assert total >= 3002
    assert response.headers['X-MAS-Files-Truncated'] == 'true'
    cursor = response.headers['X-MAS-Files-Next']
    found = client.get(f'/api/projects/{project["id"]}/files/search', params={
        'cursor': cursor, 'q': '3000.txt',
    }).raise_for_status().json()
    assert found['total'] == 1 and not found['truncated']
    assert found['items'][0]['path'] == 'runs/old/artifacts/3000.txt'
    assert client.get(f'/api/projects/{project["id"]}/files/search', params={
        'cursor': cursor, 'q': 'x',
    }).status_code == 422
    late = history / 'late.txt'
    late.write_text('created after the listing snapshot', encoding='utf-8')
    while cursor:
        page = client.get(f'/api/projects/{project["id"]}/files', params={'cursor': cursor}).raise_for_status()
        assert int(page.headers['X-MAS-Files-Total']) == total
        assert int(page.headers['X-MAS-Workspace-Total']) == 1
        rows.extend(page.json())
        cursor = page.headers.get('X-MAS-Files-Next', '')
    assert len(rows) == total == len({item['path'] for item in rows})
    assert late.relative_to(root).as_posix() not in {item['path'] for item in rows}
    assert int(client.get(f'/api/projects/{project["id"]}/files').headers['X-MAS-Files-Total']) == total + 1
    other = client.post('/api/projects', json={
        'name': 'other listing', 'task': 'Inspect another project listing', 'provider_id': 'fixture',
    }).raise_for_status().json()
    assert client.get(f'/api/projects/{other["id"]}/files', params={
        'cursor': response.headers['X-MAS-Files-Next'],
    }).status_code == 409
    assert client.get(f'/api/projects/{other["id"]}/files/search', params={
        'cursor': response.headers['X-MAS-Files-Next'], 'q': '3000.txt',
    }).status_code == 409


def test_archived_svg_can_be_previewed_without_changing_download(client):
    project = client.post('/api/projects', json={
        'name': 'svg archive', 'task': 'figure', 'provider_id': 'fixture',
    }).json()
    root = Path(project['data']['root'])
    run = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    relative = f'runs/{run["id"]}/artifacts/figure/attempt-1/outputs/results/curve.svg'
    target = root / relative
    target.parent.mkdir(parents=True)
    payload = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
    target.write_bytes(payload)
    url = f'/api/projects/{project["id"]}/delivery-file?path={relative}'
    preview = client.get(url + '&preview=true')
    assert preview.status_code == 200 and preview.content == payload
    assert preview.headers['content-type'].startswith('image/svg+xml')
    assert "sandbox" in preview.headers['content-security-policy']
    assert client.get(url + '&preview=false').headers['content-disposition'].startswith('attachment;')
    assert client.get(url.replace('.svg', '.txt') + '&preview=true').status_code == 404


def test_png_listing_preview_download_and_binary_edit_protection(client):
    project = client.post('/api/projects', json={
        'name': 'PNG preview', 'task': 'Show generated chart images.', 'provider_id': 'fixture',
    }).raise_for_status().json()
    root = Path(project['data']['root'])
    buffer = BytesIO()
    Image.new('RGB', (12, 12), '#2563eb').save(buffer, format='PNG')
    payload = buffer.getvalue()
    source = root / 'workspace/chart.png'
    source.write_bytes(payload)
    quick = client.get(f'/api/projects/{project["id"]}/files?scope=workspace').raise_for_status().json()
    entry = next(item for item in quick if item['path'] == 'workspace/chart.png')
    assert not entry['editable']
    asset = client.get(f'/api/projects/{project["id"]}/asset', params={'path': entry['path']}).raise_for_status()
    assert asset.headers['content-type'].startswith('image/png') and asset.content == payload
    metadata = client.get(f'/api/projects/{project["id"]}/file', params={'path': entry['path']}).raise_for_status().json()
    assert metadata['binary'] and not metadata['editable'] and metadata['content'] == ''
    assert client.put(f'/api/projects/{project["id"]}/file', json={
        'path': entry['path'], 'hash': metadata['hash'], 'content': 'overwrite',
    }).status_code == 403
    assert source.read_bytes() == payload
    run = module.store.create('run', {'status': 'passed'}, project_id=project['id'])
    relative = f'runs/{run["id"]}/artifacts/plot/attempt-1/outputs/chart.png'
    archived = root / relative
    archived.parent.mkdir(parents=True)
    archived.write_bytes(payload)
    preview = client.get(f'/api/projects/{project["id"]}/delivery-file',
                         params={'path': relative, 'preview': True}).raise_for_status()
    assert preview.headers['content-type'].startswith('image/png') and preview.content == payload
    download = client.get(f'/api/projects/{project["id"]}/delivery-file', params={'path': relative})
    assert download.headers['content-disposition'].startswith('attachment;')
    export = client.get(f'/api/projects/{project["id"]}/export').raise_for_status()
    with ZipFile(BytesIO(export.content)) as archive:
        assert archive.read('workspace/chart.png') == payload
