"""A rejected 4xx request never produced billable usage; release its reservation.

Uncertain outcomes (5xx, timeouts, partial streams, cancellations) must still
keep the conservative reservation so a run cannot silently overspend.
"""

import asyncio

from aiohttp import web
import pytest

from mas.providers import Providers, ProviderFailure, ProviderOutcomeUnknown
from mas.store import Store


def _register(providers, provider_id, port):
    providers.save(
        provider_id,
        {
            "name": provider_id,
            "base_url": f"http://127.0.0.1:{port}",
            "protocol": "chat",
            "model": "fixture-model",
            "api_key": "fixture-secret",
            "enabled": True,
            "stream": True,
        },
    )


def _server(handler):
    app = web.Application()
    app.router.add_post("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    return runner


@pytest.mark.parametrize("status", [400, 404, 429])
def test_explicit_rejection_releases_reservation(tmp_path, status):
    async def scenario():
        async def handle(request):
            return web.Response(status=status, text="rejected upstream")

        runner = _server(handle)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / f"rejected-{status}.sqlite3")
            providers = Providers(store)
            _register(providers, "primary", port)
            run = store.create(
                "run", {"budget": {"max_calls": 5, "max_tokens": 30000}}
            )
            with pytest.raises(ProviderFailure) as raised:
                await providers.generate(
                    "primary", None, "system", "task",
                    run_id=run["id"], max_output=512, allow_fallback=False,
                )
            call = store.get(raised.value.call_id, "call")["data"]
            assert call["status"] == "failed"
            assert call["error"] == f"模型服务 HTTP {status}"
            assert call["output"] == ""
            # A rejection processed nothing: zero usage is known, not unknown.
            assert call["usage_known"] is True
            assert call["usage"] == {}
            assert call["reservation_released"] == call["reservation_tokens"] > 0
            usage = store.get(run["id"])["data"]
            assert usage["calls_reserved"] >= 1
            assert usage["tokens_charged"] == 0
            released = [
                e for e in store.events(run["id"])
                if e["type"] == "call.budget_released"
            ]
            assert released
            # The live feed needs a terminal record per call; without it a
            # failed call would hang as "调用模型" with no duration pair.
            # A rejected call may sit at the head of a retry chain, so match
            # by call_id rather than by position.
            failed_events = {
                e["data"]["call_id"]
                for e in store.events(run["id"])
                if e["type"] == "call.failed"
            }
            assert raised.value.call_id in failed_events
            match = next(
                e for e in store.events(run["id"])
                if e["type"] == "call.failed"
                and e["data"]["call_id"] == raised.value.call_id
            )
            assert match["data"]["error"] == f"模型服务 HTTP {status}"
        finally:
            await runner.cleanup()

    asyncio.run(scenario())


def test_server_error_keeps_conservative_reservation(tmp_path):
    async def scenario():
        async def handle(request):
            return web.Response(status=500, text="upstream failure")

        runner = _server(handle)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / "server-error.sqlite3")
            providers = Providers(store)
            _register(providers, "primary", port)
            run = store.create(
                "run", {"budget": {"max_calls": 3, "max_tokens": 30000}}
            )
            with pytest.raises(ProviderOutcomeUnknown) as raised:
                await providers.generate(
                    "primary", None, "system", "task",
                    run_id=run["id"], max_output=512, allow_fallback=False,
                )
            call = store.get(raised.value.call_id, "call")["data"]
            assert "reservation_released" not in call
            assert store.get(run["id"])["data"]["tokens_charged"] == (
                call["reservation_tokens"]
            ) > 0
            assert not [
                e for e in store.events(run["id"])
                if e["type"] == "call.budget_released"
            ]
        finally:
            await runner.cleanup()

    asyncio.run(scenario())


def test_partial_stream_keeps_conservative_reservation(tmp_path):
    async def scenario():
        async def handle(request):
            return web.Response(
                text='data: {"choices":[{"delta":{"content":"part"}}]}\n\n',
                content_type="text/event-stream",
            )

        runner = _server(handle)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / "partial-stream.sqlite3")
            providers = Providers(store)
            _register(providers, "primary", port)
            run = store.create(
                "run", {"budget": {"max_calls": 3, "max_tokens": 30000}}
            )
            with pytest.raises(ProviderOutcomeUnknown) as raised:
                await providers.generate(
                    "primary", None, "system", "task",
                    run_id=run["id"], max_output=512, allow_fallback=False,
                )
            call = store.get(raised.value.call_id, "call")["data"]
            assert call["output"] == "part"
            assert "reservation_released" not in call
            assert store.get(run["id"])["data"]["tokens_charged"] == (
                call["reservation_tokens"]
            ) > 0
        finally:
            await runner.cleanup()

    asyncio.run(scenario())


def test_rejection_without_run_does_not_touch_budget(tmp_path):
    """Connection tests have no run_id; releasing must be a no-op, not an error."""
    async def scenario():
        async def handle(request):
            return web.Response(status=429, text="rate limited")

        runner = _server(handle)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / "no-run.sqlite3")
            providers = Providers(store)
            _register(providers, "primary", port)
            with pytest.raises(ProviderFailure) as raised:
                await providers.generate(
                    "primary", None, "system", "task",
                    max_output=128, allow_fallback=False,
                )
            call = store.get(raised.value.call_id, "call")["data"]
            assert call["status"] == "failed"
            assert "reservation_released" not in call
        finally:
            await runner.cleanup()

    asyncio.run(scenario())
