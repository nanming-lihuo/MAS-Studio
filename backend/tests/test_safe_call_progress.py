"""A localhost fake provider exercises call progress without revealing raw output."""
import asyncio
import json

from aiohttp import web
import pytest

from mas.providers import Providers
from mas.store import Store


@pytest.mark.parametrize("wire_streaming", [True, False])
def test_call_progress_counts_frames_without_exposing_payload(tmp_path, wire_streaming):
    async def scenario():
        text = '{"summary":"private-raw-structured-output"}'
        held = asyncio.Event()
        release = asyncio.Event()

        async def handle(request):
            if not wire_streaming:
                return web.json_response({"type": "message", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": text}]})
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)

            async def send(value):
                await response.write(f"data: {json.dumps(value)}\n\n".encode())

            await send({"type": "content_block_delta", "delta": {
                "type": "thinking_delta", "thinking": "private-reasoning"}})
            await send({"type": "content_block_delta", "delta": {
                "type": "text_delta", "text": text}})
            held.set()
            await asyncio.wait_for(release.wait(), 3)
            await send({"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
            await send({"type": "message_stop"})
            return response

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "progress.sqlite3")
        providers = Providers(store)
        generation = None
        try:
            providers.save("fixture", {"name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
                "protocol": "anthropic", "model": "fixture", "stream": True, "api_key": "fake-only"})
            run = store.create("run", {"status": "running", "budget": {"max_calls": 1,
                "max_tokens": 12000, "output_tokens": 512}})
            rid = run["id"]
            generation = asyncio.create_task(providers.generate("fixture", "fixture", "system", "task",
                run_id=rid, max_output=512, allow_fallback=False))
            if wire_streaming:
                await asyncio.wait_for(held.wait(), 3)
                for _ in range(50):
                    if any(e["type"] == "call.delta" for e in store.events(rid)):
                        break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail("no progress published while the fake provider was still streaming")
                call = store.list("call", parent_id=rid)[0]["data"]
                assert call["status"] == "running" and call["output"] == ""
                release.set()
            answer = await generation
            audit = store.get(answer["call_id"])["data"]
            assert answer["text"] == text
            assert audit["output"] == text
            assert audit["stream_requested"] is wire_streaming
            assert audit["response_chunks"] == (4 if wire_streaming else 0)
            chunks = [e["data"] for e in store.events(rid) if e["type"] == "call.delta"]
            assert audit["first_response_at"]
            assert chunks and all(set(c) <= {"call_id", "response_chunks", "first_response_at"} for c in chunks)
            if wire_streaming:
                assert chunks[0]["first_response_at"] == audit["first_response_at"]
            assert "private-" not in json.dumps(chunks)
        finally:
            release.set()
            if generation and not generation.done():
                await asyncio.gather(generation, return_exceptions=True)
            await runner.cleanup()
            store.close()

    asyncio.run(scenario())
