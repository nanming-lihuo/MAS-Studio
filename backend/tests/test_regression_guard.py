"""A rejected check is not a lost edit. Never execute the tagged response."""

import asyncio
import json

import pytest

from mas.engine import Runner, _parse_error_may_contain_edit, _verified_regression_retry
from mas.node_draft import NodeDraft
from mas.providers import ModelOutputError, json_output
from mas.resources import Resources
from mas.security import digest
from mas.store import Store
from test_core import build_runner


TAG = "<tool_call>regression</tool_call>"


@pytest.mark.parametrize("text", [
    TAG + TAG, TAG + '{"draft":{"action":"edit"}}', "prefix" + TAG,
    "<tool_call>regression", "<tool_call>draft.edit</tool_call>",
    "<tool_call>regression<param_key>files</param_key></tool_call>",
])
def test_unknown_or_mixed_tag_remains_ambiguous(text):
    assert _parse_error_may_contain_edit(text)


def prepared(tmp_path):
    store = Store(tmp_path / "guard.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    node = runner.new_node(definition)
    draft = NodeDraft(runner, node, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    return store, runner, node, draft


def test_rejected_check_waits_for_real_retry_and_accepts_unchanged_checkpoint(tmp_path, monkeypatch):
    with pytest.raises(ModelOutputError):
        json_output(TAG, strict_node_envelope=True)
    store, runner, node, draft = prepared(tmp_path)
    (runner.work / "tests").mkdir()
    (runner.work / "tests/test_service.py").write_text(
        "import unittest, service\nclass TestService(unittest.TestCase):\n"
        "    def test_value(self): self.assertEqual(service.VALUE, 1)\n", encoding="utf-8",
    )
    replies = iter([TAG, '{"draft":{"action":"run","check":"regression"}}',
                    '{"use_checkpoint":true,"files":{},"summary":"checked"}'])

    async def generate(*args, **kwargs):
        text = next(replies)
        if text.startswith('{"draft"'):
            assert not store.get(node["id"])["data"].get("development_checks")
        return {"text": text, "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(node))
    state = store.get(node["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert not state.get("interrupted_edit_guard")
    assert state["draft_checkpoint"]["revision"] == 1
    assert len(state["development_checks"]) == 1
    assert state["development_checks"][0]["passed"] is True
    assert state["submission_checks"][0]["passed"] is True
    assert any("回归标签未执行" in e["data"].get("content", "") for e in store.events(runner.id))


def test_historical_guard_requires_same_draft_and_confirmed_retry(tmp_path):
    store, runner, node, draft = prepared(tmp_path)
    call = store.create("call", {"node_id": node["id"], "output": TAG, "status": "completed"},
                        parent_id=runner.id, project_id=runner.project["id"])
    guard = {"revision": 1, "tool_steps": 0, "trigger_call_id": call["id"],
             "files_hash": digest(json.dumps(draft.files, sort_keys=True, separators=(",", ":")))}
    step = {"id": "test", "status": "succeeded", "effects": ["draft:run"]}
    node = store.patch(node["id"], {"tool_steps": [step]})
    event = {"kind": "invalid_response", "call_id": call["id"]}
    store.event(runner.id, "node.session_message", event, node["id"])
    draft.record_check({"action": "regression", "passed": True})
    assert not _verified_regression_retry(store, node, guard, draft)
    store.event(runner.id, "node.tool_result", step, "another-node")
    assert not _verified_regression_retry(store, node, guard, draft)
    store.event(runner.id, "node.tool_result", step, node["id"])
    assert _verified_regression_retry(store, node, guard, draft)
    assert not _verified_regression_retry(store, node, dict(guard, files_hash="changed"), draft)
    store.patch(call["id"], {"status": "failed"})
    assert not _verified_regression_retry(store, node, guard, draft)
    store.patch(call["id"], {"status": "completed", "output": TAG + TAG})
    assert not _verified_regression_retry(store, node, guard, draft)
    store.patch(call["id"], {"output": TAG})
    store.event(runner.id, "node.session_message", dict(event, call_id="unknown"), node["id"])
    assert not _verified_regression_retry(store, node, guard, draft)


SHORT_TAG = (
    "<tool_call>draft<param_key>action</param_key><param_value>run</param_value>"
    "<param_key>check</param_key><param_value>short</param_value>"
    "<param_key>target</param_key><param_value>service.py</param_value></tool_call>"
)


def test_short_tag_is_unequivocally_not_edit_but_still_invalid():
    assert not _parse_error_may_contain_edit(SHORT_TAG)
    with pytest.raises(ModelOutputError):
        json_output(SHORT_TAG, strict_node_envelope=True)


@pytest.mark.parametrize("text", [SHORT_TAG * 2, "edit first " + SHORT_TAG, SHORT_TAG[:-12],
                                  SHORT_TAG.replace("service.py", "../../service.py"),
                                  SHORT_TAG.replace(">run<", ">edit<")])
def test_short_like_tag_with_ambiguity_retains_guard(text):
    assert _parse_error_may_contain_edit(text)


def test_repeated_short_format_failure_is_bounded_without_dispatch(tmp_path, monkeypatch):
    store, runner, node, draft = prepared(tmp_path)
    calls = []

    async def generate(*args, **kwargs):
        calls.append(1)
        return {"text": SHORT_TAG, "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(node))
    state = store.get(node["id"])["data"]
    assert state["status"] == "failed"
    assert len(calls) == 2
    assert not state.get("interrupted_edit_guard")
    assert not state.get("development_checks")
    assert state["draft_checkpoint"]["revision"] == 1


def test_rejected_short_then_valid_retry_runs_once_without_draft_edit(tmp_path, monkeypatch):
    store, runner, node, draft = prepared(tmp_path)
    runner.project["data"].update(delivery_entry="service.py", delivery_outputs=[],
                                  execution_config={"short_args": []})
    (runner.work / "tests").mkdir()
    (runner.work / "tests/test_service.py").write_text(
        "import unittest, service\nclass TestService(unittest.TestCase):\n"
        "    def test_value(self): self.assertEqual(service.VALUE, 1)\n", encoding="utf-8",
    )
    replies = iter([SHORT_TAG, '{"draft":{"action":"run","check":"short","target":"service.py"}}',
                    '{"use_checkpoint":true,"files":{},"summary":"checked"}'])

    async def generate(*args, **kwargs):
        text = next(replies)
        if text.startswith('{"draft"'):
            assert not store.get(node["id"])["data"].get("development_checks")
        return {"text": text, "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(node))
    state = store.get(node["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert [(r["action"], r["passed"]) for r in state["development_checks"]] == [("short", True)]
    receipt = state["draft_checkpoint"]["last_check_receipt"]
    assert receipt["check"] == "short" and receipt["passed"] is True
    assert receipt["revision"] == 1 and len(receipt["workspace_sha256"]) == 64
    assert receipt["draft_sha256"] == state["draft_checkpoint"]["last_edit_receipt"]["draft_sha256"]
    assert state["draft_checkpoint"]["revision"] == 1
    assert not state.get("interrupted_edit_guard")



def test_receipts_prove_real_edit_and_separate_check_without_stale_pass(tmp_path, monkeypatch):
    from datetime import datetime

    store, runner, node, draft = prepared(tmp_path)
    first = draft.status()["last_edit_receipt"]
    assert first["node_id"] == node["id"]
    assert first["role"] == "implementation"
    assert datetime.fromisoformat(first["at"]).utcoffset() is not None
    assert first["changed_paths"] == ["service.py"]
    assert first["revision"] == 1
    assert len(first["draft_sha256"]) == 64
    assert "VALUE = 1" not in repr(first)
    draft.record_check({"passed": True, "action": "short"})
    assert draft.status()["last_check_receipt"] is None
    draft.record_check({"passed": True, "action": "short", "checked_workspace_hash": "a" * 64})
    check = draft.status()["last_check_receipt"]
    assert check["draft_sha256"] == first["draft_sha256"]
    assert check["workspace_sha256"] == "a" * 64
    assert check["revision"] == 1
    assert draft.status()["last_edit_receipt"] == first
    no_change = asyncio.run(draft.tool({"action": "edit", "files": dict(draft.files)}))
    assert "error" in no_change
    draft.edit({"files": {"service.py": "VALUE = 2\n"}})
    second = draft.status()["last_edit_receipt"]
    assert second["revision"] == 2
    assert second["draft_sha256"] != first["draft_sha256"]
    assert draft.status()["last_check_receipt"] is None
    assert draft.status()["last_check"] is None
    events = [(e["type"], e["data"]["revision"]) for e in store.events(runner.id)
              if e["type"] in {"draft.edit_receipt", "draft.check_receipt"}]
    assert events == [("draft.edit_receipt", 1), ("draft.check_receipt", 1),
                      ("draft.edit_receipt", 2)]
