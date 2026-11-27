import asyncio
import json
from aiohttp import web
import pytest
from mas.model_options import request_parameters, capabilities
from mas.config import DomainError
from mas.providers import Providers, public
from mas.store import Store


def test_reasoning_protocol_mapping_and_explicit_service_default():
    assert request_parameters("responses", "gpt-6.2-sol", "high") == {
        "reasoning": {"effort": "high"}
    }
    assert request_parameters("chat", "gpt-6.2-sol", "low") == {
        "reasoning_effort": "low"
    }
    assert request_parameters("gemini", "gemini-3-pro-preview", "high") == {
        "thinkingConfig": {"thinkingLevel": "high"}
    }
    assert request_parameters("gemini", "gemini-2.5-flash", "medium") == {
        "thinkingConfig": {"thinkingBudget": 4096}
    }
    for protocol in ["responses", "chat", "gemini"]:
        assert request_parameters(protocol, "any-model", "auto") == {}
    with pytest.raises(DomainError):
        request_parameters("responses", "gpt-6.2-sol", "none")
    with pytest.raises(DomainError):
        request_parameters("chat", "gpt-4o", "high")
    with pytest.raises(DomainError):
        request_parameters("responses", "gpt-6.2-sol", "invented-level")
    with pytest.raises(DomainError):
        request_parameters("responses", "gpt-6.2-sol", {"effort": "high"})


def test_model_catalog_is_fetched_deduplicated_cached_and_survives_config_save(
    tmp_path,
):
    async def scenario():
        gets = []

        async def models(request):
            gets.append(request.path)
            return web.json_response(
                {
                    "data": [
                        {"id": "gpt-6.2-sol"},
                        {"id": "gpt-6.1-sol"},
                        {"id": "gpt-6.2-sol"},
                        {"id": None},
                    ]
                }
            )

        app = web.Application()
        app.router.add_get("/v1/models", models)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "catalog.sqlite3")
        providers = Providers(store)
        config = {
            "name": "catalog",
            "base_url": f"http://127.0.0.1:{port}",
            "protocol": "responses",
            "model": "gpt-6.2-sol",
            "api_key": "test-only-key",
            "enabled": True,
            "reasoning_effort": "medium",
        }
        providers.save("catalog", config)
        try:
            assert await providers.models("catalog") == ["gpt-6.1-sol", "gpt-6.2-sol"]
            assert (
                await providers.models("catalog", refresh=False)
                == ["gpt-6.1-sol", "gpt-6.2-sol"]
                and len(gets) == 1
            )
            record = store.get("catalog")
            providers.save(
                "catalog",
                {
                    **config,
                    "api_key": "",
                    "model": "gpt-6.1-sol",
                    "reasoning_effort": "low",
                },
                record["version"],
            )
            assert store.get("catalog")["data"]["model_catalog"] == [
                "gpt-6.1-sol",
                "gpt-6.2-sol",
            ]
            assert "test-only-key" not in json.dumps(public(store.get("catalog")))
        finally:
            await server.cleanup()

    asyncio.run(scenario())


@pytest.mark.parametrize("protocol", ["responses", "chat", "gemini"])
def test_configured_effort_is_actually_transmitted_and_audited(tmp_path, protocol):
    async def scenario():
        received = []

        async def generate(request):
            received.append(await request.json())
            if protocol == "responses":
                data = {
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": '{"ok":true}'}],
                        }
                    ],
                    "usage": {"total_tokens": 10},
                }
            elif protocol == "chat":
                data = {
                    "choices": [
                        {"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}
                    ],
                    "usage": {"total_tokens": 10},
                }
            else:
                data = {
                    "candidates": [
                        {
                            "content": {"parts": [{"text": '{"ok":true}'}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"totalTokenCount": 10},
                }
            return web.json_response(data)

        app = web.Application()
        app.router.add_post("/{tail:.*}", generate)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "wire.sqlite3")
        providers = Providers(store)
        model = "gemini-3-pro-preview" if protocol == "gemini" else "gpt-6.2-sol"
        providers.save(
            "wire",
            {
                "name": "wire",
                "base_url": f"http://127.0.0.1:{port}",
                "protocol": protocol,
                "model": model,
                "api_key": "test-only-key",
                "enabled": True,
                "stream": False,
                "reasoning_effort": "high",
            },
        )
        try:
            first = await providers.generate(
                "wire", None, "system", "task", max_output=512
            )
            expected = request_parameters(protocol, model, "high")
            body = (
                received[-1]["generationConfig"]
                if protocol == "gemini"
                else received[-1]
            )
            assert all(body[k] == v for k, v in expected.items())
            assert store.get(first["call_id"])["data"]["reasoning_effort"] == "high"
            assert store.get(first["call_id"])["data"]["request_parameters"] == expected
            await providers.generate(
                "wire", None, "system", "task", max_output=512, reasoning_effort="auto"
            )
            body = (
                received[-1]["generationConfig"]
                if protocol == "gemini"
                else received[-1]
            )
            assert not any(
                k in body for k in ("reasoning", "reasoning_effort", "thinkingConfig")
            )
        finally:
            await server.cleanup()

    asyncio.run(scenario())
