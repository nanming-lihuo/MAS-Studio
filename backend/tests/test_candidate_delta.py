from mas.candidate_delta import describe, diff
from mas.files import snapshot
from mas.git_objects import OBJECT_STORE
from mas.security import digest


def test_frozen_delta_uses_content_not_size_and_does_not_expose_bodies(tmp_path):
    work = tmp_path / 'workspace'
    work.mkdir()
    (work / 'same.py').write_text('same', encoding='utf-8')
    (work / 'change.py').write_text('old', encoding='utf-8')
    (work / 'remove.py').write_text('gone', encoding='utf-8')
    before, after = tmp_path / 'before', tmp_path / 'after'
    repository = tmp_path / OBJECT_STORE
    snapshot(work, before, repository)
    (work / 'change.py').write_text('new', encoding='utf-8')
    (work / 'remove.py').unlink()
    (work / 'added.py').write_text('added', encoding='utf-8')
    snapshot(work, after, repository)
    result = describe(before, after, 'v1', 'v2')
    changes = {item['path']: item for item in result['changes']}
    assert result['unchanged_files'] == 1
    assert result['before_version'] == 'v1' and result['after_version'] == 'v2'
    assert {name: value['status'] for name, value in changes.items()} == {
        'added.py': 'added', 'change.py': 'modified', 'remove.py': 'removed',
    }
    assert changes['change.py']['before_sha256'] == digest(b'old')
    assert changes['change.py']['after_sha256'] == digest(b'new')
    assert changes['remove.py']['current_ref'] is None
    assert changes['added.py']['current_ref'] == 'candidate-file:added.py'
    assert all('text' not in change for change in changes.values())
    assert '-old' in diff(before, after, 'change.py') and '+new' in diff(before, after, 'change.py')
    assert '-gone' in diff(before, after, 'remove.py')


def test_legacy_materialized_snapshots_have_the_same_delta(tmp_path):
    before, after = tmp_path / 'before', tmp_path / 'after'
    before.mkdir()
    after.mkdir()
    (before / 'code.py').write_text('old', encoding='utf-8')
    (after / 'code.py').write_text('new', encoding='utf-8')
    result = describe(before, after, None, 'v2')
    assert result['changes'][0]['status'] == 'modified'
    assert result['changes'][0]['after_sha256'] == digest(b'new')
