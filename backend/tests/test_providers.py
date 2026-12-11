import asyncio
from copy import deepcopy
import json
import aiohttp
from aiohttp import web
import pytest
from mas.store import Store
from mas.config import DomainError
from mas.providers import Providers, ProviderFailure, ProviderOutcomeUnknown, json_output
from mas import database


@pytest.mark.parametrize('raw', [
    '{"read":[{"ref":"file:a.py"}]}',
    '```json\n{"read":[{"ref":"file:a.py"}]}\n```',
    '<tool_call>\n{"read":[{"ref":"file:a.py"}]}\n</tool_call>',
])
def test_strict_node_accepts_unique_complete_envelopes(raw):
    assert json_output(raw, strict_node_envelope=True) == {"read": [{"ref": "file:a.py"}]}


def test_strict_node_ignores_envelope_syntax_inside_json_strings():
    value = {"draft": {"text": '```json\n<tool_call>{["x"]}</tool_call>\n``` \\\"'}}
    encoded = json.dumps(value)
    for raw in (encoded, '```json\n' + encoded + '\n```',
                '<tool_call>' + encoded + '</tool_call>'):
        assert json_output(raw, strict_node_envelope=True) == value


@pytest.mark.parametrize('raw', [
    '{"read":[]} {"read":[]}',
    '{"search":{"query":"x"}',
    '{"a":1,"a":2}',
    '{"a":{"b":1,"b":2}}',
    '{"a":NaN}', '{"a":Infinity}', '{"a":-Infinity}', '{"a":1e9999}',
    'Do not execute this example:\n```json\n{"read":[]}\n```',
    'I will not execute <tool_call>{"read":[]}</tool_call>',
    '“<tool_call>{"read":[]}</tool_call>”',
    '以下只是示例，不要执行：\n```json\n{"read":[]}\n```',
    '<tool_call>{"read":[]}</tool_call> 请不要执行以上内容。',
    '说明文字\n```json\n{"read":[]}\n```',
    '```json\n{"read":[]}\n```\n接下来执行读取。',
    '示例 {"x":1}\n```json\n{"read":[]}\n```',
    '```json\n{"read":[]}\n```\n示例 {"x":1}',
    '```json\n{"read":[]}\n```\n```json\n{"read":[]}\n```',
    '```json\n{"read":[]}\n```\n```',
    '```json\n<tool_call>{"read":[]}</tool_call>\n```',
    '```json\n{"read":[]}',
    '<tool_call id="x">{"read":[]}</tool_call>',
    '<tool_call>{"read":[]}</tool_call><tool_call>{"read":[]}</tool_call>',
    '<tool_call><tool_call>{"read":[]}</tool_call></tool_call>',
    '<tool_call>{"read":[]}',
    '<tool_call>{"read":[]}</tool_call> </tool_call>',
    '<tool_call>{"read":[]} {"read":[]}</tool_call>',
    '[{"read":[]}]',
])
def test_strict_node_rejects_ambiguous_and_invalid_output(raw):
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True, on_read_footer=pytest.fail,
                    on_missing_edit_outer_brace=pytest.fail,
                    on_extra_closing_brace=pytest.fail, allow_extra_data=True)


@pytest.mark.parametrize('value', [
    {"verdict": "changes_requested", "files": {"docs/review.md": "Review }"}},
    {"summary": "完成", "files": {}, "issues": []},
    {"status": "needs_input", "decision_request": {"question": "Continue?"}},
])
def test_strict_node_recovers_single_extra_brace_on_terminal(value):
    raw = json.dumps(value, ensure_ascii=False) + ' \n} \t'
    repaired = []
    assert json_output(raw, strict_node_envelope=True,
                       on_extra_closing_brace=lambda: repaired.append(True)) == value
    assert repaired == [True]
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True)


@pytest.mark.parametrize('raw', [
    '{"verdict":"pass","files":{}}}}',
    '{"verdict":"pass","files":{}}} {}',
    '{"verdict":"pass","files":{}} {} }',
    '{"verdict":"pass","verdict":"pass","files":{}}}',
    '{"verdict":"pass","files":{"a":"x","a":"y"}}}',
    '{"verdict":"pass","files":{},"issues":[{"x":NaN}]} }',
    '{"verdict":"pass","files":{},"issues":[{"x":1e9999}]} }',
    '{"verdict":"pass","files":{},"read":[]} }',
    '{"verdict":"pass","files":{},"draft":{"action":"edit"}}}',
    '{"verdict":"pass","files":{},"actions":[]} }',
    '{"verdict":"pass","files":{},"unknown_tool":{}}}',
    '{"status":"needs_input","decision_request":{},"check":{}}}',
    '{"status":"needs_input","decision_request":{},"files":[],"read":[]} }',
    '{"verdict":"pass","files":[]} }',
    '{"verdict":"maybe","files":{}}}',
    '{"files":{},"status":"running"}}',
    '{"read":[]} }',
    '{} }',
    '```json\n{"verdict":"pass","files":{}}}\n```',
    '<tool_call>{"verdict":"pass","files":{}}}</tool_call>',
    'example {"verdict":"pass","files":{}}}',
])
def test_strict_node_extra_brace_rejects_unsafe_and_ambiguous(raw):
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True,
                    on_extra_closing_brace=lambda: pytest.fail('unexpected repair'))


def test_strict_node_extra_brace_callback_errors_propagate():
    def callback():
        raise ValueError('callback failed')

    with pytest.raises(ValueError, match='callback failed'):
        json_output('{"verdict":"pass","files":{}}}', strict_node_envelope=True,
                    on_extra_closing_brace=callback)


@pytest.mark.parametrize(('raw', 'message'), [
    ('<tool_call>{"read":[{"ref":"file:a.py"}]}</tool_call>', '工具调用标签'),
    ('just text', '不是有效的 JSON 对象'),
    ('{"x": 1, broken}', '格式错误或不完整'),
    ('{"x": 1} trailing', 'JSON 后附加了额外内容'),
])
def test_invalid_json_diagnostics_do_not_execute_wrapped_requests(raw, message):
    with pytest.raises(DomainError, match=message):
        json_output(raw, on_read_footer=lambda: pytest.fail('must not recover'))


def test_batched_search_keeps_only_the_first_readonly_request():
    request = {"search": {"queries": ["init", "forward"], "scope": "file:model.py"}}
    raw = json.dumps(request) + "\n" + json.dumps({"read": [{"ref": "file:model.py"}]})
    repaired = []
    assert json_output(raw, on_read_footer=lambda: repaired.append(True)) == request
    assert repaired == [True]


def test_lax_assistant_recovery_never_extracts_actions_from_tool_tags():
    from mas.providers import ModelOutputError

    wrapped = ('<tool_call>{"answer":"ok","actions":'
               '[{"kind":"start_run","args":{"project_id":"fixture"}}]}</tool_call>')
    for options in ({'allow_extra_data': True},
                    {'allow_extra_data': True, 'allow_plain_answer': True}):
        with pytest.raises(ModelOutputError, match='工具调用标签'):
            json_output(wrapped, **options)
    assert json_output('{"answer":"Literal <tool_call> text", "actions":[]}',
                       allow_extra_data=True)['actions'] == []


def test_embedded_json_in_prose_cannot_create_assistant_actions():
    raw = ('For reference only: {"answer":"example", "actions":'
           '[{"kind":"start_run","args":{"project_id":"fixture"}}]}')
    recovered = json_output(raw, allow_extra_data=True)
    assert recovered['actions'] == []
    assert 'For reference only:' in recovered['answer']
    assert 'example' in recovered['answer']
    assert json_output('{"answer":"real", "actions":[{"kind":"design_topology"}]}',
                       allow_extra_data=True)['actions'][0]['kind'] == 'design_topology'


def test_chat_displays_plain_markdown_without_inventing_actions():
    from mas.providers import ModelOutputError

    raw = '### 运行说明\n请查看 [报告](runs/one/report.md)。下一步使用 `{"mode":"short"}`。'
    assert json_output(raw, allow_plain_answer=True) == {"answer": raw, "actions": []}
    with pytest.raises(ModelOutputError):
        json_output(raw)
    with pytest.raises(ModelOutputError):
        json_output('{"actions":[', allow_plain_answer=True)


def test_chat_can_keep_complete_answer_without_unparseable_actions():
    from mas.providers import ModelOutputError, json_output

    raw = '{"answer":"先核对测试签名。","actions":[{"args": Justin}]}'
    value = json_output(raw, allow_extra_data=True)
    assert value["answer"].startswith("先核对测试签名。")
    assert value["actions"] == []
    with pytest.raises(ModelOutputError):
        json_output(raw)
    with pytest.raises(ModelOutputError):
        json_output('{"answer":"不完整', allow_extra_data=True)


def test_chat_recovers_answer_with_unescaped_quotes_without_creating_actions():
    from mas.providers import ModelOutputError

    raw = (
        r'{"answer":"将模式改成 `delivery_mode: "required"`。\n保留已有的 \"引号\"。",'
        r'"actions":[{"kind":"start_run","args":{}}]}'
    )
    value = json_output(raw, allow_extra_data=True)
    assert value["answer"].startswith('将模式改成 `delivery_mode: "required"`。\n保留已有的 "引号"。')
    assert value["actions"] == []
    with pytest.raises(ModelOutputError):
        json_output(raw)
    with pytest.raises(ModelOutputError):
        json_output(raw[:-3], allow_extra_data=True)


def test_tool_json_repair_only_accepts_matching_read_footer():
    output = '{"read":[{"ref":"file:service.py","offset":0}]}'
    footer = ' directions={"action": "read"}'
    repaired = []
    assert json_output(
        output + footer, on_read_footer=lambda: repaired.append(True)
    ) == json.loads(output)
    assert repaired == [True]
    with pytest.raises(DomainError, match="JSON 后附加了额外内容"):
        json_output(output + footer)
    for invalid in (
        output + footer + '{"draft":{}}',
        output + ' directions={"action":"check"}',
        '{"draft":{"action":"edit"}}' + footer,
        '{"read":[]}' + footer,
    ):
        with pytest.raises(DomainError):
            json_output(invalid, on_read_footer=pytest.fail)


def test_readonly_request_missing_one_outer_brace_can_be_recovered():
    raw = '{"search":{"query":"def formal","scope":"file:experiment.py"}'
    repaired = []
    assert json_output(raw, on_read_footer=lambda: repaired.append(True)) == {
        "search": {"query": "def formal", "scope": "file:experiment.py"}
    }
    assert repaired == [True]
    for raw in ('{"draft":{"action":"edit"}', '{"read":[{"ref":"file:a.py"}', '{"search":{"query":"a"},"draft":{”action”:"edit"}'):
        with pytest.raises(DomainError):
            json_output(raw, on_read_footer=pytest.fail)


def test_consecutive_read_requests_execute_only_the_first_without_premature_question():
    first = {"read": [{"ref": "file:experiment.py", "outline": True}]}
    second = {"read": [{"ref": "file:experiment.py", "symbol": "main"}]}
    question = {"status": "needs_input", "decision_request": {"question": "Please return source"}, "files": {"README.md": "Not executed"}}
    raw = "".join(json.dumps(item) for item in [first, second, question])
    recorded = []
    assert json_output(raw, on_read_footer=lambda: recorded.append(True)) == first
    assert recorded == [True]
    indexed = {"find": "课程", "index_offset": 0}
    assert json_output(json.dumps(indexed) * 2, on_read_footer=lambda: None) == indexed
    with pytest.raises(DomainError):
        json_output(json.dumps({**indexed, "index_offset": -1}) * 2, on_read_footer=pytest.fail)
    with pytest.raises(DomainError):
        json_output(raw)
    for tail in ({"draft": {"action": "edit"}}, {"status": "needs_input", "decision_request": {"permission": {"type": "execute"}}}):
        with pytest.raises(DomainError):
            json_output(json.dumps(first) + json.dumps(tail), on_read_footer=pytest.fail)


def test_concatenated_edit_and_question_are_never_repaired_as_read():
    edit = {"draft": {"action": "edit", "replace": [{"path": "a.py", "old": "a", "new": "b"}]}}
    question = {"status": "needs_input", "decision_request": {"question": "Continue?"}}
    with pytest.raises(DomainError, match="JSON 后附加了额外内容"):
        json_output(json.dumps(edit) + json.dumps(question), on_read_footer=pytest.fail)


def test_review_json_repair_accepts_only_one_extra_closing_brace():
    repaired = []
    review = '{"verdict":"changes_requested","files":{"docs/review.md":"Review"}}'
    assert json_output(
        review + "}", on_extra_closing_brace=lambda: repaired.append(True)
    ) == json.loads(review)
    assert repaired == [True]
    with pytest.raises(DomainError):
        json_output(review + "}")
    for invalid in (review + "}}", review[:-1], review + " {}"):
        with pytest.raises(DomainError):
            json_output(invalid, on_extra_closing_brace=pytest.fail)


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
@pytest.mark.parametrize("with_image,output_limit", [(False, 512), (True, 512), (False, 0)])
def test_protocol_streaming_ignores_hidden_reasoning_and_records_usage(
    tmp_path, protocol, with_image, output_limit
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
                max_output=output_limit,
            )
            assert json.loads(response["text"]) == {"ok": True}
            call = store.get(response["call_id"])["data"]
            assert call["usage_known"] and "hidden reasoning" not in call["output"]
            assert call["output_token_limit"] == output_limit
            sent_limit = {
                "chat": received[0].get("max_tokens"),
                "responses": received[0].get("max_output_tokens"),
                "gemini": received[0].get("generationConfig", {}).get("maxOutputTokens"),
            }[protocol]
            assert sent_limit == (output_limit or None)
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


@pytest.mark.parametrize("stream", [False, True])
def test_anthropic_messages_preserves_visible_text_and_actual_usage(tmp_path, stream):
    async def scenario():
        received = []

        async def handle(request):
            received.append((dict(request.headers), await request.json()))
            if not stream:
                return web.json_response({
                    "type": "message", "stop_reason": "end_turn",
                    "content": [{"type": "thinking", "thinking": "hidden"},
                                {"type": "text", "text": '{"ok":true}'}],
                    "usage": {"input_tokens": 14, "output_tokens": 9},
                })
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            events = [
                {"type": "ping"},
                {"type": "message_start", "message": {"usage": {"input_tokens": 14, "output_tokens": 1}}},
                {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hidden"}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": '{"ok":true}'}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                 "usage": {"input_tokens": 14, "output_tokens": 9}},
                {"type": "message_stop"},
            ]
            for event in events:
                await result.write(("event: " + event["type"] + "\n"
                                    + "data: " + json.dumps(event) + "\n\n").encode())
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "anthropic.sqlite3")
        providers = Providers(store)
        providers.save("fixture", {
            "name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
            "protocol": "anthropic", "model": "Xing4.1-Preview",
            "api_key": "private-test-secret", "enabled": True, "stream": stream,
        })
        run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 50000}})
        try:
            result = await providers.generate("fixture", "Xing4.1-Preview", "system", "task",
                                              run_id=run["id"], max_output=512)
            assert result["text"] == '{"ok":true}'
            headers, body = received[0]
            assert headers["x-api-key"] == "private-test-secret"
            assert "Authorization" not in headers
            assert body["system"] == "system" and body["max_tokens"] == 512
            assert body["messages"] == [{"role": "user", "content": "task"}]
            assert store.get(result["call_id"])["data"]["usage_known"]
            assert store.get(run["id"])["data"]["tokens_charged"] == 23
        finally:
            await server.cleanup()

    asyncio.run(scenario())


def test_teleai_anthropic_catalog_excludes_models_without_messages_support():
    from mas.providers import supported_models_for_protocol

    listed = ["xing4.1-preview", "Xing-Video2.1", "telechat3-438b-a24b"]
    assert supported_models_for_protocol(
        "anthropic", "https://api-maas.teleai.com.cn/v1", listed
    ) == ["TeleChat3-438B-A24B", "Xing4.1-Preview"]
    assert supported_models_for_protocol(
        "anthropic", "https://other.example/v1", listed
    ) == listed


def test_anthropic_stream_error_event_without_type_is_not_a_success(tmp_path):
    async def scenario():
        async def handle(request):
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            await result.write(b'event: error\ndata: {"code":"rate_limit","message":"try later"}\n\n')
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "anthropic-error.sqlite3")
        providers = Providers(store)
        providers.save("fixture", {
            "name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
            "protocol": "anthropic", "model": "Xing4.1-Preview",
            "api_key": "private-test-secret", "enabled": True, "stream": True,
        })
        try:
            with pytest.raises(ProviderFailure, match="流式返回错误"):
                await providers.generate("fixture", "Xing4.1-Preview", "system", "task",
                                         max_output=512, allow_fallback=False)
        finally:
            await server.cleanup()

    asyncio.run(scenario())


@pytest.mark.parametrize("protocol", ["chat", "responses", "gemini"])
@pytest.mark.parametrize("stream", [False, True])
def test_history_keeps_turns_images_redaction_and_usage(tmp_path, protocol, stream):
    async def scenario():
        received = []
        secret = "private-history-test-token"
        history = [
            {"role": "user", "content": "最早需求 " + secret},
            {"role": "assistant", "content": "请提供参考图？ " + secret},
            {
                "role": "user",
                "content": "这是参考图 " + secret,
                "images": [
                    {"id": "past-image", "mime": "image/png", "data": "aGlzdG9yeQ=="}
                ],
            },
            {"role": "assistant", "content": "本次需要什么修改？ " + secret},
        ]
        original_history = deepcopy(history)
        current_images = [
            {"id": "current-image", "mime": "image/jpeg", "data": "Y3VycmVudA=="},
            {"id": "second-current-image", "mime": "image/png", "data": "c2Vjb25k"},
        ]
        system = "系统约束 " + secret
        prompt = "修改颜色，这是新图 " + secret

        async def handle(request):
            body = await request.json()
            received.append(body)
            if protocol == "responses":
                assert body["instructions"] == "系统约束 [已脱敏]"
                assert body["store"] is False
                turns = body["input"]
                assert turns[1]["content"] == "请提供参考图？ [已脱敏]"
                assert turns[3]["content"] == "本次需要什么修改？ [已脱敏]"
                texts = [
                    (
                        turn["content"]
                        if isinstance(turn["content"], str)
                        else turn["content"][0]["text"]
                    )
                    for turn in turns
                ]
                images_by_turn = [
                    (
                        []
                        if isinstance(turn["content"], str)
                        else [
                            part["image_url"]
                            for part in turn["content"]
                            if part["type"] == "input_image"
                        ]
                    )
                    for turn in turns
                ]
                payload = {
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "done"}],
                        }
                    ],
                    "status": "completed",
                    "usage": {"total_tokens": 47},
                }
                events = [{"type": "response.completed", "response": payload}]
            elif protocol == "gemini":
                assert body["systemInstruction"]["parts"] == [
                    {"text": "系统约束 [已脱敏]"}
                ]
                turns = body["contents"]
                texts = [turn["parts"][0]["text"] for turn in turns]
                images_by_turn = [
                    [
                        "data:"
                        + part["inlineData"]["mimeType"]
                        + ";base64,"
                        + part["inlineData"]["data"]
                        for part in turn["parts"]
                        if "inlineData" in part
                    ]
                    for turn in turns
                ]
                payload = {
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "done"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"totalTokenCount": 47},
                }
                events = [payload]
            else:
                assert body["messages"][0] == {
                    "role": "system",
                    "content": "系统约束 [已脱敏]",
                }
                turns = body["messages"][1:]
                texts = [
                    (
                        turn["content"]
                        if isinstance(turn["content"], str)
                        else turn["content"][0]["text"]
                    )
                    for turn in turns
                ]
                images_by_turn = [
                    (
                        []
                        if isinstance(turn["content"], str)
                        else [
                            part["image_url"]["url"]
                            for part in turn["content"]
                            if part["type"] == "image_url"
                        ]
                    )
                    for turn in turns
                ]
                payload = {
                    "choices": [
                        {"message": {"content": "done"}, "finish_reason": "stop"}
                    ],
                    "usage": {"total_tokens": 47},
                }
                events = [payload]
            assistant_role = "model" if protocol == "gemini" else "assistant"
            assert [turn["role"] for turn in turns] == [
                "user",
                assistant_role,
                "user",
                assistant_role,
                "user",
            ]
            assert texts == [
                "最早需求 [已脱敏]",
                "请提供参考图？ [已脱敏]",
                "这是参考图 [已脱敏]",
                "本次需要什么修改？ [已脱敏]",
                "修改颜色，这是新图 [已脱敏]",
            ]
            assert images_by_turn == [
                [],
                [],
                ["data:image/png;base64,aGlzdG9yeQ=="],
                [],
                [
                    "data:image/jpeg;base64,Y3VycmVudA==",
                    "data:image/png;base64,c2Vjb25k",
                ],
            ]
            assert secret not in json.dumps(body)
            if not stream and protocol != "gemini":
                return web.json_response(payload)
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            for value in events:
                await result.write(("data: " + json.dumps(value) + "\n\n").encode())
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "history.sqlite3")
        providers = Providers(store)
        providers.save(
            "fixture",
            {
                "name": "fixture",
                "base_url": f"http://127.0.0.1:{port}",
                "protocol": protocol,
                "model": "fixture-model",
                "api_key": secret,
                "enabled": True,
                "stream": stream,
            },
        )
        run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 100000}})
        from mas.providers import image_context

        token = image_context.set(current_images)
        try:
            response = await providers.generate(
                "fixture",
                None,
                system,
                prompt,
                run_id=run["id"],
                max_output=512,
                history=history,
            )
            assert response["text"] == "done"
            assert len(received) == 1
            call = store.get(response["call_id"])["data"]
            assert [(m["role"], m["content"]) for m in call["messages"]] == [
                ("system", "系统约束 [已脱敏]"),
                *[
                    (m["role"], m["content"].replace(secret, "[已脱敏]"))
                    for m in history
                ],
                ("user", "修改颜色，这是新图 [已脱敏]"),
            ]
            assert "images" not in call["messages"][1]
            assert call["messages"][3]["images"] == [
                {"id": "past-image", "mime": "image/png"}
            ]
            assert call["messages"][-1]["images"] == [
                {"id": i["id"], "mime": i["mime"]} for i in current_images
            ]
            assert call["image_attachments"] == [
                {"id": "past-image", "mime": "image/png"},
                *[{"id": i["id"], "mime": i["mime"]} for i in current_images],
            ]
            assert call["reservation_tokens"] == (
                512
                + len((system + prompt).encode("utf-8"))
                + 128
                + 16000 * 3
                + sum(len(m["content"].encode("utf-8")) for m in history)
            )
            assert call["usage_known"] and call["status"] == "completed"
            assert response["usage"] == call["usage"]
            assert store.get(run["id"])["data"]["tokens_charged"] == 47
            persisted = json.dumps(store.list("call") + store.events(run["id"]))
            assert secret not in persisted
            for image in [*history[2]["images"], *current_images]:
                assert image["data"] not in persisted
            assert history == original_history
        finally:
            image_context.reset(token)
            await server.cleanup()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure", ["模型服务 HTTP 429", "模型输出达到上限", "模型服务 HTTP 400"]
)
def test_history_is_forwarded_through_retry_and_fallback(
    tmp_path, monkeypatch, failure
):
    async def scenario():
        providers = Providers(Store(tmp_path / "fallback.sqlite3"))
        for provider_id in ("primary", "backup"):
            providers.save(
                provider_id,
                {
                    "name": provider_id,
                    "base_url": "http://127.0.0.1:1",
                    "protocol": "chat",
                    "model": provider_id + "-model",
                    "api_key": "private-fallback-test-token",
                    "enabled": True,
                    "fallback_id": "backup" if provider_id == "primary" else None,
                    "fallback_model": (
                        "larger-model" if provider_id == "primary" else None
                    ),
                },
            )
        history = [{"role": "assistant", "content": "哪种颜色？"}]
        calls = []

        async def fake_call(
            id,
            p,
            system,
            prompt,
            project_id,
            run_id,
            node_id,
            max_output,
            *,
            history=None,
        ):
            calls.append((id, p["model"], history, prompt))
            if len(calls) == 1:
                raise ProviderFailure(failure, 502)
            return {"text": "ok"}

        async def no_sleep(seconds):
            pass

        monkeypatch.setattr(providers, "_call", fake_call)
        monkeypatch.setattr(asyncio, "sleep", no_sleep)
        result = await providers.generate(
            "primary", None, "sys", "蓝色", history=history
        )
        assert result["text"] == "ok"
        assert len(calls) == 2
        assert calls[0][:2] == ("primary", "primary-model")
        expected = (
            ("primary", "primary-model")
            if "429" in failure
            else (
                ("primary", "larger-model")
                if "上限" in failure
                else ("backup", "backup-model")
            )
        )
        assert calls[1][:2] == expected
        assert all(call[2] is history and call[3] == "蓝色" for call in calls)
        if "429" not in failure:
            calls.clear()
            with pytest.raises(ProviderFailure):
                await providers.generate(
                    "primary",
                    None,
                    "sys",
                    "蓝色",
                    history=history,
                    allow_fallback=False,
                )
            assert [(id, model) for id, model, *_ in calls] == [
                ("primary", "primary-model")
            ]

    asyncio.run(scenario())


@pytest.mark.parametrize('specific_rejection', [True, False])
def test_reasoning_parameter_downgrades_only_after_explicit_gateway_rejection(
    tmp_path, specific_rejection,
):
    async def scenario():
        received = []

        async def handle(request):
            body = await request.json()
            received.append(body)
            if 'reasoning_effort' in body:
                message = ('Unsupported parameter: reasoning_effort' if specific_rejection
                           else 'Invalid request body')
                return web.json_response({'error': {'message': message}}, status=400)
            return web.json_response({
                'choices': [{'message': {'content': '{"ok":true}'}, 'finish_reason': 'stop'}],
                'usage': {'total_tokens': 12},
            })

        app = web.Application()
        app.router.add_post('/{tail:.*}', handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / 'reasoning.sqlite3')
        providers = Providers(store)
        providers.save('fixture', {
            'name': 'fixture', 'base_url': f'http://127.0.0.1:{port}',
            'protocol': 'chat', 'model': 'fixture-model', 'api_key': 'private-test-secret',
            'enabled': True, 'stream': False,
        })
        run = store.create('run', {'budget': {'max_calls': 3, 'max_tokens': 30000}})
        try:
            if specific_rejection:
                result = await providers.generate(
                    'fixture', None, 'system', 'task', run_id=run['id'],
                    reasoning_effort='medium', max_output=128, allow_fallback=False,
                )
                assert json.loads(result['text']) == {'ok': True}
                assert len(received) == 2
                assert received[0]['reasoning_effort'] == 'medium'
                assert 'reasoning_effort' not in received[1]
                calls = store.list('call', parent_id=run['id'])
                assert {item['data']['status'] for item in calls} == {'failed', 'completed'}
                assert any(item['data'].get('error_category') == 'unsupported_reasoning'
                           for item in calls)
                assert any(event['type'] == 'provider.reasoning_downgraded'
                           for event in store.events(run['id']))
            else:
                with pytest.raises(ProviderFailure, match='HTTP 400'):
                    await providers.generate(
                        'fixture', None, 'system', 'task', run_id=run['id'],
                        reasoning_effort='medium', max_output=128, allow_fallback=False,
                    )
                assert len(received) == 1
                assert not any(event['type'] == 'provider.reasoning_downgraded'
                               for event in store.events(run['id']))
        finally:
            await server.cleanup()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [200, 504])
def test_unknown_provider_outcome_preserves_call_without_resending(tmp_path, status):
    async def scenario():
        requests = []

        async def handle(request):
            requests.append(await request.json())
            if status != 200:
                return web.Response(status=status)
            return web.Response(
                text='data: {"choices":[{"delta":{"content":"part"}}]}\n\n',
                content_type="text/event-stream",
            )

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        try:
            site = web.TCPSite(server, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / "unknown-provider.sqlite3")
            providers = Providers(store)
            for provider_id in ("backup", "primary"):
                providers.save(provider_id, {
                    "name": provider_id, "base_url": f"http://127.0.0.1:{port}",
                    "protocol": "chat", "model": "fixture-model", "api_key": "fixture-secret",
                    "enabled": True, "stream": True,
                    "fallback_id": "backup" if provider_id == "primary" else None,
                })
            run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 30000}})
            with pytest.raises(ProviderOutcomeUnknown) as raised:
                await providers.generate("primary", None, "system", "task", run_id=run["id"])
            assert len(requests) == 1
            call = store.get(raised.value.call_id, "call")["data"]
            assert call["error_category"] == "provider_outcome_unknown"
            assert raised.value.call_id in call["error"]
            assert call["usage_known"] is False
            assert call["output"] == ("part" if status == 200 else "")
            usage = store.get(run["id"])["data"]
            assert usage["calls_reserved"] == 1
            assert usage["tokens_charged"] == call["reservation_tokens"] > 0
        finally:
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
            record = store.list("call", parent_id=run["id"])[0]
            call = record["data"]
            assert (
                call["status"] == "interrupted"
                and call["output"] == "partial"
                and not call["usage_known"]
            )
            assert store.get(run["id"])["data"]["tokens_charged"] >= 512
            interrupted = [
                e for e in store.events(run["id"])
                if e["type"] == "call.failed"
                and e["data"]["call_id"] == record["id"]
            ]
            assert interrupted
            assert interrupted[-1]["data"]["status"] == "interrupted"
            assert "中断" in interrupted[-1]["data"]["error"]
        finally:
            finish.set()
            await server.cleanup()

    asyncio.run(scenario())


def test_connect_timeout_is_known_unbilled_failure_and_retried(tmp_path, monkeypatch):
    """A timeout before the request body is sent cannot be billed.

    It must be a known, unbilled failure (safe to retry) rather than an
    'outcome unknown' result that demands manual recovery and warns about a
    possible double charge that cannot exist.
    """
    async def scenario():
        store = Store(tmp_path / "connect-timeout.sqlite3")
        providers = Providers(store)
        providers.save(
            "fixture",
            {
                "name": "fixture",
                "base_url": "http://127.0.0.1:9",
                "protocol": "chat",
                "model": "fixture-model",
                "api_key": "fixture-secret",
                "enabled": True,
                "stream": True,
            },
        )

        class RefusingPost:
            async def __aenter__(self):
                raise aiohttp.ConnectionTimeoutError("Connection timeout to host")

            async def __aexit__(self, *_exc):
                return False

        class RefusingSession:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            def post(self, *_args, **_kwargs):
                return RefusingPost()

        monkeypatch.setattr(aiohttp, "ClientSession", RefusingSession)
        run = store.create("run", {"budget": {"max_calls": 5, "max_tokens": 50000}})
        with pytest.raises(ProviderFailure) as raised:
            await providers.generate(
                "fixture", None, "sys", "task", run_id=run["id"], max_output=512
            )
        assert not isinstance(raised.value, ProviderOutcomeUnknown)
        calls = store.list("call", parent_id=run["id"])
        # The connect-phase failure is retried once, then reported.
        assert len(calls) == 2
        for call in calls:
            data = call["data"]
            assert data["status"] == "failed"
            assert data["error_category"] is None
            assert data["usage_known"] is True
            assert data["usage"] == {}
            assert "结果未知" not in data["error"]
            assert "请求未发出" in data["error"]
        assert store.get(run["id"])["data"]["tokens_charged"] == 0

    asyncio.run(scenario())


def test_output_limit_without_visible_text_explains_reasoning_budget(tmp_path):
    """A reasoning model can spend the whole output cap on thinking.

    Reporting a bare "output limit" leaves the user unable to tell a provider
    fault from an exhausted reasoning budget, so the message names the cause.
    """
    async def scenario():
        async def handle(request):
            result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await result.prepare(request)
            events = [
                {"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}},
                {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "x" * 200}},
                {"type": "message_delta", "delta": {"stop_reason": "max_tokens"},
                 "usage": {"input_tokens": 11, "output_tokens": 512}},
                {"type": "message_stop"},
            ]
            for event in events:
                await result.write(("event: " + event["type"] + "\n"
                                    + "data: " + json.dumps(event) + "\n\n").encode())
            return result

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        server = web.AppRunner(app)
        await server.setup()
        site = web.TCPSite(server, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        store = Store(tmp_path / "reasoning-limit.sqlite3")
        providers = Providers(store)
        providers.save("fixture", {
            "name": "fixture", "base_url": f"http://127.0.0.1:{port}/v1",
            "protocol": "anthropic", "model": "Xing4.1-Preview",
            "api_key": "private-test-secret", "enabled": True, "stream": True,
        })
        run = store.create("run", {"budget": {"max_calls": 3, "max_tokens": 50000}})
        try:
            with pytest.raises(ProviderFailure) as raised:
                await providers.generate(
                    "fixture", None, "system", "task", run_id=run["id"], max_output=512
                )
            message = str(raised.value)
            assert "输出上限" in message
            assert "推理" in message and "可见输出" in message
        finally:
            await server.cleanup()

    asyncio.run(scenario())
