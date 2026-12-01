import asyncio
import importlib.util
from pathlib import Path
import json

import pytest
from mas.store import Store


def script():
    path = Path(__file__).resolve().parents[2] / 'scripts/replay_metrics.py'
    spec = importlib.util.spec_from_file_location('replay_metrics_diagnostics', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fixed_replay_has_reproducible_counts_and_no_provider_calls():
    path = Path(__file__).resolve().parents[2] / "scripts/replay_metrics.py"
    spec = importlib.util.spec_from_file_location("replay_metrics", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    first, second = asyncio.run(module.replay()), asyncio.run(module.replay())
    assert first["stats"] == second["stats"]
    assert first["stats"]["calls"] == 3
    assert first["stats"]["read_requests"] == 2
    assert first["stats"]["body_reads"] == 1
    assert first["stats"]["cache_hits"] == 1
    assert first["wall_seconds"] >= 0 and second["wall_seconds"] >= 0
    assert first["token_source"] == "local_estimate_not_supplier_billing"


def test_saved_round_metrics_preserve_unknown_costs_unmapped_calls_and_read_domains(tmp_path, monkeypatch):
    store = Store(tmp_path / '# diagnostic.sqlite3')
    run = store.create('run', {})
    nodes = [store.create('node', {'round': number, 'stage_id': f'fix_{number}', 'status': 'completed',
                                  'tool_steps': [{}, {}], 'unused_body': 'PRIVATE_BODY_SENTINEL'}, parent_id=run['id'])
             for number in [2, 3]]
    store.create('call', {'node_id': nodes[0]['id'], 'usage_known': True, 'seconds': 2,
                         'usage': {'input_tokens': 20, 'output_tokens': 5, 'total_tokens': 25},
                         'prompt': 'PRIVATE_BODY_SENTINEL', 'output': 'PRIVATE_BODY_SENTINEL'}, parent_id=run['id'])
    store.create('call', {'node_id': nodes[1]['id'], 'usage_known': False, 'reservation_tokens': 40}, parent_id=run['id'])
    store.create('call', {'node_id': 'missing', 'usage_known': False}, parent_id=run['id'])
    for owner, ref in [(nodes[0]['id'], 'file:x.py'), (nodes[1]['id'], 'file:x.py'),
                       (nodes[1]['id'], 'file:x.py'), (nodes[1]['id'], 'doc:x.py'), ('missing', 'file:x.py')]:
        store.event(run['id'], 'node.resource_read', {'ref': ref, 'offset': 0, 'characters': 10}, node_id=owner)
    with store.connect() as db:
        before = db.execute('SELECT id,version,data FROM objects ORDER BY id').fetchall()
        event_count = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    module = script()
    original_loads = json.loads

    def checked_loads(text, *args, **kwargs):
        assert 'PRIVATE_BODY_SENTINEL' not in text, 'diagnostics loaded source or model bodies'
        return original_loads(text, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(module.json, 'loads', checked_loads)
        result = module.saved_run(store.path, run['id'])
    assert result['totals']['calls'] == 3
    assert result['totals']['actual_tokens'] == 25 and result['totals']['reserved_tokens'] == 40
    assert result['totals']['unknown_calls'] == 2 and result['totals']['missing_reservations'] == 1
    rounds = {row['round']: row for row in result['rounds']}
    assert set(rounds) == {2, 3, None}
    assert rounds[2]['input_tokens'] == 20 and rounds[3]['read_events'] == 3
    assert rounds[3]['cross_round_position_events'] == 2
    assert rounds[3]['repeated_position_events'] == 1  # doc:x.py is a different domain.
    assert rounds[None]['calls'] == 1 and rounds[None]['read_events'] == 1
    assert sum(row['calls'] for row in rounds.values()) == result['totals']['calls']
    assert sum(row['read_events'] for row in rounds.values()) == result['body_read_events'] == 5
    assert 'PRIVATE_BODY_SENTINEL' not in json.dumps(result)
    with store.connect() as db:
        assert [tuple(row) for row in db.execute('SELECT id,version,data FROM objects ORDER BY id')] == [tuple(row) for row in before]
        assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == event_count


def test_unknown_round_is_not_guessed_from_node_name_and_no_reads_are_invented(tmp_path):
    store = Store(tmp_path / 'legacy.sqlite3')
    run = store.create('run', {})
    store.create('node', {'stage_id': 'fix_3', 'status': 'completed'}, parent_id=run['id'])
    result = script().saved_run(store.path, run['id'])
    assert result['rounds'][0]['round'] is None
    assert result['rounds'][0]['calls'] == result['rounds'][0]['read_events'] == 0


def test_read_only_diagnostic_rejects_missing_run(tmp_path):
    store = Store(tmp_path / 'empty.sqlite3')
    with pytest.raises(ValueError, match='运行不存在'):
        script().saved_run(store.path, 'missing')


def test_accounting_disagreement_is_reported_without_changing_the_budget(tmp_path):
    store = Store(tmp_path / 'accounting.sqlite3')
    run = store.create('run', {'tokens_charged': 100, 'calls_reserved': 3})
    store.create('call', {'usage_known': True, 'usage': {'total_tokens': 25}}, parent_id=run['id'])
    result = script().saved_run(store.path, run['id'])
    assert result['accounting'] == {'stored_budget_tokens': 100, 'stored_calls_reserved': 3,
                                    'call_tokens_match': False, 'call_count_match': False}
    assert store.get(run['id']) == run
