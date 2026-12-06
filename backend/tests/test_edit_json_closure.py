import json
import asyncio

import pytest

from mas.config import DomainError
from mas.providers import json_output
from mas.engine import Runner
from mas.store import Store
from test_core import build_runner


def test_complete_edit_body_can_recover_only_missing_outer_brace():
    value = {'draft': {'action': 'edit', 'replace': [
        {'path': 'run.py', 'old': '', 'new': 'print("}")\n# 中文 { }\\n'},
    ]}}
    raw = json.dumps(value, ensure_ascii=False)[:-1]
    recorded = []
    assert json_output(raw, on_missing_edit_outer_brace=lambda: recorded.append(True)) == value
    assert recorded == [True]
    with pytest.raises(DomainError):
        json_output(raw)
    assert json_output(json.dumps(value), on_missing_edit_outer_brace=pytest.fail) == value


@pytest.mark.parametrize('raw', [
    '{"draft":{"action":"edit"}',
    '{"draft":{"action":"edit","replace":[{"path":"a","old":"","new":"unfinished',
    '{"draft":{"action":"edit","replace":[{"path":"a","old":"","new":"b"}',
    '{"draft":{"action":"edit","replace":[{"path":"a","old":"","new":"b"}]',
    '{"draft":{"action":"check"}',
    '{"status":"needs_input","decision_request":{}',
    '{"draft":{"action":"edit","replace":[],"permission":true}',
    '{"draft":{"action":"edit","replace":[]}} {}',
])
def test_other_incomplete_or_combined_actions_remain_errors(raw):
    with pytest.raises(DomainError):
        json_output(raw, on_missing_edit_outer_brace=pytest.fail)


@pytest.mark.parametrize('raw', [
    '{"draft":{"action":"edit","replace":[{"path":"a","path":"b","old":"x","new":"y"}]}',
    '{"draft":{"action":"edit","replace":[{"path":"a","old":"x","new":"y"}],"other":1}',
    '{"draft":{"action":"edit","replace":[{"path":"a","old":"x","new":"y"}]} {}',
])
def test_strict_node_never_repairs_ambiguous_edit(raw):
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True, on_missing_edit_outer_brace=pytest.fail)


def test_node_records_repair_and_applies_original_replacement_once(tmp_path, monkeypatch):
    store = Store(tmp_path / 'closure.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()['graph']['nodes'] if n['kind'] == 'implementation')
    node = runner.new_node(definition)
    responses = [
        json.dumps({'draft': {'action': 'edit', 'files': {'service.py': 'VALUE = 1\n'}}}),
        json.dumps({'draft': {'action': 'edit', 'replace': [
            {'path': 'service.py', 'old': 'VALUE = 1', 'new': 'VALUE = 2'},
        ]}})[:-1],
        json.dumps({'use_checkpoint': True, 'files': {}, 'summary': 'done'}),
    ]
    count = 0

    async def generate(*args, **kwargs):
        nonlocal count
        text = responses[count]
        count += 1
        return {'text': text, 'call_id': f'closure-{count}'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.stage(node))
    result = store.get(node['id'])['data']
    assert result['status'] == 'completed', result.get('error')
    assert count == 3
    assert len(result['tool_steps']) == 2
    assert (runner.work / 'service.py').read_text(encoding='utf-8') == 'VALUE = 2\n'
    repairs = [event for event in store.events(runner.id) if event['type'] == 'output.format_repaired']
    assert len(repairs) == 1
    assert repairs[0]['data']['call_id'] == 'closure-2'
