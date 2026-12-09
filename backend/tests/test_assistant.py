import asyncio
import json
from mas.assistant import (
    Assistant,
    apply_graph_patch,
    normalize_proposal,
    visible_text,
    import_candidates,
)
from mas.graph import inspect, template, on_demand_template
from mas.store import Store
from mas.config import DomainError
import pytest


def test_partial_natural_language_and_top_level_graph_are_understood():
    graph = template("light")
    normalized = normalize_proposal({**graph, "summary": "五阶段协作"})
    assert normalized["nodes"] == graph["nodes"] and "summary" not in normalized
    assert visible_text('{"summary":"正在分析\\n参考资') == "正在分析\n参考资"
    assert "需求分析" in visible_text('{"nodes":[{"title":"需求分析"}')


def test_planner_accepts_top_level_nodes_without_unnecessary_retry(tmp_path):
    store = Store(tmp_path / "plan.sqlite3")
    p = store.create(
        "project",
        {
            "name": "fixture",
            "task": "Build a module",
            "profile": "light",
            "executor": "python",
            "standards": "",
            "budget": {},
            "provider_id": "fixture",
            "model": "fixture",
        },
    )
    g = store.create("graph", {"graph": template("light")}, project_id=p["id"])
    store.patch(p["id"], {"graph_id": g["id"]})
    job = store.create(
        "assistant_job",
        {
            "task_kind": "plan",
            "payload": {},
            "document_ids": [],
            "budget": {"output_tokens": 4096},
        },
        project_id=p["id"],
    )

    class FixtureAssistant(Assistant):
        count = 0

        async def model(self, prompt, system=""):
            self.count += 1
            return {
                **template("light"),
                "summary": "按需求、设计、实现、评审、测试执行。",
            }

    runner = FixtureAssistant(store, job["id"])
    asyncio.run(runner.run())
    result = store.get(job["id"])["data"]
    assert (
        result["status"] == "completed"
        and result["result"]["proposal"]["data"]["check"]["valid"]
        and runner.count == 1
    )
    assert isinstance(result["result"]["proposal"]["data"]["value"]["summary"], str)


def test_patch_planner_replaces_inherited_lifecycle_without_model_call(tmp_path, monkeypatch):
    store = Store(tmp_path / "patch.sqlite3")
    inherited = template("standard")
    inherited["nodes"][-1]["model"] = "reviewed-test-model"
    current = store.create("graph", {"graph": inherited})
    project = store.create("project", {"profile": "patch", "graph_id": current["id"]})
    job = store.create("assistant_job", {
        "task_kind": "plan", "payload": {"repair": True, "question": "只需要修复和实际回归"},
    }, project_id=project["id"])

    async def model(*args, **kwargs):
        pytest.fail("小修复拓扑不应再次调用模型生成生命周期")

    monkeypatch.setattr(Assistant, "model", model)
    asyncio.run(Assistant(store, job["id"]).run())
    result = store.get(job["id"])["data"]["result"]["proposal"]["data"]
    assert result["check"]["valid"] and result["check"]["metrics"]["depth"] == 2
    assert [node["kind"] for node in result["value"]["graph"]["nodes"]] == ["implementation", "review", "tests"]
    assert result["value"]["graph"]["nodes"][-1]["model"] == "reviewed-test-model"
    assert store.get(current["id"])["data"]["graph"] == inherited


@pytest.mark.parametrize("legacy", [False, True])
def test_patch_planner_responds_to_delivery_feedback_on_a_valid_graph(tmp_path, monkeypatch, legacy):
    store = Store(tmp_path / "feedback.sqlite3")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "run.py").write_text("def experiment():\n    return []\n", encoding="utf-8")
    current = template("patch")
    graph = store.create("graph", {"graph": current})
    project = store.create("project", {
        "name": "交付微调", "root": str(tmp_path), "task": "修复实验并交付真实成果", "profile": "patch", "graph_id": graph["id"],
        "executor": "python", "budget": {}, "delivery_entry": "run.py",
        "delivery_outputs": ["results/stats.csv", "results/curve.svg", "results/report.md"],
    })
    feedback = "最后还得有图片、数据和报告"
    payload = {"repair": True, "question": "请根据我的修改意见微调拓扑方案：" + feedback} if legacy else {"feedback": feedback}
    job = store.create("assistant_job", {"task_kind": "plan", "payload": payload, "scope": project["id"]}, project_id=project["id"])
    calls = []

    async def model(self, prompt, *_args, **_kwargs):
        calls.append(prompt)
        assert feedback in prompt and "results/report.md" in prompt
        evidence = json.JSONDecoder().raw_decode(prompt)[0]["configured_entry_source"]
        assert evidence["readable"] and not evidence["top_level_executable_statements"]
        return {"summary": "代码验收后由平台调用 run.py，归档图片、数据和报告。", "graph_patch": {
            "update_nodes": [{"id": "implementation", "role": "修复并验证运行入口能生成交付成果"}],
        }}

    monkeypatch.setattr(Assistant, "model", model)
    asyncio.run(Assistant(store, job["id"]).run())
    result = store.get(job["id"])["data"]["result"]["proposal"]["data"]
    assert len(calls) == 1 and result["check"]["valid"]
    assert len(result["value"]["graph"]["nodes"]) == 3
    assert result["value"]["graph"]["nodes"][0]["role"].endswith("能生成交付成果")
    assert result["delivery"]["delivery_outputs"][-1] == "results/report.md"
    assert "归档图片、数据和报告" in result["value"]["summary"]


def test_import_preview_filters_hidden_secrets_and_unsupported_files(tmp_path):
    (tmp_path / "requirements.md").write_text("# 需求\n保留输入校验", encoding="utf-8")
    (tmp_path / ".env").write_text("DO_NOT_IMPORT=secret")
    (tmp_path / "program.exe").write_bytes(b"not-a-real-executable")
    preview = import_candidates([str(tmp_path)])
    assert [x["name"] for x in preview["files"]] == [
        "requirements.md"
    ] and ".env" not in str(preview)
    with pytest.raises(DomainError):
        import_candidates([str(tmp_path / "missing")])


def test_assistant_queue_has_reserved_claim_type(tmp_path):
    store = Store(tmp_path / "queue.sqlite3")
    p = store.create("project", {})
    run = store.create_run(p["id"], {"status": "queued"}, "development-run")
    op = store.create("assistant_job", {"status": "queued"})
    store.enqueue(op["id"])
    assert store.claim("assistant-worker", kind="assistant_job") == op["id"]
    assert store.claim("development-worker", kind="run") == run["id"]


def test_chat_uses_selected_run_and_latest_same_candidate_evidence(
    tmp_path, monkeypatch
):
    from mas import assistant

    store = Store(tmp_path / "assistant.sqlite3")
    project = store.create(
        "project",
        {
            "name": "Fixture",
            "root": str(tmp_path),
            "task": "Build a module",
            "profile": "light",
        },
    )
    graph = store.create(
        "graph", {"graph": template("light")}, project_id=project["id"]
    )
    store.patch(project["id"], {"graph_id": graph["id"]})
    run = store.create(
        "run",
        {"status": "needs_input", "candidate_version": "frozen"},
        project_id=project["id"],
    )
    store.create("run", {"status": "cancelled"}, project_id=project["id"])
    evidence = f"runs/{run['id']}/logs/test-execution.txt"
    log = tmp_path / evidence
    log.parent.mkdir(parents=True)
    log.write_text("Ran 20 tests\nOK\n", encoding="utf-8")
    store.create(
        "node",
        {"code_version": "frozen", "test_result": {"passed": False, "total": 2}},
        parent_id=run["id"],
    )
    store.create(
        "node",
        {"code_version": "frozen", "verdict": "changes_requested"},
        parent_id=run["id"],
    )
    store.create(
        "node",
        {
            "code_version": "frozen",
            "test_result": {"passed": True, "total": 20},
            "artifacts": [evidence],
        },
        parent_id=run["id"],
    )
    monkeypatch.setattr(
        assistant.acceptance, "profile", lambda _run: {"entry": "test.py"}
    )
    job = store.create(
        "assistant_job",
        {
            "task_kind": "chat",
            "payload": {"message": "请复验", "run_id": run["id"]},
            "scope": project["id"],
        },
        project_id=project["id"],
    )

    class FixtureAssistant(Assistant):
        async def model(self, prompt):
            context = json.JSONDecoder().raw_decode(prompt)[0]
            state = context["current_run_evidence"]
            assert state["run_id"] == context["runs"][0]["id"] == run["id"]
            assert state["tests"] == {"passed": True, "total": 20}
            assert (
                state["review"] == "changes_requested"
                and "Ran 20 tests" in state["test_log_excerpt"]
            )
            return {
                "answer": "测试通过，评审需修改",
                "actions": [
                    {
                        "kind": "verify_candidate",
                        "args": {"run_id": run["id"], "candidate_version": "invented"},
                    }
                ],
            }

    asyncio.run(FixtureAssistant(store, job["id"]).run())
    assert store.get(job["id"])["data"]["status"] == "completed"
    action = store.list("assistant_action", parent_id=job["id"])[0]
    assert action["data"]["args"] == {
        "run_id": run["id"],
        "candidate_version": "frozen",
    }


def test_assistant_chat_receives_pending_proposal_for_interactive_refinement(
    tmp_path, monkeypatch
):
    from mas import assistant

    store = Store(tmp_path / "interactive-proposal.sqlite3")
    project = store.create(
        "project",
        {
            "name": "Fixture",
            "root": str(tmp_path),
            "task": "Build lightweight pipeline",
            "profile": "light",
            "provider_id": "gemini",
            "model": "gemini-3.8-flash-high",
        },
    )
    graph = store.create(
        "graph", {"graph": template("light")}, project_id=project["id"]
    )
    store.patch(project["id"], {"graph_id": graph["id"]})
    store.create("provider", {"name": "Gemini", "model": "gemini-3.8-flash-high", "secret": "k", "enabled": True}, id="gemini")

    # Store has an existing proposal that user wants to negotiate/refine
    proposal = store.create(
        "proposal",
        {
            "status": "pending",
            "action": "design",
            "value": {
                "summary": "初版12节点重型方案",
                "graph": template("standard"),
            },
        },
        project_id=project["id"],
    )

    job = store.create(
        "assistant_job",
        {
            "task_kind": "chat",
            "payload": {"message": "太繁琐了，请精简为3个核心节点"},
            "scope": project["id"],
            "budget": {"output_tokens": 4096},
            "provider_id": "gemini",
            "model": "gemini-3.8-flash-high",
        },
        project_id=project["id"],
    )

    class RefineAssistant(Assistant):
        async def model(self, prompt, **kwargs):
            context = json.JSONDecoder().raw_decode(prompt)[0]
            assert "pending_proposal" in context
            assert context["pending_proposal"]["proposal_id"] == proposal["id"]
            assert "初版12节点重型方案" in context["pending_proposal"]["summary"]
            # Return answer + design_topology action with an extra closing brace to test tolerance
            raw = (
                '{"answer": "已根据你的意见精简为3节点链路。", "actions": ['
                '{"kind": "design_topology", "title": "精简3节点拓扑", "summary": "3节点链路", "args": {"action": "design", "question": "精简为3节点"}}'
                ']}}\n模型附加说明'
            )
            from mas.providers import json_output
            return json_output(raw, allow_extra_data=True)

    asyncio.run(RefineAssistant(store, job["id"]).run())
    data = store.get(job["id"])["data"]
    assert data["status"] == "completed"
    assert "精简为3节点链路" in data["result"]["message"]["data"]["content"]
    assert data["result"]["actions"][0]["data"]["title"] == "精简3节点拓扑"


def test_graph_patch_promotes_new_node_misplaced_in_update_nodes():
    """A model sometimes puts a full new node in update_nodes instead of add_nodes.

    It must be promoted to an added node rather than failing the whole plan with
    '修复引用不存在的节点'. Field updates to real nodes still apply.
    """
    original = {
        "nodes": [
            {"id": "implementation", "kind": "implementation", "title": "实现", "role": "写", "agent_id": "a"},
            {"id": "review", "kind": "review", "title": "评审", "role": "查", "agent_id": "b"},
            {"id": "tests", "kind": "tests", "title": "测试", "role": "测", "agent_id": "c", "reason": "旧"},
        ]
    }
    patch = {
        "update_nodes": [
            {"id": "tests", "reason": "运行脚本并检查退出码"},
            {
                "id": "tests-output", "kind": "tests", "title": "核验精确输出",
                "role": "标准输出验收", "agent_id": "tests-output",
                "depends_on": ["implementation", "review"],
                "mode": "single", "owned_files": [],
            },
        ],
        "add_nodes": [],
        "remove_nodes": [],
    }
    out = apply_graph_patch(original, patch)
    ids = [n["id"] for n in out["nodes"]]
    assert "tests-output" in ids and len(ids) == 4
    assert next(n for n in out["nodes"] if n["id"] == "tests")["reason"] == "运行脚本并检查退出码"
    # a genuine bad reference (no full node definition) is still rejected
    with pytest.raises(DomainError, match="修复引用不存在的节点"):
        apply_graph_patch(original, {"update_nodes": [{"id": "ghost", "reason": "x"}]})


def test_graph_patch_rejects_add_node_id_collisions_without_mutating_original():
    original = {
        "nodes": [
            {"id": "existing", "kind": "document", "title": "原节点", "role": "原职责", "agent_id": "owner"},
        ]
    }
    collision = {"id": "existing", "kind": "report", "title": "覆盖", "role": "恶意覆盖", "agent_id": "other"}
    with pytest.raises(DomainError, match="新增节点重复或无效"):
        apply_graph_patch(original, {"add_nodes": [collision]})
    with pytest.raises(DomainError, match="新增节点重复或无效"):
        apply_graph_patch(original, {"add_nodes": [
            {"id": "new", "kind": "report", "title": "a", "role": "a", "agent_id": "a"},
            {"id": "new", "kind": "report", "title": "b", "role": "b", "agent_id": "b"},
        ]})
    assert original["nodes"][0]["title"] == "原节点"


def test_on_demand_plan_returns_fixed_topology_without_model_call(tmp_path):
    """on_demand projects must not let the navigator redesign the fixed topology."""
    store = Store(tmp_path / "on-demand-plan.sqlite3")
    fixed = on_demand_template()
    p = store.create(
        "project",
        {
            "name": "按需调用", "task": "写一份报告", "profile": "adaptive",
            "orchestration": "on_demand", "executor": "python", "standards": "",
            "budget": {}, "provider_id": "fixture", "model": "fixture",
        },
    )
    g = store.create("graph", {"graph": fixed}, project_id=p["id"])
    store.patch(p["id"], {"graph_id": g["id"]})
    job = store.create(
        "assistant_job",
        {"task_kind": "plan", "payload": {"action": "design", "graph": fixed},
         "document_ids": [], "budget": {"output_tokens": 4096}},
        project_id=p["id"],
    )

    class ExplodingAssistant(Assistant):
        async def model(self, prompt, system=""):
            raise AssertionError("on_demand 规划不应调用模型")

    runner = ExplodingAssistant(store, job["id"])
    asyncio.run(runner.run())
    data = store.get(job["id"])["data"]
    assert data["status"] == "completed"
    proposal_graph = data["result"]["proposal"]["data"]["value"]["graph"]
    assert [n["id"] for n in proposal_graph["nodes"]] == ["chief"]
    assert proposal_graph["on_demand"]["enabled"] is True
    assert inspect(proposal_graph, "adaptive")["valid"]
