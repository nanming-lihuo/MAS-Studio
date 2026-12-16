"""JSON examples are prompt illustrations, never actions or authorization."""
import json

import pytest

from mas import prompt_examples as ex
from mas.assistant import apply_graph_patch
from mas.graph import template
from mas.planning_validation import candidate
from mas.providers import json_output
from mas.prompts import stage_instruction


def example_values(prompt):
    return [json_output(line.split("): ", 1)[1], strict_node_envelope=True)
            for line in prompt.splitlines() if line.startswith("Format example (")]


def test_draft_examples_require_real_checkpoint_and_short_setup():
    base = example_values(ex.draft_examples("python", has_checkpoint=False, short_configured=False))
    assert base == [
        {"draft": {"action": "edit", "files": {"example.py": "value = 5\n"}}},
        {"draft": {"action": "edit", "replace": [
            {"path": "example.py", "old": "value = 4", "new": "value = 5"}]}},
        {"draft": {"action": "run", "check": "syntax", "target": "example.py"}},
        {"draft": {"action": "run", "check": "regression"}},
    ]
    configured = example_values(ex.draft_examples("python", has_checkpoint=True, short_configured=True))
    assert configured == [*base, {"draft": {"action": "run", "check": "short"}}, ex.CHECKPOINT]
    assert all("command" not in v.get("draft", {}) for v in configured)


@pytest.mark.parametrize("kind,profile,executor", [
    ("requirements", "standard", "python"), ("report", "adaptive", "python"),
    ("review", "patch", "python"), ("review", "standard", "python"),
    ("artifact_review", "adaptive", "python"), ("tests", "direct", "python"),
    ("tests", "standard", "node"), ("tests", "light", "java"),
])
def test_role_examples_are_parseable_and_do_not_mix_tools(kind, profile, executor):
    prompt = stage_instruction({"id": kind, "kind": kind, "title": "Fixture", "role": "Fixture"}, executor, profile)
    value, = example_values(prompt)
    assert isinstance(value["files"], dict) and isinstance(value["summary"], str)
    assert not set(value).intersection({"draft", "check", "delegate", "run_delivery", "use_checkpoint"})
    if kind == "artifact_review":
        assert set(value) == {"files", "summary", "verdict", "issues"} and not value["files"]
    if kind == "tests":
        assert any(f.startswith(("tests/", "src/test/java/")) for f in value["files"])
        assert value["summary"] == "Pending execution."


def test_adaptive_design_and_patch_examples_meet_current_plan_validators():
    value, = example_values(ex.graph_example("adaptive"))
    checked = candidate(json.dumps(value), "adaptive")
    assert not checked["issues"] and checked["check"]["valid"]
    delta, = example_values(ex.graph_patch_example())
    graph = template("adaptive")
    assert apply_graph_patch(graph, delta["graph_patch"]) == graph
    advice, = example_values(ex.advice_example())
    assert not candidate(json.dumps(advice), "adaptive", require_graph=False)["issues"]


@pytest.mark.parametrize("value", [ex.REPAIR, ex.SUMMARY, ex.CHECKPOINT, ex.CHAT,
                                    ex.PROJECT_CHAT, ex.CLARIFICATION, ex.TRANSCRIPT])
def test_inert_response_examples_roundtrip_strictly(value):
    assert example_values(ex.example("fixture", value)) == [value]


def test_runner_prompts_for_legal_edit_after_rejected_tag(tmp_path, monkeypatch):
    import asyncio
    from test_regression_guard import prepared
    from mas.node_draft import NodeDraft
    from mas.resources import Resources

    store, runner, node, _ = prepared(tmp_path)
    calls = []
    tag = "<tool_call>draft<param_key>action</param_key><param_value>edit</param_value></tool_call>"
    replies = [tag, '{"draft":{"action":"edit","files":{"service.py":"VALUE = 2\\n"}}}',
               '{"use_checkpoint":true,"files":{},"summary":"saved"}']

    async def generate(*args, **kwargs):
        calls.append((args[2], args[3], kwargs.get("history")))
        if len(calls) == 2:
            assert NodeDraft(runner, node, Resources()).files == {"service.py": "VALUE = 1\n"}
            prompt_and_history = str(calls[-1])
            assert "illustration only" in prompt_and_history and "draft edit: new file" in prompt_and_history
        return {"text": replies[len(calls) - 1], "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    try:
        asyncio.run(runner.stage(node))
        result = store.get(node["id"])["data"]
        assert result["status"] == "completed", result.get("error")
        assert result["draft_checkpoint"]["revision"] == 2
        retries = [e["data"].get("content", "") for e in store.events(runner.id)
                   if e["data"].get("kind") == "format_retry"]
        assert any("draft edit: new file" in item for item in retries)
        assert len(calls) == 3
    finally:
        store.close()

@pytest.mark.parametrize("case", ["ambiguous", "unknown-then-edit", "edit", "replace", "regression", "short", "short-unconfigured"])
def test_runner_retry_current_request_has_only_the_applicable_example(case, tmp_path, monkeypatch):
    import asyncio
    from test_regression_guard import prepared, TAG, SHORT_TAG

    store, runner, node, _ = prepared(tmp_path)
    if case == "short":
        runner.project["data"].update(delivery_entry="service.py", delivery_outputs=[],
                                      execution_config={"short_args": []})
    raw = {
        "ambiguous": '{"response": "unfinished',
        "unknown-then-edit": '{"response": "unfinished',
        "edit": '{"draft":{"action":"edit","files":{"service.py":"unfinished',
        "replace": '{"draft":{"action":"edit","replace":[{"path":"service.py","old":"1","new":"unfinished',
        "regression": TAG,
        "short": SHORT_TAG,
        "short-unconfigured": SHORT_TAG,
    }[case]
    sent = []

    async def generate(*args, **kwargs):
        sent.append((args[3], kwargs.get("history") or []))
        # Rejected responses are never executed; deliberately stop at the existing format cap.
        response = ('{"draft":{"action":"edit","files":{"service.py":"unfinished'
                    if case == "unknown-then-edit" and len(sent) == 2 else raw)
        return {"text": response, "call_id": f"fixture-{len(sent)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    try:
        asyncio.run(runner.stage(node))
        state = store.get(node["id"])["data"]
        assert state["status"] == "failed"
        assert len(sent) == 2
        msg, history = sent[-1]
        retry_messages = [item for item in [*(i["content"] for i in history), msg]
                          if "Format example (" in item]
        assert len(retry_messages) == 1
        actual, = example_values(retry_messages[0])
        if case in {"ambiguous", "unknown-then-edit", "short-unconfigured"}:
            assert actual == ex.CLARIFY_DRAFT_RETRY
        else:
            phase = {"edit": "file-edit", "replace": "replace"}.get(case, case)
            assert [actual] == example_values(ex.draft_example(phase))
        assert state["draft_checkpoint"]["revision"] == 1
        assert not state.get("development_checks")
    finally:
        store.close()
