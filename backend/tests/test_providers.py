import asyncio
import json
from aiohttp import web
import pytest
from mas.store import Store
from mas.providers import Providers, ProviderFailure
from mas import database


def test_fresh_install_has_no_credentials(tmp_path):
    store = Store(tmp_path / "fresh.sqlite3")
    Providers(store).initialize()
    database.initialize(store)

    assert [(p["id"], p["data"]["secret"]) for p in store.list("provider")] == [
        ("gemini", "")
    ]
    settings = database.public_settings(store.get("database_settings"))["data"]
    assert not settings["enabled"] and not settings["has_password"]


def test_saved_credentials_are_encrypted_and_survive_startup(tmp_path):
    store = Store(tmp_path / "configured.sqlite3")
    registry = Providers(store)
    registry.initialize()
    database.initialize(store)
    key = "fixture-provider-token"
    password = "fixture-database-password"
    provider = registry.save(
        "custom",
        {
            "name": "Custom",
            "base_url": "https://example.com",
            "protocol": "chat",
            "api_key": key,
        },
    )["data"]
    db_settings = database.save(store, {"data": {"password": password}})["data"]
    assert provider["has_key"] and "secret" not in provider
    assert db_settings["has_password"] and "secret" not in db_settings

    reloaded = Store(store.path)
    Providers(reloaded).initialize()
    database.initialize(reloaded)
    assert key in Providers(reloaded).secrets()
    assert password in Providers(reloaded).secrets()
    assert key not in reloaded.get("custom")["data"]["secret"]
    assert password not in reloaded.get("database_settings")["data"]["secret"]


@pytest.mark.parametrize("protocol", ["chat", "responses", "gemini"])
@pytest.mark.parametrize("with_image", [False, True])
def test_protocol_streaming_ignores_hidden_reasoning_and_records_usage(
    tmp_path, protocol, with_image
):
    async def scenario():
        received = []

        async def handle(request):
            body = await request.json()
            received.append(body)
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            if protocol == "responses":
                messages = [
                    {
                        "type": "response.reasoning_text.delta",
                        "delta": "hidden reasoning",
                    },
                    {"type": "response.output_text.delta", "delta": '{"ok":true}'},
                    {
                        "type": "response.completed",
                        "response": {
                            "status": "completed",
                            "usage": {"total_tokens": 23},
                        },
                    },
                ]
            elif protocol == "gemini":
                messages = [
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {"text": "hidden reasoning", "thought": True},
                                        {"text": '{"ok":true}'},
                                    ]
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {"totalTokenCount": 23},
                    }
                ]
            else:
                messages = [
                    {"choices": [{"delta": {"reasoning_content": "hidden reasoning"}}]},
                    {
                        "choices": [
                            {
                                "delta": {"content": '{"ok":true}'},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"total_tokens": 23},
                    },
                ]
            for value in messages:
                await result.write(("data: " + json.dumps(value) + "\n\n").encode())
            if protocol != "gemini":
                await result.write(b"data: [DONE]\n\n")
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "provider.sqlite3")
        providers = Providers(store)
        providers.save(
            "fixture",
            {
                "name": "fixture",
                "base_url": f"http://127.0.0.1:{port}",
                "protocol": protocol,
                "model": "fixture-model",
                "api_key": "private-test-secret",
                "enabled": True,
                "stream": True,
            },
        )
        run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 50000}})
        from mas.providers import image_context

        token = image_context.set(
            [{"id": "fixture-image", "mime": "image/png", "data": "fixture-base64"}]
            if with_image
            else []
        )
        try:
            response = await providers.generate(
                "fixture",
                "fixture-model",
                "system instructions",
                "task",
                run_id=run["id"],
                max_output=512,
            )
            assert json.loads(response["text"]) == {"ok": True}
            call = store.get(response["call_id"])["data"]
            assert call["usage_known"] and "hidden reasoning" not in call["output"]
            assert store.get(run["id"])["data"]["tokens_charged"] == 23
            if protocol == "responses":
                assert (
                    received[0]["store"] is False
                    and "instructions" in received[0]
                    and isinstance(received[0]["input"], list)
                )
            if protocol == "gemini":
                assert "systemInstruction" in received[0]
            if with_image:
                if protocol == "responses":
                    assert (
                        received[0]["input"][0]["content"][1]["image_url"]
                        == "data:image/png;base64,fixture-base64"
                    )
                elif protocol == "gemini":
                    assert (
                        received[0]["contents"][0]["parts"][1]["inlineData"]["data"]
                        == "fixture-base64"
                    )
                else:
                    assert (
                        received[0]["messages"][1]["content"][1]["image_url"]["url"]
                        == "data:image/png;base64,fixture-base64"
                    )
                assert call["image_attachments"][0]["id"] == "fixture-image"
        finally:
            image_context.reset(token)
            await server.cleanup()

    asyncio.run(scenario())


def test_interrupted_provider_call_retains_visible_partial_output_and_reservation(
    tmp_path,
):
    async def scenario():
        ready = asyncio.Event()
        finish = asyncio.Event()

        async def handle(request):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(
                b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
            )
            ready.set()
            await finish.wait()
            return response

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "interrupt.sqlite3")
        providers = Providers(store)
        providers.save(
            "fixture",
            {
                "name": "fixture",
                "base_url": f"http://127.0.0.1:{port}",
                "protocol": "responses",
                "model": "fixture",
                "api_key": "private-test-secret",
                "enabled": True,
                "stream": True,
            },
        )
        run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 10000}})
        task = asyncio.create_task(
            providers.generate(
                "fixture", None, "sys", "task", run_id=run["id"], max_output=512
            )
        )
        try:
            await ready.wait()
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            call = store.list("call", parent_id=run["id"])[0]["data"]
            assert (
                call["status"] == "interrupted"
                and call["output"] == "partial"
                and not call["usage_known"]
            )
            assert store.get(run["id"])["data"]["tokens_charged"] >= 512
        finally:
            finish.set()
            await server.cleanup()

    asyncio.run(scenario())
