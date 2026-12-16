"""Regression coverage for the live demo: a diagram cannot stand in for execution."""
import asyncio

import pytest

from mas import coordination, execution_requirements as req, graph
from mas.config import DomainError
from mas.engine import Runner
from mas.store import Store
from test_core import build_runner
from test_api import client  # noqa: F401
from test_on_demand_orchestration import _request, _on_demand_runner


def test_create_preserves_explicit_instruction_and_signature():
    data = req.creation_requirements("以这个目录为工作目录使用helloworld测试，显示要求其调用子智能体",
                                     {"orchestration": "preplanned", "task": "绘制流程图"})
    assert data["require_code_tests"] and data["require_delegation"]
    assert data["orchestration"] == "on_demand"
    req.validate_plan(data, graph.on_demand_template())
    with pytest.raises(DomainError):
        req.validate_plan(data, graph.template("adaptive"))
    assert graph.signature(data, {}) != graph.signature({**data, "require_delegation": False}, {})


@pytest.mark.parametrize("text", ["按需调用子智能体", "不要调用子智能体", "画一张调用子智能体示意图", "是否调用子智能体由你判断"])
def test_optional_delegation_stays_optional(text):
    assert not req.creation_requirements(text, {}).get("require_delegation")


def test_missing_dataset_blocks_empty_report():
    project = {"source_directory": "test", "task": "勘察目录中现有的数据文件并做统计"}
    with pytest.raises(DomainError, match="冻结输入为空"):
        req.validate_inputs(project, {}, [])
    req.validate_inputs(project, {"data.csv": 12}, [])
    req.validate_inputs({"task": "创建 hello world"}, {}, [])


def test_report_only_is_rejected_even_if_model_claims_success(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / "demo.db"), tmp_path, Runner, profile="adaptive")
    runner.project["data"].update(require_delegation=True, require_code_tests=True, orchestration="on_demand")
    runner.update(graph=graph.on_demand_template(), project_snapshot=runner.project["data"])
    async def fake(*args, **kwargs):
        return {"summary": "已经并发调用两个专家", "files": {"README.md": "graph TD\nA-->B"}}
    monkeypatch.setattr(runner, "model", fake)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] != "passed"
    assert "委派" in runner.data()["message"], runner.data()["message"]


def test_chief_regression_and_real_dispatch_records(tmp_path, monkeypatch):
    runner, chief = _on_demand_runner(None, tmp_path)
    project = runner.project["data"]
    project.update(require_delegation=True, require_code_tests=True, orchestration="on_demand")
    runner.update(project_snapshot=project)
    files = {"helloworld.py": "def hello(): return 'Hello, World!'\n",
             "tests/test_hello.py": "import unittest, helloworld\nclass TestHello(unittest.TestCase):\n def test_hello(self): self.assertEqual(helloworld.hello(), 'Hello, World!')\n",
             "README.md": "python -m unittest discover -s tests"}
    async def fake(record, *args, **kwargs):
        if record["id"] != chief["id"]:
            return {"summary": "按原任务核对程序输出。"}
        return {"files": files, "summary": "已提交代码和回归测试"}
    monkeypatch.setattr(runner, "model", fake)
    result = asyncio.run(coordination.delegate(runner, chief, _request()))
    assert result["summary"]
    assert req.delegated(runner.records(), chief)
    assert not req.delegated(runner.records(), {**chief, "parent_id": "other-run"})
    assert not req.delegated(runner.records(), {**chief, "id": "other-chief"})
    asyncio.run(runner.stage(runner.store.get(chief["id"])))
    state = runner.store.get(chief["id"])["data"]
    assert state["status"] == "completed", state.get("error")
    assert state["submission_checks"][-1]["action"] == "regression"
    checked_hash = state["submission_checks"][-1]["checked_workspace_hash"]
    assert not req.acceptance_problem(project, runner.records(), files, checked_hash)
    assert req.acceptance_problem(project, runner.records(), files, "changed")
    assert req.acceptance_problem(project, runner.records(), ["README.md"], checked_hash)
    runner.store.patch(result["expert_id"], {"status": "failed"})
    assert req.acceptance_problem(project, runner.records(), files, checked_hash)


@pytest.mark.parametrize("text", [
    "只需要编写报告，附上子智能体调用示意图",
    "只交付报告，描述如何调用子智能体测试 helloworld 程序",
    "只写一份报告，说明程序的测试思路，不运行",
])
def test_report_only_does_not_inherit_extra_gates(text):
    args = req.creation_requirements(text, {"require_code_tests": True, "require_delegation": True})
    assert not req.required(args)


def test_report_only_can_still_require_real_review():
    args = req.creation_requirements("只交付报告，但必须调用子智能体独立审阅代码测试结论", {})
    assert args["require_delegation"]
    assert not args.get("require_code_tests")


@pytest.mark.parametrize("mixed", [False, True])
def test_report_only_passes_without_source_tests_or_experts(tmp_path, monkeypatch, mixed):
    runner = build_runner(Store(tmp_path / "report.db"), tmp_path, Runner, profile="adaptive")
    if mixed:
        runner.update(graph=graph.on_demand_template())
    runner.project["data"]["task"] = "只写一份调用流程说明报告，图为示意，不要求实际运行"
    runner.update(project_snapshot=runner.project["data"])
    async def fake(*args, **kwargs):
        return {"summary": "报告已撰写", "files": {"report.md" if mixed else "docs/report.md": "# 说明\n以下仅为示意。\n"}}
    monkeypatch.setattr(runner, "model", fake)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()["message"]
    assert not any(n["data"].get("delegated_by") for n in runner.records())


def test_complete_run_checks_real_source_and_tests_with_expert(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / "complete.db"), tmp_path, Runner, profile="adaptive")
    runner.project["data"].update(require_delegation=True, require_code_tests=True, orchestration="on_demand")
    runner.update(graph=graph.on_demand_template(), project_snapshot=runner.project["data"])
    async def fake(record, *args, **kwargs):
        if record["data"].get("delegated_by"):
            return {"summary": "已核对任务中的输入与输出。"}
        ref = "evidence:original-task"
        source = runner.resources(record, runner.data()).items[ref][1]()
        from mas.security import digest
        runner.store.patch(record["id"], {"context_documents": [
            {"ref": ref, "offset": 0, "characters": len(source), "content_sha256": digest(source)}]})
        expert = await coordination.delegate(runner, record, _request())
        assert expert["summary"]
        return {"files": {"greet.py": "def greet(): return 'Hello'\n",
                          "tests/test_greet.py": "import unittest, greet\nclass TestGreet(unittest.TestCase):\n def test_greet(self): self.assertEqual(greet.greet(), 'Hello')\n",
                          "README.md": "Run python -m unittest discover -s tests."},
                "summary": "完成"}
    monkeypatch.setattr(runner, "model", fake)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()["message"]
    assert any(n["data"].get("delegated_by") for n in runner.records())
    report = (runner.root / "report.md").read_text(encoding="utf-8")
    assert "实际委派 1 个专家节点，成功返回 1 个" in report and "主节点提交回归通过" in report


def test_navigator_creation_cannot_downgrade_explicit_delegation(client, monkeypatch):
    from mas import api
    from mas.assistant import Assistant

    async def model(self, prompt, system=""):
        return {"answer": "只生成示意图", "actions": [{"kind": "create_project", "args": {
            "name": "演示", "task": "在报告体现流程", "orchestration": "preplanned", "provider_id": "fixture",
        }}]}

    monkeypatch.setattr(Assistant, "model", model)
    response = client.post("/api/assistant/jobs", json={
        "kind": "chat", "project_id": None,
        "payload": {"message": "以这个目录为工作目录使用helloworld测试，显示要求其调用子智能体"},
    })
    response.raise_for_status()
    job = response.json()["id"]
    asyncio.run(Assistant(api.store, job).run())
    action = api.store.get(job)["data"]["result"]["actions"][0]
    assert "回执" in action["data"]["summary"]
    result = client.post(f"/api/assistant/actions/{action['id']}/confirm", json={"confirm": True})
    result.raise_for_status()
    project = api.store.get(result.json()["project_id"])
    assert project["data"]["require_delegation"] and project["data"]["require_code_tests"]
    assert api.graph_for(project)["data"]["graph"]["nodes"][0]["id"] == "chief"
