"""Automatic Messages request sizing and the user-visible audit trail."""

import asyncio

from aiohttp import web
import pytest

from mas.compaction import request_tokens
from mas.config import CallTokenBudgetExceeded, DomainError
from mas.providers import Providers, anthropic_auto_output
from mas.runtime_model import amend
from mas.store import Store


@pytest.mark.parametrize("model,expected", [
    ("Xing4.1-Preview", 128000),
    ("Xing4.0-29B-A4B", 64000),
    ("TeleChat3-438B-A24B", 64000),
    ("some-other-model", 32768),
])
def test_teleai_automatic_request_respects_window_and_model(model, expected):
    p = {"model": model, "base_url": "https://api-maas.teleai.com.cn/v1"}
    assert anthropic_auto_output(p, 896000, 6000) == expected
    assert anthropic_auto_output(p, 16000, 12000) == 3744
    with pytest.raises(DomainError, match="上下文不足"):
        anthropic_auto_output(p, 16000, 15900)
    p["base_url"] = "https://api-maas.teleai.com.cn.example.org"
    assert anthropic_auto_output(p, 896000, 6000) == 32768


def test_automatic_limit_is_sent_recorded_and_reserved_consistently(tmp_path):
    async def scenario():
        received = []

        async def handle(request):
            received.append(await request.json())
            return web.json_response({
                "type": "message", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 92, "output_tokens": 8},
            })

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "automatic.sqlite3")
        providers = Providers(store)
        try:
            providers.save("fixture", {
                "name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
                "protocol": "anthropic", "model": "fixture", "stream": False,
                "api_key": "private-test-secret", "context_input_tokens": 16000,
            })
            run = store.create("run", {
                "status": "running",
                "budget": {"max_calls": 3, "max_tokens": 50000, "output_tokens": 64000},
            })
            rid = run["id"]
            history = [{"role": "user", "content": "hello"}]
            for window, expected in (
                (16000, 16000 - request_tokens("system", history, "task") - 256),
                (100000, 32768),
            ):
                amend(store, rid, "fixture", "fixture", "auto", False, window, 0)
                response = await providers.generate(
                    "fixture", "fixture", "system", "task", run_id=rid,
                    history=history, max_output=0,
                )
                call = store.get(response["call_id"])["data"]
                assert received[-1]["max_tokens"] == call["output_token_limit"] == expected
                assert call["requested_output_token_limit"] == 0
                assert call["reservation_tokens"] == expected + 128 + len("systemhellotask")
                events = [e for e in store.events(rid) if e["type"] in {"call.started", "call.completed"}]
                assert len(events) == 2 * len(received)
                assert all(e["data"]["reservation_tokens"] == call["reservation_tokens"] for e in events[-2:])
                assert events[-1]["data"]["protocol"] == "anthropic"
            store.patch(rid, {"tokens_charged": 46000})
            await providers.generate("fixture", "fixture", "system", "task", run_id=rid, max_output=0)
            assert received[-1]["max_tokens"] == 4000 - 128 - len("systemtask")
            assert store.get(rid)["data"]["tokens_charged"] == 46100
            store.patch(rid, {"tokens_charged": 49500})
            with pytest.raises(CallTokenBudgetExceeded):
                await providers.generate("fixture", "fixture", "system", "task", run_id=rid, max_output=0)
            assert len(received) == 3
        finally:
            await server.cleanup()
            store.close()

    asyncio.run(scenario())
