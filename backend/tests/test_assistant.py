import asyncio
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
