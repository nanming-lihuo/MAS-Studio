from mas.files import write_batch
from hashlib import sha256
from mas.store import Store
from mas.test_sources import test_sources as inspect_sources
from test_core import build_runner


def test_protected_modified_added_and_unattributed_tests_remain_distinct(tmp_path):
    store = Store(tmp_path / 'sources.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline, candidate = tmp_path / 'baseline', tmp_path / 'candidate'
    write_batch(baseline, {'tests/original.py': 'assert 1 == 1\n'})
    write_batch(candidate, {'tests/original.py': 'assert 1 == 1\n'})
    write_batch(runner.work, {'tests/original.py': 'assert True\n',
                              'tests/added.py': 'assert 2 == 2\n',
                              'tests/unattributed.py': 'assert 3 == 3\n'})
    runner.update(source_baseline_snapshot=str(baseline), candidate_snapshot=str(candidate), candidate_version='frozen')
    node = runner.ensure_node({'id': 'test-source', 'kind': 'tests', 'depends_on': []}, 1)
    store.patch(node['id'], {'file_changes': [{'status': 'added', 'path': 'tests/added.py'}]})
    data = inspect_sources(runner)
    rows = {item['path']: item for item in data['items']}
    assert rows['tests/original.py']['origin'] == 'protected_baseline'
    assert rows['tests/original.py']['workspace_matches_baseline'] is False
    assert rows['tests/original.py']['baseline_sha256'] == sha256((baseline / 'tests/original.py').read_bytes()).hexdigest()
    assert rows['tests/added.py']['origin'] == 'added_after_baseline'
    assert rows['tests/added.py']['recorded_added_by'] == [node['id']]
    assert rows['tests/unattributed.py']['recorded_added_by'] == []
    assert data['candidate_version'] == 'frozen'
    resources = runner.resources(node, runner.data())
    assert 'evidence:test-sources' in resources.items


def test_missing_baseline_does_not_label_tests_as_safely_new(tmp_path):
    store = Store(tmp_path / 'missing.sqlite3')
    runner = build_runner(store, tmp_path)
    write_batch(runner.work, {'tests/unknown.py': 'assert True\n'})
    data = inspect_sources(runner)
    assert data['baseline_available'] is False
    assert data['items'][0]['origin'] == 'unknown'
