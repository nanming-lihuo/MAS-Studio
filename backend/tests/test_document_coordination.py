import asyncio
import json
from pathlib import Path

import pytest

from mas.engine import Runner
from mas import coordination
from mas.store import Store
from test_artifact_reviews import graph
from test_core import build_runner


def test_delivery_closes_only_unstarted_expert_nodes(tmp_path):
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    stale = runner.new_node({"id": "consult_probe", "kind": "report", "title": "只读核查",
                             "role": "核查", "agent_id": "expert", "depends_on": [], "mode": "single"}, 1)
    normal = runner.new_node(graph()["nodes"][0], 1)
    assert runner.store.get(stale["id"])["data"]["status"] == "pending"

    assert coordination.close_stale(runner) == [stale["id"]]
    assert runner.store.get(stale["id"])["data"]["status"] == "interrupted"
    assert runner.store.get(normal["id"])["data"]["status"] == "pending"
    with runner.store.connect() as db:
        [event] = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM events WHERE run_id=? AND type='coordination.stale_closed'",
            (runner.id,))]
    assert stale["id"] in event["message"]

    assert coordination.close_stale(runner) == []


def test_reading_focus_resumes_only_missing_evidence_once(tmp_path):
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    node = runner.new_node(graph()["nodes"][0])
    refs = ["historical-output:metrics.json", "historical-output:curve.png"]
    runner.store.patch(node["id"], {"attempt": 2, "status": "running", "tool_steps": [{"id": "a"}],
                                    "context_documents": [{"ref": refs[0], "characters": 130},
                                                          {"ref": refs[1], "characters": 70}]})
    assert refs[1] in coordination.reading_focus(runner, node, refs)
    assert refs[0] not in coordination.reading_focus(runner, node, refs)
    [decision] = runner.store.get(node["id"])["data"]["coordination_decisions"].values()
    assert decision["evidence"] == [refs[1]]


@pytest.mark.parametrize("enabled,recovers,status,handoffs", [
    (False, True, "failed", 0),
    (True, True, "passed", 1),
    (True, False, "failed", 1),
])
def test_review_handoff_requires_actual_read(tmp_path, monkeypatch, enabled, recovers, status, handoffs):
    store = Store(tmp_path / "db.sqlite3")
    runner = build_runner(store, tmp_path, Runner, profile="adaptive")
    inherited = tmp_path / "project" / "workspace" / "tests" / "test_inherited.py"
    inherited.parent.mkdir()
    inherited.write_text("raise AssertionError('document run executed inherited tests')", encoding="utf-8")
    runner.update(graph={**graph(), "coordinate_documents": enabled,
                         "word_report": {"source": "docs/report.md", "filename": "report.docx",
                                         "producer": "draft", "reviewer": "verify"}})
    runner.providers.save("fixture", {"base_url": "https://example.com", "protocol": "responses",
                                     "model": "fixture", "api_key": "fixture"})
    calls = []

    async def generate(*args, **kwargs):
        state = store.get(args[6])["data"]
        calls.append(state["stage_id"])
        if state["stage_id"] == "draft":
            value = {"files": {"docs/report.md": "# Report\n2 + 3 = 5."}, "summary": "saved"}
        elif recovers and state.get("coordination_decisions") and not state.get("context_documents"):
            targets = state["artifact_targets"]["targets"][0]["files"]
            value = {"read": [{"ref": "artifact:" + target["path"]} for target in targets]}
        else:
            value = {"files": {}, "verdict": "pass", "issues": [], "summary": "reviewed"}
        return {"text": json.dumps(value), "call_id": f"fixture-{len(calls)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    state = runner.latest()["verify"]["data"]
    assert runner.data()["status"] == status, state.get("error")
    assert "source_baseline" not in runner.latest()
    decisions = list(state.get("coordination_decisions", {}).values())
    assert len(decisions) == handoffs
    if decisions:
        assert decisions[0]["result"] == ("pass" if status == "passed" else "failed")
        assert decisions[0]["version"] == state["artifact_targets"]["version"]
        assert calls.count("draft") == 1
    if status == "passed":
        [output] = runner.data()["delivery_check"]["outputs"]
        assert output["path"] == "report.docx" and output["download"]
        assert output["validation"]["package_checked"]
        assert (Path(runner.project["data"]["root"]) / output["artifact"]).is_file()


@pytest.mark.parametrize("fault", ["format_exhausted", "missing_word_source"])
def test_expert_returns_advice_to_original_document_owner(tmp_path, monkeypatch, fault):
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph={**graph(), "coordinate_documents": True,
                         "document_experts": {fault: {"agent_id": "editor", "role": "文档协议核查"}},
                         "word_report": {"source": "docs/report.md", "filename": "final.docx",
                                         "producer": "draft", "reviewer": "verify"}})
    runner.providers.save("fixture", {"base_url": "https://example.com", "protocol": "responses",
                                      "model": "fixture", "api_key": "fixture"})
    stages = []

    async def generate(*args, **kwargs):
        state = runner.store.get(args[6])["data"]
        stage = state["stage_id"]
        stages.append(stage)
        if stage.startswith("consult_"):
            value = {"summary": "提交 docs/report.md 并核对最终版本"}
        elif stage == "draft" and not state.get("coordination_decisions"):
            if fault == "format_exhausted":
                return {"text": "invalid JSON " + str(len(stages)), "call_id": str(len(stages))}
            value = {"files": {"docs/notes.md": "interim note"}, "summary": "draft"}
        elif stage == "draft":
            value = {"files": {"docs/report.md": "# Report\nMeasured result."}, "summary": "saved"}
        elif not state.get("context_documents"):
            targets = state["artifact_targets"]["targets"][0]["files"]
            value = {"read": [{"ref": "artifact:" + t["path"]} for t in targets]}
        else:
            value = {"files": {}, "summary": "reviewed", "verdict": "pass", "issues": []}
        return {"text": json.dumps(value), "call_id": str(len(stages))}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.latest()["draft"]["data"].get("error")
    [expert_stage] = [s for s in stages if s.startswith("consult_")]
    assert stages[stages.index(expert_stage) + 1] == "draft"
    assert runner.latest()[expert_stage]["data"]["status"] == "completed"
    assert len(runner.data()["delivery_check"]["outputs"]) == 1


def test_dispute_consults_readonly_expert_with_versioned_upstream_evidence(tmp_path, monkeypatch):
    runner = build_runner(Store(tmp_path / "db.sqlite3"), tmp_path, Runner, profile="adaptive")
    runner.update(graph={**graph(), "coordinate_documents": True, "document_experts": {
        "ownership_dispute": {"agent_id": "fact_checker", "role": "来源核查"}}})
    runner.providers.save("fixture", {"base_url": "https://example.com", "protocol": "responses",
                                      "model": "fixture", "api_key": "fixture"})
    calls = []

    async def generate(*args, **kwargs):
        state = runner.store.get(args[6])["data"]
        stage = state["stage_id"]
        calls.append(stage)
        if stage == "draft":
            value = {"files": {"docs/report.md": "Results: five observations."}, "summary": "done"}
        elif stage.startswith("consult_"):
            assert "five observations" in args[3]
            value = {"summary": "原文提供观测数，审阅者可依据该版本复核。"}
        else:
            file = state["artifact_targets"]["targets"][0]["files"][0]
            ref = "artifact:" + file["path"]
            if not state.get("context_documents"):
                value = {"read": [{"ref": ref}]}
            elif not state.get("coordination_decisions"):
                value = {"coordination_request": {"reason": "核对计数应由作者还是审阅者接手", "refs": [ref]}}
            else:
                value = {"files": {}, "summary": "reviewed", "verdict": "pass", "issues": []}
        return {"text": json.dumps(value), "call_id": str(len(calls))}

    monkeypatch.setattr(runner.providers, "generate", generate)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.latest()["verify"]["data"].get("error")
    assert len([s for s in calls if s.startswith("consult_")]) == 1
