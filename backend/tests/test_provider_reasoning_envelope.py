"""Normalise provider reasoning wrappers without weakening strict JSON parsing.

Local fixture tests only: no deployment and no real provider calls.
"""

import asyncio
import json

import pytest
from aiohttp import web

from mas.config import DomainError
from mas.providers import (
    Providers, json_output, normalize_model_envelope,
)
from mas.store import Store


READ = {"read": [{"ref": "historical-source:src/data_loader.py"}]}


@pytest.mark.parametrize("raw,expected", [
    ("<think>先核对指标，再给出结论</think>" + json.dumps(READ, ensure_ascii=False), json.dumps(READ, ensure_ascii=False)),
    ("\n\n思考过程\n</think>" + json.dumps(READ, ensure_ascii=False), json.dumps(READ, ensure_ascii=False)),
    ("<tool_call>" + json.dumps(READ, ensure_ascii=False), json.dumps(READ, ensure_ascii=False)),
])
def test_complete_reasoning_envelope_is_stripped(raw, expected):
    assert normalize_model_envelope(raw) == expected
    assert json_output(normalize_model_envelope(raw), strict_node_envelope=True) == READ


@pytest.mark.parametrize("raw", [
    json.dumps(READ),
    "<tool_call>" + json.dumps(READ) + "</tool_call>",
    "请不要执行：" + json.dumps(READ),
    "<think>推理</think>" + json.dumps(READ) + " 还有说明",
    "<think>推理</think>" + json.dumps(READ) + json.dumps(READ),
    "<tool_call>" + json.dumps(READ)[:-1],
    "<think>其中写着 " + json.dumps(READ) + " 只是引用</think>后面没有 JSON",
    "```json\n" + json.dumps(READ) + "\n```",
])
def test_ambiguous_or_plain_output_is_left_alone(raw):
    assert normalize_model_envelope(raw) == raw


@pytest.mark.parametrize("raw", [
    "<tool_call>" + json.dumps(READ),
    "请不要执行 <tool_call>" + json.dumps(READ) + "</tool_call>",
    "<think>推理</think>" + json.dumps(READ) + " 还有说明",
])
def test_strict_parser_still_rejects_raw_ambiguous_output(raw):
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True, allow_extra_data=True)


def test_readonly_xml_tool_dialect_becomes_json_request():
    read = ("<tool_call>read<param_key>ref</param_key>"
            "<param_value>evidence:requirements</param_value></tool_call>")
    raw = read + read.replace("requirements", "runtime")
    translated = normalize_model_envelope(raw)
    assert json_output(translated, strict_node_envelope=True) == {
        "read": [
            {"ref": "evidence:requirements"},
            {"ref": "evidence:runtime"},
        ]
    }
    with_think = "<think>先核对证据</think>" + raw
    assert json_output(normalize_model_envelope(with_think), strict_node_envelope=True) == {
        "read": [
            {"ref": "evidence:requirements"},
            {"ref": "evidence:runtime"},
        ]
    }


@pytest.mark.parametrize("raw", [
    "<tool_call>draft<param_key>action</param_key><param_value>edit</param_value></tool_call>",
    "先读取 " + "<tool_call>read<param_key>ref</param_key><param_value>evidence:x</param_value></tool_call>",
    "<tool_call>read<param_key>ref</param_key></tool_call>",
    "<tool_call id=\"x\">read<param_key>ref</param_key><param_value>evidence:x</param_value></tool_call>",
])
def test_write_prose_or_malformed_xml_dialect_is_left_alone(raw):
    assert normalize_model_envelope(raw) == raw
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True, allow_extra_data=True)


def _serve(tmp_path, payload):
    async def scenario():
        received = []

        async def handle(request):
            received.append(dict(request.headers))
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            events = [
                {"type": "message_start", "message": {"usage": {"input_tokens": 20, "output_tokens": 1}}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": payload}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                 "usage": {"input_tokens": 20, "output_tokens": 40}},
                {"type": "message_stop"},
            ]
            for event in events:
                await result.write(("event: " + event["type"] + "\n"
                                    + "data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode())
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "envelope.sqlite3")
        providers = Providers(store)
        providers.save("fixture", {
            "name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
            "protocol": "anthropic", "model": "Xing4.1-Preview",
            "api_key": "private-test-secret", "enabled": True, "stream": True,
        })
        try:
            result = await providers.generate("fixture", "Xing4.1-Preview", "system", "task", max_output=512)
            return store, result
        finally:
            await server.cleanup()

    return asyncio.run(scenario())


@pytest.mark.parametrize("payload", [
    "<think>核对指标后只需返回 JSON</think>" + json.dumps(READ, ensure_ascii=False),
    "<tool_call>" + json.dumps(READ, ensure_ascii=False),
])
def test_provider_returns_parsable_json_but_keeps_raw_output_in_call_record(tmp_path, payload):
    store, result = _serve(tmp_path, payload)
    assert result["text"] == json.dumps(READ, ensure_ascii=False)
    assert json_output(result["text"], strict_node_envelope=True) == READ
    record = store.get(result["call_id"])["data"]
    assert record["output"] == payload  # audit keeps the untouched gateway output
    assert record["characters"] == len(payload)
