from concurrent.futures import ThreadPoolExecutor

import pytest

from mas.loops import LoopBudgetExceeded
from mas.store import Store


def setup(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    loop = {'id': 'docs', 'driver': 'draft', 'reviewers': ['review'], 'max_rounds': 3, 'max_tokens': 100}
    run = store.create('run', {'graph': {'loops': [loop]}, 'budget': {'max_tokens': 1000, 'max_calls': 100}})
    node = store.create('node', {'stage_id': 'draft', 'definition': {'kind': 'document'}}, parent_id=run['id'])
    return store, run['id'], node['id']


def test_unknown_usage_stays_reserved_and_actual_usage_reconciles_without_reset(tmp_path):
    store, run, node = setup(tmp_path)
    store.reserve_call(run, 60, node_id=node)
    with pytest.raises(LoopBudgetExceeded): store.reserve_call(run, 50, node_id=node)
    assert store.get(run)['data']['calls_reserved'] == 1
    store.settle_tokens(run, 60, 60, node_id=node)
    assert store.get(run)['data']['loop_tokens']['docs'] == 60
    store.settle_tokens(run, 60, 10, node_id=node)
    assert store.get(run)['data']['loop_tokens']['docs'] == 10
    child = store.create('node', {'stage_id': 'child', 'definition': {'kind': 'document'}, 'member_of': node}, parent_id=run)
    store.reserve_call(run, 90, node_id=child['id'])
    assert store.get(run)['data']['loop_tokens']['docs'] == 100


def test_parallel_reservations_cannot_overrun_the_same_loop(tmp_path):
    store, run, node = setup(tmp_path)
    def reserve():
        try:
            store.reserve_call(run, 64, node_id=node)
            return True
        except LoopBudgetExceeded:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: reserve(), range(2))) == 1
    data = store.get(run)['data']
    assert data['tokens_charged'] == data['loop_tokens']['docs'] == 64
