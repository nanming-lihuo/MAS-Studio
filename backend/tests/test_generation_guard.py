import asyncio
import json

import pytest
from aiohttp import web

from mas.config import DomainError
from mas.execution_plan import overall_plan
from mas.generation_guard import repeated_closing_tail
from mas.providers import ProviderFailure, Providers
from mas.revision_text import append_feedback
from mas.run_config import ProjectInput
from mas.store import Store
from mas.resources import Resources


def test_original_requirement_is_preserved_or_revision_is_rejected():
    original = "ORIGINAL REQUIREMENT\n" + "a" * 29970
    with pytest.raises(DomainError, match="未截断原始需求"):
        append_feedback(original, "extra changes" * 10)
    assert append_feedback("original", "first").startswith("original\n")
    assert append_feedback(append_feedback("original", "first"), "second").startswith("original\n")
    assert ProjectInput(name="task", task="write a report").profile == "adaptive"


def test_plan_preserves_all_node_identities_and_shows_dependencies():
    nodes = [{"id": f"stage_{i}", "title": "title" * 50, "role": "role" * 1000, "depends_on": [f"stage_{i-1}"] if i else []} for i in range(32)]
    run = {"graph": {"nodes": nodes, "rationale": "actual plan", "feedback_loop": {"max_rounds": 3, "exit_condition": "verified"}}, "budget": {"max_rounds": 5}}
    text = overall_plan({"task": "full objective"}, run, nodes[10], 2)
    assert len(text) < 4096
    assert all(node["id"] in text for node in nodes)
    assert "上游：stage_9" in text and "下游：stage_11" in text
    assert "当前轮次：2/3" in text
    assert "full objective" in text and "actual plan" in text
    run["repair_delivery_until_round"] = 4
    assert "当前轮次：4/4" in overall_plan({"task": "full", "profile": "adaptive"}, run, nodes[10], 4)
    assert "当前轮次：2/5" in overall_plan({"task": "full", "profile": "patch"}, {**run, "repair_delivery_until_round": None}, nodes[10], 2)


def test_repetition_guard_rejects_closing_loop_but_keeps_normal_large_data():
    assert repeated_closing_tail('{"draft":' + "a" * 3000 + '"}' * 2048)
    assert not repeated_closing_tail(json.dumps({"values": [0] * 10000}))
    assert not repeated_closing_tail(json.dumps({"code": "print('hello')\n" * 1000}))
    assert not repeated_closing_tail('"}' * 100)


def test_initial_resource_index_exposes_documents_and_current_source_before_old_logs():
    resources = Resources()
    for i in range(100):
        resources.add(f'evidence:old-{i}', f'old-{i}.log', lambda: 'old')
    for ref in ['doc:course', 'file:experiment.py', 'manifest:candidate', 'evidence:runtime']:
        resources.add(ref, ref, lambda: 'body must not be in the index')
    index = resources.list()
    assert len(index) == 70
    assert all(ref in [item['ref'] for item in index] for ref in ['doc:course','file:experiment.py','manifest:candidate','evidence:runtime'])
    assert 'body must not be in the index' not in json.dumps(index)
    assert len(resources.list('old-', 70)) == 30


@pytest.mark.parametrize("protocol", ["responses", "chat", "gemini"])
def test_provider_stops_repetition_preserves_output_and_unknown_usage(tmp_path, protocol):
    async def scenario():
        output = '{"draft":{"new":"' + "a" * 3000 + '"}' * 2048
        requests = []

        async def handle(request):
            requests.append(await request.json())
            if protocol == "responses":
                value = {"type": "response.output_text.delta", "delta": output}
            elif protocol == "chat":
                value = {"choices": [{"delta": {"content": output}}]}
            else:
                value = {"candidates": [{"content": {"parts": [{"text": output}]}}]}
            return web.Response(text="data: " + json.dumps(value) + "\n\n", content_type="text/event-stream")

        app = web.Application()
        app.router.add_post('/{tail:.*}', handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / 'guard.sqlite3')
        providers = Providers(store)
        providers.save('fixture', {'name': 'fixture', 'base_url': f'http://127.0.0.1:{port}', 'protocol': protocol, 'model': 'fixture', 'api_key': 'fixture-secret', 'stream': True})
        run = store.create('run', {'budget': {'max_calls': 3, 'max_tokens': 100000}})
        try:
            with pytest.raises(ProviderFailure, match="重复生成"):
                await providers.generate('fixture', None, 'system', 'task', run_id=run['id'], allow_fallback=False)
            [call] = store.list('call', parent_id=run['id'])
            assert len(requests) == 1
            assert call['data']['output'] == output
            assert call['data']['status'] == 'failed'
            assert call['data']['usage_known'] is False
            assert call['data']['error_category'] == 'output_repetition'
            assert store.get(run['id'])['data']['tokens_charged'] == call['data']['reservation_tokens']
        finally:
            await server.cleanup()

    asyncio.run(scenario())
