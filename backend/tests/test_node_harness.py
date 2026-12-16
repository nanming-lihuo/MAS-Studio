import asyncio
import json
from pathlib import Path

import pytest

from mas import compaction, public_search
from mas.assistant import Assistant
from mas.config import DomainError
from mas.decisions import answer
from mas.providers import ModelOutputError, Providers
from mas.resources import Resources
from mas.store import Store


@pytest.mark.parametrize("response", [
    {"read": [{"ref": "file:a"}], "draft": {"action": "edit"}},
    {"web_search": "term", "clarify": {"question": "why"}},
    {"draft": {"action": "edit"}, "status": "needs_input"},
    {"read": [{"ref": "file:a"}], "decision_request": {"permission": True}},
    {"read": [{"ref": "file:a"}], "view_pdf": {"ref": "doc:a", "page": 1}},
    {"draft": {"action": "edit"}, "status": "incomplete"},
    {"draft": {"action": "edit"}, "files": {"a.py": "value = 1"}},
    {"read": [{"ref": "file:a"}], "summary": "done"},
    {"draft": {"action": "edit"}, "unexpected": "ignored before"},
    {"read": [], "index_offset": 1},
])
def test_ambiguous_tool_responses_never_execute(response):
    resources = Resources()
    calls = []
    resources.add("file:a", "a", lambda: calls.append("read") or "content")

    async def call(_):
        return response

    async def tool(value):
        calls.append(value)
        return {}

    with pytest.raises(ModelOutputError, match="多个工具动作或同时包含工具动作") as error:
        asyncio.run(resources.complete(call, "task", lambda *_: calls.append("on_read"),
                                       on_draft=tool, on_web_search=tool, on_clarify=tool))
    assert error.value.ambiguous_tool_request is True
    assert calls == []


def test_unavailable_tool_is_not_treated_as_final():
    resources = Resources()
    resources.add("file:a", "a", lambda: "content")

    async def call(_):
        return {"draft": {"action": "edit"}}

    with pytest.raises(ModelOutputError, match="当前节点不可用") as error:
        asyncio.run(resources.complete(call, "task", lambda *_: None))
    assert error.value.ambiguous_tool_request is True
    assert "已授权工具（" in str(error.value)


def test_check_request_on_draft_backed_role_routes_to_draft_run():
    resources = Resources()
    resources.add("file:a", "a", lambda: "content")
    draft_calls = []
    check_calls = []

    async def draft_tool(request):
        draft_calls.append(request)
        return {"passed": True, "action": "regression"}

    async def check_tool(request):
        check_calls.append(request)
        return {"passed": True}

    responses = iter([
        {"check": {"action": "regression", "files": {"a.py": "x = 1\n"}}},
        {"summary": "done"},
    ])

    async def call(_):
        return next(responses)

    result = asyncio.run(resources.complete(
        call,
        "task",
        lambda *_: None,
        on_draft=draft_tool,
        rounds=4,
    ))
    assert result == {"summary": "done"}
    assert draft_calls == [
        {"action": "run", "check": "regression", "files": {"a.py": "x = 1\n"}}
    ]
    assert check_calls == []



def test_ambiguous_reissue_is_rejected_before_reserved_step():
    responses = iter([
        {"read": [{"ref": "file:a"}]},
        {"draft": {"action": "edit"}, "search": {"query": "x"}},
    ])
    executed = []

    async def call(_):
        return next(responses)

    async def draft(value):
        executed.append(value)
        return {}

    with pytest.raises(DomainError, match="多个工具动作"):
        asyncio.run(Resources().complete(call, "task", lambda *_: executed.append("read"),
                                         on_draft=draft, rounds=1, reserve_edit_steps=1))
    assert executed == []


def test_single_read_batch_and_single_draft_execute_once():
    resources = Resources()
    reads, edits = [], []
    for name in ("a", "b"):
        resources.add("file:" + name, name,
                      lambda name=name: reads.append(name) or name)
    responses = iter([
        {"read": [{"ref": "file:a"}, {"ref": "file:b"}]},
        {"draft": {"action": "edit"}},
        {"summary": "done"},
    ])

    async def call(_):
        return next(responses)

    async def draft(value):
        edits.append(value)
        return {"ok": True}

    result = asyncio.run(resources.complete(call, "task", lambda *_: None,
                                            on_draft=draft, rounds=2))
    assert result == {"summary": "done"}
    assert reads == ["a", "b"]
    assert edits == [{"action": "edit"}]


@pytest.mark.parametrize("decision", [
    {"status": "needs_input"},
    {"decision_request": {"question": "Confirm?"}},
    {"decision_request": {}},
])
def test_automatic_pages_do_not_replace_pending_decision(decision):
    resources = Resources()
    resources.visual_sources["doc:a"] = Path("a.pdf")
    response = {**decision, "required_document_pages": {"ref": "doc:a", "pages": [1]}}
    pages = []

    async def call(_):
        return response.copy()

    async def read_pages(request):
        pages.append(request)
        return {}

    result = asyncio.run(resources.complete(call, "task", lambda *_: None,
                                            page_images={}, on_document_pages=read_pages,
                                            on_unread=lambda *_: None))
    assert result == {**response, "status": "needs_input"}
    assert pages == []


def test_ambiguous_response_is_rejected_without_available_tools():
    async def call(_):
        return {"read": [], "status": "needs_input"}

    with pytest.raises(DomainError, match="多个工具动作或同时包含工具动作"):
        asyncio.run(Resources().complete(call, "task", lambda *_: None))


def test_find_offset_and_terminal_domain_fields_are_allowed():
    resources = Resources()
    requests = iter([{"find": "a", "index_offset": 1},
                     {"summary": "done", "domain_field": "preserved"}])
    observations = []

    async def call(_):
        return next(requests)

    value = asyncio.run(resources.complete(call, "task", lambda *_: None,
                                           on_tool_result=observations.append, rounds=1,
                                           on_draft=lambda _: None))
    assert value["domain_field"] == "preserved"
    assert len(observations) == 1


@pytest.mark.parametrize("with_tools", [False, True])
def test_bare_decision_is_normalized_for_engine(with_tools):
    async def call(_):
        return {"decision_request": {"question": "Confirm?"}}

    async def draft(_):
        pytest.fail("A decision must not execute a tool")

    result = asyncio.run(Resources().complete(
        call, "task", lambda *_: None, on_draft=draft if with_tools else None,
    ))
    assert result == {"status": "needs_input", "decision_request": {"question": "Confirm?"}}


@pytest.mark.parametrize("outcome", ["corrected", "old_checkpoint", "exhausted", "decision"])
def test_mixed_draft_through_engine_retries_safely(tmp_path, monkeypatch, outcome):
    from mas.engine import Runner
    from mas.files import file_bytes, write_batch
    from test_core import FixtureRunner, build_runner

    class DevelopingRunner(FixtureRunner):
        async def model(self, record, system, prompt, **kwargs):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt, **kwargs)
            return await super().model(record, system, prompt, **kwargs)

    store = Store(tmp_path / "mixed.sqlite3")
    runner = build_runner(store, tmp_path, DevelopingRunner)
    runner.update(budget={**runner.data()["budget"], "max_node_steps": 4})
    write_batch(runner.root.parent.parent / "workspace", {"service.py": "def add(a,b): return a-b\n"})
    initial = {"draft": {"action": "edit", "replace": [
        {"path": "service.py", "old": "a-b", "new": "a+b"}]}}
    mixed = {"draft": {"action": "edit", "replace": [
        {"path": "service.py", "old": "a+b", "new": "a + b"}]},
        "files": {"service.py": "should not execute"}}
    corrected = {"draft": mixed["draft"]}
    checkpoint = {"use_checkpoint": True, "files": {}, "summary": "Saved"}
    followup = {"corrected": corrected, "old_checkpoint": checkpoint,
                "exhausted": mixed, "decision": {"decision_request": {"question": "Confirm?"}}}[outcome]
    responses = iter([initial, mixed, followup, checkpoint])
    calls = []

    async def generate(self, *args, **kwargs):
        calls.append(kwargs.get("history", []))
        return {"text": json.dumps(next(responses)), "call_id": f"fixture-{len(calls)}"}

    monkeypatch.setattr(Providers, "generate", generate)
    asyncio.run(runner.run_job())
    node = runner.latest()["implementation"]["data"]
    expected_retries = 2 if outcome == "old_checkpoint" else 1
    assert len([e for e in store.events(runner.id) if e["type"] == "output.retry"]) == expected_retries
    assert node["draft_checkpoint"]["revision"] == (2 if outcome == "corrected" else 1)
    if outcome == "corrected":
        assert runner.data()["status"] == "passed"
        assert b"a + b" in file_bytes(runner.work, "service.py")
        assert len(calls) == 4
    else:
        assert b"a-b" in file_bytes(runner.work, "service.py")
        assert len(calls) == (4 if outcome == "old_checkpoint" else 3)
        if outcome == "decision":
            assert node["status"] == "needs_input"
            assert node["decision_request"]["question"] == "Confirm?"
        else:
            assert node["status"] == "failed"
            assert ("纠错额度已用完" if outcome == "exhausted" else "草稿未产生新修改") in node["error"]


@pytest.mark.parametrize("corrected", [True, False])
def test_last_steps_are_available_for_draft_work_even_after_a_repeated_read(corrected):
    resources = Resources()
    read = {"read": [{"ref": "file:service.py"}]}
    edit = {"draft": {"action": "edit", "files": {"service.py": "VALUE = 1\n"}}}
    final = {"summary": "saved", "files": {}, "use_checkpoint": True}
    responses = iter([read, edit if corrected else read, final])
    requested = []
    changes = []

    async def call(prompt):
        requested.append(prompt)
        return next(responses)

    async def draft(action):
        changes.append(action)
        return {"revision": 1}

    def unexpected_read(*args):
        pytest.fail("A reserved edit step was consumed by a read")

    value = asyncio.run(resources.complete(
        call, "repair task", unexpected_read, rounds=1,
        on_draft=draft, reserve_edit_steps=2,
    ))
    assert "用于保存草稿或执行自检" in requested[1]
    assert changes == ([edit["draft"]] if corrected else [])
    if corrected:
        assert value == final
    else:
        assert value["status"] == "needs_input"


def test_assistant_reuses_saved_summary_in_its_own_scope(tmp_path):
    store = Store(tmp_path / "assistant.sqlite3")
    scope = "first-project"
    messages = [
        store.create(
            "chat", {"role": "user", "content": f"history {i}"}, project_id=scope
        )
        for i in range(18)
    ]
    history = [{**item["data"], "message_id": item["id"]} for item in messages]
    calls = []

    async def model(prompt, **kwargs):
        calls.append(prompt)
        return {"summary": "The confirmed source is A."}

    def reopen():
        assistant = Assistant.__new__(Assistant)
        assistant.store = Store(store.path)
        assistant.providers = Providers(assistant.store)
        assistant.data = {"scope": scope}
        assistant.id = "fixture-job"
        assistant.model = model
        return assistant

    first = asyncio.run(reopen().compact_conversation(history))
    assert asyncio.run(reopen().compact_conversation(history)) == first
    assert len(calls) == 1 and first["conversation"] == history[-10:]
    assert first["earlier_conversation_summary"] == "The confirmed source is A."
    assert store.get(messages[0]["id"])["data"]["content"] == "history 0"


def test_assistant_empty_conversation_needs_no_summary(tmp_path):
    store = Store(tmp_path / "empty-assistant.sqlite3")
    assistant = Assistant.__new__(Assistant)
    assistant.store = store
    assistant.providers = Providers(store)
    assistant.data = {"scope": "new-workspace"}
    assistant.id = "empty-assistant-job"
    assert asyncio.run(assistant.compact_conversation([])) == {"conversation": []}


@pytest.mark.parametrize("valid_summary", [True, False])
def test_assistant_compaction_covers_every_trimmed_message(
    tmp_path, valid_summary,
):
    store = Store(tmp_path / "summary-failure.sqlite3")
    scope = "conversation-scope"
    messages = [
        store.create(
            "chat", {"role": "user", "content": f"decision {i}: " + "约束" * 3000},
            project_id=scope,
        )
        for i in range(18)
    ]
    history = [{**item["data"], "message_id": item["id"]} for item in messages]
    assistant = Assistant.__new__(Assistant)
    assistant.store = store
    assistant.providers = Providers(store)
    assistant.data = {
        "scope": scope, "context_input_tokens": 16384,
        "budget": {"output_tokens": 2048},
    }
    assistant.id = "summary-failure-job"
    summary_requests = []

    async def invalid_summary(prompt, **kwargs):
        summary_requests.append((prompt, kwargs))
        return {"summary": "Earlier decisions are saved."} if valid_summary else {}

    assistant.model = invalid_summary
    if valid_summary:
        result = asyncio.run(assistant.compact_conversation(history))
        assert result["earlier_conversation_summary"].startswith(
            "Earlier decisions are saved."
        )
        assert "摘要未核对截取部分之外的内容" in result["earlier_conversation_summary"]
        assert store.list("conversation_compaction", project_id=scope)[0]["data"]["partial_history"]
        assert result["omitted_conversation_messages"] == 0
        assert result["conversation"][0]["message_id"] in {
            item["id"] for item in messages[14:]
        }
    else:
        with pytest.raises(DomainError, match="较早对话仍有未覆盖的消息"):
            asyncio.run(assistant.compact_conversation(history))
    assert len(summary_requests) == 1
    prompt, options = summary_requests[0]
    assert options["output_limit"] <= 2048
    assert compaction.estimate(prompt) + options["output_limit"] + 256 <= 16384
    assert '"truncated": true' in prompt
    assert store.get(messages[0]["id"])["data"]["content"].startswith("decision 0:")


def test_numbered_replies_survive_reopen_and_are_idempotent(tmp_path):
    path = tmp_path / "harness.sqlite3"
    store = Store(path)
    run = store.create("run", {"status": "needs_input"}, project_id="p")
    nodes = [
        store.create(
            "node",
            {
                "status": "needs_input",
                "attempt": 2,
                "decision_request": {"id": key, "question": key},
            },
            parent_id=run["id"],
        )
        for key in ("levy", "seed")
    ]
    store = Store(path)
    with pytest.raises(DomainError):
        answer(store, run["id"], {"levy": "Use SFU", "wrong": "none"})
    assert store.get(nodes[0]["id"])["data"]["status"] == "needs_input"
    payload = {"levy": "Use the SFU definition"}
    first = answer(store, run["id"], payload)
    assert answer(Store(path), run["id"], payload)["version"] == first["version"]
    assert first["data"]["confirmed_decisions"][0]["node_id"] == nodes[0]["id"]
    assert store.get(nodes[1]["id"])["data"]["status"] == "needs_input"
    assert len(store.events(run["id"])) == 1


def test_reply_while_other_nodes_run_keeps_worker_lease(tmp_path):
    store = Store(tmp_path / "live.sqlite3")
    run = store.create("run", {"status": "running"}, project_id="p")
    node = store.create(
        "node",
        {
            "status": "needs_input",
            "decision_request": {"id": "question", "question": "Which source?"},
        },
        parent_id=run["id"],
    )
    store.enqueue(run["id"])
    store.claim("original-worker")
    assert (
        answer(store, run["id"], {"question": "Source A"})["data"]["status"]
        == "running"
    )
    assert store.get(node["id"])["data"]["status"] == "pending"
    assert store.heartbeat(run["id"], "original-worker")


def test_old_tool_context_is_replaced_but_recent_results_stay():
    resources = Resources()
    for index in range(12):
        resources.add(str(index), str(index), lambda i=index: f"{i:02d}" * 2000)
    requests = []
    saved = []

    async def call(prompt):
        requests.append(prompt)
        if len(requests) > 4:
            return {"summary": "finished"}
        start = (len(requests) - 1) * 3
        return {"read": [{"ref": str(i)} for i in range(start, start + 3)]}

    def record_result(data):
        saved.append(data)
        return f"tool:{len(saved)}"

    async def compact(prefix, previous):
        async def model(prompt):
            assert "tool:1" in prompt
            return {"summary": "read source tool:1"}

        return await compaction.summarize(model, prefix, previous)

    result = asyncio.run(
        resources.complete(
            call,
            "Task",
            lambda *_: None,
            rounds=5,
            context_tokens=12000,
            on_tool_result=record_result,
            compact=compact,
        )
    )
    assert result["summary"] == "finished"
    assert len(saved) == 4 and saved[0][0]["text"].startswith("000000")
    assert "read source tool:1" in requests[-1] and "000000000000" not in requests[-1]
    assert "090909090909" in requests[-1]


def test_search_only_sends_public_terms_and_keeps_external_evidence(monkeypatch):
    sent = []
    monkeypatch.setenv("MAS_TAVILY_API_KEY", "fake-search-key")

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        @property
        def content(self):
            return self

        async def iter_chunked(self, _):
            yield b'{"results":[{"url":"https://www.sfu.ca/~ssurjano/levy.html","title":"Levy","content":"Definition"}]}'

    class Session(Response):
        def __init__(self, **kwargs):
            pass

        def post(self, url, **kwargs):
            sent.append((url, kwargs))
            return Response()

    monkeypatch.setattr(public_search.aiohttp, "ClientSession", Session)
    assert "error" in asyncio.run(public_search.search("C:\\private.txt", []))
    assert "error" in asyncio.run(
        public_search.search("secret-credential", ["secret-credential"])
    )
    assert not sent
    result = asyncio.run(public_search.search("Levy benchmark function SFU", []))
    assert sent[0][1]["json"]["query"] == "Levy benchmark function SFU"
    assert sent[0][1]["allow_redirects"] is False
    assert result["sources"][0]["id"].startswith("source:")
    assert result["sources"][0]["excerpt"] == "Definition"
    assert "fake-search-key" not in str(result)


def test_readonly_check_hint_uses_empty_file_map():
    resources = Resources()
    prompts = []

    async def call(prompt):
        prompts.append(prompt)
        return {"summary": "done"}

    asyncio.run(resources.complete(
        call, "task", lambda *_: None, on_check=lambda _: None,
    ))
    assert '"check":{"action":"regression","files":{}}' in prompts[0]
    assert "草稿文件全文" not in prompts[0]


def test_todo_write_is_forwarded_and_acknowledged():
    resources = Resources()
    prompts, seen = [], []

    async def on_todo(value):
        seen.append(value)
        return {"counts": {"pending": 1, "in_progress": 0, "completed": 0}}

    async def call(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {"todo_write": [{"content": "核对数据", "status": "pending"}]}
        return {"summary": "done"}

    result = asyncio.run(
        resources.complete(call, "task", lambda *_: None, on_todo=on_todo)
    )
    assert result == {"summary": "done"}
    assert seen == [[{"content": "核对数据", "status": "pending"}]]
    assert '"todo_write"' in prompts[0]


def test_todo_write_may_accompany_a_final_submission():
    resources = Resources()
    seen = []

    async def on_todo(value):
        seen.append(value)
        return {"counts": {"pending": 0, "in_progress": 0, "completed": 1}}

    async def call(_):
        return {
            "todo_write": [{"content": "核对数据", "status": "completed"}],
            "summary": "done",
        }

    result = asyncio.run(
        resources.complete(call, "task", lambda *_: None, on_todo=on_todo)
    )
    assert result == {"summary": "done"}
    assert seen == [[{"content": "核对数据", "status": "completed"}]]


def test_todo_write_may_accompany_another_tool_action():
    resources = Resources()
    resources.add("file:a", "a", lambda: "content")
    prompts, seen = [], []

    async def on_todo(value):
        seen.append(value)
        return {"counts": {"pending": 1, "in_progress": 0, "completed": 0}}

    async def call(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {
                "todo_write": [{"content": "读取资料", "status": "in_progress"}],
                "read": [{"ref": "file:a"}],
            }
        return {"summary": "done"}

    result = asyncio.run(
        resources.complete(call, "task", lambda *_: None, on_todo=on_todo)
    )
    assert result == {"summary": "done"}
    assert seen == [[{"content": "读取资料", "status": "in_progress"}]]
    assert '"todo_write"' in prompts[1]
    assert '"text": "content"' in prompts[1]


def test_todo_write_does_not_excuse_mixed_tool_and_final_fields():
    resources = Resources()
    resources.add("file:a", "a", lambda: "content")

    async def on_todo(_):
        return {"counts": {}}

    async def call(_):
        return {
            "todo_write": [{"content": "核对数据", "status": "pending"}],
            "read": [{"ref": "file:a"}],
            "summary": "done",
        }

    with pytest.raises(ModelOutputError, match="多个工具动作或同时包含工具动作"):
        asyncio.run(
            resources.complete(call, "task", lambda *_: None, on_todo=on_todo)
        )
