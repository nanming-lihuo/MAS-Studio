"""Ordinary engineering handoffs preserve instance identity across recovery."""

import asyncio
import json

from mas.engine import Runner
from mas.node_session import NodeSession
from mas.store import Store
from test_core import build_runner


def test_non_loop_handoff_binds_upstream_attempt_and_notifies_on_change(tmp_path, monkeypatch):
    store = Store(tmp_path / 'identity.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    runner.providers.save('fixture', {
        'base_url': 'https://example.com', 'protocol': 'responses',
        'model': 'fixture', 'api_key': 'fixture',
    })
    graph = runner.data()['graph']
    assert not graph.get('loops')
    upstream_definition = graph['nodes'][0]
    downstream_definition = next(
        item for item in graph['nodes'] if upstream_definition['id'] in item.get('depends_on', [])
    )
    upstream = runner.ensure_node(upstream_definition, 1)
    downstream = runner.ensure_node(downstream_definition, 1)
    store.patch(upstream['id'], {'summary': 'same conclusion', 'attempt': 1})
    bound = []
    original_bind = NodeSession.bind_context

    def capture(session, value):
        bound.append(value)
        return original_bind(session, value)

    async def generate(*args, **kwargs):
        sent = args[3] + json.dumps(kwargs.get('history', []), ensure_ascii=False)
        assert upstream['id'] in sent
        assert '可澄清的直接上游实例' in sent
        return {'text': '{"summary":"done"}', 'call_id': 'identity'}

    monkeypatch.setattr(NodeSession, 'bind_context', capture)
    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.model(downstream, 'system', 'task'))
    source = next(item for item in bound[-1]['upstream'] if item['source_node'] == upstream['id'])
    assert source['source_attempt'] == 1
    assert source['source_round'] == 1
    store.patch(upstream['id'], {'attempt': 2})
    asyncio.run(runner.model(store.get(downstream['id']), 'system', 'task'))
    source = next(item for item in bound[-1]['upstream'] if item['source_node'] == upstream['id'])
    assert source['source_attempt'] == 2
    updates = [m for m in NodeSession(store, downstream).messages() if m.get('kind') == 'context_update']
    assert updates
    assert '"source_attempt": 2' in updates[-1]['content']
    assert upstream['id'] in updates[-1]['content']
