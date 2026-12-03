import asyncio
import pytest

from mas import compaction
from mas.config import DomainError
from mas.engine import Runner
from mas.node_session import NodeSession
from mas.store import Store
from test_core import build_runner


def test_large_window_summarizes_old_history_and_keeps_recent_evidence(tmp_path):
    store = Store(tmp_path / 'rolling.sqlite3')
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    session = NodeSession(store, node)
    session.start('Original requirements must survive')
    session.append('user', 'User confirmed the mathematical definition', kind='human_reply')
    for index in range(15):
        session.append('assistant', f'analysis {index}: ' + 'a' * 1800, kind='response')
        session.append('user', f'evidence {index}: ' + 'b' * 1800, kind='tool_result')
    originals = session.messages()
    captured = []
    async def summarize(prefix, previous):
        captured.extend(prefix)
        return 'Verified old work; continue with recent evidence.'
    projected = asyncio.run(session.project(summarize, input_limit=1_000_000))
    assert captured and captured[-1]['role'] != 'assistant'
    body = '\n'.join(message['content'] for message in projected)
    assert 'Original requirements must survive' in body
    assert 'User confirmed the mathematical definition' in body
    assert 'Verified old work' in body
    assert 'evidence 14:' in body and 'analysis 12:' in body
    assert 'analysis 0:' not in body
    assert sum(len(message['content']) for message in projected) < sum(len(message['content']) for message in originals)
    assert session.messages() == originals
    events = store.events(runner.id, limit=1000)
    started = next(event['data'] for event in events if event['type'] == 'node.session_compaction_started')
    assert started['reason'] == 'rolling_history'
    assert started['input_limit'] == 1_000_000


def test_short_or_small_history_does_not_trigger_rolling_summary():
    small = [{'role': 'user', 'content': 'short'} for _ in range(30)]
    assert compaction.select_prefix('', small, 1_000_000) == []
    brief = [{'role': 'user', 'content': 'x' * 10000} for _ in range(4)]
    assert compaction.select_prefix('', brief, 1_000_000) == []


def test_repeated_rolling_compaction_naturally_renews_with_verified_handoff(tmp_path):
    store = Store(tmp_path / 'renewal.sqlite3')
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    session = NodeSession(store, node)
    session.start('Preserve the required CSV and plots')
    session.append('user', 'Confirmed seed 42', kind='human_reply')
    old_id = session.id
    summaries = []
    async def summarize(prefix, previous):
        summaries.append(prefix)
        return 'Verified progress; preserve required CSV and plots; seed 42.'
    for batch in range(3):
        for index in range(15):
            session.append('assistant', f'batch {batch} analysis {index}: ' + 'a' * 1800, kind='response')
            session.append('user', f'batch {batch} evidence {index}: ' + 'b' * 1800, kind='tool_result')
        asyncio.run(session.project(summarize, input_limit=1_000_000))
    assert len(summaries) == 3 and session.id != old_id
    assert store.get(session.id)['data']['previous_session_id'] == old_id
    restored = NodeSession(store, store.get(node['id']))
    projected = asyncio.run(restored.project(input_limit=1_000_000))
    body = '\n'.join(item['content'] for item in projected)
    assert 'Preserve the required CSV and plots' in body
    assert 'Confirmed seed 42' in body
    assert 'batch 2 evidence 14:' in body
    assert store.get(old_id, 'node_session')


def test_continuation_projection_cannot_bypass_input_budget(tmp_path, monkeypatch):
    store = Store(tmp_path / 'continuation.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    runner.providers.save('fixture', {
        'base_url': 'https://example.com', 'protocol': 'responses',
        'model': 'fixture', 'api_key': 'fixture',
    })
    runner.update(context_input_tokens=8192, budget={**runner.data()['budget'], 'output_tokens': 1024})
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    original = NodeSession.project
    calls = []
    async def project(session, summarize=None, input_limit=None):
        calls.append(input_limit)
        if len(calls) == 1:
            return [{'role': 'assistant', 'content': 'Continue after prior response'}]
        return await original(session, summarize, input_limit)
    async def generate(*args, **kwargs):
        pytest.fail('Oversized continuation must fail before a provider request')
    monkeypatch.setattr(NodeSession, 'project', project)
    monkeypatch.setattr(runner.providers, 'generate', generate)
    with pytest.raises(DomainError, match='超过输入预算'):
        asyncio.run(runner.model(node, 'system', 'x' * 30000))
    assert len(calls) == 2 and calls[0] == calls[1] and 1024 <= calls[0] <= 6656


def test_system_context_reduces_history_budget_without_dropping_rules(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / 'system-budget.sqlite3'), tmp_path, Runner)
    runner.update(context_input_tokens=16000)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    original = NodeSession.project
    limits, requests = [], []
    rules = '必须保留原始公式。' * 650

    async def project(session, summarize=None, input_limit=None):
        limits.append(input_limit)
        return await original(session, summarize, input_limit)

    async def generate(*args, **kwargs):
        requests.append((args[2], kwargs.get('history', []), args[3], kwargs['max_output']))
        return {'text': '{"summary":"done","files":{}}', 'call_id': 'system-budget'}

    monkeypatch.setattr(NodeSession, 'project', project)
    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.model(node, rules, '检查原要求'))
    [request] = requests
    assert rules in request[0]
    system_tokens = compaction.message_tokens({'role': 'system', 'content': request[0]})
    assert limits[0] + system_tokens + request[3] <= 16000


def test_system_plus_task_cannot_overflow_window_before_provider_request(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / 'system-task.sqlite3'), tmp_path, Runner)
    runner.update(context_input_tokens=16000)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)

    async def generate(*args, **kwargs):
        pytest.fail('The combined system/task window must be checked before contacting a provider')

    monkeypatch.setattr(runner.providers, 'generate', generate)
    with pytest.raises(DomainError, match='输入预算'):
        asyncio.run(runner.model(node, '约束。' * 3500, '任务。' * 1200))


def test_oversized_system_is_rejected_without_provider_request(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / 'oversized-system.sqlite3'), tmp_path, Runner)
    runner.update(context_input_tokens=8192)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)

    async def generate(*args, **kwargs):
        pytest.fail('An oversized static system context must not trigger a provider request')

    monkeypatch.setattr(runner.providers, 'generate', generate)
    with pytest.raises(DomainError, match='系统上下文'):
        asyncio.run(runner.model(node, '必须核对原要求。' * 2000, '执行任务'))


def test_request_estimate_counts_images_without_counting_base64_as_text():
    large = [{'role': 'user', 'content': 'evidence', 'images': [{'data': 'x' * 100000}]}]
    small = [{'role': 'user', 'content': 'evidence', 'images': [{'data': ''}]}]
    assert compaction.request_tokens('rules', large, 'continue') == compaction.request_tokens('rules', small, 'continue')
    without = [{'role': 'user', 'content': 'evidence'}]
    assert compaction.request_tokens('rules', small, 'continue') >= compaction.request_tokens('rules', without, 'continue') + 1600


def test_oversized_compaction_is_not_sent_and_original_history_survives(tmp_path, monkeypatch):
    store = Store(tmp_path / 'compaction-window.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    runner.update(context_input_tokens=8192)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    session = NodeSession(store, node)
    session.start('Original user requirement')
    session.append('user', '历史证据。' * 6000, kind='tool_result')
    originals = session.messages()

    async def project(current, summarize=None, input_limit=None):
        result = await summarize(originals[1:], '')
        assert result is None
        raise DomainError('会话超过输入预算，原件保留', 409)

    async def generate(*args, **kwargs):
        pytest.fail('An oversized summary request must not reach the provider')

    monkeypatch.setattr(NodeSession, 'project', project)
    monkeypatch.setattr(runner.providers, 'generate', generate)
    with pytest.raises(DomainError, match='输入预算'):
        asyncio.run(runner.model(node, 'rules', 'continue'))
    assert session.messages() == originals
    assert not store.get(node['id'])['data'].get('pending_context_compaction')
