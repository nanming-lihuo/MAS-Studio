"""On-demand main-agent architecture: bounded read-only delegation.

Covers the delegate ledger closed loop, dedup, read-only/evidence gates,
delegation cap, graph validation, and zero regression of the default path.
"""

import asyncio
import json

import pytest

from mas import coordination, graph as graph_module
from mas.config import DomainError
from mas.engine import Runner
from mas.security import digest, redact
from mas.store import Store
from test_core import build_runner

from test_artifact_reviews import graph as document_graph


REF = "evidence:original-task"


def _on_demand_runner(store, tmp_path, monkeypatch=None):
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph=graph_module.on_demand_template())
    chief = runner.new_node(graph_module.on_demand_template()["nodes"][0])
    content = runner.resources(chief, runner.data()).items[REF][1]()
    runner.store.patch(chief["id"], {
        "status": "running",
        "attempt": 1,
        "context_documents": [{
            "ref": REF, "offset": 0, "characters": min(120, len(content)),
            "content_sha256": digest(content),
        }],
    })
    return runner, chief


def _request(role="evidence_expert", question="这段话是否支持结论？", refs=None):
    return {"role": role, "question": question, "refs": refs if refs is not None else [REF]}


def test_delegate_creates_readonly_expert_and_returns_advice(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    captured = {}

    async def model(record, system, prompt, **kwargs):
        captured.update(system=system, prompt=prompt, opinion_only=kwargs.get("opinion_only"))
        return {"summary": "只读核查支持结论"}

    monkeypatch.setattr(runner, "model", model)

    result = asyncio.run(coordination.delegate(runner, chief, _request()))

    source = runner.resources(chief, runner.data()).items[REF][1]()
    assert result["summary"] == "只读核查支持结论"
    assert result["expert"] == "evidence_expert"
    assert "只读建议" in result["note"]
    prompt_data = json.loads(captured["prompt"].split("\n", 1)[1])
    assert prompt_data["evidence"][0]["excerpt"] == source[:120]
    assert captured["opinion_only"] is True
    expert = runner.store.get(result["expert_id"])["data"]
    assert expert["stage_id"].startswith("delegate_")
    assert expert["status"] == "completed"
    assert expert["delegated_by"] == chief["id"]
    assert expert["definition"]["kind"] == "report"
    # fingerprint consistency: ledger keyed by the same fingerprint returned
    decisions = runner.store.get(chief["id"])["data"]["coordination_decisions"]
    assert result["fingerprint"] in decisions
    assert decisions[result["fingerprint"]]["trigger"] == coordination.ON_DEMAND_DELEGATE
    _assert_event(runner, "orchestration.delegate_started")
    started, finished = [
        event for event in runner.store.events(runner.id)
        if event["type"] in {"orchestration.delegate_started", "orchestration.delegated"}
    ]
    assert started["data"]["expert_id"] == finished["data"]["expert_id"] == result["expert_id"]
    assert started["data"]["expert_role"] == finished["data"]["expert_role"] == "evidence_expert"
    assert started["data"]["expert_agent_id"] == "evidence_consultant"
    assert started["seq"] < finished["seq"] and started["at"] <= finished["at"]
    _assert_event(runner, "orchestration.delegated")


def test_delegate_resolves_refs_from_the_owner_draft_overlay(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    from mas.node_draft import NodeDraft
    from mas.resources import Resources

    draft = NodeDraft(runner, chief, Resources())
    saved = asyncio.run(draft.tool({
        "action": "edit",
        "files": {"solution.py": "value = 1\n"},
    }))
    assert saved["revision"] == 1
    content = "value = 1\n"
    runner.store.patch(chief["id"], {
        "context_documents": [{
            "ref": "file:solution.py", "offset": 0,
            "characters": len(content), "content_sha256": digest(content),
        }],
    })
    captured = {}

    async def model(record, system, prompt, **kwargs):
        captured["prompt"] = prompt
        return {"summary": "draft evidence is readable"}

    monkeypatch.setattr(runner, "model", model)
    result = asyncio.run(coordination.delegate(
        runner, chief, _request(refs=["file:solution.py"]),
    ))
    assert result.get("summary") == "draft evidence is readable"
    assert "不在本运行的授权资料范围内" not in json.dumps(result, ensure_ascii=False)
    assert "solution.py" in captured["prompt"] or "value = 1" in captured["prompt"]


def test_delegate_expert_reads_owner_draft_with_readonly_tools(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    from mas.node_draft import NodeDraft
    from mas.resources import Resources

    draft = NodeDraft(runner, chief, Resources())
    asyncio.run(draft.tool({
        "action": "edit",
        "files": {"solution.py": "VALUE = 42\n"},
    }))
    content = "VALUE = 42\n"
    runner.store.patch(chief["id"], {
        "context_documents": [{
            "ref": "file:solution.py", "offset": 0,
            "characters": len(content), "content_sha256": digest(content),
        }],
    })
    runner.update(
        budget={**runner.data()["budget"], "output_tokens": 32768},
        context_input_tokens=128000,
    )
    prompts, limits, histories = [], [], []

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        limits.append(kwargs.get("max_output"))
        histories.append(json.dumps(kwargs.get("history"), ensure_ascii=False))
        if len(prompts) == 1:
            return {
                "text": json.dumps({"read": [{"ref": "file:solution.py"}]}),
                "call_id": "expert-read",
            }
        return {
            "text": json.dumps({"summary": "草稿当前值为 VALUE = 42"}),
            "call_id": "expert-final",
        }

    monkeypatch.setattr(runner.providers, "generate", generate)
    result = asyncio.run(coordination.delegate(
        runner, chief, _request(refs=["file:solution.py"]),
    ))
    assert result.get("summary") == "草稿当前值为 VALUE = 42"
    # The expert read the delegator's draft overlay through the read tool and
    # received the tool result in its session history.
    assert len(prompts) == 2
    assert "VALUE = 42" in histories[1]
    expert = runner.store.get(result["expert_id"])["data"]
    assert any(
        item.get("ref") == "file:solution.py"
        for item in expert.get("context_documents", [])
    )
    # Expert output budget follows the run budget instead of a fixed cap.
    assert limits[0] == 32768


def test_expert_read_rounds_follow_node_step_budget(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    from mas.node_draft import NodeDraft
    from mas.resources import Resources

    draft = NodeDraft(runner, chief, Resources())
    asyncio.run(draft.tool({
        "action": "edit",
        "files": {"solution.py": "VALUE = 42\n"},
    }))
    content = "VALUE = 42\n"
    runner.store.patch(chief["id"], {
        "context_documents": [{
            "ref": "file:solution.py", "offset": 0,
            "characters": len(content), "content_sha256": digest(content),
        }],
    })
    # Resource-request rounds are for draft nodes taking detours; reading is an
    # expert's actual work, so it follows the node step budget.
    runner.update(budget={
        **runner.data()["budget"], "max_resource_rounds": 1, "max_node_steps": 4,
    })
    prompts = []

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        if len(prompts) <= 3:
            return {
                "text": json.dumps({"read": [{"ref": "file:solution.py"}]}),
                "call_id": f"expert-read-{len(prompts)}",
            }
        return {
            "text": json.dumps({"summary": "草稿当前值为 VALUE = 42"}),
            "call_id": "expert-final",
        }

    monkeypatch.setattr(runner.providers, "generate", generate)
    result = asyncio.run(coordination.delegate(
        runner, chief, _request(refs=["file:solution.py"]),
    ))
    assert result.get("summary") == "草稿当前值为 VALUE = 42"
    assert len(prompts) == 4


def test_exhausted_expert_step_budget_is_not_recoverable(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    from mas.node_draft import NodeDraft
    from mas.resources import Resources

    draft = NodeDraft(runner, chief, Resources())
    asyncio.run(draft.tool({
        "action": "edit",
        "files": {"solution.py": "VALUE = 42\n"},
    }))
    content = "VALUE = 42\n"
    runner.store.patch(chief["id"], {
        "context_documents": [{
            "ref": "file:solution.py", "offset": 0,
            "characters": len(content), "content_sha256": digest(content),
        }],
    })
    runner.update(budget={**runner.data()["budget"], "max_node_steps": 2})
    prompts = []

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        return {
            "text": json.dumps({"read": [{"ref": "file:solution.py"}]}),
            "call_id": f"expert-read-{len(prompts)}",
        }

    monkeypatch.setattr(runner.providers, "generate", generate)
    failed = asyncio.run(coordination.delegate(
        runner, chief, _request(refs=["file:solution.py"]),
    ))
    assert failed["status"] == "failed"
    assert "max_node_steps" in failed["error"]
    assert failed["recoverable"] is False
    assert "recovery" not in failed
    expert_id = failed["expert_id"]
    node = runner.store.get(expert_id)["data"]
    assert node["delegation_failure_class"] == "limit"
    assert node["delegation_recoverable"] is False

    # Recovering the same node cannot create allowance; the platform says so
    # instead of burning attempts that fail identically.
    denied = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
    assert "无法原地恢复" in denied["error"]
    assert len(prompts) == 3

    # Repeating the same fingerprint also reports the expert as not recoverable.
    duplicate = asyncio.run(coordination.delegate(
        runner, chief, _request(refs=["file:solution.py"]),
    ))
    assert duplicate["duplicate"] is True
    assert duplicate["recoverable"] is False
    assert "recovery" not in duplicate


def test_expert_read_inside_delegate_does_not_deadlock_tool_lock(tmp_path, monkeypatch):
    """The delegating node holds its tool lock while awaiting the expert.

    A single run-wide lock deadlocked the expert's own read tool; locks must be
    per node so the expert can read the owner's draft while the delegate tool
    is still executing.
    """
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    from mas.node_draft import NodeDraft
    from mas.resources import Resources
    from mas.tool_runtime import ToolRuntime

    draft = NodeDraft(runner, chief, Resources())
    asyncio.run(draft.tool({
        "action": "edit",
        "files": {"solution.py": "VALUE = 42\n"},
    }))
    content = "VALUE = 42\n"
    runner.store.patch(chief["id"], {
        "context_documents": [{
            "ref": "file:solution.py", "offset": 0,
            "characters": len(content), "content_sha256": digest(content),
        }],
    })
    calls = []

    async def generate(*args, **kwargs):
        calls.append(args[3])
        if len(calls) == 1:
            return {
                "text": json.dumps({"read": [{"ref": "file:solution.py"}]}),
                "call_id": "expert-read",
            }
        return {
            "text": json.dumps({"summary": "草稿当前值为 VALUE = 42"}),
            "call_id": "expert-final",
        }

    monkeypatch.setattr(runner.providers, "generate", generate)

    async def delegate_with_lock():
        observations = []
        runtime = ToolRuntime(runner, chief, Resources())
        async with runtime.execute(
            {"delegate": {"requests": [_request(refs=["file:solution.py"])]}},
            observations,
        ) as allowed:
            assert allowed
            result = await coordination.delegate(
                runner, chief, _request(refs=["file:solution.py"]),
            )
            observations.append({"delegate": result})
        return observations

    observations = asyncio.run(asyncio.wait_for(delegate_with_lock(), timeout=5))
    assert observations[0]["delegate"]["summary"] == "草稿当前值为 VALUE = 42"
    assert len(calls) == 2


def test_delegate_redacts_and_rejects_changed_or_stale_evidence(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    original = runner.resources(chief, runner.data()).items[REF][1]()
    secret = "sensitive-fixture-token-123"
    resource = runner.resources

    def secret_resource(owner, run):
        resources = resource(owner, run)
        resources.items[REF] = (resources.items[REF][0], lambda: original + " " + secret)
        return resources

    monkeypatch.setattr(runner, "resources", secret_resource)
    safe_content = redact(original + " " + secret, [secret])
    runner.store.patch(chief["id"], {"context_documents": [{
        "ref": REF, "offset": 0, "characters": len(safe_content),
        "content_sha256": digest(safe_content),
    }]})
    monkeypatch.setattr(runner.providers, "secrets", lambda: [secret])
    captured = {}

    async def model(record, system, prompt, **kwargs):
        captured["prompt"] = prompt
        return {"summary": "advice"}

    monkeypatch.setattr(runner, "model", model)
    asyncio.run(coordination.delegate(runner, chief, _request()))
    assert secret not in captured["prompt"]
    prompt_data = json.loads(captured["prompt"].split("\n", 1)[1])
    assert prompt_data["evidence"][0]["excerpt"].endswith(" [已脱敏]")

    # A read receipt bound to different source bytes must fail closed.
    second_root = tmp_path / "second-runner"
    second_root.mkdir()
    runner2, chief2 = _on_demand_runner(Store(second_root / "second.sqlite3"), second_root)
    source2 = runner2.resources(chief2, runner2.data()).items[REF][1]()
    runner2.store.patch(chief2["id"], {"context_documents": [{
        "ref": REF, "offset": 0, "characters": 20,
        "content_sha256": digest(source2 + " changed"),
    }]})
    calls = []

    async def never_model(*args, **kwargs):
        calls.append(True)
        return {"summary": "unexpected"}

    monkeypatch.setattr(runner2, "model", never_model)
    rejected = asyncio.run(coordination.delegate(runner2, chief2, _request()))
    assert "版本已变化" in rejected["error"]
    assert calls == []


def test_parallel_delegates_run_concurrently_and_join_all_results(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    active = 0
    maximum = 0
    completed = []

    async def concurrent_model(record, system, prompt, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.02)
        active -= 1
        stage = record["data"]["stage_id"]
        completed.append(stage)
        return {"summary": "并行建议:" + stage}

    monkeypatch.setattr(runner, "model", concurrent_model)
    request = {"requests": [
        _request(question="并行问题一？"),
        _request(question="并行问题二？"),
        _request(question="并行问题三？"),
    ]}
    result = asyncio.run(coordination.delegate_many(runner, chief, request))

    assert result["status"] == "joined"
    assert result["completed"] == 3 and result["failed"] == 0
    assert len(result["results"]) == 3
    assert maximum > 1
    assert len(completed) == 3
    expert_nodes = [node for node in runner.records()
                    if node["data"].get("delegated_by") == chief["id"]]
    assert len(expert_nodes) == 3
    assert all(node["data"]["status"] == "completed" for node in expert_nodes)
    starts = [event for event in runner.store.events(runner.id)
              if event["type"] == "orchestration.delegate_started"]
    assert len(starts) == 3
    assert len({event["data"]["batch_id"] for event in starts}) == 1
    assert sorted(event["data"]["batch_index"] for event in starts) == [1, 2, 3]
    assert all(event["data"]["batch_size"] == 3 for event in starts)


def test_parallel_delegate_unknown_failure_is_returned_not_replayed(tmp_path, monkeypatch):
    from mas.providers import ProviderOutcomeUnknown

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    calls = []

    async def sometimes_unknown(record, system, prompt, **kwargs):
        stage = record["data"]["stage_id"]
        calls.append(stage)
        if 'unknown' in prompt:
            raise ProviderOutcomeUnknown("response outcome unknown")
        return {"summary": "建议已返回"}

    monkeypatch.setattr(runner, "model", sometimes_unknown)
    unknown_request = _request(question="unknown result?")
    result = asyncio.run(coordination.delegate_many(runner, chief, {"requests": [
        _request(question="known result?"), unknown_request,
    ]}))

    assert result["status"] == "joined"
    assert result["completed"] == 1 and result["failed"] == 1
    unknown = next(item for item in result["results"] if item.get("status") == "unknown")
    assert "未自动重放" in unknown["error"]
    assert len(calls) == 2
    assert runner.store.get(unknown["expert_id"])["data"]["status"] == "interrupted"
    retried = asyncio.run(coordination.delegate(runner, chief, unknown_request))
    assert retried["duplicate"] is True and retried["status"] == "unknown"
    assert "未自动重放" in retried["error"]
    assert len(calls) == 2
    decision = runner.store.get(chief["id"])["data"]["coordination_decisions"][unknown["fingerprint"]]
    assert decision["result"] == "unknown"


def test_failed_delegate_same_fingerprint_is_not_reported_completed(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    calls = []

    async def failed_model(*args, **kwargs):
        calls.append(True)
        raise RuntimeError("fixture expert failure")

    monkeypatch.setattr(runner, "model", failed_model)
    request = _request(question="明确失败后核验状态?")
    first = asyncio.run(coordination.delegate(runner, chief, request))
    second = asyncio.run(coordination.delegate(runner, chief, request))

    assert first["status"] == "failed"
    assert second["duplicate"] is True and second["status"] == "failed"
    assert "已以 failed 结束" in second["error"]
    assert len(calls) == 1


def test_cancelling_parallel_delegate_cancels_all_child_calls(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    both_started = asyncio.Event()
    started_count = 0
    cancelled = []

    async def slow_model(record, system, prompt, **kwargs):
        nonlocal started_count
        started_count += 1
        if started_count == 2:
            both_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(record["id"])
            raise

    monkeypatch.setattr(runner, "model", slow_model)

    delegated_requests = [
        _request(question="取消一?"), _request(question="取消二?"),
    ]

    async def run_and_cancel():
        task = asyncio.create_task(coordination.delegate_many(
            runner, chief, {"requests": delegated_requests},
        ))
        await both_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_and_cancel())
    assert len(cancelled) == 2
    delegated = [node["data"] for node in runner.records() if node["data"].get("delegated_by")]
    assert len(delegated) == 2
    assert all(node["status"] == "interrupted" for node in delegated)
    retry = asyncio.run(coordination.delegate(runner, chief, delegated_requests[0]))
    assert retry["duplicate"] is True and retry["status"] == "interrupted"
    assert "未自动重放" in retry["error"]
    assert started_count == 2
    decisions = runner.store.get(chief["id"])["data"]["coordination_decisions"]
    assert all(decisions[node["delegation_fingerprint"]]["result"] == "interrupted" for node in delegated)


@pytest.mark.parametrize(
    ("batch", "unknown"), [(False, False), (True, False), (True, True)],
)
def test_main_tool_loop_joins_real_delegate_results_before_next_model_step(
    tmp_path, monkeypatch, batch, unknown,
):
    from mas.providers import ProviderOutcomeUnknown

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    resources = runner.resources(chief, runner.data())
    requests = []
    delegated = []
    expert_calls = []
    active = 0
    maximum = 0

    async def expert_model(record, system, prompt, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        expert_calls.append(record["id"])
        try:
            await asyncio.sleep(0.02)
            if unknown and "并行核验二?" in prompt:
                raise ProviderOutcomeUnknown("fixture outcome unknown")
            return {"summary": "建议来自 " + record["data"]["stage_id"]}
        finally:
            active -= 1

    monkeypatch.setattr(runner, "model", expert_model)

    async def model_call(prompt):
        requests.append(prompt)
        if len(requests) == 1:
            payload = (
                {"requests": [
                    _request(question="并行核验一?"), _request(question="并行核验二?"),
                ]}
                if batch else _request(question="单项核验?")
            )
            return {"delegate": payload}
        return {"summary": "主智能体已读取委派结果并继续"}

    async def on_delegate(arguments):
        delegated.append(arguments)
        return await coordination.delegate_many(runner, chief, arguments)

    result = asyncio.run(resources.complete(
        model_call, "main agent", lambda *_: None, on_delegate=on_delegate,
        rounds=2, read_rounds=2, include_index=False,
    ))

    assert result["summary"] == "主智能体已读取委派结果并继续"
    assert len(requests) == 2 and len(delegated) == 1
    if batch:
        assert len(expert_calls) == 2 and maximum > 1
        assert '"status": "joined"' in requests[1]
        assert "建议来自" in requests[1]
        if unknown:
            assert '"status": "unknown"' in requests[1]
            assert "未自动重放" in requests[1]
            assert sum(node["data"]["status"] == "interrupted" for node in runner.records()
                       if node["data"].get("delegated_by") == chief["id"]) == 1
        else:
            assert all(node["data"]["status"] == "completed" for node in runner.records()
                       if node["data"].get("delegated_by") == chief["id"])
    else:
        assert len(expert_calls) == 1 and maximum == 1
        assert "建议来自" in requests[1]


def test_main_agent_can_finish_without_delegating_and_prompt_defines_mixed_contract(tmp_path):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    resources = runner.resources(chief, runner.data())
    prompts = []

    async def model_call(prompt):
        prompts.append(prompt)
        return {"summary": "现有证据足够，无需委派；完成代码与配套说明。"}

    result = asyncio.run(resources.complete(
        model_call, "main agent", lambda *_: None,
        on_delegate=lambda _: pytest.fail("不应自动触发委派"),
        delegate_experts=runner.data()["graph"]["on_demand"]["experts"],
        rounds=2, read_rounds=2, include_index=False,
    ))

    assert '{"delegate":' in prompts[0]
    assert '{"requests":[' in prompts[0] or '{"requests": [' in prompts[0]
    assert "evidence_expert" in prompts[0] and "format_expert" in prompts[0]
    assert result["summary"].startswith("现有证据足够")
    assert not [node for node in runner.records() if node["data"].get("delegated_by")]


def test_delegate_dedups_same_evidence_and_question(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    calls = []
    monkeypatch.setattr(runner, "model", _advice_model(runner, monkeypatch, ["建议一"], calls))

    first = asyncio.run(coordination.delegate(runner, chief, _request()))
    second = asyncio.run(coordination.delegate(runner, chief, _request()))

    assert first.get("fingerprint")
    assert second.get("duplicate") is True
    assert second["fingerprint"] == first["fingerprint"]
    assert len(calls) == 1
    experts = [n for n in runner.records() if str(n["data"].get("stage_id", "")).startswith("delegate_")]
    assert len(experts) == 1


def test_delegate_repairs_format_error_inside_same_expert_node(tmp_path, monkeypatch):
    from mas.providers import ModelOutputError

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    calls = []

    async def model(record, system, prompt, **kwargs):
        calls.append(record["id"])
        if len(calls) == 1:
            raise ModelOutputError("模型输出不是单个 JSON 对象")
        assert "上次输出未能通过平台解析" in prompt
        return {"summary": "修正后的结论"}

    monkeypatch.setattr(runner, "model", model)
    result = asyncio.run(coordination.delegate(runner, chief, _request()))

    assert result["summary"] == "修正后的结论"
    # The corrective request reuses the same expert node (and its session),
    # so the expert keeps the context it already built.
    assert len(calls) == 2 and len(set(calls)) == 1
    experts = [n for n in runner.records() if str(n["data"].get("stage_id", "")).startswith("delegate_")]
    assert len(experts) == 1
    assert experts[0]["data"]["status"] == "completed"
    retries = [e for e in runner.store.events(runner.id)
               if e["type"] == "orchestration.delegate_retry"]
    assert len(retries) == 1
    assert retries[0]["data"]["status"] == "retrying"
    assert retries[0]["data"]["expert_id"] == experts[0]["id"]


def test_delegate_passes_prior_conclusion_of_same_expert_as_context(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    prompts = []

    async def model(record, system, prompt, **kwargs):
        prompts.append(prompt)
        return {"summary": "首轮结论：证据充分" if len(prompts) == 1 else "第二轮结论"}

    monkeypatch.setattr(runner, "model", model)
    asyncio.run(coordination.delegate(runner, chief, _request(question="第一问？")))
    asyncio.run(coordination.delegate(runner, chief, _request(question="第二问？")))

    assert len(prompts) == 2
    assert "第二问？" in prompts[1]
    # Earlier conclusions of the same expert travel as re-verifiable context.
    assert "首轮结论：证据充分" in prompts[1]
    assert "第一问？" not in prompts[1]


def test_delegate_recovers_same_failed_expert_node_and_session(tmp_path, monkeypatch):
    from mas.providers import ProviderFailure

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    seen = []

    async def model(record, system, prompt, **kwargs):
        seen.append((record["id"], prompt))
        if len(seen) == 1:
            raise ProviderFailure("模型服务 HTTP 400", 400)
        return {"summary": "恢复后的结论"}

    monkeypatch.setattr(runner, "model", model)
    failed = asyncio.run(coordination.delegate(runner, chief, _request()))
    assert failed["status"] == "failed"
    assert failed["recoverable"] is True
    assert failed["recovery"]["failure_class"] == "provider"
    assert failed["recovery"]["limit"] == 5
    expert_id = failed["expert_id"]
    assert runner.store.get(expert_id)["data"]["status"] == "failed"

    recovered = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
    assert recovered["summary"] == "恢复后的结论"
    assert recovered["recovered"] is True
    assert recovered["expert_id"] == expert_id
    # The retry re-enters the same expert node, so its session context is kept.
    assert len(seen) == 2 and seen[0][0] == seen[1][0] == expert_id
    assert "恢复上一次未完成的调用" in seen[1][1]
    node = runner.store.get(expert_id)["data"]
    assert node["status"] == "completed" and node["attempt"] == 2
    assert node["delegation_recoveries"] == 1
    delegates = [n for n in runner.records()
                 if str(n["data"].get("stage_id", "")).startswith("delegate_")]
    assert len(delegates) == 1
    retries = [e for e in runner.store.events(runner.id)
               if e["type"] == "orchestration.delegate_retry"]
    assert retries and retries[-1]["data"]["status"] == "recovering"
    completed = [e for e in runner.store.events(runner.id)
                 if e["type"] == "orchestration.delegated"]
    assert completed[-1]["data"]["recovered"] is True

    again = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
    assert "只有失败或中断" in again["error"]


def test_provider_failures_allow_bounded_repeated_recovery(tmp_path, monkeypatch):
    from mas.providers import ProviderFailure

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)

    async def model(record, system, prompt, **kwargs):
        raise ProviderFailure("模型服务 HTTP 429", 429)

    monkeypatch.setattr(runner, "model", model)
    failed = asyncio.run(coordination.delegate(runner, chief, _request()))
    assert failed["recovery"]["failure_class"] == "provider"
    assert failed["recovery"]["limit"] == 5
    expert_id = failed["expert_id"]

    for _ in range(5):
        result = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
        assert result["status"] == "failed" and result["recovered"] is True
    node = runner.store.get(expert_id)["data"]
    assert node["attempt"] == 6 and node["delegation_recoveries"] == 5
    assert node["status"] == "failed"

    blocked = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
    assert "已用完" in blocked["error"]


def test_format_failures_allow_two_recoveries(tmp_path, monkeypatch):
    from mas.providers import ModelOutputError

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)

    async def model(record, system, prompt, **kwargs):
        raise ModelOutputError("JSON 格式错误", 502)

    monkeypatch.setattr(runner, "model", model)
    failed = asyncio.run(coordination.delegate(runner, chief, _request()))
    assert failed["recovery"]["failure_class"] == "format"
    assert failed["recovery"]["limit"] == 2
    expert_id = failed["expert_id"]

    for _ in range(2):
        recovered = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
        assert recovered["status"] == "failed" and recovered["recovered"] is True
    blocked = asyncio.run(coordination.delegate(runner, chief, {"recover": expert_id}))
    assert "已用完" in blocked["error"]


def test_delegate_rejects_recovery_of_another_owners_expert(tmp_path, monkeypatch):
    from mas.providers import ProviderFailure

    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    other = runner.new_node({"id": "other", "kind": "implementation", "title": "其他",
                             "role": "其他负责人", "agent_id": "other", "depends_on": []})

    async def model(record, system, prompt, **kwargs):
        raise ProviderFailure("模型服务 HTTP 400", 400)

    monkeypatch.setattr(runner, "model", model)
    failed = asyncio.run(coordination.delegate(runner, chief, _request()))
    denied = asyncio.run(coordination.delegate(runner, other, {"recover": failed["expert_id"]}))
    assert "只能恢复本节点发起" in denied["error"]


def test_delegate_rejects_undeclared_role_unread_refs_and_bad_shape(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    monkeypatch.setattr(runner, "model", _advice_model(runner, monkeypatch, ["unused"]))

    assert "声明" in asyncio.run(coordination.delegate(runner, chief, _request(role="ghost_expert")))["error"]
    assert "未读" in asyncio.run(coordination.delegate(runner, chief, _request(refs=["evidence:not-read"])))["error"]
    bad_shape = asyncio.run(coordination.delegate(runner, chief, {"role": "evidence_expert", "question": "问"}))
    assert "error" in bad_shape and "refs" in bad_shape["error"]
    assert not [n for n in runner.records() if str(n["data"].get("stage_id", "")).startswith("delegate_")]


def test_delegate_enforces_cap_per_owner(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    g = runner.data()["graph"]
    g["on_demand"]["max_delegates"] = 1
    runner.update(graph=g)
    monkeypatch.setattr(runner, "model", _advice_model(runner, monkeypatch, ["建议"]))

    asyncio.run(coordination.delegate(runner, chief, _request(question="第一个问题？")))
    blocked = asyncio.run(coordination.delegate(runner, chief, _request(question="第二个问题？")))

    assert "上限" in blocked["error"]
    assert not blocked.get("expert_id")


def test_delegate_is_readonly_and_experts_are_external_to_pool(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    seen = {}

    async def fake_model(record, system, prompt, **kwargs):
        seen["system"] = system
        seen["prompt"] = prompt
        seen["opinion_only"] = kwargs.get("opinion_only")
        seen["kind"] = record["data"]["definition"]["kind"]
        return {"summary": "只读建议"}

    monkeypatch.setattr(runner, "model", fake_model)
    asyncio.run(coordination.delegate(runner, chief, _request()))

    assert "只读专家" in seen["system"]
    # Experts get a read-only resource environment over the run's files and
    # the owner's draft overlay; they still only return a summary.
    assert "read" in seen["system"] and "search" in seen["system"]
    assert "没有工具" not in seen["system"]
    assert "不要输出工具调用" in seen["system"]
    assert "不要包含工具请求" in seen["prompt"]
    assert seen["opinion_only"] is True
    assert seen["kind"] == "report"
    member_agents = {n["agent_id"] for n in runner.data()["graph"]["nodes"]}
    experts = runner.data()["graph"]["on_demand"]["experts"]
    assert all(e["agent_id"] not in member_agents for e in experts.values())


def test_on_demand_chief_is_told_to_write_its_own_tests():
    from mas.prompts import stage_instruction

    chief = graph_module.on_demand_template()["nodes"][0]
    assert chief.get("owns_tests") is True
    instruction = stage_instruction(chief, "python", "adaptive")
    # A single mixed chief has no separate tests node; forbidding tests would
    # leave a software delivery without any executable verification.
    assert "没有独立的测试节点" in instruction
    assert "不写 tests/ 测试" not in instruction

    preplanned = graph_module.template("standard")["nodes"]
    implementation = next(n for n in preplanned if n["kind"] == "implementation")
    assert not implementation.get("owns_tests")
    assert "不写 tests/ 测试" in stage_instruction(implementation, "python", "standard")


def test_validate_on_demand_rejects_invalid_graphs():
    good = graph_module.on_demand_template()
    assert coordination.validate_on_demand(good, "adaptive") is None

    bad_profile = graph_module.on_demand_template()
    with pytest.raises(DomainError):
        coordination.validate_on_demand(bad_profile, "standard")

    duplicate_member = graph_module.on_demand_template()
    duplicate_member["on_demand"]["experts"]["evidence_expert"]["agent_id"] = "chief"
    with pytest.raises(DomainError):
        coordination.validate_on_demand(duplicate_member, "adaptive")

    bad_cap = graph_module.on_demand_template()
    bad_cap["on_demand"]["max_delegates"] = 99
    with pytest.raises(DomainError):
        coordination.validate_on_demand(bad_cap, "adaptive")

    bad_field = graph_module.on_demand_template()
    bad_field["on_demand"]["surprise"] = True
    with pytest.raises(DomainError):
        coordination.validate_on_demand(bad_field, "adaptive")


def test_default_preplanned_mode_has_no_delegate_tool(tmp_path, monkeypatch):
    """Default graph must not expose the delegate tool (zero regression)."""
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph=document_graph())
    seen = {}

    original_complete = None

    async def capture_complete(*args, **kwargs):
        seen["on_delegate"] = kwargs.get("on_delegate")
        seen["delegate_experts"] = kwargs.get("delegate_experts")
        return {"files": {}, "summary": "done"}

    from mas import resources as resources_module
    monkeypatch.setattr(resources_module.Resources, "complete", capture_complete)
    node = runner.new_node(document_graph()["nodes"][0])
    asyncio.run(runner.model(node, "sys", "prompt"))
    assert seen["on_delegate"] is None
    assert seen["delegate_experts"] is None


def test_on_demand_main_node_wires_delegate_callback(tmp_path, monkeypatch):
    """Engine must pass a live delegate callback into the tool loop for the main node."""
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph=graph_module.on_demand_template())
    chief = runner.new_node(graph_module.on_demand_template()["nodes"][0])
    seen = {}

    async def capture_complete(*args, **kwargs):
        seen["on_delegate"] = kwargs.get("on_delegate")
        seen["delegate_experts"] = kwargs.get("delegate_experts")
        return {"files": {}, "summary": "done"}

    from mas import resources as resources_module
    monkeypatch.setattr(resources_module.Resources, "complete", capture_complete)
    asyncio.run(runner.model(chief, "sys", "prompt"))

    assert callable(seen["on_delegate"]), "on_demand 主节点应接入委派回调"
    assert set(seen["delegate_experts"]) == {"format_expert", "evidence_expert"}


def test_close_stale_also_closes_delegate_nodes(tmp_path):
    runner, chief = _on_demand_runner(Store(tmp_path / "db.sqlite3"), tmp_path)
    delegate = runner.new_node({
        "id": "delegate_probe", "kind": "report", "title": "委派", "role": "核查",
        "agent_id": "expert", "depends_on": [], "mode": "single",
    }, 1)
    runner.store.patch(delegate["id"], {"status": "running", "delegated_by": chief["id"]})
    assert delegate["id"] in coordination.close_stale(runner)
    assert runner.store.get(delegate["id"])["data"]["status"] == "interrupted"


def _advice_model(runner, monkeypatch, summaries, calls=None):
    """Build an async fake model that returns one structured summary per call."""
    iterator = iter(summaries)

    async def fake_model(record, system, prompt, **kwargs):
        if calls is not None:
            calls.append(record["data"]["stage_id"])
        return {"summary": next(iterator)}

    return fake_model


def _assert_event(runner, event_type):
    with runner.store.connect() as db:
        rows = list(db.execute(
            "SELECT data FROM events WHERE run_id=? AND type=?", (runner.id, event_type)
        ))
    assert rows, f"expected event {event_type}"
    return [json.loads(row[0]) for row in rows]
