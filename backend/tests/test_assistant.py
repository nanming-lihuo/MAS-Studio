import asyncio
import json
from mas.assistant import Assistant, normalize_proposal, visible_text, import_candidates
from mas.graph import template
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
