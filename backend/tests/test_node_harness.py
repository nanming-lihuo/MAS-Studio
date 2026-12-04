import asyncio

import pytest

from mas import compaction, public_search
from mas.assistant import Assistant
from mas.config import DomainError
from mas.decisions import answer
from mas.providers import Providers
from mas.resources import Resources
from mas.store import Store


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
