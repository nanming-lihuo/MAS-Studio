from pathlib import Path

from mas.store import Store
from mas.tracked_temp import tracked_temporary


def test_temporary_execution_directory_has_provenance_and_closes(tmp_path):
    store = Store(tmp_path / 'records.sqlite3')
    project = store.create('project', {'root': str(tmp_path)}, id='project')
    run = store.create('run', {'status': 'running'}, project_id=project['id'])
    run_root = tmp_path / 'runs' / run['id']
    run_root.mkdir(parents=True)
    with tracked_temporary(store, run['id'], project['id'], run_root, '.development-') as scratch:
        assert scratch.is_relative_to(run_root)
        (scratch / 'draft.txt').write_text('temporary')
        record = store.list('temporary_directory', project_id=project['id'])[0]
        assert record['data']['status'] == 'open'
        assert Path(record['data']['path']) == scratch
    assert not scratch.exists()
    assert store.get(record['id'])['data']['status'] == 'closed'
