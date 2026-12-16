import asyncio
import json as jsonlib

import aiohttp
import pytest

from mas.providers import ModelOutputError, ProviderFailure, Providers, native_response_format
from mas.store import Store


OFFICIAL = "https://api-maas.teleai.com.cn/v1/chat/completions"


@pytest.mark.parametrize("protocol,model,url", [
    ("anthropic", "Xing4.1-Preview", OFFICIAL),
    ("chat", "Xing4.0-29B-A4B", OFFICIAL),
    ("chat", "Xing4.1-Preview", "https://api-maas.teleai.com.cn.example.org/v1/chat/completions"),
])
def test_unknown_capability_is_off(protocol, model, url):
    assert native_response_format("expert_summary", {"protocol": protocol, "model": model}, url) is None


@pytest.mark.parametrize("contract,text,code,kind,error,effort", [
    ("expert_summary", '{"summary":"check"}', 200, "json_schema", None, "auto"),
    ("expert_summary", '{"summary":"check","todos":[]}', 200, "json_schema", None, "auto"),
    ("expert_summary", '{"summary":"check","todos":[{"content":"核对","status":"completed"}]}', 200, "json_schema", None, "auto"),
    ("expert_summary", '{"summary":"check","todos":[{"content":"核对","status":"done"}]}', 200, "json_schema", ModelOutputError, "auto"),
    ("node_json_object", '{"draft":{"action":"status"}}', 200, "json_object", None, "auto"),
    ("expert_summary", '{"summary":"check","unexpected":1}', 200, "json_schema", ModelOutputError, "auto"),
    ("expert_summary", "", 400, "json_schema", ProviderFailure, "auto"),
    (None, "", 400, None, ProviderFailure, "auto"),
    ("node_json_object", '{"draft":{"action":"status"}}', 200, "json_object", None, "medium"),
    ("node_json_object", "", 400, None, ProviderFailure, "none"),
    ("node_json_object", "", 400, None, ProviderFailure, "image"),
])
def test_verified_route_only_at_wire(tmp_path, monkeypatch, contract, text, code, kind, error, effort):
    calls = []

    class MockResponse:
        status = code
        headers = {"Content-Type": "application/json"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        content = None

        async def read(self, limit):
            return b"fixture rejection"

        async def json(self, **_):
            if contract is None:
                return {"content": [{"type":"text","text":text}], "stop_reason":"end_turn",
                        "usage":{"input_tokens":5,"output_tokens":4}}
            return {"choices":[{"message":{"content":text},"finish_reason":"stop"}],
                    "usage":{"prompt_tokens":5,"completion_tokens":4,"total_tokens":9}}

    class MockSession:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def post(self, url, *, headers, json):
            calls.append((url, json.get("response_format"), "Authorization" in headers, json))
            response = MockResponse()
            response.content = response
            return response

    monkeypatch.setattr(aiohttp, "ClientSession", MockSession)
    store = Store(tmp_path / "native.sqlite3")
    providers = Providers(store)
    providers.save("fixture", {"name":"fixture","base_url":"https://api-maas.teleai.com.cn/v1",
        "protocol":"anthropic","model":"Xing4.1-Preview","api_key":"fixture-secret","stream":False})
    run = store.create("run", {"budget":{"max_calls":5,"max_tokens":100000}})
    cap = 512
    submitted_effort = "auto" if effort == "image" else effort
    history = [{"role":"user","content":"photo","images":[{"id":"fixture-image","data":"aA==",
                    "mime":"image/png"}]}] if effort == "image" else None
    kwargs = dict(run_id=run["id"], max_output=cap, structured_contract=contract,
                  reasoning_effort=submitted_effort, history=history)
    if error:
        with pytest.raises(error):
            asyncio.run(providers.generate("fixture", None, "Reply in JSON", "synthetic", **kwargs))
    else:
        got = asyncio.run(providers.generate("fixture", None, "Reply in JSON", "synthetic", **kwargs))
        assert got["text"] == text
    assert len(calls) == 1
    url, fmt, bearer, body = calls[0]
    assert body.get("max_completion_tokens") == (cap if kind else None)
    if cap:
        assert body.get("max_tokens") == (None if kind else cap)
    assert "reasoning_effort" not in body
    if effort == "none":
        assert body.get("thinking", {}).get("type") == "disabled"
    assert url == (OFFICIAL if kind else "https://api-maas.teleai.com.cn/v1/messages")
    assert bearer == bool(kind)
    assert (fmt or {}).get("type") == kind
    if kind == "json_schema":
        assert fmt["json_schema"]["strict"] is True
        assert fmt["json_schema"]["schema"]["additionalProperties"] is False
    assert store.get("fixture","provider")["data"]["protocol"] == "anthropic"
    if code == 200:
        row = store.list("call",parent_id=run["id"])[0]["data"]
        assert row["protocol"] == ("chat" if kind else "anthropic")
        assert row["usage_known"] is True
        assert row.get("native_output_mode") == kind
        if kind:
            assert row["reasoning_effort_requested"] == submitted_effort
            assert row["reasoning_effort_effective"] == "provider_default"
            assert row["reasoning_effort"] == "auto"

 

@pytest.mark.parametrize("url,model,contract,stream,status,kind", [
    ("https://api.sharesai.xyz", "gpt-6.2-sol", "expert_summary", False, 200, "json_schema"),
    ("https://api.sharesai.xyz/v1", "gpt-6.2-sol", "expert_summary", True, 200, "json_schema"),
    ("https://api.sharesai.xyz/v1/responses", "gpt-6.2-sol", "node_json_object", False, 200, "json_object"),
    ("https://api.sharesai.xyz", "gpt-6.2-sol", "node_json_object", True, 200, "json_object"),
    ("https://api.sharesai.xyz", "gpt-6.2-sol", "expert_summary", False, 400, "json_schema"),
    ("https://api.sharesai.xyz", "other-model", "expert_summary", False, 200, None),
    ("https://api.sharesai.xyz.example.org", "gpt-6.2-sol", "expert_summary", False, 200, None),
    ("https://api.sharesai.xyz", "gpt-6.2-sol", None, False, 200, None),
])
def test_sharesai_responses_native_matrix(tmp_path, monkeypatch, url, model, contract, stream, status, kind):
    calls = []
    text = '{"summary":"local fixture"}' if contract else 'ordinary prose'
    payload = {"status":"completed", "output":[{"type":"message","content":[{"type":"output_text","text":text}]}],
               "usage":{"input_tokens":7,"output_tokens":5,"total_tokens":12}}

    class MockResponse:
        def __init__(self):
            self.headers = {"Content-Type": "text/event-stream" if stream else "application/json"}
            self.status = status
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def json(self, **_):
            return payload

        async def __aiter__(self):
            for event in ({"type":"response.output_text.delta","delta":text},
                          {"type":"response.completed","response":payload}):
                yield ("data: " + jsonlib.dumps(event) + "\n").encode()
                yield b"\n"

    class MockSession:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def post(self, endpoint, *, headers, json):
            calls.append((endpoint, json))
            return MockResponse()

    monkeypatch.setattr(aiohttp, "ClientSession", MockSession)
    store = Store(tmp_path / "sharesai.sqlite3")
    providers = Providers(store)
    providers.save("fixture", {"name":"fixture","base_url":url,"protocol":"responses",
        "model":model,"api_key":"fixture-secret","stream":stream})
    run = store.create("run", {"budget":{"max_calls":5,"max_tokens":100000}})
    args = ("fixture", None, "Reply with JSON when requested", "synthetic")
    kwargs = dict(run_id=run["id"], max_output=512, structured_contract=contract)
    if status == 400:
        with pytest.raises(ProviderFailure):
            asyncio.run(providers.generate(*args, **kwargs))
    else:
        assert asyncio.run(providers.generate(*args, **kwargs))["text"] == text
    assert len(calls) == 1
    endpoint, body = calls[0]
    assert endpoint.endswith("/v1/responses")
    assert body["max_output_tokens"] == 512 and body["stream"] == stream
    assert "response_format" not in body
    fmt = body.get("text", {}).get("format", {})
    assert fmt.get("type") == kind
    if kind == "json_schema":
        assert fmt["strict"] is True and fmt["schema"]["required"] == ["summary", "todos"]
        assert "json_schema" not in fmt
    row = store.list("call", parent_id=run["id"])[0]["data"]
    assert row.get("native_output_mode") == kind and row["protocol"] == "responses"
    if status == 200:
        assert row["usage"]["total_tokens"] == 12


def test_automatic_output_keeps_native_json_contract(tmp_path, monkeypatch):
    calls = []

    class MockResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        content = None

        async def json(self, **_):
            return {
                "choices": [
                    {"message": {"content": '{"draft":{"action":"status"}}'}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
            }

    class MockSession:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def post(self, url, *, headers, json):
            calls.append((url, json))
            response = MockResponse()
            response.content = response
            return response

    monkeypatch.setattr(aiohttp, "ClientSession", MockSession)
    store = Store(tmp_path / "auto-native.sqlite3")
    providers = Providers(store)
    providers.save("fixture", {
        "name": "fixture", "base_url": "https://api-maas.teleai.com.cn/v1",
        "protocol": "anthropic", "model": "Xing4.1-Preview",
        "api_key": "fixture-secret", "stream": False, "context_input_tokens": 896000,
    })
    run = store.create("run", {"budget": {"max_calls": 5, "max_tokens": 260000}})
    got = asyncio.run(providers.generate(
        "fixture", None, "Reply in JSON", "synthetic", run_id=run["id"],
        max_output=0, structured_contract="node_json_object", reasoning_effort="medium",
    ))
    assert got["text"] == '{"draft":{"action":"status"}}'
    assert len(calls) == 1
    url, body = calls[0]
    assert url == OFFICIAL
    assert body["response_format"]["type"] == "json_object"
    assert body["max_completion_tokens"] == 128000
    assert "max_tokens" not in body
    row = store.list("call", parent_id=run["id"])[0]["data"]
    assert row["protocol"] == "chat"
    assert row["native_output_mode"] == "json_object"
    assert row["requested_output_token_limit"] == 0
    assert row["output_token_limit"] == body["max_completion_tokens"]
    assert row["reasoning_effort_requested"] == "medium"
    assert row["reasoning_effort_effective"] == "provider_default"
