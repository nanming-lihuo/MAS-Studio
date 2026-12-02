import asyncio
import json
from pathlib import Path

import pytest

from mas import artifact_reviews
from mas.artifact_loops import instance_id
from mas.config import DomainError
from mas.engine import Runner
from mas.graph import signature, validate
from mas.providers import ProviderFailure
from mas.store import Store
from test_core import build_runner
from test_artifact_reviews import graph


def loop_graph(maximum=4):
    value = graph()
    value['loops'] = [{'id': 'report_check', 'driver': 'draft', 'reviewers': ['verify'], 'max_rounds': maximum,
                       'exit_condition': 'all_reviewers_pass', 'carry': ['issues', 'decisions'], 'on_nonconvergence': 'needs_input'}]
    value['nodes'].append({'id': 'final', 'kind': 'report', 'title': '最终交接', 'role': '汇总定稿',
                           'agent_id': 'publisher', 'depends_on': ['verify'], 'mode': 'single'})
    return value


@pytest.mark.parametrize('mode,expected,last_round', [('converge', 'passed', 2), ('limit', 'needs_input', 2), ('repeat', 'needs_input', 3), ('interrupt', 'waiting_provider', 2), ('budget_extend', 'needs_input', 2), ('clarify', 'needs_input', 3)])
def test_document_loop_versions_downstream_gate_stop_and_durable_resume(tmp_path, monkeypatch, mode, expected, last_round):
    store = Store(tmp_path / 'db.sqlite3')
    runner = build_runner(store, tmp_path, Runner, profile='adaptive')
    value = loop_graph(2 if mode == 'limit' else 5)
    validate(value, 'adaptive')
    runner.update(graph=value, budget={**runner.data()['budget'], 'max_rounds': 2 if mode == 'budget_extend' else 5})
    runner.providers.save('fixture', {'base_url': 'https://example.com', 'protocol': 'responses', 'model': 'fixture', 'api_key': 'fixture'})
    calls, interrupted = [], False

    async def generate(*args, **kwargs):
        nonlocal interrupted
        state = store.get(args[6])['data']
        definition = state['definition']
        logical = definition.get('logical_stage_id') or state['stage_id']
        number = state['round']
        if logical == 'final':
            assert runner.latest()['draft']['data']['round'] == (3 if mode == 'budget_extend' else 4 if mode == 'clarify' else 2)
            assert runner.data()['loop_states']['report_check']['status'] == 'passed'
            result = {'files': {'docs/final.md': '核对后的定稿'}, 'summary': 'final'}
        elif logical == 'draft':
            text = 'unchanged report' if mode in {'repeat', 'clarify'} else f'report revision {number}'
            result = {'files': {'docs/report.md': text}, 'summary': text}
        elif mode == 'interrupt' and number == 2 and not interrupted:
            interrupted = True
            raise ProviderFailure('fixture interrupted', 502)
        elif not state.get('context_documents'):
            paths = [file['path'] for target in state['artifact_targets']['targets'] for file in target['files']]
            result = {'read': [{'ref': 'artifact:' + path} for path in paths]}
        else:
            passed = ((mode in {'converge', 'interrupt'} and number >= 2)
                      or (mode == 'budget_extend' and number >= 3)
                      or (mode == 'clarify' and runner.data().get('input_revision', 0) > 0))
            result = {'files': {}, 'summary': 'checked', 'verdict': 'pass' if passed else 'changes_requested',
                      'issues': [] if passed else [{'id': 'citation', 'severity': 'high', 'description': '缺少依据', 'file': 'docs/report.md'}]}
        calls.append(result)
        return {'text': json.dumps(result), 'call_id': 'fixture-' + str(len(calls))}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == expected, runner.data().get('message')
    state = runner.data()['loop_states']['report_check']
    assert state['round'] == last_round
    original = next(record for record in runner.records() if record['data']['stage_id'] == 'verify')
    if mode in {'interrupt', 'budget_extend', 'clarify'}:
        if mode == 'interrupt':
            pending = runner.latest()['verify']
            store.patch(pending['id'], {'status': 'pending', 'error': ''})
        elif mode == 'budget_extend':
            from mas.budgets import amend
            amend(store, runner.id, {'max_rounds': 5})
        else:
            runner.update(input_revision=1, instruction='已补充引用规则，请继续复核。')
        store.finish(runner.id, 'test-worker')
        store.queue_run_job(runner.id, {})
        assert store.claim('test-worker') == runner.id
        resumed = Runner(store, runner.id, 'test-worker')
        monkeypatch.setattr(resumed.providers, 'generate', generate)
        asyncio.run(resumed.run_job())
        assert resumed.data()['status'] == 'passed', resumed.data().get('message')
        runner = resumed
    if runner.data()['status'] == 'passed':
        final_round = 3 if mode == 'budget_extend' else 4 if mode == 'clarify' else 2
        assert runner.latest()['draft']['data']['round'] == final_round
        assert runner.latest()['verify']['data']['definition']['logical_stage_id'] == 'verify'
        with pytest.raises(DomainError, match='版本已变化'):
            artifact_reviews.verify_current(runner, original)
        reports = [record for record in runner.records() if record['data']['definition'].get('logical_stage_id', record['data']['stage_id']) == 'draft']
        assert len(reports) == final_round
        assert all((Path(runner.project['data']['root']) / record['data']['produced_artifacts'][0]).is_file() for record in reports)
        resources = runner.resources(runner.latest()['final'], runner.data())
        assert all('artifact:' + record['data']['produced_artifacts'][0] in resources.items for record in reports)
        assert runner.latest()['final']['data']['resolved_dependencies'][0]['node_id'] == runner.latest()['verify']['id']
    else:
        assert runner.latest()['final']['data']['status'] == 'pending'
        assert state['hard_stop']
        assert ('连续两轮' if mode == 'repeat' else '轮上限') in runner.data()['message']
        before = len(calls)
        asyncio.run(runner.run_job())
        assert len(calls) == before


@pytest.mark.parametrize('field,value', [('max_rounds', True), ('max_rounds', 21), ('max_tokens', -1), ('exit_condition', 'always_pass'), ('extra', 1)])
def test_invalid_loop_contract_is_not_silently_accepted(field, value):
    candidate = loop_graph()
    candidate['loops'][0][field] = value
    with pytest.raises(DomainError): validate(candidate, 'adaptive')


@pytest.mark.parametrize('field', ['logical_stage_id', 'loop_id'])
def test_runtime_alias_fields_cannot_be_injected_into_confirmed_graph(field):
    candidate = loop_graph()
    candidate['nodes'][0][field] = 'someone_else'
    with pytest.raises(DomainError, match='保留字段'): validate(candidate, 'adaptive')


def test_loop_signature_and_instance_identity_are_stable_and_bounded():
    candidate = loop_graph()
    original = signature({}, candidate)
    candidate['loops'][0]['max_rounds'] += 1
    assert signature({}, candidate) != original
    loop = candidate['loops'][0]
    assert instance_id(loop, 'draft', 1) == 'draft'
    assert len(instance_id(loop, 'a'*48, 20)) <= 48


def test_long_roles_and_preexisting_graph_nodes_cannot_collide_with_runtime_ids():
    candidate = loop_graph(2)
    first, second = 'same_long_review_prefix_alpha', 'same_long_review_prefix_beta'
    candidate['nodes'][1]['id'] = first
    candidate['nodes'][2]['depends_on'] = [first]
    candidate['nodes'].append({**candidate['nodes'][1], 'id': second, 'agent_id': 'another_auditor'})
    loop = candidate['loops'][0]
    loop['reviewers'] = [first, second]
    validate(candidate, 'adaptive')
    assert instance_id(loop, first, 2) != instance_id(loop, second, 2)
    candidate['nodes'].append({'id': instance_id(loop, 'draft', 2), 'kind': 'document', 'title': '冲突节点',
                               'role': 'not a runtime instance', 'agent_id': 'other', 'depends_on': [], 'mode': 'single'})
    with pytest.raises(DomainError, match='实例标识冲突'): validate(candidate, 'adaptive')


def test_loop_token_limit_stops_before_any_http_request(tmp_path, monkeypatch):
    import httpx
    store = Store(tmp_path / 'db.sqlite3')
    runner = build_runner(store, tmp_path, Runner, profile='adaptive')
    value = loop_graph()
    value['loops'][0]['max_tokens'] = 1
    runner.update(graph=value)
    runner.providers.save('fixture', {'base_url': 'https://example.com', 'protocol': 'responses', 'model': 'fixture', 'api_key': 'fixture'})
    async def forbidden(*args, **kwargs): raise AssertionError('HTTP must not start')
    monkeypatch.setattr(httpx.AsyncClient, 'send', forbidden)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'needs_input', runner.data().get('message')
    assert 'token 预算不足' in runner.data()['message']
    assert store.list('call', parent_id=runner.id) == []


def test_disjoint_loops_both_finish_before_the_shared_downstream(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db.sqlite3')
    runner = build_runner(store, tmp_path, Runner, profile='adaptive')
    value = loop_graph(2)
    value['nodes'] = value['nodes'][:2]
    for node in graph()['nodes']:
        node = {**node, 'id': node['id'] + '_b', 'agent_id': node['agent_id'] + '_b',
                'depends_on': [item + '_b' for item in node['depends_on']]}
        if node['kind'] == 'artifact_review': node['review_of'] = ['draft_b']
        value['nodes'].append(node)
    value['loops'].append({**value['loops'][0], 'id': 'second', 'driver': 'draft_b', 'reviewers': ['verify_b']})
    value['nodes'].append({'id': 'final', 'kind': 'report', 'title': '合并报告', 'role': '合并已核对结果',
                           'agent_id': 'publisher', 'depends_on': ['verify', 'verify_b'], 'mode': 'single'})
    validate(value, 'adaptive')
    runner.update(graph=value)
    runner.providers.save('fixture', {'base_url': 'https://example.com', 'protocol': 'responses', 'model': 'fixture', 'api_key': 'fixture'})
    sequence = 0
    async def generate(*args, **kwargs):
        nonlocal sequence
        sequence += 1
        state = store.get(args[6])['data']
        logical = state['definition'].get('logical_stage_id', state['stage_id'])
        if logical == 'final':
            assert all(item['status'] == 'passed' for item in runner.data()['loop_states'].values())
            result = {'files': {'docs/final.md': 'all checked'}, 'summary': 'merged'}
        elif state['definition']['kind'] == 'document':
            result = {'files': {f'docs/{logical}.md': f'{logical} revision {state["round"]}'}, 'summary': 'draft'}
        elif not state.get('context_documents'):
            path = state['artifact_targets']['targets'][0]['files'][0]['path']
            result = {'read': [{'ref': 'artifact:' + path}]}
        else:
            result = {'files': {}, 'verdict': 'pass' if state['round'] == 2 else 'changes_requested',
                      'issues': [] if state['round'] == 2 else [{'id': 'fix', 'description': 'revise'}], 'summary': 'checked'}
        return {'text': json.dumps(result), 'call_id': 'fixture-' + str(sequence)}
    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'passed', runner.data().get('message')
    assert {key: state['round'] for key, state in runner.data()['loop_states'].items()} == {'report_check': 2, 'second': 2}
