from concurrent.futures import ThreadPoolExecutor
import asyncio
import json

import pytest

from mas.clarifications import request, validate_pending, dispatch
from mas.resources import Resources
from mas.engine import Runner
from mas.config import DomainError
from mas.providers import ProviderFailure
from mas.store import Store
from mas.upstream_error_audit import validate_result
from test_core import build_runner


def setup(tmp_path):
    store = Store(tmp_path / 'questions.sqlite3')
    runner = build_runner(store, tmp_path)
    definitions = runner.data()['graph']['nodes']
    source = runner.ensure_node(definitions[0], 1)
    dependent = next(d for d in definitions if definitions[0]['id'] in d.get('depends_on', []))
    node = runner.ensure_node(dependent, 1)
    store.patch(node['id'], {'status': 'running'})
    return store, runner, source, node


def test_upstream_error_blocks_delivery_even_after_reopen(tmp_path):
    store, runner, source, node = setup(tmp_path)
    report = request(store, runner.id, node['id'], source['id'], 'Is upstream correct?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered',
                'answer': {'status': 'upstream_error', 'answer': 'possible error',
                           'source_refs': ['session:source:1']}})
    assert asyncio.run(runner.deliver()) is False
    assert runner.data()['status'] == 'needs_input'
    assert report['id'] in runner.data()['message']
    reopened = Store(store.path)
    restored = Runner(reopened, runner.id, 'restored')
    assert restored.upstream_error_blocked()
    assert reopened.get(report['id'])['data']['status'] == 'answered'


def test_non_error_clarification_does_not_block(tmp_path):
    store, runner, source, node = setup(tmp_path)
    for status in ('answered', 'unknown'):
        item = request(store, runner.id, node['id'], source['id'], f'{status} question?', ['doc:a'])
        store.patch(item['id'], {'status': 'answered',
                    'answer': {'status': status, 'answer': 'response', 'source_refs': []}})
    assert not runner.upstream_error_blocked()


def test_stale_upstream_error_does_not_block_new_source_version(tmp_path):
    store, runner, source, node = setup(tmp_path)
    report = request(store, runner.id, node['id'], source['id'], 'Is upstream correct?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered',
                'answer': {'status': 'upstream_error', 'answer': 'old error',
                           'source_refs': ['session:source:1']}})
    assert runner.upstream_error_blocked()
    store.patch(source['id'], {'attempt': 2})
    assert not runner.upstream_error_blocked()
    assert store.get(report['id'])['data']['status'] == 'stale'


def test_upstream_error_independent_audit_can_clear_unfounded_report(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(runner.id, {'candidate_version': 'candidate-v1'})
    report = request(store, runner.id, node['id'], source['id'], 'Is this wrong?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered',
                'answer': {'status': 'upstream_error', 'answer': 'possibly wrong',
                           'source_refs': ['session:source:1']}})
    calls = []

    async def model(record, system, prompt):
        calls.append(record['id'])
        resources = runner.resources(record, runner.data())
        assert 'possibly wrong' in resources.items['evidence:clarification-report'][1]()
        store.patch(record['id'], {'context_documents': [
            {'ref': ref, 'characters': 50, 'candidate_version': runner.data()['candidate_version']} for ref in (
                'evidence:clarification-report', 'evidence:original-task',
                'evidence:runtime', 'candidate-file:solution.py')
        ]})
        return {'classification': 'no_error', 'reason': 'current candidate is correct',
                'counterexample': 'source claim contradicts solution.py',
                'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime', 'candidate-file:solution.py']}

    monkeypatch.setattr(runner, 'model', model)
    assert asyncio.run(runner.resolve_upstream_errors()) is False
    assert not runner.upstream_error_blocked()
    assert len(calls) == 1
    assert asyncio.run(runner.resolve_upstream_errors()) is False
    assert len(calls) == 1
    store.patch(runner.id, {'input_revision': 1})
    assert runner.upstream_error_blocked()


def test_confirmed_upstream_error_routes_to_bounded_repair(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(runner.id, {'candidate_version': 'candidate-v1'})
    report = request(store, runner.id, node['id'], source['id'], 'Is this wrong?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered',
                'answer': {'status': 'upstream_error', 'answer': 'wrong result',
                           'source_refs': ['session:source:1']}})
    called = []

    async def model(record, system, prompt):
        store.patch(record['id'], {'context_documents': [
            {'ref': ref, 'characters': 50, 'candidate_version': runner.data()['candidate_version']} for ref in (
                'evidence:clarification-report', 'evidence:original-task',
                'evidence:runtime', 'candidate-file:solution.py')
        ]})
        return {'classification': 'confirmed_error', 'reason': 'wrong formula',
                'counterexample': 'expected 2, got 3',
                'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime', 'candidate-file:solution.py']}

    async def repair():
        called.append(runner.data()['upstream_repair'])

    monkeypatch.setattr(runner, 'model', model)
    monkeypatch.setattr(runner, 'repair', repair)
    assert asyncio.run(runner.resolve_upstream_errors()) is True
    assert len(called) == 1
    assert called[0]['report_id'] == report['id'] and called[0]['round'] == 2
    assert runner.data()['status'] == 'running'
    store.patch(runner.id, {'input_revision': 1})
    asyncio.run(runner.run_job())
    assert len(called) == 1
    assert runner.data()['status'] == 'needs_input'
    assert runner.data().get('upstream_repair') is None


def test_upstream_error_audit_rejects_author_claim_without_current_evidence():
    value = {'classification': 'confirmed_error', 'reason': 'wrong formula',
             'counterexample': 'expected 2, got 3',
             'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                             'evidence:runtime']}
    with pytest.raises(DomainError, match='相关原件'):
        validate_result(value, set(value['source_refs']), set())


def test_uncertain_upstream_report_stays_unpublished(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(runner.id, {'candidate_version': 'candidate-v1'})
    report = request(store, runner.id, node['id'], source['id'], 'Is this wrong?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered', 'answer': {
        'status': 'upstream_error', 'answer': 'possibly wrong',
        'source_refs': ['session:source:1'],
    }})

    async def model(record, system, prompt):
        store.patch(record['id'], {'context_documents': [
            {'ref': ref, 'characters': 50} for ref in (
                'evidence:clarification-report', 'evidence:original-task', 'evidence:runtime')
        ]})
        return {'classification': 'uncertain', 'reason': 'original data absent',
                'counterexample': 'the original measurement is missing',
                'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime']}

    monkeypatch.setattr(runner, 'model', model)
    assert asyncio.run(runner.resolve_upstream_errors()) is True
    assert runner.data()['status'] == 'needs_input'
    assert runner.upstream_error_blocked()
    assert not runner.data().get('upstream_repair')


def test_confirmed_upstream_error_respects_total_round_budget(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(runner.id, {'candidate_version': 'candidate-v1',
                            'budget': {**runner.data()['budget'], 'max_rounds': 1}})
    report = request(store, runner.id, node['id'], source['id'], 'Is this wrong?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered', 'answer': {
        'status': 'upstream_error', 'answer': 'wrong', 'source_refs': ['session:source:1'],
    }})

    async def model(record, system, prompt):
        store.patch(record['id'], {'context_documents': [
            {'ref': ref, 'characters': 50, 'candidate_version': runner.data()['candidate_version']}
            for ref in ('evidence:clarification-report', 'evidence:original-task',
                        'evidence:runtime', 'candidate-file:solution.py')
        ]})
        return {'classification': 'confirmed_error', 'reason': 'wrong formula',
                'counterexample': 'expected 2, got 3',
                'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime', 'candidate-file:solution.py']}

    monkeypatch.setattr(runner, 'model', model)
    assert asyncio.run(runner.resolve_upstream_errors()) is True
    assert runner.data()['status'] == 'limit_reached'
    assert not runner.data().get('upstream_repair')


def test_new_upstream_audit_does_not_reuse_old_repair_round(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(runner.id, {'candidate_version': 'candidate-v1',
                            'budget': {**runner.data()['budget'], 'max_rounds': 3}})
    store.create('node', {'stage_id': 'replan_2', 'round': 2, 'status': 'completed',
                          'definition': {'id': 'replan_2', 'kind': 'report'},
                          'decision': {'action': 'repair_code', 'reason': 'old audit'}},
                 project_id=runner.project['id'], parent_id=runner.id)
    report = request(store, runner.id, node['id'], source['id'], 'New report?', ['doc:a'])
    store.patch(report['id'], {'status': 'answered', 'answer': {
        'status': 'upstream_error', 'answer': 'new issue', 'source_refs': ['session:source:1'],
    }})

    async def model(record, system, prompt):
        store.patch(record['id'], {'context_documents': [
            {'ref': ref, 'characters': 50, 'candidate_version': runner.data()['candidate_version']}
            for ref in ('evidence:clarification-report', 'evidence:original-task',
                        'evidence:runtime', 'candidate-file:solution.py')
        ]})
        return {'classification': 'confirmed_error', 'reason': 'new defect',
                'counterexample': 'current candidate fails new evidence',
                'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime', 'candidate-file:solution.py']}

    rounds = []

    async def repair():
        rounds.append(runner.data()['upstream_repair']['round'])

    monkeypatch.setattr(runner, 'model', model)
    monkeypatch.setattr(runner, 'repair', repair)
    assert asyncio.run(runner.resolve_upstream_errors()) is True
    assert rounds == [3]


def test_question_is_durable_idempotent_and_bound_to_attempt(tmp_path):
    store, runner, source, node = setup(tmp_path)
    args = (runner.id, node['id'], source['id'])
    first = request(store, *args, 'Which unit?', ['doc:requirements'])
    again = request(store, *args, '  WHICH   unit? ', ['doc:requirements'])
    assert again['id'] == first['id']
    reopened = Store(store.path)
    assert reopened.get(first['id'])['data']['target_id'] == source['id']
    reopened.close()
    store.patch(first['id'], {'status': 'answered'})
    store.patch(source['id'], {'attempt': 2})
    changed = request(store, *args, 'Which unit?', ['doc:requirements'])
    assert changed['id'] != first['id']
    assert changed['data']['source_attempt'] == 2


def test_concurrent_retries_create_one_question(tmp_path):
    store, runner, source, node = setup(tmp_path)
    def create(_):
        return request(store, runner.id, node['id'], source['id'], 'Meaning?', ['doc:requirements'])['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(create, range(8)))
    assert len(set(ids)) == 1


def test_unrelated_targets_pending_and_question_limit(tmp_path):
    store, runner, source, node = setup(tmp_path)
    args = (runner.id, node['id'], source['id'])
    with pytest.raises(DomainError, match='直接上游'):
        request(store, runner.id, node['id'], node['id'], 'Why?', ['doc:requirements'])
    first = request(store, *args, 'Question 0', ['doc:requirements'])
    with pytest.raises(DomainError, match='已有'):
        request(store, *args, 'Another', ['doc:requirements'])
    store.patch(first['id'], {'status': 'answered'})
    for number in (1, 2):
        item = request(store, *args, f'Question {number}', ['doc:requirements'])
        store.patch(item['id'], {'status': 'answered'})
    with pytest.raises(DomainError, match='上限'):
        request(store, *args, 'Fourth', ['doc:requirements'])
    assert request(store, *args, 'Question 0', ['doc:requirements'])['id'] == first['id']


def test_cancelled_run_cannot_accept_a_question(tmp_path):
    store, runner, source, node = setup(tmp_path)
    runner.update(status='cancelled')
    with pytest.raises(DomainError, match='运行状态'):
        request(store, runner.id, node['id'], source['id'], 'Why?', ['doc:requirements'])


@pytest.mark.parametrize('change', ['attempt', 'artifact_version', 'candidate_version', 'source_baseline_hash'])
def test_pending_question_is_invalidated_by_new_evidence_version(tmp_path, change):
    store, runner, source, node = setup(tmp_path)
    item = request(store, runner.id, node['id'], source['id'], 'Why?', ['doc:requirements'])
    assert validate_pending(store, item['id'])['data']['status'] == 'queued'
    identity = runner.id if change in {'candidate_version', 'source_baseline_hash'} else source['id']
    store.patch(identity, {change: 'new-version'})
    invalid = validate_pending(store, item['id'])
    assert invalid['data']['status'] == 'stale'
    assert invalid['data']['target_id'] == source['id']
    version = invalid['version']
    assert validate_pending(store, item['id'])['version'] == version
    assert store.get(node['id'])['data']['status'] == 'running'


def test_cancelled_run_cancels_pending_question_without_calling_upstream(tmp_path):
    store, runner, source, node = setup(tmp_path)
    item = request(store, runner.id, node['id'], source['id'], 'Why?', ['doc:requirements'])
    runner.update(status='cancelled')
    assert validate_pending(store, item['id'])['data']['status'] == 'cancelled'
    assert store.get(source['id'])['data'] == source['data']


def test_readonly_dispatch_reuses_answer_and_does_not_deadlock_one_slot(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    store.patch(source['id'], {'session_id': 'upstream-session', 'status': 'completed'})
    seq = store.event(runner.id, 'node.session_message', {
        'session_id': 'upstream-session', 'content': 'Distance is measured in metres.'
    }, source['id'])
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    calls = []

    async def generate(*args, **kwargs):
        calls.append((args, kwargs))
        return {'text': json.dumps({'status': 'answered', 'answer': 'Metres',
                                    'source_refs': [f'session:upstream-session:{seq}']}), 'call_id': 'answer-1'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    async def run():
        runner.model_slots = asyncio.Semaphore(1)
        arguments = {'target_id': source['id'], 'question': 'What unit?', 'evidence': ['doc:requirements']}
        first = await asyncio.wait_for(dispatch(runner, node, resources, arguments), 2)
        second = await dispatch(runner, node, resources, arguments)
        assert first == second
        assert first['answer'] == 'Metres'
    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0][0][5] == runner.id
    assert calls[0][0][6] == node['id']
    assert calls[0][1]['allow_fallback'] is False
    assert store.get(source['id'])['data']['status'] == 'completed'


def test_failed_dispatch_is_not_automatically_replayed(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    calls = []
    async def generate(*args, **kwargs):
        calls.append(True)
        raise RuntimeError('connection lost after send')
    monkeypatch.setattr(runner.providers, 'generate', generate)
    async def run():
        arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
        with pytest.raises(RuntimeError):
            await dispatch(runner, node, resources, arguments)
        result = await dispatch(runner, node, resources, arguments)
        assert 'unknown' in result['error']
    asyncio.run(run())
    assert len(calls) == 1


def test_preflight_budget_rejection_can_retry_without_unknown_call(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    store.patch(source['id'], {'session_id': 'source-session'})
    seq = store.event(runner.id, 'node.session_message',
                      {'session_id': 'source-session', 'content': 'metres'}, source['id'])
    calls = []

    async def generate(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise DomainError('已达到模型调用预算上限')
        return {'text': json.dumps({'status': 'answered', 'answer': 'metres',
                                    'source_refs': [f'session:source-session:{seq}']}),
                'call_id': 'valid-call'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
    first = asyncio.run(dispatch(runner, node, resources, arguments))
    record = store.list('clarification', parent_id=runner.id)[0]
    assert '尚未发出' in first['error']
    assert record['data']['status'] == 'queued'
    assert not record['data'].get('call_ids')
    assert runner.data().get('calls_reserved', 0) == 0
    second = asyncio.run(dispatch(runner, node, resources, arguments))
    assert second['answer'] == 'metres' and len(calls) == 2
    assert store.get(record['id'])['data']['status'] == 'answered'


def test_second_format_call_rejected_before_send_resumes_one_remaining_try(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    store.patch(source['id'], {'session_id': 'source-session'})
    seq = store.event(runner.id, 'node.session_message',
                      {'session_id': 'source-session', 'content': 'metres'}, source['id'])
    calls = []

    async def generate(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            return {'text': '{', 'call_id': 'invalid-call'}
        if len(calls) == 2:
            raise DomainError('剩余 token 预算不足以预留本次输入及输出')
        return {'text': json.dumps({'status': 'answered', 'answer': 'metres',
                                    'source_refs': [f'session:source-session:{seq}']}),
                'call_id': 'valid-call'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
    first = asyncio.run(dispatch(runner, node, resources, arguments))
    record = store.list('clarification', parent_id=runner.id)[0]
    assert '尚未发出' in first['error']
    assert record['data']['status'] == 'queued' and record['data']['call_ids'] == ['invalid-call']
    second = asyncio.run(dispatch(runner, node, resources, arguments))
    assert second['answer'] == 'metres' and len(calls) == 3
    assert store.get(record['id'])['data']['call_ids'] == ['invalid-call', 'valid-call']


def test_completed_invalid_answer_gets_one_bounded_format_retry(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    calls = []

    async def generate(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            return {'text': '{', 'call_id': 'invalid-call'}
        return {'text': json.dumps({'status': 'answered', 'answer': 'metres',
                                    'source_refs': ['session:source-session:1']}),
                'call_id': 'valid-call'}

    store.patch(source['id'], {'session_id': 'source-session'})
    store.event(runner.id, 'node.session_message',
                {'session_id': 'source-session', 'content': 'metres'}, source['id'])
    monkeypatch.setattr(runner.providers, 'generate', generate)
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
    result = asyncio.run(dispatch(runner, node, resources, arguments))
    saved = store.list('clarification', parent_id=runner.id)[0]['data']
    assert result['answer'] == 'metres'
    assert saved['status'] == 'answered' and saved['answer_attempts'] == 2
    assert saved['call_ids'] == ['invalid-call', 'valid-call']
    assert len(calls) == 2 and '上一答复已完整返回' in calls[1][2]


def test_two_invalid_answers_are_not_mislabeled_unknown_or_replayed(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')
    calls = []

    async def generate(*args, **kwargs):
        calls.append(True)
        return {'text': json.dumps({'status': 'upstream_error', 'answer': 'wrong',
                                    'source_refs': []}), 'call_id': f'invalid-{len(calls)}'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
    first = asyncio.run(dispatch(runner, node, resources, arguments))
    second = asyncio.run(dispatch(runner, node, resources, arguments))
    saved = store.list('clarification', parent_id=runner.id)[0]['data']
    assert first['error'] and second['error'] and len(calls) == 2
    assert saved['status'] == 'invalid_output' and saved['answer_attempts'] == 2
    assert saved['call_ids'] == ['invalid-1', 'invalid-2']
    assert not saved.get('answer')


def test_provider_uncertainty_retains_failed_call_identity(tmp_path, monkeypatch):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:requirements', 'Requirements', lambda: 'unit?')

    async def generate(*args, **kwargs):
        error = ProviderFailure('connection lost after send', 502)
        error.call_id = 'uncertain-call'
        raise error

    monkeypatch.setattr(runner.providers, 'generate', generate)
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:requirements']}
    with pytest.raises(ProviderFailure):
        asyncio.run(dispatch(runner, node, resources, arguments))
    saved = store.list('clarification', parent_id=runner.id)[0]['data']
    assert saved['status'] == 'unknown' and saved['call_id'] == 'uncertain-call'
    assert saved['call_ids'] == ['uncertain-call']


def test_resources_deliver_clarification_as_tool_result_then_continue():
    resources = Resources()
    seen = []
    replies = []
    async def call(prompt):
        seen.append(prompt)
        return ({'clarify': {'target_id': 'source', 'question': 'Unit?', 'evidence': ['doc:a']}}
                if len(seen) == 1 else {'summary': 'continued'})
    async def answer(arguments):
        replies.append(arguments)
        return {'status': 'answered', 'answer': 'metres'}
    result = asyncio.run(resources.complete(call, 'task', lambda *args: None,
                                           on_clarify=answer, rounds=2))
    assert result == {'summary': 'continued'}
    assert len(replies) == 1
    assert 'metres' in seen[1]


@pytest.mark.parametrize('kind', ['missing', 'self', 'bad_type', 'blank_question', 'bad_ref'])
def test_invalid_question_returns_tool_feedback_without_a_model_call(tmp_path, monkeypatch, kind):
    store, runner, source, node = setup(tmp_path)
    resources = Resources()
    resources.add('doc:a', 'A', lambda: 'content')
    arguments = {'target_id': source['id'], 'question': 'Unit?', 'evidence': ['doc:a']}
    if kind == 'missing':
        arguments['target_id'] = 'nonexistent'
    elif kind == 'self':
        arguments['target_id'] = node['id']
    elif kind == 'bad_type':
        arguments['target_id'] = []
    elif kind == 'blank_question':
        arguments['question'] = ' '
    else:
        arguments['evidence'] = ['doc:unavailable']
    async def forbidden(*args, **kwargs):
        raise AssertionError('invalid request must not contact a provider')
    monkeypatch.setattr(runner.providers, 'generate', forbidden)
    result = asyncio.run(dispatch(runner, node, resources, arguments))
    assert result['error']
    assert not store.list('clarification', parent_id=runner.id)
    assert store.get(node['id'])['data']['status'] == 'running'


def test_runner_routes_question_answer_and_continuation_through_durable_tool(tmp_path, monkeypatch):
    store = Store(tmp_path / 'runner-clarification.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    runner.providers.save('fixture', {'base_url': 'https://example.com', 'protocol': 'responses',
                                     'model': 'fixture', 'api_key': 'fixture'})
    definitions = runner.data()['graph']['nodes']
    source = runner.ensure_node(definitions[0], 1)
    store.patch(source['id'], {'session_id': 'source-session', 'status': 'completed'})
    seq = store.event(runner.id, 'node.session_message', {
        'session_id': 'source-session', 'content': 'The quantity is in metres.'
    }, source['id'])
    node = runner.ensure_node(next(d for d in definitions if definitions[0]['id'] in d.get('depends_on', [])), 1)
    store.patch(node['id'], {'status': 'running'})
    calls = []
    async def generate(*args, **kwargs):
        calls.append(args)
        if args[2].startswith('你是原上游的只读澄清分支'):
            value = {'status': 'answered', 'answer': 'metres', 'source_refs': [f'session:source-session:{seq}']}
        elif len(calls) == 1:
            value = {'clarify': {'target_id': source['id'], 'question': 'Unit?',
                                 'evidence': ['evidence:requirements']}}
        else:
            assert 'metres' in args[3]
            value = {'summary': 'continued after clarification'}
        return {'text': json.dumps(value), 'call_id': f'call-{len(calls)}'}
    monkeypatch.setattr(runner.providers, 'generate', generate)
    async def run():
        runner.model_slots = asyncio.Semaphore(1)
        return await asyncio.wait_for(runner.model(store.get(node['id']), 'system', 'task'), 5)
    value = asyncio.run(run())
    assert value['summary'] == 'continued after clarification'
    assert len(calls) == 3
    steps = store.get(node['id'])['data']['tool_steps']
    assert len(steps) == 1 and steps[0]['status'] == 'succeeded'
    assert steps[0]['effects'] == ['clarify']
    assert store.list('clarification', parent_id=runner.id)[0]['data']['status'] == 'answered'
    assert store.get(source['id'])['data']['status'] == 'completed'


@pytest.mark.parametrize('change', ['summary', 'session', 'message', 'documents', 'session_context'])
def test_source_evidence_change_invalidates_answer_even_without_attempt_change(tmp_path, change):
    store, runner, source, node = setup(tmp_path)
    session = store.create('node_session', {'context_sha256': 'old'}, parent_id=runner.id)
    store.patch(source['id'], {'session_id': session['id'], 'summary': 'old summary'})
    first = request(store, runner.id, node['id'], source['id'], 'Unit?', ['doc:a'])
    store.patch(first['id'], {'status': 'answered', 'answer': {'answer': 'old'}})
    if change == 'summary':
        store.patch(source['id'], {'summary': 'corrected summary'})
    elif change == 'session':
        store.patch(source['id'], {'session_id': 'another-session'})
    elif change == 'message':
        store.event(runner.id, 'node.session_message', {'session_id': session['id'], 'content': 'new evidence'}, source['id'])
    elif change == 'documents':
        store.patch(source['id'], {'context_documents': [{'ref': 'file:a', 'sha256': 'new'}]})
    else:
        store.patch(session['id'], {'context_sha256': 'new'})
    assert validate_pending(store, first['id'])['data']['status'] == 'stale'
    second = request(store, runner.id, node['id'], source['id'], 'Unit?', ['doc:a'])
    assert second['id'] != first['id']
    assert second['data']['status'] == 'queued'


def test_new_evidence_retires_pending_request_without_blocking_new_question(tmp_path):
    store, runner, source, node = setup(tmp_path)
    first = request(store, runner.id, node['id'], source['id'], 'Unit?', ['doc:a'])
    store.patch(source['id'], {'summary': 'new evidence'})
    second = request(store, runner.id, node['id'], source['id'], 'Unit?', ['doc:a'])
    assert second['id'] != first['id']
    assert store.get(first['id'])['data']['status'] == 'stale'
