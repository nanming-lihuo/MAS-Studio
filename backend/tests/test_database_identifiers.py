import pytest

from mas import database
from mas.config import DomainError
from mas.store import Store


@pytest.mark.parametrize('project,run', [('bad`schema', 'run'), ('a'*65, 'run'), ('project', 'bad-user')])
def test_database_identifiers_are_checked_before_any_admin_connection(tmp_path, monkeypatch, project, run):
    store = Store(tmp_path / 'db.sqlite3')
    database.initialize(store)
    store.patch('database_settings', {'enabled': True})
    def forbidden(*args, **kwargs): raise AssertionError('must not connect')
    monkeypatch.setattr(database, 'connect', forbidden)
    with pytest.raises(DomainError, match='标识不合法'): database.prepare(store, project, run)
    assert store.list('database_binding') == []
