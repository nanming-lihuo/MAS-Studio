from pathlib import Path
import pytest

from mas import api as module
from mas import temporary_retention
from test_api import client


def _orphan(client):
    project = client.post('/api/projects', json={
        'name': 'orphan cleanup', 'task': 'Safely review tracked temporary workspaces.',
        'provider_id': 'fixture',
    }).raise_for_status().json()
    root = Path(project['data']['root'])
    run = module.store.create('run', {'status': 'failed'}, project_id=project['id'])
    scratch = root / 'runs' / run['id'] / '.development-fixture'
    scratch.mkdir(parents=True)
    file = scratch / 'draft.py'
    file.write_text('print(1)')
    record = module.store.create('temporary_directory', {
        'path': str(scratch), 'purpose': '.development-', 'status': 'open',
        'run_id': run['id'],
    }, project_id=project['id'], parent_id=run['id'])
    return project, scratch, file, record


def test_tracked_orphan_requires_fresh_preview_and_records_deletion(client):
    project, scratch, file, record = _orphan(client)
    url = f'/api/projects/{project["id"]}'
    old = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    assert old['directory_count'] == 1 and old['file_count'] == 1
    file.write_text('changed')
    assert client.post(url + '/temporary-cleanup', json={'token': old['token']}).status_code == 409
    current = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    receipt = client.post(url + '/temporary-cleanup', json={'token': current['token']}).raise_for_status().json()
    assert receipt['removed_directories'] == 1 and not scratch.exists()
    assert module.store.get(record['id'])['data']['status'] == 'cleaned'


def test_referenced_or_active_temporary_directory_is_preserved(client):
    project, scratch, _, record = _orphan(client)
    url = f'/api/projects/{project["id"]}/temporary-cleanup-preview'
    module.store.create('note', {'evidence': scratch.name}, project_id=project['id'])
    preview = client.get(url).raise_for_status().json()
    assert preview['directory_count'] == 0 and preview['skipped']
    assert scratch.exists()
    module.store.patch(record['parent_id'], {'status': 'running'})
    assert client.get(url).status_code == 409


def test_outside_target_and_partial_delete_failure_preserve_directory(client, tmp_path, monkeypatch):
    project, scratch, _, record = _orphan(client)
    url = f'/api/projects/{project["id"]}'
    outside = tmp_path / 'outside'
    outside.mkdir()
    module.store.patch(record['id'], {'path': str(outside)})
    blocked = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    assert blocked['directory_count'] == 0 and blocked['skipped']
    assert outside.exists() and scratch.exists()
    module.store.patch(record['id'], {'path': str(scratch)})
    current = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    original_unlink = Path.unlink
    def fail(path, *args, **kwargs):
        if path.parent == scratch:
            raise OSError('file in use')
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail)
    receipt = client.post(url + '/temporary-cleanup', json={'token': current['token']}).raise_for_status().json()
    assert receipt['removed_directories'] == 0 and len(receipt['failures']) == 1
    assert scratch.exists() and module.store.get(record['id'])['data']['status'] == 'open'


def test_new_reference_invalidates_existing_preview(client):
    project, scratch, _, _ = _orphan(client)
    url = f'/api/projects/{project["id"]}'
    preview = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    module.store.create('note', {'evidence': scratch.name}, project_id=project['id'])
    assert client.post(url + '/temporary-cleanup', json={'token': preview['token']}).status_code == 409
    assert scratch.exists()


def test_link_inside_orphan_is_never_deleted(client, tmp_path):
    project, scratch, _, _ = _orphan(client)
    outside = tmp_path / 'outside'
    outside.mkdir()
    try:
        (scratch / 'link').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('This Windows installation cannot create test symlinks')
    preview = client.get(f'/api/projects/{project["id"]}/temporary-cleanup-preview').raise_for_status().json()
    assert preview['directory_count'] == 0 and preview['skipped']
    assert outside.exists() and scratch.exists()


def test_new_file_after_final_scan_survives_cleanup(client, monkeypatch):
    project, scratch, _, _ = _orphan(client)
    url = f'/api/projects/{project["id"]}'
    preview = client.get(url + '/temporary-cleanup-preview').raise_for_status().json()
    original = temporary_retention._contents
    calls = []
    def changed(path):
        result = original(path)
        calls.append(path)
        if len(calls) == 2:
            (path / 'new-evidence.txt').write_text('must survive')
        return result
    monkeypatch.setattr(temporary_retention, '_contents', changed)
    receipt = client.post(url + '/temporary-cleanup', json={'token': preview['token']}).raise_for_status().json()
    assert receipt['removed_directories'] == 0 and receipt['failures']
    assert (scratch / 'new-evidence.txt').read_text() == 'must survive'
