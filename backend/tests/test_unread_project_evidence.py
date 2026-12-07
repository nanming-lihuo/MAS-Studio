"""Coordination must hand 'evidence missing' back to the owner when it is mounted.

These are local fixture runs. They do not deploy, call a provider, or deliver a Word.
"""

import asyncio
import json

import pytest

from mas.engine import Runner
from mas.store import Store
from test_artifact_reviews import graph
from test_core import build_runner


UNREAD = [
    "evidence:artifact-targets（本轮 artifact 精确版本与文件清单正文）",
    "本轮 artifact 正文（docs/report.md）",
]


def build(tmp_path, *, coordinate=True, experts=None):
    store = Store(tmp_path / "db.sqlite3")
    runner = build_runner(store, tmp_path, Runner, profile="adaptive")
    topology = graph()
    if coordinate:
        topology = {**topology, "coordinate_documents": True}
    if experts:
        topology = {**topology, "document_experts": experts}
    runner.update(graph=topology)
    runner.providers.save("fixture", {"base_url": "https://example.com", "protocol": "responses",
                                     "model": "fixture", "api_key": "fixture"})
    return store, runner


def needs_input(missing=UNREAD, **extra):
    return {"status": "needs_input", "required_unread": missing, "summary": "本会话尚未取得资料", **extra}


def read_targets(state):
    return {"read": [{"ref": "artifact:" + file["path"]}
                     for target in state["artifact_targets"]["targets"]
                     for file in target["files"]]}


def passed():
    return {"files": {}, "summary": "按原始数值核对完成", "verdict": "pass", "issues": []}


def events(runner, kind):
    with runner.store.connect() as db:
        return [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM events WHERE run_id=? AND type=? ORDER BY seq",
            (runner.id, kind),
        )]


def test_mounted_evidence_is_handed_back_and_owner_finishes(tmp_path, monkeypatch):
    store, runner = build(tmp_path)
    stages = []

    async def generate(*args, **kwargs):
        state = store.get(args[6])["data"]
        stages.append(state["stage_id"])
        if state["definition"]["kind"] == "document":
            value = {"files": {"docs/report.md": "# 结论\n2 + 3 = 5。"}, "summary": "报告已保存"}
        elif state["stage_id"].startswith("consult_"):
            value = {"summary": "按引用补读即可，无需用户补充"}
        elif not state.get("coordination_decisions"):
            value = needs_input()
        elif not state.get("context_documents"):
            value = read_targets(state)
        else:
            value = passed()
        return {"text": json.dumps(value, ensure_ascii=False), "call_id": f"fixture-{len(stages)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data().get("message")
    state = runner.latest()["verify"]["data"]
    assert "decision_request" not in state or not state["decision_request"]
    [decision] = state["coordination_decisions"].values()
    assert decision["trigger"] == "unread_project_evidence"
    assert decision["owner"] == runner.latest()["verify"]["id"]
    assert decision["version"] == [state["artifact_targets"]["version"], runner.data().get("delivery_reference")]
    assert decision["result"] == "pass"
    assert decision["remaining"]["max_calls"] is not None
    assert any(item["ref"] == "evidence:artifact-targets" and item.get("sha256")
               for item in decision["evidence"])
    assert any(item["ref"].startswith("artifact:") for item in decision["evidence"])
    assert all("condition" in d for d in [decision])
    assert len(events(runner, "coordination.handoff")) == 1
    assert len(events(runner, "coordination.result")) == 1
    assert runner.latest()["verify"]["data"]["artifact_version"]


@pytest.mark.parametrize("value,coordinate", [
    (needs_input(["需要用户另行上传的第三方实测数据"]), True),
    (needs_input(UNREAD, decision_request={"question": "是否追加预算", "options": ["允许", "拒绝"]}), True),
    (needs_input(UNREAD, decision_request={"question": "是否授权提额", "permission": {"member": "author"}}), True),
    (needs_input(), False),
])
def test_genuine_human_questions_are_preserved(tmp_path, monkeypatch, value, coordinate):
    store, runner = build(tmp_path, coordinate=coordinate)

    async def generate(*args, **kwargs):
        state = store.get(args[6])["data"]
        if state["definition"]["kind"] == "document":
            result = {"files": {"docs/report.md": "# 结论\n2 + 3 = 5。"}, "summary": "报告已保存"}
        else:
            result = value
        return {"text": json.dumps(result, ensure_ascii=False), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    verify = runner.latest()["verify"]["data"]
    assert verify["decision_request"]["id"]
    assert not verify.get("coordination_decisions")
    assert not events(runner, "coordination.handoff")


def test_repeated_needs_input_hands_off_once_then_escalates(tmp_path, monkeypatch):
    store, runner = build(tmp_path)
    calls = []

    async def generate(*args, **kwargs):
        state = store.get(args[6])["data"]
        calls.append(state["stage_id"])
        if state["definition"]["kind"] == "document":
            value = {"files": {"docs/report.md": "# 结论\n2 + 3 = 5。"}, "summary": "报告已保存"}
        else:
            value = needs_input()
        return {"text": json.dumps(value, ensure_ascii=False), "call_id": f"fixture-{len(calls)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    verify = runner.latest()["verify"]["data"]
    assert len(verify["coordination_decisions"]) == 1
    assert len(events(runner, "coordination.handoff")) == 1
    assert verify["decision_request"]["id"]
    assert calls.count("verify") <= 4


def test_configured_readonly_expert_returns_to_original_owner(tmp_path, monkeypatch):
    store, runner = build(tmp_path, experts={
        "unread_project_evidence": {"agent_id": "evidence_finder", "role": "只读核查项目内证据归属"}})
    stages = []

    async def generate(*args, **kwargs):
        state = store.get(args[6])["data"]
        stages.append(state["stage_id"])
        if state["definition"]["kind"] == "document":
            value = {"files": {"docs/report.md": "# 结论\n2 + 3 = 5。"}, "summary": "报告已保存"}
        elif state["stage_id"].startswith("consult_"):
            value = {"summary": "依据已在项目内，由审阅节点按引用读取"}
        elif not state.get("coordination_decisions"):
            value = needs_input()
        elif not state.get("context_documents"):
            value = read_targets(state)
        else:
            value = passed()
        return {"text": json.dumps(value, ensure_ascii=False), "call_id": f"fixture-{len(stages)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data().get("message")
    expert = next(stage for stage in stages if stage.startswith("consult_"))
    assert runner.latest()[expert]["data"]["status"] == "completed"
    assert stages[stages.index(expert) + 1] == "verify"
    [returned] = events(runner, "coordination.expert_returned")
    assert "依据已在项目内" in returned["message"]
