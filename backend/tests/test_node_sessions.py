import asyncio
import copy
import json

import pytest

from mas.config import CallTokenBudgetExceeded, DomainError
from mas import compaction
from mas.decisions import answer
from mas.engine import Runner, _legacy_guard_has_only_readonly_parse_failures, _parse_error_may_contain_edit
from mas.node_session import NodeSession
from mas.node_draft import NodeDraft
from mas.providers import ModelOutputError, OutputLimitReached, ProviderFailure, Providers, RepeatedOutput, json_output
from mas.runtime_model import amend as switch_model
from mas.resources import Resources, ResourceLimitExceeded
from mas.budgets import amend as amend_budget
from mas.security import digest
from mas.resume import instruction_for_node, resume_run
from mas.store import Store
from mas.tool_runtime import ToolRuntime
from mas.files import write_batch, file_bytes
from test_core import build_runner, FixtureRunner


@pytest.mark.parametrize('text', [
    'Let me read the test file before patching.',
    '准备修改 X[test_end:]，确认 "日期" 之后再保存。',
])
def test_explanatory_text_without_object_does_not_claim_edit(text):
    assert not _parse_error_may_contain_edit(text)
    with pytest.raises(ModelOutputError):
        json_output(text, strict_node_envelope=True)


@pytest.mark.parametrize('suffix', [' trailing explanation', ' prin'])
def test_readonly_json_with_plain_trailing_text_is_not_edit_ambiguous(suffix):
    text = '{"search":{"query":"check"}}' + suffix
    assert not _parse_error_may_contain_edit(text)
    with pytest.raises(ModelOutputError):
        json_output(text, strict_node_envelope=True)


@pytest.mark.parametrize('suffix', [
    ' {"draft":{"action":"edit"}}',
    ' example {"draft":{"action":"edit"}}',
    ' <tool_call>{"draft":{}}</tool_call>',
])
def test_readonly_json_with_trailing_tool_syntax_remains_ambiguous(suffix):
    assert _parse_error_may_contain_edit('{"search":{"query":"check"}}' + suffix)


def test_legacy_guard_recovery_requires_only_verified_readonly_parse_failures(tmp_path):
    store = Store(tmp_path / "legacy-guard-recovery.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    session = NodeSession(store, record, runner.providers.secrets())
    safe = store.create("call", {"output": '{"search":{"query":"helper"}} print',
                                 "status": "completed", "node_id": record["id"]},
                        project_id=runner.project["id"], parent_id=runner.id, id="call-safe")
    session.append("assistant", "该响应无法解析", kind="invalid_response", call_id=safe["id"])
    guard = {"revision": 1, "tool_steps": 0}
    assert _legacy_guard_has_only_readonly_parse_failures(store, store.get(record["id"]), guard)

    unsafe = store.create("call", {"output": '{"draft":{"action":"edit"}} trailing',
                                   "status": "completed", "node_id": record["id"]},
                          project_id=runner.project["id"], parent_id=runner.id, id="call-unsafe")
    session.append("assistant", "另一个响应无法解析", kind="invalid_response", call_id=unsafe["id"])
    assert not _legacy_guard_has_only_readonly_parse_failures(store, store.get(record["id"]), guard)


def test_stage_clears_legacy_false_positive_guard_and_accepts_saved_checkpoint(tmp_path, monkeypatch):
    store = Store(tmp_path / "stage-legacy-guard.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    session = NodeSession(store, store.get(record["id"]))
    session.start("implementation test")
    call = store.create(
        "call", {"output": '{"search":{"query":"helper"}} print',
                 "status": "completed", "node_id": record["id"]},
        project_id=runner.project["id"], parent_id=runner.id, id="legacy-invalid-read",
    )
    session.append("assistant", "Invalid response retained", kind="invalid_response", call_id=call["id"])
    store.patch(record["id"], {"interrupted_edit_guard": {"revision": 1, "tool_steps": 0}})

    async def model(*args, **kwargs):
        return {"files": {"service.py": "VALUE = 1\n"}, "summary": "saved draft"}

    monkeypatch.setattr(runner, "model", model)
    asyncio.run(runner.stage(store.get(record["id"])))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state.get("interrupted_edit_guard") is None
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert any(event["type"] == "output.recovery_guard_cleared" for event in store.events(runner.id))


def test_stage_preserves_legacy_guard_for_ambiguous_edit_response(tmp_path, monkeypatch):
    store = Store(tmp_path / "stage-legacy-ambiguous-guard.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    session = NodeSession(store, store.get(record["id"]))
    session.start("implementation test")
    call = store.create(
        "call", {"output": '{"draft":{"action":"edit"}} trailing',
                 "status": "completed", "node_id": record["id"]},
        project_id=runner.project["id"], parent_id=runner.id, id="legacy-invalid-edit",
    )
    session.append("assistant", "Invalid response retained", kind="invalid_response", call_id=call["id"])
    guard = {"revision": 1, "tool_steps": 0}
    store.patch(record["id"], {"interrupted_edit_guard": guard})

    async def model(*args, **kwargs):
        return {"use_checkpoint": True, "files": {}, "summary": "saved draft"}

    monkeypatch.setattr(runner, "model", model)
    asyncio.run(runner.stage(store.get(record["id"])))
    state = store.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert state["interrupted_edit_guard"] == guard
    assert "草稿未产生新修改" in state["error"]


def test_empty_draft_ambiguity_does_not_block_direct_file_submission(tmp_path, monkeypatch):
    store = Store(tmp_path / "empty-draft-ambiguity.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    replies = iter([
        '{"draft":{"action":"edit","files":',
        json.dumps({"files": {"service.py": "VALUE = 1\n"}, "summary": "complete"}),
    ])

    async def generate(*args, **kwargs):
        return {"text": next(replies), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(store.get(record["id"])))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state.get("interrupted_edit_guard") is None
    # Without saved work there is no guard; the direct submission is the
    # re-issued request and passes the ordinary stage validation.
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_empty_draft_guard_blocks_checkpoint_without_new_files(tmp_path, monkeypatch):
    store = Store(tmp_path / "empty-draft-guard.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    replies = iter([
        '{"draft":{"action":"edit","files":',
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "done"}),
    ])

    async def generate(*args, **kwargs):
        return {"text": next(replies), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(store.get(record["id"])))
    state = store.get(record["id"])["data"]
    # An ambiguous request may still hide an intended edit even when nothing
    # is saved yet, so an empty checkpoint cannot claim completion.
    assert state["status"] == "failed"
    assert "没有已保存的草稿" in state["error"]
    assert state["interrupted_edit_guard"] is not None
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize("fix_escape", [True, False])
def test_document_escape_retry_after_tool_format_error(tmp_path, fix_escape):
    class RetryRunner(FixtureRunner):
        calls = 0

        async def model(self, record, system, prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise ModelOutputError("节点回复包含多个工具动作")
            if self.calls == 2 or not fix_escape:
                return json_output(
                    r'{"files":{"docs/report.md":"采用 \(e\) 表示误差。"},"summary":"报告"}',
                    strict_node_envelope=True,
                )
            return {"files": {"docs/report.md": "采用 e 表示误差。"}, "summary": "报告"}

    store = Store(tmp_path / "document-escape.sqlite3")
    runner = build_runner(store, tmp_path, RetryRunner)
    definition = {
        "id": "report", "kind": "document", "mode": "single",
        "title": "报告", "role": "写报告", "agent_id": "writer", "depends_on": [],
    }
    record = runner.ensure_node(definition, 1)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert runner.calls == 3
    assert state["status"] == ("completed" if fix_escape else "failed")
    retries = [e["data"]["message"] for e in store.events(runner.id) if e["type"] == "output.retry"]
    assert len(retries) == 2 and "非法反斜杠转义" in retries[-1]


@pytest.mark.parametrize('outcome', ['fixed', 'format_exhausted', 'checks_exhausted', 'provider_unknown'])
def test_implementation_submission_and_format_retry_budgets_are_independent(tmp_path, monkeypatch, outcome):
    class RetryRunner(FixtureRunner):
        calls = 0

        async def model(self, record, system, prompt, **kwargs):
            self.calls += 1
            if self.calls == 2:
                if outcome == 'provider_unknown':
                    raise ProviderFailure('供应商结果未知', 502)
                raise ModelOutputError('JSON 格式错误', 502)
            if outcome == 'format_exhausted' and self.calls == 3:
                raise ModelOutputError('JSON 格式错误', 502)
            return {'files': {'service.py': f'value = {self.calls}\n'}, 'summary': 'draft'}

    store = Store(tmp_path / 'retry.sqlite3')
    runner = build_runner(store, tmp_path, RetryRunner)
    definition = next(n for n in runner.data()['graph']['nodes'] if n['kind'] == 'implementation')
    record = runner.ensure_node(definition, 1)
    session = NodeSession(store, record)
    session.start('implementation')
    checks = []
    monkeypatch.setattr(runner, 'implementation_checks', lambda *args: [{'action': 'short'}])

    async def check(record, request, submission=False):
        passed = outcome == 'fixed' and len(checks) == 2
        result = {'action': 'short', 'attempt': 1, 'passed': passed, 'log': f'log-{len(checks) + 1}', 'excerpt': 'failure'}
        checks.append(result)
        store.patch(record['id'], {'submission_checks': checks[:]})
        return result

    monkeypatch.setattr(runner, 'check_development_draft', check)
    asyncio.run(runner.stage(record))
    state = store.get(record['id'])['data']
    assert state['session_id'] == session.id
    assert state['submission_checks'] == checks
    if outcome == 'fixed':
        assert runner.calls == 4 and [c['passed'] for c in checks] == [False, False, True]
        assert state['status'] == 'completed'
        assert (runner.work / 'service.py').read_text(encoding='utf-8') == 'value = 4\n'
    else:
        assert state['status'] == ('waiting_provider' if outcome == 'provider_unknown' else 'failed')
        assert runner.calls == {'format_exhausted': 3, 'checks_exhausted': 4, 'provider_unknown': 2}[outcome]
        assert len(checks) == (3 if outcome == 'checks_exhausted' else 1)
        assert state['draft_checkpoint']['revision'] == len(checks)
        assert not (runner.work / 'service.py').exists()
        if outcome == 'format_exhausted':
            assert '输出格式纠错额度已用完' in state['error']
        if outcome == 'checks_exhausted':
            assert '提交前短测仍未通过' in state['error'] and 'log-3' in state['error']
    assert len([e for e in store.events(runner.id) if e['type'] == 'output.retry']) == (0 if outcome == 'provider_unknown' else 1)


def test_context_update_sends_changed_fields_and_old_sessions_get_full_refresh(tmp_path):
    store = Store(tmp_path / 'context-delta.sqlite3')
    runner = build_runner(store, tmp_path)
    definition = runner.data()['graph']['nodes'][0]
    session = NodeSession(store, runner.ensure_node(definition, 1))
    original = {'requirements': [{'id': 'REQ1', 'text': 'KEEP THIS LONG ORIGINAL REQUIREMENT'}],
                'candidate_version': 'v1', 'upstream': []}
    session.bind_context(original)
    assert not session.messages()
    session.bind_context({**original, 'candidate_version': 'v2'})
    update = session.messages()[-1]['content']
    assert '"candidate_version": "v2"' in update
    assert 'KEEP THIS LONG ORIGINAL REQUIREMENT' not in update
    assert 'evidence:requirements' in update
    assert store.get(session.id)['data']['context_field_hashes']

    # An existing session without field hashes must not infer what its older
    # context contained; its next update gets a complete refresh.
    with store.connect(transaction=True) as db:
        row = db.execute('SELECT data FROM objects WHERE id=?', (session.id,)).fetchone()
        state = json.loads(row['data'])
        state.pop('context_field_hashes')
        db.execute('UPDATE objects SET data=? WHERE id=?', (json.dumps(state), session.id))
    session.bind_context({**original, 'candidate_version': 'v3'})
    assert 'KEEP THIS LONG ORIGINAL REQUIREMENT' in session.messages()[-1]['content']


def test_exhausted_node_tool_steps_do_not_trigger_format_retry(tmp_path):
    class ToolBudgetRunner(FixtureRunner):
        calls = 0

        async def model(self, record, system, prompt):
            self.calls += 1
            raise ResourceLimitExceeded('节点工具步骤预算已用尽（max_node_steps）', 409)

    store = Store(tmp_path / 'tool-budget.sqlite3')
    runner = build_runner(store, tmp_path, ToolBudgetRunner)
    definition = next(
        item for item in runner.data()['graph']['nodes']
        if item['kind'] == 'implementation'
    )
    record = runner.ensure_node(definition, 1)
    asyncio.run(runner.stage(record))
    assert runner.calls == 1
    assert store.get(record['id'])['data']['status'] == 'budget_exhausted'
    assert not any(event['type'] == 'output.retry' for event in store.events(runner.id))


def test_exhausted_resource_rounds_have_an_actionable_limit(tmp_path):
    resources = Resources()
    resources.add('doc:fixture', 'fixture', lambda: 'evidence')
    calls = []

    async def read_again(prompt):
        calls.append(prompt)
        return {'read': [{'ref': 'doc:fixture'}]}

    with pytest.raises(ResourceLimitExceeded, match='max_resource_rounds'):
        asyncio.run(resources.complete(
            read_again, 'task', lambda *_: None, rounds=0,
        ))
    assert len(calls) == 1


def test_resource_round_limit_can_resume_original_run_after_budget_amendment(
    tmp_path, monkeypatch,
):
    class ResumingRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record['data']['stage_id'] == 'requirements':
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    store = Store(tmp_path / 'resource-resume.sqlite3')
    runner = build_runner(store, tmp_path, ResumingRunner)
    runner.update(budget={**runner.data()['budget'], 'max_resource_rounds': 1})
    responses = iter([
        {'find': 'service'},
        {'find': 'service'},
        {'files': {'docs/requirements.md': '# Requirement\nAdd two numbers'},
         'summary': 'Requirements captured',
         'requirements': [{'id': 'REQ1', 'text': 'add', 'acceptance': '2+3=5'}]},
    ])
    calls = []

    async def generate(self, *args, **kwargs):
        calls.append(args[3])
        return {'text': json.dumps(next(responses)), 'call_id': f'fixture-{len(calls)}'}

    monkeypatch.setattr(Providers, 'generate', generate)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'budget_exhausted'
    assert len(calls) == 2
    first_node = runner.latest()['requirements']
    assert len(first_node['data']['tool_steps']) == 1
    assert not any(event['type'] == 'output.retry' for event in store.events(runner.id))
    store.finish(runner.id, 'test-worker')
    amended = amend_budget(store, runner.id, {'max_resource_rounds': 2})
    resumed_record = resume_run(store, amended, {}, '', [])
    assert resumed_record['id'] == runner.id
    assert resumed_record['data']['status'] == 'queued'
    assert store.claim('new-worker') == runner.id
    resumed = ResumingRunner(Store(store.path), runner.id, 'new-worker')
    asyncio.run(resumed.run_job())
    assert resumed.data()['status'] == 'passed', resumed.data()
    assert len(calls) == 3
    assert resumed.latest()['requirements']['id'] == first_node['id']


def test_older_long_tool_result_is_projected_as_readable_artifact(tmp_path):
    store = Store(tmp_path / "tool-projection.sqlite3")
    runner = build_runner(store, tmp_path)
    definition = runner.data()["graph"]["nodes"][0]
    node = runner.ensure_node(definition, 1)
    session = NodeSession(store, node)
    session.start("Read the source")
    path = f"runs/{runner.id}/artifacts/{node['id']}/attempt-1/tools/first.json"
    old = "A" * 9000
    session.tool_result([{"ref": "candidate-file:long.py", "text": old}], path)
    for marker in ("B", "C"):
        session.tool_result([{"text": marker * 6000}], path.replace("first", marker))

    projected = json.dumps(asyncio.run(session.project()), ensure_ascii=False)
    assert old not in projected
    assert "artifact:" + path in projected
    assert "candidate-file:long.py" in projected
    assert "9000" in projected
    assert "B" * 6000 in projected and "C" * 6000 in projected
    assert any(old in message["content"] for message in session.messages())


def test_source_stays_visible_until_context_pressure_requires_archiving(tmp_path):
    store = Store(tmp_path / "visible.sqlite3")
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    session = NodeSession(store, node)
    session.start("Read and edit the source")
    path = f"runs/{runner.id}/artifacts/{node['id']}/attempt-1/tools/first.json"
    for marker in ("first", "second", "third"):
        session.tool_result([{"ref": "file:source.py", "text": marker * 1500}], path)
    visible = json.dumps(asyncio.run(session.project(input_limit=128000)))
    assert all(marker * 1500 in visible for marker in ("first", "second", "third"))
    pressured = session.project_tool_results(session.messages(), input_limit=10000)
    assert "omitted_characters" in json.dumps(pressured)
    assert "first" * 1500 in json.dumps(session.messages())


def test_large_window_still_caps_repeated_archived_tool_bodies(tmp_path):
    store = Store(tmp_path / 'large-window-tools.sqlite3')
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    session = NodeSession(store, node)
    session.start('Inspect earlier source and keep the latest observations')
    path = f"runs/{runner.id}/artifacts/{node['id']}/attempt-1/tools/"
    for index in range(12):
        session.tool_result([{'ref': f'file:part-{index}.py', 'text': chr(65 + index) * 6000}],
                            path + f'{index}.json')
    projected = json.dumps(asyncio.run(session.project(input_limit=128000)), ensure_ascii=False)
    assert 'A' * 6000 not in projected
    assert 'artifact:' + path + '0.json' in projected
    assert f"session:{session.id}:" in projected
    assert 'K' * 6000 in projected and 'L' * 6000 in projected
    assert 'A' * 6000 in json.dumps(session.messages())


def test_nested_old_check_logs_shrink_without_losing_status_and_provenance(tmp_path):
    store = Store(tmp_path / "nested-projection.sqlite3")
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    session = NodeSession(store, node)
    path = f"runs/{runner.id}/artifacts/{node['id']}/attempt-1/tools/check.json"
    log = "FAILURE LOG " * 1000
    check = {"passed": False, "exit_codes": [1], "log": "logs/check.txt", "excerpt": log}
    session.tool_result([{"draft": {"revision": 7, "last_check": check}}], path)
    for marker in ("B", "C"):
        session.tool_result([{"text": marker * 6000}], path.replace("check", marker))
    projected = session.project_tool_results(session.messages())
    first = json.loads(projected[0]["content"].split("\n", 1)[1])
    saved = first["result"][0]["draft"]
    assert saved["revision"] == 7
    assert saved["last_check"]["passed"] is False
    assert saved["last_check"]["exit_codes"] == [1]
    assert saved["last_check"]["log"] == "logs/check.txt"
    assert saved["last_check"]["excerpt"] == {"omitted_characters": len(log)}
    assert first["ref"] == "artifact:" + path
    assert log in json.dumps(session.messages())


def test_status_and_cache_pointers_do_not_evict_source_when_pressure_is_bounded(tmp_path):
    store = Store(tmp_path / "pointer.sqlite3")
    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    session = NodeSession(store, node)
    path = f"runs/{runner.id}/artifacts/{node['id']}/attempt-1/tools/first.json"
    session.tool_result([{"ref": "file:needed.py", "text": "SOURCE" * 1000}], path)
    session.tool_result([{"text": "OLDER" * 10000}], path)
    session.tool_result([{"already_read": True, "cached_ref": "read-cache:one"}], path)
    session.tool_result([{"draft": {"revision": 0}}], path)
    projected = session.project_tool_results(session.messages(), 15000)
    assert "SOURCE" * 1000 in json.dumps(projected)
    assert "OLDER" * 10000 not in json.dumps(projected)


def test_literal_search_explains_unsupported_alternatives():
    resources = Resources()
    resources.add("file:main.py", "main.py", lambda: "def first(): pass\ndef second(): pass")
    result = resources.search("first|second", "", ())
    assert result["matches"] == []
    assert "字面匹配" in result["note"]


def test_batch_search_uses_exact_current_source_in_one_tool_round():
    resources = Resources()
    resources.add("file:main.py", "main.py", lambda: "def first(): pass\ndef second(): pass")
    resources.add("read-cache:old", "main.py", lambda: pytest.fail("searched stale cache"))
    replies = iter([
        {"search": {"queries": ["FIRST", "second", "missing"], "scope": "file:main.py"}},
        {"summary": "done"},
    ])
    observed = []

    async def call(prompt):
        return next(replies)

    asyncio.run(resources.complete(
        call, "task", lambda *args: None, rounds=1, on_tool_result=observed.extend,
    ))
    assert observed == [{
        "results": [
            {"query": "first", "matches": [{"ref": "file:main.py", "line": 1}]},
            {"query": "second", "matches": [{"ref": "file:main.py", "line": 2}]},
            {"query": "missing", "matches": []},
        ],
        "limited": False,
    }]


def test_failed_check_focus_uses_current_draft_paths_and_stops_after_edit(tmp_path):
    store = Store(tmp_path / "focus.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(node for node in runner.data()["graph"]["nodes"] if node["kind"] == "implementation")
    record = runner.ensure_node(definition, 1)
    draft = NodeDraft(runner, record, Resources())
    scratch = runner.root.resolve() / ".development-test"
    draft.save({
        "revision": 1,
        "files": {"service.py": "def main():\n    return run()\n"},
        "last_check": {
            "passed": False,
            "log": "check.log",
            "excerpt": (
                f'  File "{scratch / "service.py"}", line 2, in main\n'
                f'  File "{tmp_path / "service.py"}", line 1, in external\n'
            ),
        },
    })
    assert draft.failure_locations() == [{
        "ref": "file:service.py", "failure_line": 2, "symbol_in_trace": "main",
        "start_line": 1, "end_line": 2, "source_excerpt": "def main():\n    return run()",
    }]
    draft.edit({"replace": [{"path": "service.py", "old": "return run()", "new": "return 42"}]})
    assert draft.failure_locations() == []


def test_draft_replace_accepts_crlf_anchor_from_source_reader(tmp_path):
    store = Store(tmp_path / "draft-newlines.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(node for node in runner.data()["graph"]["nodes"] if node["kind"] == "implementation")
    record = runner.ensure_node(definition, 1)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "def main():\n    return 1\n"}})
    draft.edit({"replace": [{"path": "service.py", "old": "def main():\r\n    return 1",
                             "new": "def main():\r\n    return 2"}]})
    assert draft.files["service.py"] == "def main():\n    return 2\n"


def test_retry_instruction_only_reaches_the_interrupted_nodes(tmp_path):
    store = Store(tmp_path / "resume-scope.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    runner.update(status="failed", instruction="Project requirement")
    store.finish(runner.id, "test-worker")
    definitions = runner.data()["graph"]["nodes"]
    impl = runner.ensure_node(next(x for x in definitions if x["kind"] == "implementation"), 1)
    tests = runner.ensure_node(next(x for x in definitions if x["kind"] == "tests"), 1)
    store.patch(impl["id"], {"status": "failed"})
    resumed = resume_run(
        store, store.get(runner.id), {"instruction": "Submit the saved checkpoint"},
        "Submit the saved checkpoint", [], scope_instruction=True,
    )["data"]
    assert instruction_for_node(resumed, impl) == "Project requirement\n\nSubmit the saved checkpoint"
    assert instruction_for_node(resumed, tests) == "Project requirement"
    assert "Submit the saved checkpoint" in runner.context(impl)
    assert "Submit the saved checkpoint" not in runner.context(tests)


@pytest.mark.parametrize("read_current", [True, False])
def test_review_requires_reading_the_current_candidate_before_a_verdict(tmp_path, monkeypatch, read_current):
    store = Store(tmp_path / "review-proof.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    snapshot = tmp_path / "candidate"
    write_batch(snapshot, {"service.py": "def add(a, b): return a + b\n"})
    runner.update(candidate_version="new-version", candidate_snapshot=str(snapshot))
    runner.providers.save("fixture", {"base_url": "https://example.com", "protocol": "responses", "model": "fixture", "api_key": "fixture"})
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "review")
    node = runner.ensure_node(definition, 1)
    store.patch(node["id"], {"context_documents": [{"ref": "candidate-file:service.py", "candidate_version": "old-version", "characters": 100}]})
    final = {"verdict": "changes_requested", "issues": [{"file": "service.py"}], "summary": "checked", "files": {}}
    responses = iter([{"read": [{"ref": "candidate-file:service.py"}]}, final] if read_current else [final])

    async def generate(*args, **kwargs):
        return {"text": json.dumps(next(responses)), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    if read_current:
        assert asyncio.run(runner.model(node, "system", "review"))["summary"] == "checked"
    else:
        with pytest.raises(DomainError, match="尚未读取本次冻结候选"):
            asyncio.run(runner.model(node, "system", "review"))


def test_nodes_share_locations_for_the_same_frozen_candidate(tmp_path, monkeypatch):
    store = Store(tmp_path / "shared-locations.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    snapshot = tmp_path / "snapshot"
    write_batch(snapshot, {"service.py": "DO_NOT_INLINE_SOURCE = 1\n"})
    runner.update(candidate_version="current", candidate_snapshot=str(snapshot))
    runner.providers.save("fixture", {
        "base_url": "https://example.com", "protocol": "responses",
        "model": "fixture", "api_key": "fixture",
    })
    nodes = runner.data()["graph"]["nodes"]
    previous = runner.ensure_node(nodes[0], 1)
    current = runner.ensure_node(
        next(node for node in nodes if node["kind"] == "implementation"), 1
    )
    store.patch(previous["id"], {"context_documents": [
        {"ref": "candidate-file:service.py", "candidate_version": "current", "lines": [8, 12]},
        {"ref": "candidate-file:service.py", "candidate_version": "current", "offset": 10, "characters": 15},
        {"ref": "candidate-file:service.py", "candidate_version": "stale", "lines": [35, 40]},
        {"ref": "candidate-file:outside.py", "candidate_version": "current", "lines": [60, 72]},
    ]})
    requests = []

    async def generate(*args, **kwargs):
        requests.append(args[2])
        return {"text": '{"summary":"done"}', "call_id": "locations"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.model(current, "system", "task"))
    system = requests[0]
    assert '"ref": "candidate-file:service.py", "lines": [8, 12]' in system
    assert '"offset": 10, "characters": 15' in system
    assert "[35, 40]" not in system
    assert "outside.py" not in system
    assert "DO_NOT_INLINE_SOURCE" not in system


def test_active_model_switch_applies_to_next_call_in_same_node(tmp_path, monkeypatch):
    store = Store(tmp_path / "active-model.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    runner.providers.save(
        "fixture",
        {
            "base_url": "https://example.com",
            "protocol": "responses",
            "model": "fixture",
            "api_key": "test-model-switch-key",
        },
    )
    runner.update(status="running")
    definition = next(
        node for node in runner.data()["graph"]["nodes"] if node["kind"] == "implementation"
    )
    node = runner.ensure_node(definition, 1)
    seen = []

    async def generate(*args, **kwargs):
        seen.append((args[1], kwargs["max_output"]))
        if len(seen) == 1:
            switch_model(
                store,
                runner.id,
                "fixture",
                "replacement-model",
                "auto",
                False,
                32000,
                4096,
            )
            response = {"draft": {"action": "status"}}
        else:
            response = {"files": {"service.py": "VALUE = 1\n"}, "summary": "done"}
        return {"text": json.dumps(response), "call_id": f"active-switch-{len(seen)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    value = asyncio.run(runner.model(node, "system", "task"))
    assert value["summary"] == "done"
    assert seen == [("fixture", 2048), ("replacement-model", 4096)]
    assert runner.data()["status"] == "running"


def test_format_retry_uses_short_history_without_losing_confirmed_replies(tmp_path):
    store = Store(tmp_path / "format-retry.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Verify all outputs")
    session.append("user", "Confirmed input source", kind="human_reply")
    session.append("user", "old body " + "x" * 15000, kind="tool_result")
    for i in range(7):
        session.append("user", f"tool step {i}", kind="tool_result")
    session.append("user", "Return one valid JSON request", kind="format_retry")

    async def summarize(prefix, previous):
        pytest.fail("no extra model request should be needed for this retry")

    projection = asyncio.run(session.project(summarize, 8000))
    sent = "\n".join(message["content"] for message in projection)
    assert "Verify all outputs" in sent
    assert "Confirmed input source" in sent
    assert "old body" not in sent
    assert projection[-1]["content"] == "Return one valid JSON request"
    assert any("old body" in message["content"] for message in session.messages())


@pytest.mark.parametrize("failure", ["empty", "output_limit", "reservation"])
def test_failed_compaction_is_not_sent_twice_and_session_is_renewed(tmp_path, failure):
    store = Store(tmp_path / "renew.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Keep all agreed outputs")
    session.append("user", "Confirmed seed 42", kind="human_reply", decision_id="seed")
    for i in range(10):
        session.append("user", str(i) + "x" * 1800, kind="tool_result")
    old_id = session.id
    calls = []

    async def summarize(prefix, previous):
        calls.append(prefix)
        if failure == "reservation":
            async def over_budget(_prompt):
                raise CallTokenBudgetExceeded("摘要请求预留额度不足")

            return await compaction.summarize(over_budget, prefix, previous)
        if failure == "output_limit":
            async def capped_provider(prompt):
                error = OutputLimitReached("摘要输出触顶")
                error.call_id = "summary-cap"
                raise error

            return await compaction.summarize(capped_provider, prefix, previous)
        return None

    if failure == "empty":
        with pytest.raises(DomainError):
            asyncio.run(session.project(summarize, input_limit=6000))
    projection = asyncio.run(session.project(summarize, input_limit=6000))
    if failure == "output_limit":
        event = next(event for event in store.events(run["id"])
                     if event["type"] == "node.session_compaction_output_limit")
        assert event["data"]["call_id"] == "summary-cap"
    if failure == "reservation":
        assert any(event["type"] == "node.session_compaction_budget"
                   for event in store.events(run["id"]))
    assert len(calls) == 1
    assert session.id != old_id
    assert store.get(node["id"])["data"]["session_id"] == session.id
    with store.connect() as db:
        count = db.execute(
            "SELECT count(*) FROM events WHERE type='node.session_message' "
            "AND json_extract(data,'$.session_id')=?", (old_id,),
        ).fetchone()[0]
    assert count == 12
    assert "Confirmed seed 42" in json.dumps(projection)
    assert "Keep all agreed outputs" in json.dumps(projection)


def test_third_successful_compaction_renews_without_losing_the_task(tmp_path):
    store = Store(tmp_path / "three-compactions.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Preserve output contract")
    store.patch(session.id, {"compaction_count": 2})
    for i in range(10):
        session.append("user", str(i) + "x" * 1800, kind="tool_result")
    old_id = session.id

    async def summarize(prefix, previous):
        return "Verified handoff. Read old evidence if needed."

    asyncio.run(session.project(summarize, input_limit=6000))
    assert old_id != session.id
    restored = NodeSession(store, store.get(node["id"]))
    assert restored.id == session.id
    projected = json.dumps(asyncio.run(restored.project()))
    assert "Verified handoff" in projected and "Preserve output contract" in projected
    assert store.get(session.id)["data"]["previous_session_id"] == old_id


@pytest.mark.parametrize("reread_evidence", [False, True])
def test_read_cache_reuses_same_version_but_rereads_changed_content(tmp_path, reread_evidence):
    store = Store(tmp_path / "reads.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    text = ["ORIGINAL_CONTENT"]
    observed = []

    async def read_once(ref):
        session.append("user", "Read the current version", kind="continuation")
        resources = Resources()
        resources.add(ref, "service.py", lambda: text[0])
        replies = iter([{"read": [{"ref": ref}]}, {"summary": "done"}])

        async def call(prompt):
            return next(replies)

        def capture(result):
            observed.extend(result)

        return await resources.complete(call, "task", lambda *args: None,
                                        rounds=2, session=session, on_tool_result=capture,
                                        reread_evidence=reread_evidence)

    asyncio.run(read_once("file:service.py"))
    asyncio.run(read_once("candidate-file:service.py"))
    text[0] = "CHANGED_CONTENT"
    asyncio.run(read_once("file:service.py"))
    assert any(item.get("already_read") for item in observed) is not reread_evidence
    assert [item.get("text") for item in observed].count("ORIGINAL_CONTENT") == (2 if reread_evidence else 1)
    assert any(item.get("text") == "CHANGED_CONTENT" for item in observed)


def test_large_configured_window_is_used_for_the_node_session(tmp_path, monkeypatch):
    store = Store(tmp_path / "window.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    runner.update(context_input_tokens=128000)
    record = runner.new_node(next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"))
    limits = []
    project = NodeSession.project

    async def capture(self, summarize=None, input_limit=None):
        limits.append(input_limit)
        return await project(self, summarize, input_limit)

    async def generate(*args, **kwargs):
        return {"text": '{"summary":"done","files":{"service.py":"VALUE=1"}}', "call_id": "window-call"}

    monkeypatch.setattr(NodeSession, "project", capture)
    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.model(record, "system", "task"))
    assert limits[0] == 128000 - 2048 - 4096


def test_python_outline_and_symbol_return_only_the_requested_definition():
    resources = Resources()
    resources.add("file:module.py", "module.py", lambda: (
        "HEADER = 1\nclass Solver:\n    def run(self):\n        return 42\nTAIL = 9\n"
    ))
    replies = iter([
        {"read": [{"ref": "file:module.py", "outline": True}]},
        {"read": [{"ref": "file:module.py", "symbol": "Solver.run"}]},
        {"files": {}, "summary": "done"},
    ])
    observed = []

    async def call(prompt):
        return next(replies)

    def capture(items):
        observed.extend(items)

    asyncio.run(resources.complete(call, "task", lambda *args: None,
                                   rounds=3, on_tool_result=capture))
    assert observed[0]["symbols"][1]["symbol"] == "Solver.run"
    assert observed[1]["lines"] == [3, 4]
    assert "return 42" in observed[1]["text"] and "TAIL" not in observed[1]["text"]


def test_long_source_requires_a_located_range_before_returning_body():
    resources = Resources()
    resources.add("file:module.py", "module.py", lambda: "\n".join(
        f"value_{index} = {index}" for index in range(1, 351)
    ) + "\n")
    replies = iter([
        {"read": [{"ref": "file:module.py"}]},
        {"search": {"query": "value_320", "scope": "module.py"}},
        {"read": [{"ref": "file:module.py", "start_line": 320, "end_line": 322}]},
        {"summary": "done"},
    ])
    observed = []

    async def call(_prompt):
        return next(replies)

    asyncio.run(resources.complete(call, "task", lambda *args: None,
                                   rounds=4, on_tool_result=observed.extend))
    assert "超过 300 行" in observed[0]["error"]
    assert "text" not in observed[0]
    assert observed[-1]["lines"] == [320, 322]
    assert "value_320" in observed[-1]["text"]


def test_pending_session_only_replays_unprocessed_model_responses(tmp_path):
    store = Store(tmp_path / "pending.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    result = {"status": "needs_input", "decision_request": {"question": "Which input?"}}
    session.response(result)
    assert session.pending() == result
    session.human_question({"id": "scope", "question": "Which input?"})
    assert session.pending() is None
    session.append("assistant", "Preserved error pointer", kind="invalid_response")
    assert session.pending() is None


def test_truncated_draft_edit_cannot_close_old_checkpoint(tmp_path, monkeypatch):
    store = Store(tmp_path / "short-handoff.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    requests = []
    raw = [
        json.dumps({"draft": {"action": "edit", "files": {"service.py": "VALUE = 1\n"}}}),
        '{"draft":{"action":"edit","replace":[{"path":"service.py","old":"VALUE = 1","new":"VALUE =',
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved draft",
                    "handoff": {"saved_files": ["invented.py"],
                                "pending_verification": "Adam compatibility pending",
                                "next_step": "Review check results"}}),
    ]

    async def generate(*args, **kwargs):
        requests.append((args[3], kwargs.get("history")))
        return {"text": raw[min(len(requests) - 1, len(raw) - 1)], "call_id": f"handoff-{len(requests)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    result = store.get(record["id"])["data"]
    assert result["status"] == "failed"
    assert "草稿未产生新修改" in result["error"]
    assert len(result["tool_steps"]) == 1
    assert len(requests) == 4
    assert result["draft_checkpoint"]["revision"] == 1
    assert result.get("checkpoint_handoff") is None
    assert not (runner.work / "invented.py").exists()
    assert not (runner.work / "service.py").exists()


def test_wrapped_tool_executes_once_before_publishing(tmp_path, monkeypatch):
    store = Store(tmp_path / "wrapped-tool.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    edit = {"action": "edit", "files": {"service.py": "VALUE = 1\n"}}
    replies = iter([
        '<tool_call>' + json.dumps({"draft": edit}) + '</tool_call>',
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved edit"}),
    ])
    edits = []
    original_edit = NodeDraft.edit

    def track_edit(self, request):
        edits.append(request)
        return original_edit(self, request)

    async def generate(*args, **kwargs):
        return {"text": next(replies), "call_id": "wrapped"}

    monkeypatch.setattr(NodeDraft, "edit", track_edit)
    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    result = store.get(record["id"])["data"]
    assert result["status"] == "completed", result.get("error")
    assert edits == [edit]
    assert len(result["tool_steps"]) == 1
    assert result["draft_checkpoint"]["revision"] == 1
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 1\n"


@pytest.mark.parametrize("invalid", [
    '<tool_call>{"draft":{"action":"edit","files":{"service.py":"BAD"}}}',
    '<tool_call>{"draft":{"action":"edit","files":{"service.py":"BAD"}}}</tool_call>'
    '<tool_call>{"draft":{"action":"edit","files":{"service.py":"BAD"}}}</tool_call>',
    json.dumps({"draft": {"action": "edit", "files": {"service.py": "BAD"}}, "read": []}),
    json.dumps({"draft": {"action": "edit", "files": {"service.py": "BAD"}},
                "status": "needs_input", "decision_request": {"question": "Proceed?"}}),
], ids=["unclosed-tag", "multiple-envelopes", "multiple-actions", "action-and-decision"])
def test_invalid_tool_requires_valid_reissue_before_publishing(tmp_path, monkeypatch, invalid):
    store = Store(tmp_path / "invalid-wrapped-tool.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    edit = {"action": "edit", "files": {"service.py": "VALUE = 2\n"}}
    replies = iter([invalid, json.dumps({"draft": edit}),
                    json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved edit"})])
    edits = []
    requests = []
    original_edit = NodeDraft.edit

    def track_edit(self, request):
        edits.append(request)
        return original_edit(self, request)

    async def generate(*args, **kwargs):
        if len(requests) == 1:
            assert edits == []
            state = store.get(record["id"])["data"]
            assert not state.get("tool_steps")
            assert not state.get("draft_checkpoint")
            assert not (runner.work / "service.py").exists()
        requests.append(args[3])
        return {"text": next(replies), "call_id": f"invalid-{len(requests)}"}

    monkeypatch.setattr(NodeDraft, "edit", track_edit)
    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    result = store.get(record["id"])["data"]
    assert result["status"] == "completed", result.get("error")
    assert len(requests) == 3
    assert edits == [edit]
    assert len(result["tool_steps"]) == 1
    assert result["draft_checkpoint"]["revision"] == 1
    assert len([event for event in store.events(runner.id) if event["type"] == "output.retry"]) == 1
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 2\n"


@pytest.mark.parametrize("extra", [
    {"status": "needs_input", "decision_request": {"question": "Proceed?"}},
    {"delete_files": ["service.py"]},
    {"handoff": {"pending_verification": "check", "decision_request": {"question": "Proceed?"}}},
    {"handoff": {"next_step": {"draft": {"action": "run"}}}},
    {"handoff": {"saved_files": ["x"] * 21}},
    {"handoff": {"pending_verification": "x" * 2001}},
    {"handoff": {"next_step": "run\x00command"}},
    {"handoff": ["unexpected"]},
    {"use_checkpoint": False}, {"files": {"injected.py": "bad"}}, {"summary": " "},
])
def test_handoff_rejects_control_or_unbounded_fields(tmp_path, monkeypatch, extra):
    store = Store(tmp_path / "rejected-handoff.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({'files': {'service.py': 'VALUE = 1\n'}})
    reply = {"use_checkpoint": True, "files": {}, "summary": "Saved"} | extra
    async def generate(*args, **kwargs):
        return {"text": json.dumps(reply), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    with pytest.raises(ModelOutputError):
        asyncio.run(runner.model(record, 'system', 'handoff', handoff_only=True))
    result = store.get(record["id"])["data"]
    assert result["status"] != "completed"
    assert result.get("checkpoint_handoff") is None
    assert not (runner.work / "service.py").exists()
    assert not (runner.work / "injected.py").exists()
    assert result["draft_checkpoint"]["revision"] == 1


@pytest.mark.parametrize(("summary", "marker"), [
    ("Saved fixture-private-token-78432", "fixture-private-token-78432"),
    ("oversized-marker-" + "x" * 2001, "oversized-marker-"),
    ("control-marker-\x00-invalid", "control-marker-"),
])
def test_handoff_rejects_unsafe_summary_without_leaking(tmp_path, monkeypatch, summary, marker):
    store = Store(tmp_path / "unsafe-summary.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({'files': {'service.py': 'VALUE = 1\n'}})
    monkeypatch.setattr(runner.providers, "secrets", lambda: ["fixture-private-token-78432"])

    async def generate(*args, **kwargs):
        return {"text": json.dumps({"use_checkpoint": True, "files": {}, "summary": summary}), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    with pytest.raises(ModelOutputError):
        asyncio.run(runner.model(record, 'system', 'handoff', handoff_only=True))
    result = store.get(record["id"])["data"]
    events = store.events(runner.id)
    assert result["status"] != "completed"
    assert result.get("checkpoint_handoff") is None
    assert result["draft_checkpoint"]["revision"] == 1
    assert marker not in json.dumps(result, ensure_ascii=False)
    assert marker not in json.dumps(events, ensure_ascii=False)
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize('max_steps', [0, 1])
@pytest.mark.parametrize('text_field', ['summary', 'handoff'])
def test_clean_saved_checkpoint_can_be_delivered_without_tool_steps(tmp_path, monkeypatch, max_steps, text_field):
    store = Store(tmp_path / 'clean-handoff.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    runner.update(budget={**runner.data()['budget'], 'max_node_steps': max_steps})
    definition = next(n for n in runner.data()['graph']['nodes'] if n['kind'] == 'implementation')
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({'files': {'service.py': 'VALUE = 1\n'}})

    async def generate(*args, **kwargs):
        return {'text': json.dumps({'use_checkpoint': True, 'files': {}, text_field: 'Saved'}), 'call_id': 'clean'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.stage(record))
    state = store.get(record['id'])['data']
    assert state['status'] == 'completed', state.get('error')
    assert state['summary'] == 'Saved'
    assert not state.get('unresolved_model_output')
    assert (runner.work / 'service.py').read_text(encoding='utf-8') == 'VALUE = 1\n'


def test_explicit_valid_handoff_preserves_unverified_metadata(tmp_path, monkeypatch):
    store = Store(tmp_path / 'explicit-handoff.sqlite3')
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()['graph']['nodes'] if n['kind'] == 'implementation')
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({'files': {'service.py': 'VALUE = 1\n'}})

    async def generate(*args, **kwargs):
        return {'text': json.dumps({'use_checkpoint': True, 'files': {}, 'summary': 'Saved',
                                    'handoff': {'pending_verification': 'Still pending'}}), 'call_id': 'fixture'}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    value = asyncio.run(runner.model(record, 'system', 'handoff', handoff_only=True))
    assert value['files']['service.py'] == 'VALUE = 1\n'
    handoff = store.get(record['id'])['data']['checkpoint_handoff']
    assert handoff['unverified'] is True
    assert handoff['information']['pending_verification'] == 'Still pending'


def test_guarded_handoff_does_not_record_unverified_metadata(tmp_path, monkeypatch):
    store = Store(tmp_path / "guarded-handoff.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": {"revision": 1, "tool_steps": 0}})

    async def generate(*args, **kwargs):
        return {"text": json.dumps({"use_checkpoint": True, "files": {}, "summary": "saved",
                                    "handoff": {"pending_verification": "pending"}}), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.model(store.get(record["id"]), "system", "handoff", handoff_only=True))
    assert not store.get(record["id"])["data"].get("checkpoint_handoff")
    assert not any(e["type"] == "node.checkpoint_handoff" for e in store.events(runner.id))


def test_handoff_without_saved_draft_is_rejected(tmp_path, monkeypatch):
    store = Store(tmp_path / "empty-handoff.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)

    async def generate(*args, **kwargs):
        return {"text": json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved",
                                    "handoff": {"pending_verification": "Still pending"}}),
                "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    with pytest.raises(DomainError, match="没有已保存的草稿"):
        asyncio.run(runner.model(record, "system", "handoff", handoff_only=True))
    assert "checkpoint_handoff" not in store.get(record["id"])["data"]


def test_test_node_can_correct_an_empty_checkpoint(tmp_path, monkeypatch):
    store = Store(tmp_path / "test-checkpoint.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "tests")
    record = runner.new_node(definition)
    replies = iter([
        {"use_checkpoint": True, "files": {}, "summary": "Saved"},
        {"status": "needs_input", "decision_request": {
            "question": "Which source file is the observed data?",
            "reason": "The candidate contains synthetic input.",
            "options": ["Provide the original dataset"],
        }},
    ])

    async def generate(*args, **kwargs):
        return {"text": json.dumps(next(replies)), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    assert store.get(record["id"])["data"]["status"] == "needs_input"
    assert len([event for event in store.events(runner.id) if event["type"] == "output.retry"]) == 1


def test_repeated_output_cannot_force_checkpoint_handoff(tmp_path, monkeypatch):
    store = Store(tmp_path / "handoff-check-failure.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    outputs = iter([
        json.dumps({"draft": {"action": "edit", "files": {"service.py": "VALUE = 1\n"}}}),
        '{"files": {',
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved",
                    "handoff": {"pending_verification": "Compatibility unresolved"}}),
        '{"files": {',
    ])
    async def generate(*args, **kwargs):
        text = next(outputs)
        if text == '{"files": {':
            raise RepeatedOutput('模型输出重复', 502)
        return {"text": text, "call_id": "fixture"}

    async def fail_check(record, request, submission=False):
        assert submission
        return {"passed": False, "action": "short", "error": "failed check"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    monkeypatch.setattr(runner, "implementation_checks", lambda *args: [{}])
    monkeypatch.setattr(runner, "check_development_draft", fail_check)
    asyncio.run(runner.stage(record))
    result = store.get(record["id"])["data"]
    assert result["status"] != "completed"
    assert result["checkpoint_handoff"] is None
    assert not any(e["type"] == "node.checkpoint_handoff" for e in store.events(runner.id))
    assert result["draft_checkpoint"]["revision"] == 1
    assert result["draft_checkpoint"]["last_check"] is None
    assert not (runner.work / "service.py").exists()


def test_repeated_output_can_continue_after_valid_local_edits(tmp_path, monkeypatch):
    store = Store(tmp_path / "handoff-repair.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    outputs = iter([
        json.dumps({"draft": {"action": "edit", "files": {"service.py": "VALUE = 1\n"}}}),
        '{"files": {',
        json.dumps({"draft": {"action": "edit", "replace": [
            {"path": "service.py", "old": "VALUE = 1", "new": "VALUE = 15"}]}}),
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Saved"}),
        json.dumps({"draft": {"action": "edit", "replace": [
            {"path": "service.py", "old": "VALUE = 15", "new": "VALUE = 2"}]}}),
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Repaired"}),
    ])
    checks = iter([False, True])
    async def generate(*args, **kwargs):
        text = next(outputs)
        if text == '{"files": {':
            raise RepeatedOutput('模型输出重复', 502)
        return {"text": text, "call_id": "fixture"}

    async def check(record, request, submission=False):
        return {"passed": next(checks), "action": "short", "error": "failed check"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    monkeypatch.setattr(runner, "implementation_checks", lambda *args: [{}])
    monkeypatch.setattr(runner, "check_development_draft", check)
    asyncio.run(runner.stage(record))
    result = store.get(record["id"])["data"]
    assert result["status"] == "completed", result.get("error")
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert not any(e["type"] == "node.checkpoint_handoff" for e in store.events(runner.id))


def test_duplicated_read_and_wait_reply_can_recover_only_the_read():
    read = '{"read":[{"ref":"candidate-file:service.py"}]}'
    status = '{"status":"needs_input","decision_request":{"question":"先返回资料"},"files":{}}'
    recovered = []
    callback = lambda: recovered.append(True)
    assert json_output(read + status, on_read_footer=callback) == json.loads(read)
    assert recovered == [True]
    with pytest.raises(DomainError):
        json_output(read + '{"draft":{"action":"edit"}}', on_read_footer=callback)


@pytest.mark.parametrize("retry_succeeds", [True, False])
def test_output_limit_recovery_preserves_saved_edit(tmp_path, monkeypatch, retry_succeeds):
    class IncrementalRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    store = Store(tmp_path / "resume-edit.sqlite3")
    runner = build_runner(store, tmp_path, IncrementalRunner)
    runner.update(budget={**runner.data()["budget"], "max_node_steps": 2})
    write_batch(
        runner.root.parent.parent / "workspace",
        {"service.py": "# Keep this comment\ndef add(a,b): return a-b\n"},
    )
    messages = []

    async def generate(self, *args, **kwargs):
        messages.append((args[2], kwargs["history"], args[3]))
        if len(messages) == 2 or (len(messages) == 3 and not retry_succeeds):
            raise OutputLimitReached("模型报告达到输出上限")
        if (len(messages) == 3 and retry_succeeds) or (len(messages) == 4 and not retry_succeeds):
            return {"text": json.dumps({"draft": {"action": "edit", "replace": [
                {"path": "service.py", "old": "a+b", "new": "a + b"},
            ]}}), "call_id": "edit-3"}
        value = (
            {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "a-b", "new": "a+b"}],
                }
            }
            if len(messages) == 1
            else {"use_checkpoint": True, "files": {}, "summary": "Retained edit"}
        )
        return {"text": json.dumps(value), "call_id": f"edit-{len(messages)}"}

    monkeypatch.setattr(Providers, "generate", generate)
    asyncio.run(runner.run_job())
    if retry_succeeds:
        assert runner.data()["status"] == "passed", runner.data()
        assert len(messages) == 4
        assert b"a + b" in file_bytes(runner.work, "service.py")
        return
    assert len(messages) == 3
    assert runner.data()["status"] == "waiting_provider"
    node = runner.latest()["implementation"]
    assert node["data"]["draft_checkpoint"]["revision"] == 1
    assert b"a-b" in file_bytes(runner.work, "service.py")

    store.finish(runner.id, "test-worker")
    reopened = Store(store.path)
    resume_run(reopened, reopened.get(runner.id), {}, "", [])
    assert reopened.claim("resumed-worker") == runner.id
    resumed = IncrementalRunner(reopened, runner.id, "resumed-worker")
    asyncio.run(resumed.run_job())
    assert resumed.data()["status"] == "passed", resumed.data()
    assert resumed.latest()["implementation"]["id"] == node["id"]
    assert len(messages) == 5


@pytest.mark.parametrize("bad_output", [
    '{"read":[{"ref":"file:service.py"}]}}',
    '这是一段无法作为平台请求解析的说明文字。',
    'Let me read the test file before patching.',
    '准备修改 X[test_end:]，确认 "日期" 之后再保存。',
    '{"status":"incomplete","summary":"unfinished"}}}',
    '{"use_checkpoint":true,"files":{},"summary":"done"}}}',
])
def test_non_edit_parse_error_retries_checkpoint_in_real_stage(tmp_path, monkeypatch, bad_output):
    store = Store(tmp_path / "non-edit-format.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    outputs = iter([bad_output, json.dumps({"use_checkpoint": True, "files": {}, "summary": "saved"})])

    async def generate(*args, **kwargs):
        return {"text": next(outputs), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert not state.get("interrupted_edit_guard")
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_invalid_decision_and_later_format_error_recover_to_delivery(tmp_path, monkeypatch):
    class RecoveryRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    store = Store(tmp_path / "automatic-recovery.sqlite3")
    runner = build_runner(store, tmp_path, RecoveryRunner)
    runner.project["data"].update(delivery_entry="service.py", delivery_outputs=["result.csv"])
    script = (
        "from pathlib import Path\n"
        "def add(a, b): return a + b\n"
        "if __name__ == '__main__':\n"
        "    Path('result.csv').write_text('sum\\n5\\n', encoding='utf-8')\n"
    )
    replies = iter([
        json.dumps({"status": "needs_input", "summary": "Saved the progress summary", "files": {}}),
        json.dumps({"draft": {"action": "edit", "files": {"service.py": script}}}),
        "I will now submit the saved checkpoint.",
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "Submit the saved implementation"}),
    ])

    async def generate(*args, **kwargs):
        return {"text": next(replies), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    state = runner.data()
    assert state["status"] == "passed", state.get("message")
    assert state["delivery_check"]["passed"]
    assert state["delivery_check"]["outputs"][0]["path"] == "result.csv"
    node = runner.latest()["implementation"]["data"]
    assert node["attempt"] == 1 and node["draft_checkpoint"]["revision"] == 1
    events = store.events(runner.id)
    assert sum(event["type"] == "output.retry" for event in events) == 2
    assert not any(event["type"] == "node.needs_input" for event in events)
    assert not state.get("confirmed_decisions")


def test_terminal_extra_brace_repaired_in_real_stage(tmp_path, monkeypatch):
    store = Store(tmp_path / "terminal-repair.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    calls = []

    async def generate(*args, **kwargs):
        calls.append(1)
        return {"text": '{"use_checkpoint":true,"files":{},"summary":"done"}}', "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert len(calls) == 1
    assert any(e["type"] == "output.format_repaired" for e in store.events(runner.id))


def test_non_edit_parse_error_then_budget_exhaustion_does_not_create_guard(tmp_path, monkeypatch):
    store = Store(tmp_path / "non-edit-budget.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    calls = 0

    async def generate(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"text": '{"read":[{"ref":"file:service.py"}]}}', "call_id": "invalid"}
        raise CallTokenBudgetExceeded("预算已耗尽")

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] != "completed"
    assert not state.get("interrupted_edit_guard")
    assert state["draft_checkpoint"]["revision"] == 1
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize("edit_request", [
    {"files": {"service.py": "VALUE = 1\n"}},
    {"replace": [{"path": "service.py", "old": "VALUE = 1", "new": "VALUE = 1"}]},
    {"replace": [{"path": "service.py", "old": "VALUE = 1", "new": "VALUE = 2"},
                 {"path": "service.py", "old": "VALUE = 2", "new": "VALUE = 1"}]},
])
def test_noop_edit_cannot_clear_guard_in_real_stage(tmp_path, monkeypatch, edit_request):
    store = Store(tmp_path / "guard-noop.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": {"revision": 1, "tool_steps": 0}})
    outputs = iter([json.dumps({"draft": {"action": "edit", **edit_request}}),
                    json.dumps({"use_checkpoint": True, "files": {}, "summary": "saved"})])

    async def generate(*args, **kwargs):
        return {"text": next(outputs), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert state["draft_checkpoint"]["revision"] == 1
    assert state["interrupted_edit_guard"]["revision"] == 1
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize("failure", ["ambiguous", "output_limit", "repeated"])
@pytest.mark.parametrize("submission", ["checkpoint", "direct"])
def test_interrupted_edit_guard_survives_stage_reentry(tmp_path, monkeypatch, failure, submission):
    store = Store(tmp_path / "persistent-guard.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    calls = 0

    async def generate(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"text": '{"files": {', "call_id": "invalid"}
        if calls == 2:
            if failure == "ambiguous":
                return {"text": '{"draft":{"action":"edit","files":', "call_id": "ambiguous"}
            if failure == "output_limit":
                raise OutputLimitReached("output limit")
            raise RepeatedOutput("repeated output", 502)
        result = ({"use_checkpoint": True, "files": {}, "summary": "saved"}
                  if submission == "checkpoint" else
                  {"files": {"service.py": "VALUE = 1\n"}, "summary": "saved"})
        return {"text": json.dumps(result), "call_id": "resume"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] != "completed"
    assert state["interrupted_edit_guard"]["revision"] == 1
    reopened = Store(store.path)
    resumed = Runner(reopened, runner.id, "resumed-worker")
    monkeypatch.setattr(resumed.providers, "generate", generate)
    asyncio.run(resumed.stage(reopened.get(record["id"])))
    state = reopened.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert "草稿未产生新修改" in state["error"]
    assert state["interrupted_edit_guard"]["revision"] == 1
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize("step_status", ["failed", "unknown", "succeeded-check"])
def test_interrupted_edit_guard_does_not_accept_unrelated_revision_or_unsettled_edit(tmp_path, monkeypatch, step_status):
    store = Store(tmp_path / "guard-unsettled.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": {"revision": 1, "tool_steps": 0}})
    draft.save({"revision": 2, "files": draft.files, "last_check": None})
    step = ({"status": "succeeded", "effects": ["draft:run"]} if step_status == "succeeded-check"
            else {"status": step_status, "effects": ["draft:edit"]})
    store.patch(record["id"], {"tool_steps": [step]})

    async def generate(*args, **kwargs):
        return {"text": json.dumps({"use_checkpoint": True, "files": {}, "summary": "saved"}),
                "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(store.get(record["id"])))
    state = store.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert "草稿未产生新修改" in state["error"]
    assert not (runner.work / "service.py").exists()


@pytest.mark.parametrize("case", ["override", "revert", "valid", "legacy"])
def test_guard_requires_net_change_and_preserved_draft_in_stage(tmp_path, monkeypatch, case):
    store = Store(tmp_path / "guard-net-change.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    outputs = [
        '{"draft":{"action":"edit","files":',
        json.dumps({"draft": {"action": "edit", "replace": [
            {"path": "service.py", "old": "VALUE = 1", "new": "VALUE = 2"}]}}),
    ]
    if case == "revert":
        outputs.append(json.dumps({"draft": {"action": "edit", "replace": [
            {"path": "service.py", "old": "VALUE = 2", "new": "VALUE = 1"}]}}))
    result = {"use_checkpoint": True, "files": {}, "summary": "saved"}
    if case == "override":
        result["files"] = {"service.py": "VALUE = 1\n"}
    outputs.append(json.dumps(result))
    replies = iter(outputs)

    async def generate(*args, **kwargs):
        if case == "legacy" and store.get(record["id"])["data"].get("interrupted_edit_guard"):
            guard = dict(store.get(record["id"])["data"]["interrupted_edit_guard"])
            if "files_hash" in guard:
                guard.pop("files_hash")
                store.patch(record["id"], {"interrupted_edit_guard": guard})
        return {"text": next(replies), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    if case == "legacy":
        # Reenter after the first response so the stage reads the legacy guard.
        first = next(replies)
        async def first_only(*args, **kwargs):
            return {"text": first, "call_id": "fixture"}
        monkeypatch.setattr(runner.providers, "generate", first_only)
        # A second format failure exhausts correction and preserves the guard.
        asyncio.run(runner.stage(record))
        guard = dict(store.get(record["id"])["data"]["interrupted_edit_guard"])
        guard.pop("files_hash")
        store.patch(record["id"], {"interrupted_edit_guard": guard})
        monkeypatch.setattr(runner.providers, "generate", generate)
        asyncio.run(runner.stage(store.get(record["id"])))
    else:
        asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    if case == "valid":
        assert state["status"] == "completed", state.get("error")
        assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    else:
        assert state["status"] == "failed", state
        assert not (runner.work / "service.py").exists()


def test_interrupted_edit_guard_allows_edit_after_stage_reentry(tmp_path, monkeypatch):
    store = Store(tmp_path / "persistent-guard-repair.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    NodeDraft(runner, record, Resources()).edit({"files": {"service.py": "VALUE = 1\n"}})
    outputs = iter([
        '{"files": {',
        '{"draft":{"action":"edit","files":',
        json.dumps({"draft": {"action": "edit", "replace": [
            {"path": "service.py", "old": "VALUE = 1", "new": "VALUE = 2"}]}}),
        json.dumps({"use_checkpoint": True, "files": {}, "summary": "repaired"}),
    ])

    async def generate(*args, **kwargs):
        return {"text": next(outputs), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    assert store.get(record["id"])["data"]["interrupted_edit_guard"]["revision"] == 1
    reopened = Store(store.path)
    resumed = Runner(reopened, runner.id, "resumed-worker")
    monkeypatch.setattr(resumed.providers, "generate", generate)
    asyncio.run(resumed.stage(reopened.get(record["id"])))
    state = reopened.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state["draft_checkpoint"]["revision"] == 2
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 2\n"


def _guard_for(draft, trigger_call_id="invalid-call", revision=1):
    return {
        "revision": revision,
        "files_hash": digest(json.dumps(
            draft.files, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )),
        "tool_steps": 0,
        "trigger_call_id": trigger_call_id,
    }


def test_guard_review_clears_guard_when_model_confirms_no_pending_edit(tmp_path, monkeypatch):
    store = Store(tmp_path / "guard-review.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": _guard_for(draft)})
    prompts = []

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        return {"text": json.dumps({
            "use_checkpoint": True,
            "files": {},
            "summary": "reviewed the invalid call, nothing pending",
            "guard_review": {"call_id": "invalid-call", "outcome": "no_pending_edit"},
        }), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state["interrupted_edit_guard"] is None
    assert state["draft_checkpoint"]["revision"] == 1
    assert (runner.work / "service.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert "guard_review" in prompts[0] and "invalid-call" in prompts[0]
    events = [e for e in store.events(runner.id) if e["type"] == "output.recovery_guard_cleared"]
    assert events[-1]["data"].get("trigger_call_id") == "invalid-call"
    assert events[-1]["data"].get("review") == "no_pending_edit"


def test_guard_rejection_guides_model_within_same_stage(tmp_path, monkeypatch):
    store = Store(tmp_path / "guard-review-retry.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": _guard_for(draft)})
    prompts = []
    replies = iter([
        {"use_checkpoint": True, "files": {}, "summary": "saved"},
        {"use_checkpoint": True, "files": {}, "summary": "saved",
         "guard_review": {"call_id": "invalid-call", "outcome": "no_pending_edit"}},
    ])

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        return {"text": json.dumps(next(replies)), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state["interrupted_edit_guard"] is None
    assert len(prompts) == 2
    assert "草稿变更保护仍在" in prompts[1] and "guard_review" in prompts[1]
    assert len([e for e in store.events(runner.id) if e["type"] == "output.retry"]) == 1


@pytest.mark.parametrize("review", [
    {"call_id": "another-call", "outcome": "no_pending_edit"},
    {"call_id": "invalid-call", "outcome": "pending_edit"},
    {"call_id": "invalid-call"},
    "invalid-call",
])
def test_guard_review_requires_matching_trigger_call_and_outcome(tmp_path, monkeypatch, review):
    store = Store(tmp_path / "guard-review-invalid.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": _guard_for(draft)})
    calls = 0

    async def generate(*args, **kwargs):
        nonlocal calls
        calls += 1
        return {"text": json.dumps({
            "use_checkpoint": True, "files": {}, "summary": "saved", "guard_review": review,
        }), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert "草稿未产生新修改" in state["error"]
    assert state["interrupted_edit_guard"]["revision"] == 1
    assert calls == 2
    assert not (runner.work / "service.py").exists()


def test_guard_review_cannot_drop_saved_draft_files(tmp_path, monkeypatch):
    store = Store(tmp_path / "guard-review-drop.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    draft = NodeDraft(runner, record, Resources())
    draft.edit({"files": {"service.py": "VALUE = 1\n"}})
    store.patch(record["id"], {"interrupted_edit_guard": _guard_for(draft)})

    async def generate(*args, **kwargs):
        return {"text": json.dumps({
            "files": {"other.py": "OTHER = 1\n"},
            "summary": "replaced",
            "guard_review": {"call_id": "invalid-call", "outcome": "no_pending_edit"},
        }), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    state = store.get(record["id"])["data"]
    assert state["status"] == "failed"
    assert "草稿未产生新修改" in state["error"]
    assert state["interrupted_edit_guard"]["revision"] == 1
    assert not (runner.work / "service.py").exists()
    assert not (runner.work / "other.py").exists()


def test_node_conversation_survives_question_restart_and_real_debugging(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "sessions.sqlite3")

    class DevelopingRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, DevelopingRunner)
    runner.update(
        context_input_tokens=100000,
        budget={**runner.data()["budget"], "max_node_steps": 15},
    )
    write_batch(
        runner.root.parent.parent / "workspace",
        {
            "service.py": "def add(a,b): return a+b\n",
            "tests/test_existing.py": "import unittest\nfrom service import add\nclass TestExisting(unittest.TestCase):\n def test_sum(self): self.assertEqual(add(2,3),5)\n",
        },
    )
    outputs = iter(
        [
            {"read": [{"ref": "file:service.py"}]},
            {
                "draft": {
                    "action": "edit",
                    "files": {"service.py": "def add(a,b): return a-b\n"},
                }
            },
            {"draft": {"action": "run", "check": "regression"}},
            {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "a-b", "new": "a+b"}],
                }
            },
            {"draft": {"action": "run", "check": "regression"}},
            {
                "status": "needs_input",
                "decision_request": {
                    "question": "Which output label belongs in README?",
                    "options": ["CSV", "JSON"],
                },
            },
            {
                "draft": {
                    "action": "edit",
                    "files": {"README.md": "Output label: CSV\n"},
                }
            },
            {
                "use_checkpoint": True,
                "files": {},
                "summary": "Implemented and self-tested",
            },
        ]
    )
    seen = []
    bindings = []

    async def generate(self, *args, **kwargs):
        bindings.append((args[0], args[1], kwargs.get("allow_fallback", True)))
        messages = [*kwargs.get("history", []), {"role": "user", "content": args[3]}]
        seen.append(messages)
        return {
            "text": json.dumps(next(outputs)),
            "call_id": "fixture-" + str(len(seen)),
        }

    monkeypatch.setattr(Providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    node = runner.latest()["implementation"]
    first_session = node["data"]["session_id"]
    checks = node["data"]["development_checks"]
    assert [check["passed"] for check in checks] == [False, True]
    assert "AssertionError" in (runner.root.parent.parent / checks[0]["log"]).read_text(
        encoding="utf-8"
    )
    request = node["data"]["decision_request"]
    reopened = Store(store.path)
    Providers(reopened).save(
        "alternate",
        {
            "name": "Alternate",
            "base_url": "https://example.com",
            "protocol": "responses",
            "api_key": "alternate-fixture-key",
            "model": "alternate-default",
        },
    )
    switch_model(reopened, runner.id, "alternate", "alternate-explicit", "auto", False)
    receipt = answer(reopened, runner.id, {request["id"]: "CSV"})
    assert receipt["data"]["status"] == "queued"
    assert (
        answer(reopened, runner.id, {request["id"]: "CSV"})["version"]
        == receipt["version"]
    )
    resumed = DevelopingRunner(reopened, runner.id, "resumed-worker")
    asyncio.run(resumed.run_job())
    assert resumed.data()["status"] == "passed", resumed.data()
    node = resumed.latest()["implementation"]
    assert node["data"]["session_id"] == first_session
    assert len(node["data"]["development_checks"]) == 2
    assert "CSV" in file_bytes(resumed.work, "README.md").decode()
    after_reply = seen[6]
    assert bindings[:6] == [("fixture", "fixture", True)] * 6
    assert bindings[6:] == [("alternate", "alternate-explicit", False)] * 2
    assert any(
        m["role"] == "assistant" and "Which output label" in m["content"]
        for m in after_reply
    )
    assert any(
        m["role"] == "user" and "AssertionError" in m["content"] for m in after_reply
    )
    assert any(
        m["role"] == "user" and "CSV" in m["content"] and "答复" in m["content"]
        for m in after_reply
    )
    assert (
        len(
            [
                m
                for m in NodeSession(reopened, node).messages()
                if m.get("decision_id") == request["id"] and m["role"] == "user"
            ]
        )
        == 1
    )


def test_response_before_tool_execution_is_replayed_without_another_model_call(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "pending.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    record = runner.new_node(runner.data()["graph"]["nodes"][0])
    session = NodeSession(store, record)
    session.start("Read original material")
    session.response({"read": [{"ref": "file:service.py"}]})
    write_batch(runner.work, {"service.py": "VALUE = 42\n"})
    calls = []

    async def generate(*args, **kwargs):
        calls.append(kwargs.get("history"))
        assert "42" in args[3]
        return {"text": '{"summary":"Read completed"}', "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    assert (
        asyncio.run(runner.model(record, "fixture", "task"))["summary"]
        == "Read completed"
    )
    assert len(calls) == 1
    assert len(store.get(record["id"])["data"]["tool_steps"]) == 1


def test_unknown_execution_is_not_automatically_replayed(tmp_path, monkeypatch):
    store = Store(tmp_path / "unknown.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    definition = next(
        n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
    )
    record = runner.new_node(definition)
    session = NodeSession(store, record)
    session.start("Run a check")
    session.response({"draft": {"action": "run"}})
    store.patch(
        record["id"],
        {
            "pending_tool_step": {
                "id": "crashed",
                "status": "started",
                "operations": ["draft"],
                "effects": ["draft:run"],
            }
        },
    )
    responses = iter(
        [
            {"draft": {"action": "run"}},
            {"summary": "Unknown execution requires inspection"},
        ]
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("Unknown command replayed")

    async def generate(*args, **kwargs):
        return {"text": json.dumps(next(responses)), "call_id": "fixture"}

    monkeypatch.setattr(runner, "check_development_draft", forbidden)
    monkeypatch.setattr(runner.providers, "generate", generate)
    result = asyncio.run(runner.model(store.get(record["id"]), "fixture", "task"))
    assert "Unknown" in result["summary"]
    assert store.get(record["id"])["data"]["interrupted_tool_step"]["id"] == "crashed"


def test_session_pagination_stable_team_identity_and_isolation(tmp_path):
    store = Store(tmp_path / "identity.sqlite3")
    run = store.create("run", {})
    parent = store.create(
        "node", {"stage_id": "build", "round": 1}, parent_id=run["id"]
    )

    def member(slot):
        return store.create(
            "node", {"member_of": parent["id"], "team_slot": slot}, parent_id=run["id"]
        )

    first = NodeSession(store, member("package-1"))
    first.start("Task")
    for i in range(240):
        first.append("user", str(i))
    second = NodeSession(Store(store.path), member("package-1"))
    assert first.id == second.id
    assert len(second.messages()) == 241
    page = second.messages(limit=50)
    assert (
        len(page) == 50 and len(second.messages(after=page[-1]["seq"], limit=50)) == 50
    )
    assert not NodeSession(store, member("package-2")).messages()


def test_compaction_retains_decision_and_original_history(tmp_path):
    store = Store(tmp_path / "compact.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Keep the original product contract")
    for i in range(8):
        session.response({"read": [i]})
        session.tool_result([{str(i): "evidence " * 700}])
    session.human_question({"id": "scope", "question": "Keep the interface?"})
    session.append(
        "user", "Keep interface unchanged", kind="human_reply", decision_id="scope"
    )
    before = session.messages()

    async def summarize(prefix, previous):
        assert prefix[-1]["role"] == "user"
        return "Previously read original evidence"

    projected = asyncio.run(session.project(summarize, 14000))
    assert len(session.messages()) == len(before)
    assert "Keep interface unchanged" in json.dumps(projected)
    assert "original product contract" in json.dumps(projected)
    assert "Previously read" in json.dumps(projected)


def test_changed_instructions_at_same_revision_are_appended_in_order(tmp_path):
    store = Store(tmp_path / "instructions.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Task")
    for text in ("A", "A", "B", "A"):
        session.sync_replies({"instruction": text, "input_revision": 1})
    assert [
        m["content"].split("\n")[-1]
        for m in session.messages()
        if m.get("kind") == "human_reply"
    ] == ["A", "B", "A"]


def test_challenge_review_rechecks_the_new_candidate(tmp_path, monkeypatch):
    store = Store(tmp_path / "challenge.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    parent = runner.ensure_node(
        {
            "id": "team",
            "title": "Team",
            "kind": "implementation",
            "role": "build",
            "mode": "challenge",
        },
        1,
    )
    reviewed = []

    async def generate(*args, **kwargs):
        node = store.get(args[6])
        role = node["data"]["definition"]["role"]
        if role == "证据审查者":
            reviewed.append([*kwargs.get("history", []), {"content": args[3]}])
            value = (
                {
                    "issues": [
                        {
                            "severity": "blocking",
                            "file": "service.py",
                            "quote": "return a-b",
                            "requirement": "REQ1",
                            "verification": "2+3=5",
                        }
                    ]
                }
                if len(reviewed) == 1
                else {"issues": []}
            )
        else:
            value = {
                "files": {
                    "service.py": (
                        "def add(a,b): return a-b\n"
                        if role == "实现者"
                        else "def add(a,b): return a+b\n"
                    )
                }
            }
        return {"text": json.dumps(value), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    assert "a+b" in asyncio.run(runner.team(parent, "build"))["files"]["service.py"]
    assert len(reviewed) == 2
    assert "a+b" in reviewed[1][-1]["content"]


def test_rejected_final_output_is_not_replayed_after_error_is_cleared(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "reject.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    record = runner.new_node(
        next(
            n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
        )
    )
    seen = []

    async def generate(*args, **kwargs):
        seen.append([*kwargs.get("history", []), {"content": args[3]}])
        value = (
            {"files": {"tests/test_forbidden.py": "forbidden"}}
            if len(seen) <= 2
            else {"files": {"service.py": "VALUE = 1\n"}}
        )
        return {"text": json.dumps(value), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(record))
    assert store.get(record["id"])["data"]["status"] == "failed"
    store.patch(record["id"], {"status": "pending", "error": ""})
    asyncio.run(runner.stage(store.get(record["id"])))
    assert store.get(record["id"])["data"]["status"] == "completed"
    assert len(seen) == 3
    assert "平台未接纳" in json.dumps(seen[2], ensure_ascii=False)


def test_cancelled_started_effect_is_unknown_and_journaled_atomically(tmp_path):
    store = Store(tmp_path / "effect.sqlite3")
    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(
            n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
        )
    )
    session = NodeSession(store, record)
    session.start("Task")
    session.response({"draft": {"action": "edit"}})

    async def cancelled():
        with pytest.raises(asyncio.CancelledError):
            async with ToolRuntime(
                runner, record, Resources(), session=session
            ).execute({"draft": {"action": "edit"}}, []):
                raise asyncio.CancelledError

    asyncio.run(cancelled())
    state = store.get(record["id"])["data"]
    assert state["interrupted_tool_step"]["status"] == "unknown"
    assert state["pending_tool_step"] is None
    assert session.messages()[-1]["kind"] == "tool_result"
    assert "unknown" in session.messages()[-1]["content"]


def test_pdf_image_replays_after_reopen_without_storing_base64(tmp_path, monkeypatch):
    from PIL import Image
    from mas.providers import image_context

    store = Store(tmp_path / "images.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    source = tmp_path / "original.pdf"
    Image.new("RGB", (30, 30), "red").save(source)
    doc = store.create(
        "document",
        {"name": source.name, "source_path": str(source), "text": "image"},
        project_id=runner.project["id"],
    )
    runner.update(document_ids=[doc["id"]])
    record = runner.new_node(runner.data()["graph"]["nodes"][0])
    images = []
    calls = 0

    async def generate(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "text": json.dumps(
                    {"view_pdf": {"ref": "doc:" + doc["id"], "page": 1}}
                ),
                "call_id": "first",
            }
        if calls == 2:
            images.extend(image_context.get())
            raise asyncio.CancelledError
        assert image_context.get()[0]["data"] == images[0]["data"]
        return {"text": '{"summary":"Image restored"}', "call_id": "resumed"}

    monkeypatch.setattr(
        Providers, "generate", lambda self, *args, **kwargs: generate(*args, **kwargs)
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner.model(record, "fixture", "Read image"))
    resumed = Runner(Store(store.path), runner.id, "new-worker")
    assert (
        asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))[
            "summary"
        ]
        == "Image restored"
    )
    session = NodeSession(store, store.get(record["id"]))
    assert images[0]["data"][:80] not in json.dumps(session.messages())
    session.append("user", "Inspect again", kind="continuation")
    source.write_bytes(source.read_bytes() + b"\n% source revision changed")
    with pytest.raises(DomainError, match="原件版本已变化"):
        asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))


def test_mixed_draft_edit_requests_a_local_patch_without_writing():
    responses = iter([
        {"draft": {"action": "edit", "replace": []}, "files": {"a.py": "a=1"}},
        {"use_checkpoint": True, "files": {}},
    ])
    prompts = []

    async def call(prompt):
        prompts.append(prompt)
        return next(responses)

    async def unexpected_write(request):
        pytest.fail(f"Malformed draft reached the edit tool: {request}")

    with pytest.raises(DomainError, match="本次工具请求均未执行") as exc:
        asyncio.run(Resources().complete(call, "task", lambda *_: None, on_draft=unexpected_write))
    assert getattr(exc.value, "ambiguous_tool_request", False)
    assert len(prompts) == 1


@pytest.mark.parametrize("repair_only", [False, True])
def test_unread_evidence_is_recorded_and_only_repair_planning_can_continue(repair_only):
    result = {
        "required_unread": ["缺少关键日志"],
        **({"action": "repair_code"} if repair_only else {"verdict": "pass"}),
    }
    resources = Resources()
    recorded = []

    async def call(prompt):
        return result

    completion = resources.complete(
        call,
        "task",
        lambda *_: None,
        on_unread=recorded.append,
        allow_unread_repair_plan=True,
    )
    if repair_only:
        assert asyncio.run(completion) == result
    else:
        with pytest.raises(DomainError, match="必要资料尚未读取"):
            asyncio.run(completion)
    assert recorded == [["缺少关键日志"]]


@pytest.mark.parametrize("malformed", [
    '下面是计划：{"action":"repair_code"}',
    '{"action":"repair_code","files":{"tests/__init__.py":"生成内容"}}',
])
def test_replan_corrects_invalid_output_in_same_node(tmp_path, malformed):
    class ReplanRunner(Runner):
        requests = []

        async def model(self, record, system, prompt):
            self.requests.append((record["id"], prompt))
            text = malformed if len(self.requests) == 1 else '{"action":"repair_code"}'
            return json_output(text)

    store = Store(tmp_path / "replan-output.sqlite3")
    runner = build_runner(store, tmp_path, ReplanRunner)
    node = runner.new_node({"id": "replan_2", "kind": "report"}, 2)
    assert asyncio.run(runner.plan_repair(node, "task")) == {"action": "repair_code"}
    assert len(runner.requests) == 2
    assert all(node_id == node["id"] for node_id, _ in runner.requests)
    assert "只返回一个合法 JSON 对象" in runner.requests[-1][1]
    assert store.events(runner.id)[0]["type"] == "output.retry"


def test_known_platform_logs_are_read_before_asking_the_user():
    resources = Resources()
    resources.add("doc:one", "Text", lambda: "Original material")
    resources.add(
        "evidence:runtime",
        "运行事实",
        lambda: "Platform budget is recorded, not a missing user authorization",
    )
    resources.add(
        "evidence:baseline",
        "logs/baseline-execution.txt",
        lambda: "Traceback: ModuleNotFoundError: algorithms",
    )
    calls = []

    async def call(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return {"read": [{"ref": "doc:one"}]}
        if len(calls) == 2:
            return {
                "required_unread": [
                    "最新冻结基线完整stdout/stderr与traceback未取得",
                    "正式授权、预算账本未取得",
                ]
            }
        assert "ModuleNotFoundError: algorithms" in prompt
        assert "Platform budget is recorded" in prompt
        return {"summary": "Diagnose import path from real evidence"}

    result = asyncio.run(resources.complete(call, "Task", lambda *_: None, rounds=1))
    assert result["summary"] == "Diagnose import path from real evidence"
    assert len(calls) == 3


def test_runtime_evidence_includes_baseline_traceback_and_source_manifest(tmp_path):
    store = Store(tmp_path / "evidence.sqlite3")
    runner = build_runner(store, tmp_path)
    write_batch(
        runner.work,
        {
            "service.py": "VALUE = 1\n",
            "tests/test_existing.py": "import unittest\nclass Baseline(unittest.TestCase):\n def test_failure(self): self.assertEqual(1, 2)\n",
        },
    )
    asyncio.run(runner.prepare_baseline())
    record = runner.new_node(runner.data()["graph"]["nodes"][0])
    resources = runner.resources(record, runner.data())
    facts = json.loads(resources.items["evidence:runtime"][1]())
    assert facts["baseline_validation"]["passed"] is False
    assert "service.py" in json.loads(resources.items["manifest:source"][1]())["files"]
    assert "VALUE = 1" in resources.items["source-file:service.py"][1]()
    assert any(
        "Traceback" in load()
        for info, load in resources.items.values()
        if info["ref"].startswith("evidence:")
        and info["name"].endswith("baseline-execution.txt")
    )


def test_compaction_failure_keeps_history_and_reopen_projection(tmp_path):
    store = Store(tmp_path / "failure.sqlite3")
    run = store.create("run", {})
    node = store.create("node", {}, parent_id=run["id"])
    session = NodeSession(store, node)
    session.start("Contract")
    for i in range(7):
        session.response({"read": i})
        session.tool_result([{"text": "evidence " * 800}])

    async def no_summary(*args):
        return None

    before = session.messages()
    with pytest.raises(DomainError, match="输入预算"):
        asyncio.run(session.project(no_summary, 3000))
    assert session.messages() == before
    assert not store.get(session.id)["data"].get("compacted_through")
    assert asyncio.run(NodeSession(Store(store.path), node).project()) == asyncio.run(
        session.project()
    )


def test_question_reply_only_reaches_the_target_team_session(tmp_path):
    store = Store(tmp_path / "team-answer.sqlite3")
    run = store.create("run", {"status": "needs_input"}, project_id="project")
    parent = store.create("node", {"status": "needs_input"}, parent_id=run["id"])

    def member(slot):
        return store.create(
            "node", {"member_of": parent["id"], "team_slot": slot}, parent_id=run["id"]
        )

    first, second = NodeSession(store, member("first")), NodeSession(
        store, member("second")
    )
    first.start("First task")
    second.start("Second task")
    request = {"id": "scope", "question": "Choose output", "session_id": first.id}
    first.human_question(request)
    store.patch(parent["id"], {"decision_request": request})
    result = answer(store, run["id"], {"scope": "CSV"})
    second.sync_replies(result["data"])
    assert (
        first.messages()[-1]["role"] == "user"
        and "CSV" in first.messages()[-1]["content"]
    )
    assert len(second.messages()) == 1


@pytest.mark.parametrize(
    "previous,current",
    [
        (
            {"effects": ["draft:run"], "operations": ["draft"]},
            {"check": {"action": "regression", "files": {}}},
        ),
        ({"effects": ["check"], "operations": ["check"]}, {"draft": {"action": "run"}}),
        ({"operations": ["draft"]}, {"check": {"action": "short", "files": {}}}),
    ],
)
def test_unknown_execution_barrier_cannot_be_bypassed_by_tool_alias(
    tmp_path, previous, current
):
    store = Store(tmp_path / "aliases.sqlite3")
    runner = build_runner(store, tmp_path)
    record = runner.new_node(runner.data()["graph"]["nodes"][0])
    store.patch(
        record["id"],
        {"interrupted_tool_step": {"id": "unknown", "status": "unknown", **previous}},
    )
    observations = []

    async def attempted():
        async with ToolRuntime(runner, record, Resources()).execute(
            current, observations
        ) as allowed:
            assert allowed is False

    asyncio.run(attempted())
    assert "阻止重放" in observations[0]["error"]
    assert store.get(record["id"])["data"]["interrupted_tool_step"]["id"] == "unknown"


def test_node_cannot_deliver_while_an_effect_remains_unknown(tmp_path, monkeypatch):
    store = Store(tmp_path / "unknown-delivery.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    record = runner.new_node(
        next(
            n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
        )
    )
    store.patch(
        record["id"],
        {
            "interrupted_tool_step": {
                "id": "unknown",
                "status": "unknown",
                "effects": ["draft:run"],
                "operations": ["draft"],
            }
        },
    )

    async def generate(*args, **kwargs):
        return {
            "text": '{"files":{"service.py":"VALUE = 1"},"summary":"done"}',
            "call_id": "fixture",
        }

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.stage(store.get(record["id"])))
    assert store.get(record["id"])["data"]["status"] == "needs_input"
    assert not (runner.work / "service.py").exists()


def test_role_tools_cannot_modify_other_roles_files(tmp_path):
    store = Store(tmp_path / "permissions.sqlite3")
    runner = build_runner(store, tmp_path)
    write_batch(runner.work, {"tests/test_existing.py": "original regression"})
    for kind, files in [
        ("review", {"service.py": "changed"}),
        ("tests", {"service.py": "changed"}),
        ("tests", {"tests/test_existing.py": "changed"}),
        ("implementation", {"tests/test_new.py": "changed"}),
        ("implementation", {"Tests/test_new.py": "changed"}),
        ("implementation", {"src/Test/Main.java": "changed"}),
    ]:
        with pytest.raises(DomainError):
            runner.validate_draft_files({"kind": kind}, files)
    runner.validate_draft_files({"kind": "tests"}, {"tests/test_new.py": "new test"})


def test_rework_stage_inherits_implementation_session_and_receives_feedback_turn(
    tmp_path, monkeypatch
):
    store = Store(tmp_path / "rework-continuity.sqlite3")

    class FeedbackRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, FeedbackRunner)
    runner.update(
        context_input_tokens=100000,
        budget={**runner.data()["budget"], "max_node_steps": 10},
    )
    write_batch(
        runner.work,
        {"service.py": "def add(a,b): return 0\n"},
    )
    messages_received = []

    async def generate(self, *args, **kwargs):
        history = kwargs.get("history") or []
        prompt_text = args[3]
        messages_received.append((args[2], history, prompt_text))
        turn = len(messages_received)
        if turn == 1:
            # Round 1 implementation: write initial draft
            val = {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "return 0", "new": "return a-b"}],
                }
            }
        elif turn == 2:
            # Round 1 checkpoint submission
            val = {"use_checkpoint": True, "files": {}, "summary": "Initial draft with minus"}
        elif turn == 3:
            # Round 2 rework: received QA feedback, do surgical replacement
            assert any("质检打回反馈" in m.get("content", "") or "评审" in m.get("content", "") for m in [*history, {"content": prompt_text}])
            val = {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "return a-b", "new": "return a+b"}],
                }
            }
        elif turn == 4:
            # Round 2 final submission
            val = {"use_checkpoint": True, "files": {}, "summary": "Fixed addition operator"}
        else:
            raise AssertionError(f"Unexpected turn {turn}")
        return {"text": json.dumps(val), "call_id": f"turn-{turn}"}

    monkeypatch.setattr(Providers, "generate", generate)

    # 1. Execute Round 1 implementation
    impl_def = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    impl_node = runner.new_node(impl_def, round=1)
    asyncio.run(runner.stage(impl_node))
    impl_state = store.get(impl_node["id"])["data"]
    assert impl_state["status"] == "completed"
    session_id = impl_state["session_id"]
    assert session_id
    original_checks = [{"attempt": 1, "action": "regression", "passed": False}] * 6
    store.patch(impl_node["id"], {"development_checks": original_checks})

    # 2. Simulate QA rejection and create Round 2 rework node
    rework_def = {
        "id": "fix_2",
        "kind": "implementation",
        "title": "缺陷修复",
        "role": "只修复产品代码，保留全部测试和公共接口",
        "agent_id": impl_def["agent_id"],
        "depends_on": ["review", "tests"],
        "mode": "single",
        "fix_evidence": "Reviewer rejected: Evaluator requires add(2,3) to return 5, but got -1.",
        "rework_of": impl_node["id"],
        "session_id": session_id,
        "draft_checkpoint": impl_state.get("draft_checkpoint"),
        "owned_files": impl_state.get("owned_files", []),
    }
    fix_node = runner.new_node(rework_def, round=2)
    assert fix_node["data"]["session_id"] == session_id
    assert fix_node["data"]["rework_of"] == impl_node["id"]

    # 3. Execute Round 2 rework
    asyncio.run(runner.stage(fix_node))
    fix_state = store.get(fix_node["id"])["data"]
    assert fix_state["status"] == "completed"
    assert fix_state["session_id"] == session_id
    assert not fix_state.get("development_checks")
    assert fix_state["draft_checkpoint"]["revision"] == 1
    assert store.get(impl_node["id"])["data"]["development_checks"] == original_checks

    # 4. Verify continuity: Round 2 session contains Round 1 messages + Round 2 feedback
    session = NodeSession(store, fix_node)
    msgs = session.messages()
    assert any(m.get("kind") == "qa_feedback" for m in msgs)
    assert any("Evaluator requires add(2,3)" in m.get("content", "") for m in msgs)
    assert any("Initial draft with minus" in m.get("content", "") for m in msgs)

    # 5. Verify workspace has the final fixed file
    content = (runner.work / "service.py").read_text(encoding="utf-8")
    assert "return a+b" in content


def test_bounded_feedback_loop_graph_specification():
    from mas.graph import template, validate

    g = template("standard")
    assert "feedback_loop" in g
    assert g["feedback_loop"]["target"] == "implementation"
    assert "tests" in g["feedback_loop"]["sources"]
    assert g["feedback_loop"]["max_rounds"] == 3

    # Valid graph passes
    ordered = validate(g, "standard")
    assert len(ordered) == len(g["nodes"])

    # Invalid max_rounds is rejected
    g_bad = copy.deepcopy(g)
    g_bad["feedback_loop"]["max_rounds"] = 0
    with pytest.raises(DomainError, match="max_rounds"):
        validate(g_bad, "standard")

    # Invalid target is rejected
    g_bad2 = copy.deepcopy(g)
    g_bad2["feedback_loop"]["target"] = "nonexistent"
    with pytest.raises(DomainError, match="目标节点不存在"):
        validate(g_bad2, "standard")


def test_draft_roles_check_through_draft_not_resending_file_text(tmp_path, monkeypatch):
    """Roles that own a draft run checks through draft.run against that draft;
    they are not offered the resource-level check that wants full file text."""
    store = Store(tmp_path / "prompt-scope.sqlite3")

    class ImplementationRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt)
            return await super().model(record, system, prompt)

    captured = []

    async def generate(self, *args, **kwargs):
        captured.append((args[2], args[3]))
        return {
            "text": json.dumps({
                "status": "needs_input",
                "decision_request": {"question": "Which label?", "options": ["A"]},
            }),
            "call_id": "fixture-1",
        }

    monkeypatch.setattr(Providers, "generate", generate)
    runner = build_runner(store, tmp_path, ImplementationRunner)
    asyncio.run(runner.run_job())
    assert captured
    system, prompt = captured[0]
    assert '"draft":{"action":"run","check":"syntax"' in system
    assert '"draft":{"action":"run","check":"regression"' in system
    assert '"check":{"action":"regression","files"' not in prompt
