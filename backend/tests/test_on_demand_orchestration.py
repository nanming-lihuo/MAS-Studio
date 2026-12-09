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
    _assert_event(runner, "orchestration.delegated")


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
        seen["opinion_only"] = kwargs.get("opinion_only")
        seen["kind"] = record["data"]["definition"]["kind"]
        return {"summary": "只读建议"}

    monkeypatch.setattr(runner, "model", fake_model)
    asyncio.run(coordination.delegate(runner, chief, _request()))

    assert "只读专家" in seen["system"]
    assert seen["opinion_only"] is True
    assert seen["kind"] == "report"
    member_agents = {n["agent_id"] for n in runner.data()["graph"]["nodes"]}
    experts = runner.data()["graph"]["on_demand"]["experts"]
    assert all(e["agent_id"] not in member_agents for e in experts.values())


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
        return {"files": {}, "summary": "done"}

    from mas import resources as resources_module
    monkeypatch.setattr(resources_module.Resources, "complete", capture_complete)
    node = runner.new_node(document_graph()["nodes"][0])
    asyncio.run(runner.model(node, "sys", "prompt"))
    assert seen["on_delegate"] is None


def test_on_demand_main_node_wires_delegate_callback(tmp_path, monkeypatch):
    """Engine must pass a live delegate callback into the tool loop for the main node."""
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph=graph_module.on_demand_template())
    chief = runner.new_node(graph_module.on_demand_template()["nodes"][0])
    seen = {}

    async def capture_complete(*args, **kwargs):
        seen["on_delegate"] = kwargs.get("on_delegate")
        return {"files": {}, "summary": "done"}

    from mas import resources as resources_module
    monkeypatch.setattr(resources_module.Resources, "complete", capture_complete)
    asyncio.run(runner.model(chief, "sys", "prompt"))

    assert callable(seen["on_delegate"]), "on_demand 主节点应接入委派回调"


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
