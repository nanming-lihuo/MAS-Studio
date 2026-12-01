import pytest

from mas.config import DomainError
from mas.store import Store


def test_keyset_pages_keep_ties_scoped_and_survive_deletion_and_newer_inserts(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    for i in range(205): store.create('node', {'i': i}, project_id='p', parent_id='run', id=f'n{i:04}')
    with store.connect() as db:
        db.execute("UPDATE objects SET created_at='same' WHERE kind='node'")
    first = store.page('node', project_id='p', parent_id='run', limit=100)
    assert first['has_more'] and len(first['items']) == 100
    cursor = first['next_cursor']
    with store.connect() as db: db.execute('DELETE FROM objects WHERE id=?', (first['items'][-1]['id'],))
    store.create('node', {'newer': True}, project_id='p', parent_id='run', id='newer')
    with store.connect() as db: db.execute("UPDATE objects SET created_at='z-new' WHERE id='newer'")
    second = store.page('node', project_id='p', parent_id='run', limit=100, cursor=cursor)
    last = store.page('node', project_id='p', parent_id='run', limit=100, cursor=second['next_cursor'])
    items = first['items'] + second['items'] + last['items']
    assert len(items) == len({item['id'] for item in items}) == 205
    assert not last['has_more'] and last['next_cursor'] is None
    assert 'newer' not in {item['id'] for item in items}
    with pytest.raises(DomainError, match='查询范围'): store.page('node', parent_id='another', cursor=cursor)
    assert len(list(store.iter_all('node', page_size=31))) == 205


@pytest.mark.parametrize('cursor', ['bad', 'W10', False, 7])
def test_invalid_cursors_are_explicit_errors(tmp_path, cursor):
    store = Store(tmp_path / 'db.sqlite3')
    with pytest.raises(DomainError, match='游标'): store.page('node', cursor=cursor)
