import os
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from mas import api as module
from mas.store import Store
from mas.providers import Providers
from mas.security import protect


def test_presentation_environment_reports_discovery_without_claiming_render_success(client):
    result = client.get('/api/environment/presentation').raise_for_status().json()
    assert result['host_only'] is True and result['automatic_install'] is False
    assert result['authoring']['verified'] is False
    assert result['renderers']['libreoffice']['verified'] is False
    assert result['renderers']['powerpoint']['verified'] is False
    assert '逐页渲染' in result['note']


@pytest.mark.parametrize("format_name, filename", [
    ("PNG", "figure.png"),
    ("JPEG", "figure.jpg"),
    ("WEBP", "figure.webp"),
])
def test_imported_image_retains_original_and_exposes_visual_page(
    client, tmp_path, format_name, filename
):
    from PIL import Image
    from mas.assistant import import_candidates

    project = client.post(
        "/api/projects",
        json={"name": "Image references", "task": "Inspect figure", "output_directory": str(tmp_path / "project")},
    ).raise_for_status().json()
    image = BytesIO()
    Image.new("RGB", (31, 19), "blue").save(image, format=format_name)
    original = image.getvalue()
    source = tmp_path / filename
    source.write_bytes(original)
    (tmp_path / "notes.md").write_text("# Notes", encoding="utf-8")
    candidates = import_candidates([str(source), str(tmp_path / "notes.md")])
    assert {item["name"] for item in candidates["files"]} == {filename, "notes.md"}

    route = f"/api/projects/{project['id']}/documents"
    record = client.post(route, files={"file": (filename, original)}).raise_for_status().json()
    assert "原图已保留" in record["data"]["text"]
    assert "不要仅凭此索引推断图中数据" in record["data"]["text"]
    visual = f"{route}/{record['id']}/visual"
    assert client.get(visual).raise_for_status().json() == {"pages": 1}
    assert client.get(visual + "?download=true").raise_for_status().content == original
    preview = client.get(visual + "?page=1").raise_for_status()
    with Image.open(BytesIO(preview.content)) as rendered:
        assert rendered.format == "PNG"
        assert rendered.size == (31, 19)
    assert client.get(visual + "?page=2").status_code == 404


def test_imported_image_rejects_extension_mismatch(client, tmp_path):
    from PIL import Image

    project = client.post(
        "/api/projects",
        json={"name": "Invalid figure", "task": "Inspect figure", "output_directory": str(tmp_path / "project")},
    ).raise_for_status().json()
    image = BytesIO()
    Image.new("RGB", (3, 3), "red").save(image, format="JPEG")
    response = client.post(
        f"/api/projects/{project['id']}/documents",
        files={"file": ("spoofed.png", image.getvalue())},
    )
    assert response.status_code == 422


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = Store(tmp_path / "api.sqlite3", pool_size=4)
    providers = Providers(store)
    store.create(
        "provider",
        {
            "name": "Fixture",
            "base_url": "https://example.com",
            "protocol": "chat",
            "model": "fixture",
            "secret": protect("fixture-key"),
            "enabled": True,
        },
        id="fixture",
    )
    store.create("settings", {"default_provider": "fixture"}, id="settings")
    monkeypatch.setattr(module, "store", store)
    monkeypatch.setattr(module, "providers", providers)
    with TestClient(module.app) as client:
        result = client.get("/api/bootstrap")
        client.headers["X-CSRF-Token"] = result.json()["csrf"]
        yield client


def test_revision_overflow_rejects_without_truncating_the_original_task(client):
    original = "original requirement\n" + "x" * 29900
    response = client.post('/api/projects', json={'name': 'Long requirement', 'task': original, 'provider_id': 'fixture'})
    assert response.status_code == 200
    project = response.json()
    assert project['data']['profile'] == 'adaptive'
    response = client.post('/api/projects/' + project['id'] + '/revise', json={'feedback': 'new requirement ' * 30})
    assert response.status_code == 422
    assert '未截断原始需求' in response.text
    assert module.store.get(project['id'])['data']['task'] == original


def test_revise_keep_task_prepares_new_run_without_appending_feedback(client):
    p = make_project(client)
    original = p["data"]["task"]
    draft = client.post(
        f"/api/projects/{p['id']}/revise",
        json={
            "feedback": "从原任务准备新运行",
            "keep_task": True,
            "patch": {"budget": {"max_calls": 12, "max_tokens": 50000}},
        },
    )
    draft.raise_for_status()
    assert draft.json()["id"] == p["id"]
    assert draft.json()["data"]["task"] == original
    assert draft.json()["data"]["budget"]["max_calls"] == 12
    assert draft.json()["data"]["budget"]["max_tokens"] == 50000

    module.store.patch(p["id"], {"current_version": "fixture", "status": "ready"})
    child = client.post(
        f"/api/projects/{p['id']}/revise",
        json={
            "feedback": "从原任务准备新运行",
            "keep_task": True,
            "patch": {
                "task": "Prepared new run requirement",
                "budget": {"max_calls": 15, "max_tokens": 60000},
            },
        },
    )
    child.raise_for_status()
    data = child.json()
    assert data["id"] != p["id"]
    assert data["data"]["task"] == "Prepared new run requirement"
    assert data["data"]["budget"]["max_calls"] == 15
    assert data["data"]["budget"]["max_tokens"] == 60000
    assert data["data"]["revision_feedback"] == "从原任务准备新运行"
    assert not module.store.list("run", project_id=data["id"])


def test_legacy_required_unread_exposes_local_pdf_recovery(client, monkeypatch):
    from PIL import Image
    import io
    from mas.graph import template

    p = (
        client.post(
            "/api/projects",
            json={
                "name": "Local evidence",
                "task": "Read original pages",
                "provider_id": "fixture",
            },
        )
        .raise_for_status()
        .json()
    )
    buffer = io.BytesIO()
    image = Image.new("RGB", (24, 20), "white")
    image.save(buffer, format="PDF", save_all=True, append_images=[image] * 19)
    doc = (
        client.post(
            f"/api/projects/{p['id']}/documents",
            files={"file": ("course.pdf", buffer.getvalue(), "application/pdf")},
        )
        .raise_for_status()
        .json()
    )
    run = module.store.create(
        "run",
        {
            "status": "needs_input",
            "document_ids": [doc["id"]],
            "graph": template("light"),
            "budget": module.Budget().model_dump(),
        },
        project_id=p["id"],
    )
    missing = [
        "课程 PDF 第12、13页：没有可核对的原页内容。",
        "课程 PDF 第14–16、18–20页：没有原页内容。",
    ]
    node = module.store.create(
        "node",
        {
            "stage_id": "requirements",
            "definition": {"kind": "requirements"},
            "status": "needs_input",
            "round": 1,
            "required_unread": missing,
            "error": "必要资料尚未读取",
        },
        project_id=p["id"],
        parent_id=run["id"],
    )
    detail = client.get(f"/api/runs/{run['id']}").raise_for_status().json()
    assert detail["local_document_questions"][node["id"]] == [
        12,
        13,
        14,
        15,
        16,
        18,
        19,
        20,
    ]
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    resumed = (
        client.post(f"/api/runs/{run['id']}/nodes/{node['id']}/read-local-document")
        .raise_for_status()
        .json()
    )
    assert resumed["data"]["status"] == "queued"
    assert not resumed["data"].get("confirmed_decisions")
    assert module.store.get(node["id"])["data"]["document_evidence_request"][
        "pages"
    ] == [12, 13, 14, 15, 16, 18, 19, 20]


def test_authentication_and_host_binding(client):
    assert (
        client.get("/api/projects", headers={"host": "attacker.example"}).status_code
        == 400
    )
    assert (
        client.post("/api/projects", json={}, headers={"X-CSRF-Token": ""}).status_code
        == 403
    )
    assert (
        client.get(
            "/api/projects", headers={"origin": "https://attacker.example"}
        ).status_code
        == 403
    )
    raw = TestClient(module.app)
    assert raw.get("/api/projects").status_code == 401


def test_switch_run_model_while_active_and_preserves_run_state(client):
    owner = module.store.create(
        "project", {"name": "Fixture", "provider_id": "other", "model": "project-model"}
    )
    run = module.store.create(
        "run",
        {
            "status": "running",
            "provider_id": "old",
            "model": "old-model",
            "calls_reserved": 7,
            "tokens_charged": 123,
            "project_snapshot": {"model": "old-model"},
        },
        project_id=owner["id"],
    )
    completed = module.store.create(
        "node",
        {"status": "completed", "session_id": "original-session"},
        parent_id=run["id"],
    )
    route = f"/api/runs/{run['id']}/model"
    body = {"provider_id": "fixture", "model": "new-model", "reasoning_effort": "auto"}
    active_call = module.store.create("call", {"status": "running"}, parent_id=run["id"])
    active_update = client.put(route, json=body).raise_for_status().json()
    assert active_update["data"]["status"] == "running"
    assert module.store.get(active_call["id"]) == active_call
    module.store.patch(active_call["id"], {"status": "completed"})
    module.store.patch(run["id"], {"status": "waiting_provider"})
    assert client.put(route, json={**body, "provider_id": "missing"}).status_code == 422
    updated = client.put(route, json=body).raise_for_status().json()
    data = updated["data"]
    assert data["runtime_model_override"]["model"] == "new-model"
    assert not data["runtime_model_override"]["allow_fallback"]
    assert (data["status"], data["calls_reserved"], data["tokens_charged"]) == (
        "waiting_provider",
        7,
        123,
    )
    assert data["project_snapshot"] == {"model": "old-model"}
    assert module.store.get(owner["id"]) == owner
    assert module.store.get(completed["id"]) == completed
    assert [item["type"] for item in module.store.events(run["id"])] == [
        "run.model_changed"
    ]
    module.store.patch(run["id"], {"budget": {"output_tokens": 8192}})
    assert (
        client.put(route, json={**body, "context_input_tokens": 8000}).status_code
        == 422
    )
    assert (
        client.put(route, json={**body, "context_input_tokens": 2_000_001}).status_code
        == 422
    )
    overridden = (
        client.put(
            route,
            json={**body, "context_input_tokens": 1_000_000, "output_tokens": 16384},
        )
        .raise_for_status()
        .json()
    )
    assert (
        overridden["data"]["runtime_model_override"]["context_input_tokens"]
        == 1_000_000
    )
    assert overridden["data"]["runtime_model_override"]["output_tokens"] == 16384
    assert overridden["data"]["budget"]["output_tokens"] == 8192
    assert client.put(route, json={**body, "output_tokens": 16384}).status_code == 422
    assert client.put(route, json={**body, "output_tokens": 262145}).status_code == 422
    assert (
        client.put(
            route,
            json={**body, "context_input_tokens": 1_000_000, "output_tokens": 64000},
        )
        .raise_for_status()
        .json()["data"]["runtime_model_override"]["output_tokens"]
        == 64000
    )
    assert client.put(route, json={**body, "output_tokens": 1}).status_code == 422
    unlimited = client.put(route, json={**body, "output_tokens": 0}).raise_for_status().json()
    assert unlimited["data"]["runtime_model_override"]["output_tokens"] == 0
    inherited = (
        client.put(route, json={**body, "context_input_tokens": None, "output_tokens": None})
        .raise_for_status()
        .json()
    )
    assert inherited["data"]["runtime_model_override"]["context_input_tokens"] == 16_000
    assert "output_tokens" not in inherited["data"]["runtime_model_override"]


def test_document_revision_invalidates_confirmation_and_old_version_is_retained(client):
    p = client.post(
        "/api/projects",
        json={
            "name": "API fixture",
            "task": "Build addition module",
            "profile": "light",
            "provider_id": "fixture",
            "execution_mode": "trusted_local",
        },
    ).json()
    detail = client.get("/api/projects/" + p["id"]).json()
    g = detail["graph"]
    assert (
        client.post(
            "/api/projects/" + p["id"] + "/graph/approve",
            json={"version": g["version"]},
        ).status_code
        == 200
    )
    first = client.post(
        "/api/projects/" + p["id"] + "/documents/text",
        json={"name": "norms.md", "text": "original"},
    ).json()
    second = client.post(
        "/api/projects/" + p["id"] + "/documents/text",
        json={
            "name": "norms.md",
            "text": "new",
            "expected_hash": first["data"]["hash"],
        },
    ).json()
    assert (
        second["data"]["revision"] == 2
        and module.store.get(first["id"])["data"]["text"] == "original"
    )
    assert (
        client.post(
            "/api/projects/" + p["id"] + "/runs",
            json={"request_id": "changed-documents"},
        ).status_code
        == 409
    )
    assert (
        client.get(
            "/api/projects/" + p["id"] + "/file", params={"path": "../studio.sqlite3"}
        ).status_code
        == 422
    )


def test_delivered_workspace_keeps_confirmed_execution_visible(client, tmp_path):
    p = client.post(
        "/api/projects",
        json={
            "name": "Delivered confirmation",
            "task": "Deliver a module",
            "profile": "light",
            "provider_id": "fixture",
            "execution_mode": "trusted_local",
            "output_directory": str(tmp_path / "delivered"),
        },
    ).raise_for_status().json()
    detail = client.get(f"/api/projects/{p['id']}").raise_for_status().json()
    g = detail["graph"]
    client.post(
        f"/api/projects/{p['id']}/graph/approve", json={"version": g["version"]}
    ).raise_for_status()
    confirmed = module.store.get(g["id"])
    assert confirmed["data"]["approved"] and confirmed["data"]["signature"]
    used_signature = confirmed["data"]["signature"]
    module.store.create(
        "run",
        {"status": "passed", "graph_signature": used_signature},
        project_id=p["id"],
    )
    before = module.store.get(p["id"])
    delivered_hash = "d" * 64
    module.store.patch(
        p["id"], {"workspace_hash": delivered_hash, "current_version": delivered_hash}
    )
    after = module.store.get(p["id"])
    assert module.signature(before["data"], g["data"]["graph"]) != module.signature(
        after["data"], g["data"]["graph"]
    )
    detail = client.get(f"/api/projects/{p['id']}").raise_for_status().json()
    assert detail["graph"]["data"]["approved"] is False
    assert detail["graph"]["data"]["executed"] is True


def test_provider_public_data_has_no_key(client):
    result = client.get("/api/providers").json()
    assert "fixture-key" not in str(result) and "dpapi:" not in str(result)
    assert result["providers"][0]["data"]["has_key"]


def test_resume_paused_run_updates_visible_status(client):
    p = module.store.create("project", {"name": "Paused test"})
    r = module.store.create(
        "run", {"status": "paused", "pause_requested": True}, project_id=p["id"]
    )
    result = client.post("/api/runs/" + r["id"] + "/control", json={"action": "resume"})
    assert result.status_code == 200
    assert result.json()["data"]["status"] == "running"
    assert result.json()["data"]["pause_requested"] is False


def test_pilot_verification_requires_confirmation_and_the_same_candidate(
    client, monkeypatch
):
    p = make_project(client)
    run = module.store.create(
        "run",
        {"status": "needs_input", "candidate_version": "frozen"},
        project_id=p["id"],
    )
    monkeypatch.setattr(module.acceptance, "profile", lambda _: {"entry": "check.py"})
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    graph = module.graph_for(p)
    action = module.store.create(
        "assistant_action",
        {
            "project_id": p["id"],
            "project_version": p["version"],
            "graph_version": graph["version"],
            "status": "pending",
            "kind": "verify_candidate",
            "title": "复验",
            "summary": "复跑原样测试",
            "args": {"run_id": run["id"], "candidate_version": "frozen"},
        },
        project_id=p["id"],
    )
    route = f"/api/assistant/actions/{action['id']}"
    assert not client.get(route + "/preview").raise_for_status().json().get("error")
    assert client.post(route + "/confirm", json={}).status_code != 200
    module.store.patch(run["id"], {"candidate_version": "changed"})
    assert client.get(route + "/preview").json()["error"]
    assert client.post(route + "/confirm", json={"confirm": True}).status_code == 409
    module.store.patch(run["id"], {"candidate_version": "frozen"})
    result = (
        client.post(route + "/confirm", json={"confirm": True})
        .raise_for_status()
        .json()
    )
    assert result["run_id"] == run["id"]
    assert module.store.get(run["id"])["data"]["verification_pending"] is True


def test_model_effort_inheritance_is_frozen_for_run_and_changes_invalidate_confirmation(
    client,
):
    module.store.patch(
        "fixture", {"model": "gpt-6.2-sol", "reasoning_effort": "medium"}
    )
    p = client.post(
        "/api/projects",
        json={
            "name": "Reasoning fixture",
            "task": "Build addition module",
            "profile": "light",
            "provider_id": "fixture",
            "execution_mode": "trusted_local",
        },
    ).json()
    assert p["data"]["model"] == ""
    detail = client.get("/api/projects/" + p["id"]).json()
    g = detail["graph"]
    g["data"]["graph"]["nodes"][2]["reasoning_effort"] = "high"
    saved = client.put(
        "/api/projects/" + p["id"] + "/graph",
        json={"graph": g["data"]["graph"], "version": g["version"]},
    ).json()
    client.post(
        "/api/projects/" + p["id"] + "/graph/approve",
        json={"version": saved["version"]},
    ).raise_for_status()
    run = client.post(
        "/api/projects/" + p["id"] + "/runs", json={"request_id": "reasoning-frozen"}
    ).json()
    assert (
        run["data"]["model"] == "gpt-6.2-sol"
        and run["data"]["reasoning_effort"] == "medium"
    )
    assert run["data"]["graph"]["nodes"][2]["reasoning_effort"] == "high"
    module.store.patch("fixture", {"model": "gpt-6.1-sol", "reasoning_effort": "low"})
    frozen = client.get("/api/runs/" + run["id"]).json()["run"]["data"]
    assert (
        frozen["model"] == "gpt-6.2-sol"
        and frozen["graph"]["nodes"][2]["reasoning_effort"] == "high"
    )
    config = client.get("/api/providers/fixture/model-options?model=gpt-6.2-sol").json()
    assert "max" in [x["value"] for x in config["options"]]


def test_delivered_project_cannot_start_another_run(client):
    project = make_project(client, "Frozen delivered project")
    module.store.patch(project["id"], {"current_version": "delivered-version"})

    response = client.post(
        f"/api/projects/{project['id']}/runs",
        json={"request_id": "must-not-rerun-delivered"},
    )

    assert response.status_code == 409
    assert "已交付版本" in response.json()["detail"]
    assert not list(module.store.iter_all("run", project_id=project["id"]))


def make_project(client, name="Control fixture"):
    response = client.post(
        "/api/projects",
        json={
            "name": name,
            "task": "Build a validated addition module",
            "profile": "light",
            "provider_id": "fixture",
            "execution_mode": "trusted_local",
        },
    )
    response.raise_for_status()
    return response.json()


def test_delivery_supplement_waits_for_a_newer_saved_repair_draft(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = make_project(client)
    run = module.store.create("run", {
        "status": "delivery_pending", "sealed_round": 5,
        "budget": {"max_rounds": 8},
        "candidate_version": "old-candidate", "candidate_bytes_hash": "old-bytes",
        "candidate_snapshot": "old-snapshot",
        "delivery_check": {"passed": False, "code_version": "old-candidate"},
        "project_snapshot": {**project["data"], "profile": "adaptive"},
        "adaptive_accepted_candidate": "old-candidate",
    }, project_id=project["id"])
    node = module.store.create("node", {
        "round": 6, "status": "needs_input", "stage_id": "fix_6",
        "definition": {"kind": "implementation"},
        "draft_checkpoint": {"revision": 2, "paths": ["service.py"]},
    }, parent_id=run["id"], project_id=project["id"])
    url = f"/api/runs/{run['id']}"
    state = client.get(url).raise_for_status().json()["delivery"]
    assert state["blocked_by_repair_round"] == 6
    assert not state["can_run"]
    response = client.post(url + "/run-delivery", json={
        "confirm": True, "candidate_version": "old-candidate",
        "delivery_entry": "service.py", "delivery_outputs": ["results.csv"],
    })
    assert response.status_code == 409 and "第 6 轮已有修复草稿" in response.json()["detail"]
    queued = client.post(url + "/control", json={
        "action": "repair_delivery", "confirm": True, "instruction": "继续已保存的第 6 轮修复",
    }).raise_for_status().json()["data"]
    assert queued["status"] == "queued" and queued["repair_delivery_until_round"] == 6
    assert module.store.get(node["id"])["data"]["draft_checkpoint"]["revision"] == 2


def test_delivery_repair_waits_for_an_answer_to_the_existing_question(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = make_project(client)
    run = module.store.create("run", {
        "status": "needs_input", "sealed_round": 5, "budget": {"max_rounds": 8},
        "candidate_version": "old", "delivery_check": {"passed": False},
    }, project_id=project["id"])
    node = module.store.create("node", {
        "status": "needs_input", "stage_id": "fix_6", "round": 6,
        "decision_request": {"id": "formal-proof", "question": "Which evidence?"},
        "draft_checkpoint": {"revision": 4, "paths": ["experiment.py"]},
    }, parent_id=run["id"], project_id=project["id"])
    url = f"/api/runs/{run['id']}/control"
    response = client.post(url, json={"action": "repair_delivery", "confirm": True, "instruction": "continue"})
    assert response.status_code == 409
    result = client.post(url, json={"action": "resume", "answers": {"formal-proof": "review.md"}})
    assert result.raise_for_status().json()["data"]["status"] == "queued"
    assert module.store.get(node["id"])["data"]["draft_checkpoint"]["revision"] == 4


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_delivery_plan_and_frozen_supplement(
    client, monkeypatch, tmp_path, legacy
):
    import asyncio
    from mas.engine import Runner

    monkeypatch.setattr(module, "startup_worker", lambda: None)
    p = (
        client.post(
            "/api/projects",
            json={
                "name": "Frozen experiment",
                "task": "平台应执行测试和全量实验，交付实际实验数据及收敛曲线。",
                "profile": "light",
                "provider_id": "fixture",
                "context_input_tokens": 32000,
                "execution_mode": "trusted_local",
                "output_directory": str(tmp_path / "experiment"),
            },
        )
        .raise_for_status()
        .json()
    )
    pid = p["id"]
    graph = client.get(f"/api/projects/{pid}/graph").raise_for_status().json()
    client.post(
        f"/api/projects/{pid}/graph/approve", json={"version": graph["version"]}
    ).raise_for_status()
    route = f"/api/projects/{pid}/runs"
    blocked = client.post(route, json={"request_id": "blocked-experiment"})
    assert blocked.status_code == 409 and "必交产物" in blocked.text
    r = (
        client.post(
            route, json={"request_id": "develop-experiment", "development_only": True}
        )
        .raise_for_status()
        .json()
    )
    rid = r["id"]
    assert r["data"]["context_input_tokens"] == 32000
    assert all(
        node["context_input_tokens"] == 32000 for node in r["data"]["graph"]["nodes"]
    )
    assert module.store.claim("fixture", kind="run") == rid
    runner = Runner(module.store, rid, "fixture")
    (runner.work / "run_experiment.py").write_text(
        "from pathlib import Path\n"
        'Path("results.csv").write_text("trial,value\\n1,2.5\\n")\n'
        'Path("curve.svg").write_text(\'<svg xmlns="http://www.w3.org/2000/svg"/>\')\n',
        encoding="utf-8",
    )
    version = runner.seal("experiment")
    review = runner.new_node({"id": "review", "kind": "review", "title": "Review"})
    tests = runner.new_node({"id": "tests", "kind": "tests", "title": "Tests"})
    module.store.patch(
        review["id"],
        {"status": "completed", "code_version": version, "verdict": "pass"},
    )
    module.store.patch(
        tests["id"],
        {
            "status": "completed",
            "code_version": version,
            "test_result": {"passed": True},
        },
    )
    assert not asyncio.run(runner.deliver())
    assert runner.data()["status"] == "delivery_pending"
    workspace = Path(p["data"]["root"]) / "workspace"
    if legacy:
        module.store.patch(
            pid, {"current_version": version, "current_delivery_id": f"run-{rid}"}
        )
        runner.update(status="passed", delivery_snapshot_id=f"run-{rid}")
        (workspace / "user-work.txt").write_text("keep", encoding="utf-8")
    module.store.finish(rid, "fixture")
    detail = client.get(f"/api/runs/{rid}").raise_for_status().json()
    assert detail["delivery"]["can_run"] and not detail["delivery"]["delivery_passed"]
    assert (
        client.get(f"/api/projects/{pid}").json()["project"]["data"]["status"]
        == "delivery_pending"
    )
    body = {
        "confirm": True,
        "candidate_version": version,
        "delivery_entry": "run_experiment.py",
        "delivery_outputs": ["results.csv", "curve.svg"],
        "execution_config": {
            "output_checks": {"results.csv": {"min_rows": 1, "finite": ["value"]}}
        },
    }
    supplement_route = f"/api/runs/{rid}/run-delivery"
    assert (
        client.post(
            supplement_route, json={**body, "delivery_entry": "missing.py"}
        ).status_code
        == 409
    )
    if legacy:
        import json
        from mas.assistant import Assistant

        async def model(self, prompt):
            context = json.JSONDecoder().raw_decode(prompt)[0]
            assert context["current_run_evidence"]["candidate_version"] == version
            assert any(
                file["path"] == "run_experiment.py" and "results.csv" in file["excerpt"]
                for file in context["frozen_candidate_sources"]["excerpts"]
            )
            return {
                "answer": "使用冻结候选中的脚本。",
                "actions": [
                    {"kind": "start_run", "args": {}},
                    {"kind": "run_delivery", "args": {**body, "run_id": rid}},
                ],
            }

        monkeypatch.setattr(Assistant, "model", model)
        plan_route = f"/api/runs/{rid}/delivery-plan"
        assert (
            client.post(plan_route, json={"candidate_version": "stale"}).status_code
            == 409
        )
        plan = (
            client.post(plan_route, json={"candidate_version": version})
            .raise_for_status()
            .json()
        )
        assert (
            client.post(plan_route, json={"candidate_version": version}).json()["id"]
            == plan["id"]
        )
        asyncio.run(Assistant(module.store, plan["id"]).run())
        (action,) = module.store.get(plan["id"])["data"]["result"]["actions"]
        assert action["data"]["kind"] == "run_delivery"
        action_route = f"/api/assistant/actions/{action['id']}"
        assert module.store.get(rid)["data"]["status"] == "passed"
        module.store.patch(
            action["id"],
            {"args": {**action["data"]["args"], "delivery_entry": "missing.py"}},
        )
        assert "缺少运行文件" in client.get(action_route + "/preview").json()["error"]
        module.store.patch(action["id"], {"args": action["data"]["args"]})
        preview = client.get(action_route + "/preview").raise_for_status().json()
        assert preview["configuration"]["delivery_outputs"] == body["delivery_outputs"]
        client.post(
            action_route + "/confirm", json={"confirm": True}
        ).raise_for_status()
        queued = module.store.get(rid)
    else:
        queued = client.post(supplement_route, json=body).raise_for_status().json()
    assert queued["data"]["project_snapshot"] == r["data"]["project_snapshot"]
    assert module.store.claim("supplement", kind="run") == rid
    asyncio.run(Runner(module.store, rid, "supplement").run_job())
    module.store.finish(rid, "supplement")
    detail = client.get(f"/api/runs/{rid}").raise_for_status().json()
    assert detail["delivery"]["delivery_passed"], detail["run"]["data"].get(
        "delivery_check"
    )
    assert detail["run"]["data"]["candidate_version"] == version
    outputs = detail["run"]["data"]["delivery_check"]["outputs"]
    assert {item["path"] for item in outputs} == {"results.csv", "curve.svg"}
    assert not detail["calls"]
    assert client.post(supplement_route, json=body).status_code == 409
    if legacy:
        assert (workspace / "user-work.txt").read_text(encoding="utf-8") == "keep"


def test_delete_provider_requires_confirmation_erases_key_and_keeps_history(client):
    client.put(
        "/api/providers/unused",
        json={
            "data": {
                "name": "Unused fixture",
                "base_url": "https://example.org",
                "protocol": "chat",
                "model": "fixture",
                "api_key": "test-only-delete-key",
                "enabled": False,
            }
        },
    ).raise_for_status()
    old = module.store.get("unused")
    call = module.store.create(
        "call",
        {"provider_id": "unused", "status": "completed", "output": "retained history"},
    )
    assert client.delete("/api/providers/unused").status_code == 422
    result = client.request(
        "DELETE",
        "/api/providers/unused",
        json={"confirm": True, "version": old["version"]},
    )
    assert result.status_code == 200
    assert "unused" not in [
        p["id"] for p in client.get("/api/providers").json()["providers"]
    ]
    assert (
        not module.store.get("unused")["data"]["secret"]
        and module.store.get(call["id"])["data"]["output"] == "retained history"
    )


def test_delete_active_provider_is_blocked_and_default_is_reassigned(client):
    p = make_project(client)
    r = module.store.create(
        "run", {"status": "running", "provider_id": "fixture"}, project_id=p["id"]
    )
    original = module.store.get("fixture")
    assert (
        client.request(
            "DELETE",
            "/api/providers/fixture",
            json={"confirm": True, "version": original["version"]},
        ).status_code
        == 409
    )
    module.store.patch(r["id"], {"status": "passed"})
    client.put(
        "/api/providers/backup",
        json={
            "data": {
                "name": "Backup fixture",
                "base_url": "https://example.org",
                "protocol": "chat",
                "model": "fixture",
                "api_key": "backup-test-key",
                "enabled": True,
                "fallback_id": "fixture",
            }
        },
    ).raise_for_status()
    result = client.request(
        "DELETE",
        "/api/providers/fixture",
        json={"confirm": True, "version": original["version"]},
    )
    assert result.status_code == 200
    assert client.get("/api/providers").json()["default"] == "backup"
    assert not module.store.get("backup")["data"].get("fallback_id")


def test_draft_feedback_changes_current_configuration_and_revisions_share_one_project(
    client,
):
    p = make_project(client)
    changed = client.post(
        "/api/projects/" + p["id"] + "/revise", json={"feedback": "增加输入校验"}
    ).json()
    assert changed["id"] == p["id"] and len(client.get("/api/projects").json()) == 1
    client.post(
        "/api/projects/" + p["id"] + "/documents/text",
        json={"name": "team.md", "text": "风格保持一致"},
    ).raise_for_status()
    module.store.patch(p["id"], {"current_version": "test-baseline", "status": "ready"})
    root = module.store.get(p["id"])
    base = Path(root["data"]["root"])
    delivered = base / "versions" / "test-baseline"
    (delivered / "docs").mkdir(parents=True)
    (delivered / "docs" / "contract.md").write_text(
        "published contract", encoding="utf-8"
    )
    (delivered / "service.py").write_bytes(b"value = 1\r\n")
    (base / "workspace" / "service.py").write_text("value = 2\n", encoding="utf-8")
    history = base / "runs" / "old-run" / "report.md"
    history.parent.mkdir(parents=True)
    history.write_text("old run", encoding="utf-8")
    g = module.store.get(root["data"]["graph_id"])
    child = client.post(
        "/api/projects/" + p["id"] + "/revise", json={"feedback": "增加新的独立函数"}
    ).json()
    grouped = client.get("/api/projects").json()
    assert len(grouped) == 1 and len(grouped[0]["revisions"]) == 2
    detail = client.get("/api/projects/" + child["id"]).json()
    assert detail["family"]["id"] == p["id"]
    child_files = (
        client.get(f"/api/projects/{child['id']}/files").raise_for_status().json()
    )
    assert {
        file["path"] for file in child_files if file["path"].startswith("workspace/")
    } == {
        "workspace/docs/contract.md",
        "workspace/service.py",
    }
    assert not any(file["path"].startswith("runs/") for file in child_files)
    child_code = client.get(
        f"/api/projects/{child['id']}/file", params={"path": "workspace/service.py"}
    )
    assert child_code.raise_for_status().json()["content"] == "value = 1\n"
    child_root = Path(detail["project"]["data"]["root"])
    assert not (child_root / "workspace" / "service.py").exists()
    with ZipFile(
        BytesIO(
            client.get(f"/api/projects/{child['id']}/export").raise_for_status().content
        )
    ) as archive:
        assert archive.read("workspace/service.py") == b"value = 1\r\n"
    version = module.store.create(
        "version", {"path": str(delivered)}, project_id=p["id"]
    )
    with ZipFile(
        BytesIO(
            client.get(f"/api/projects/{p['id']}/versions/{version['id']}/download")
            .raise_for_status()
            .content
        )
    ) as archive:
        assert archive.read("service.py") == b"value = 1\r\n"
    old_files = client.get(f"/api/projects/{p['id']}/files").raise_for_status().json()
    assert any(file["path"] == "runs/old-run/report.md" for file in old_files)
    assert not any(file["path"].startswith("iterations/") for file in old_files)
    client.put(
        f"/api/projects/{child['id']}/file",
        json={
            "path": "workspace/service.py",
            "hash": child_code.json()["hash"],
            "content": "value = 3\n",
        },
    ).raise_for_status()
    assert (child_root / "workspace" / "service.py").read_text() == "value = 3\n"
    assert (delivered / "service.py").read_text() == "value = 1\n"
    assert (
        detail["project"]["data"]["budget"] == root["data"]["budget"]
        and len(detail["documents"]) == 1
    )
    assert (
        detail["graph"]["data"]["graph"] == g["data"]["graph"]
        and not detail["graph"]["data"]["approved"]
    )
    old_config = {
        k: v for k, v in root["data"].items() if k in module.ProjectInput.model_fields
    }
    assert (
        client.put(
            "/api/projects/" + p["id"],
            json={
                **old_config,
                "version": root["version"],
                "standards": "should not mutate delivered config",
            },
        ).status_code
        == 409
    )
    new_graph = detail["graph"]["data"]["graph"]
    new_graph["nodes"][0]["title"] = "新版本专属需求节点"
    client.put(
        "/api/projects/" + child["id"] + "/graph",
        json={"graph": new_graph, "version": detail["graph"]["version"]},
    ).raise_for_status()
    assert (
        module.store.get(root["data"]["graph_id"])["data"]["graph"]["nodes"][0]["title"]
        != "新版本专属需求节点"
    )
    result = client.request(
        "DELETE", "/api/projects/" + child["id"], json={"confirm": True}
    )
    assert result.status_code == 200
    assert (
        client.get("/api/projects").json() == []
        and len(client.get("/api/projects/trash").json()) == 1
    )
    client.post("/api/projects/" + p["id"] + "/restore").raise_for_status()
    assert len(client.get("/api/projects").json()) == 1


def test_budget_extension_preserves_usage_and_completed_nodes(client):
    p = make_project(client)
    r = module.store.create_run(
        p["id"],
        {
            "status": "budget_exhausted",
            "budget": {"max_calls": 4, "max_tokens": 5000, "max_rounds": 2},
            "calls_reserved": 4,
            "tokens_charged": 4000,
        },
        "budget-extension",
    )
    good = module.store.create("node", {"status": "completed"}, parent_id=r["id"])
    blocked = module.store.create(
        "node", {"status": "budget_exhausted"}, parent_id=r["id"]
    )
    result = client.post(
        "/api/runs/" + r["id"] + "/budget",
        json={"confirm": True, "max_calls": 12, "max_tokens": 50000, "resume": True},
    )
    result.raise_for_status()
    d = result.json()["data"]
    assert (
        d["calls_reserved"] == 4
        and d["tokens_charged"] == 4000
        and d["status"] == "queued"
    )
    assert (
        module.store.get(good["id"])["data"]["status"] == "completed"
        and module.store.get(blocked["id"])["data"]["status"] == "pending"
    )
    assert (
        client.post(
            "/api/runs/" + r["id"] + "/budget", json={"confirm": True, "max_calls": 2}
        ).status_code
        == 422
    )


def test_planning_call_cap_stops_structural_retry(client, monkeypatch):
    import asyncio
    from mas.assistant import Assistant
    from mas.providers import operation_context

    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = make_project(client)
    body = {"kind": "plan", "project_id": project["id"],
            "max_calls": 1, "allow_fallback": False}
    for invalid in (0, True, 33):
        assert client.post("/api/assistant/jobs", json={**body, "max_calls": invalid}).status_code == 422

    requests = []

    async def generate(self, provider, model, system, prompt, **kwargs):
        assert kwargs["allow_fallback"] is False
        self.store.reserve_call(operation_context.get(), 128)
        requests.append(prompt)
        return {"text": '{"summary":"missing graph"}'}

    monkeypatch.setattr(Providers, "generate", generate)
    response = client.post("/api/assistant/jobs", json=body)
    response.raise_for_status()
    job_id = response.json()["id"]
    asyncio.run(Assistant(module.store, job_id).run())
    data = module.store.get(job_id)["data"]
    assert data["status"] == "budget_exhausted"
    assert data["calls_reserved"] == 1
    assert len(requests) == 1


def run_assistant_fixture(client, monkeypatch, pid, response):
    import asyncio
    from mas.assistant import Assistant

    async def model(self, prompt, system=""):
        return response

    monkeypatch.setattr(Assistant, "model", model)
    result = client.post(
        "/api/assistant/jobs",
        json={
            "kind": "chat",
            "project_id": pid,
            "payload": {"message": "按要求提出操作，确认前不要执行"},
        },
    )
    result.raise_for_status()
    id = result.json()["id"]
    asyncio.run(Assistant(module.store, id).run())
    job = client.get("/api/assistant/jobs/" + id).json()
    assert job["data"]["status"] == "completed", job
    assert job["data"]["budget"]["max_calls"] == 32
    assert job["data"]["budget"]["output_tokens"] == 65536
    return job["data"]["result"]


def test_assistant_creation_import_requires_confirmation_and_is_idempotent(
    client, monkeypatch, tmp_path
):
    doc = tmp_path / "requirements.md"
    doc.write_text("# 需求\n实现加法，非数字输入报错", encoding="utf-8")
    result = run_assistant_fixture(
        client,
        monkeypatch,
        None,
        {
            "answer": "准备创建项目并导入资料，等待确认。",
            "actions": [
                {
                    "kind": "create_project",
                    "title": "创建验收项目",
                    "summary": "导入指定资料",
                    "args": {
                        "name": "Confirmed fixture",
                        "task": "Build a validated addition module",
                        "profile": "light",
                        "provider_id": "fixture",
                        "document_paths": [str(doc)],
                    },
                }
            ],
        },
    )
    assert client.get("/api/projects").json() == []
    action = result["actions"][0]
    url = "/api/assistant/actions/" + action["id"] + "/confirm"
    assert client.post(url, json={"confirm": False}).status_code == 422
    module.store.patch(action["id"], {"error": "旧的确认错误"})
    applied = client.post(url, json={"confirm": True})
    applied.raise_for_status()
    pid = applied.json()["project_id"]
    assert module.store.get(action["id"])["data"].get("error") == ""
    assert len(client.get("/api/projects/" + pid).json()["documents"]) == 1
    assert (
        client.post(url, json={"confirm": True}).json()["project_id"] == pid
        and len(client.get("/api/projects").json()) == 1
    )


def test_assistant_config_updates_current_version_and_context_is_isolated(
    client, monkeypatch
):
    p = make_project(client)
    other = make_project(client, "Separate project")
    module.store.create(
        "chat",
        {"role": "user", "content": "other-project-private-marker"},
        project_id=other["id"],
    )
    result = run_assistant_fixture(
        client,
        monkeypatch,
        p["id"],
        {
            "answer": "仅调整当前项目并发。",
            "actions": [
                {
                    "kind": "update_project",
                    "title": "调整并发",
                    "summary": "并发改成3",
                    "args": {"patch": {"budget": {"concurrency": 3}}},
                }
            ],
        },
    )
    assert module.store.get(p["id"])["data"]["budget"]["concurrency"] == 2
    action = result["actions"][0]
    client.post(
        "/api/assistant/actions/" + action["id"] + "/confirm", json={"confirm": True}
    ).raise_for_status()
    assert (
        module.store.get(p["id"])["data"]["budget"]["concurrency"] == 3
        and len(client.get("/api/projects").json()) == 2
    )
    assert "other-project-private-marker" not in str(
        client.get("/api/assistant/history", params={"project_id": p["id"]}).json()
    )


def test_assistant_previews_complete_project_configuration(client, monkeypatch):
    p = make_project(client)
    patch = {
        "profile": "standard",
        "context_input_tokens": 48000,
        "budget": {"output_tokens": 12000},
        "public_search_permission": "ask",
        "delivery_mode": "required",
        "delivery_entry": "experiment.py",
        "delivery_outputs": ["results.csv"],
        "execution_config": {"args": ["--formal"], "short_args": ["--smoke"]},
    }
    response = run_assistant_fixture(client, monkeypatch, p["id"], {
        "answer": "补齐运行配置后确认启动。",
        "actions": [
            {"kind": "update_project", "title": "确认配置", "args": {"patch": patch}},
            {"kind": "start_run", "title": "开始运行", "args": {}},
        ],
    })
    (action,) = response["actions"]
    assert action["data"]["kind"] == "update_project"
    route = f"/api/assistant/actions/{action['id']}"
    preview = client.get(route + "/preview").raise_for_status().json()
    assert not preview["delivery_gap"]
    effective = preview["configuration"]
    assert effective["context_input_tokens"] == 48000
    assert effective["budget"]["concurrency"] == 2
    assert effective["budget"]["output_tokens"] == 12000
    assert effective["profile"] == "standard"
    assert effective["execution_config"]["short_args"] == ["--smoke"]
    assert effective["public_search_permission"] == "ask"
    assert module.store.get(p["id"])["data"]["delivery_outputs"] == []
    client.post(route + "/confirm", json={"confirm": True}).raise_for_status()
    assert module.store.get(p["id"])["data"]["delivery_outputs"] == ["results.csv"]


def test_confirmed_planning_rebases_following_start_action(client, monkeypatch):
    import copy
    from mas.graph import inspect, signature

    p = make_project(client)
    result = run_assistant_fixture(
        client,
        monkeypatch,
        p["id"],
        {
            "answer": "先规划再确认运行",
            "actions": [
                {"kind": "design_topology", "title": "规划", "args": {}},
                {"kind": "start_run", "title": "运行", "args": {}},
            ],
        },
    )
    plan_action, start_action = result["actions"]
    client.post(
        "/api/assistant/actions/" + plan_action["id"] + "/confirm",
        json={"confirm": True},
    ).raise_for_status()
    current = client.get("/api/projects/" + p["id"]).json()
    graph = copy.deepcopy(current["graph"]["data"]["graph"])
    graph["nodes"][0]["title"] = "已重新设计的需求分析"
    proposal = module.store.create(
        "proposal",
        {
            "status": "pending",
            "value": {"graph": graph},
            "check": inspect(graph, p["data"]["profile"]),
            "source_action_id": plan_action["id"],
        },
        project_id=p["id"],
    )
    client.put(
        "/api/projects/" + p["id"] + "/graph",
        json={
            "version": current["graph"]["version"],
            "graph": graph,
        },
    ).raise_for_status()
    assert module.store.get(proposal["id"])["data"]["status"] == "applied"
    updated = client.get("/api/projects/" + p["id"]).json()
    action = module.store.get(start_action["id"])["data"]
    assert action["graph_version"] == updated["graph"]["version"]
    assert action["source_signature"] == signature(updated["project"]["data"], graph)
    started = client.post(
        "/api/assistant/actions/" + start_action["id"] + "/confirm",
        json={"confirm": True},
    )
    started.raise_for_status()
    run = module.store.get(started.json()["run_id"])
    assert run["project_id"] == p["id"]
    assert run["data"]["graph"]["nodes"][0]["title"] == graph["nodes"][0]["title"]
    assert [n["id"] for n in run["data"]["graph"]["nodes"]] == [
        n["id"] for n in graph["nodes"]
    ]


def test_small_changes_reuse_draft_and_no_branch_before_delivery(client):
    p = make_project(client)
    pid = p["id"]
    module.store.create(
        "version",
        {"path": "unused", "hash": "fixture"},
        id="fixture-snapshot",
        project_id=pid,
    )
    assert (
        client.post(f"/api/projects/{pid}/versions/fixture-snapshot/branch").status_code
        == 409
    )
    first = client.post(
        f"/api/projects/{pid}/revise",
        json={
            "feedback": "small change before delivery",
            "patch": {"budget": {"concurrency": 16}},
        },
    )
    first.raise_for_status()
    assert first.json()["id"] == pid
    assert first.json()["data"]["budget"]["concurrency"] == 16
    module.store.patch(pid, {"current_version": "fixture-snapshot", "status": "ready"})
    draft = client.post(
        f"/api/projects/{pid}/revise", json={"feedback": "add feature"}
    ).json()
    next_change = client.post(
        f"/api/projects/{pid}/revise",
        json={
            "feedback": "adjust feature label",
            "patch": {"budget": {"concurrency": 8}},
        },
    )
    next_change.raise_for_status()
    assert next_change.json()["id"] == draft["id"]
    assert next_change.json()["data"]["budget"]["concurrency"] == 8
    assert len(client.get(f"/api/projects/{pid}").json()["family"]["revisions"]) == 2


def test_revision_archive_restore_and_rollback_preserve_versions(client):
    p = make_project(client)
    pid = p["id"]
    module.store.patch(pid, {"current_version": "fixture", "status": "ready"})
    child = client.post(
        f"/api/projects/{pid}/revise", json={"feedback": "new feature"}
    ).json()
    cid = child["id"]
    assert client.get("/api/projects").json()[0]["id"] == cid
    url = f"/api/projects/{pid}/development-version"
    assert client.post(url, json={"action": "activate"}).status_code == 422
    assert (
        client.post(
            f"/api/projects/{cid}/development-version",
            json={"action": "activate", "confirm": True},
        ).status_code
        == 422
    )
    client.post(url, json={"action": "activate", "confirm": True}).raise_for_status()
    assert client.get("/api/projects").json()[0]["id"] == pid
    client.post(
        f"/api/projects/{cid}/development-version",
        json={"action": "archive", "confirm": True},
    ).raise_for_status()
    assert len(client.get(f"/api/projects/{pid}").json()["family"]["revisions"]) == 1
    versions = client.get(f"/api/projects/{pid}/development-versions").json()
    assert versions[-1]["archived"] and versions[-1]["number"] == 2
    assert (
        client.post(url, json={"action": "archive", "confirm": True}).status_code == 422
    )
    client.post(
        f"/api/projects/{cid}/development-version",
        json={"action": "restore", "confirm": True},
    ).raise_for_status()
    assert len(client.get(f"/api/projects/{pid}").json()["family"]["revisions"]) == 2
    module.store.create("run", {"status": "running"}, project_id=cid)
    assert (
        client.post(url, json={"action": "activate", "confirm": True}).status_code
        == 409
    )


def test_replace_archived_child_keeps_original_history_and_number(client):
    parent = make_project(client)["id"]
    module.store.patch(parent, {"current_version": "fixture", "status": "ready"})
    old = client.post(f"/api/projects/{parent}/revise", json={"feedback": "old draft"}).json()["id"]
    control = f"/api/projects/{old}/development-version"
    client.post(control, json={"action": "archive", "confirm": True}).raise_for_status()
    created = client.post(f"/api/projects/{parent}/revise", json={
        "feedback": "replacement", "replace_archived_revision": old,
    })
    created.raise_for_status()
    new = created.json()["id"]
    history = client.get(f"/api/projects/{parent}/development-versions").json()
    assert [(r["id"], r["number"], r["archived"]) for r in history] == [
        (parent, 1, False), (old, 2, True), (new, 2, False)]
    assert client.post(control, json={"action": "restore", "confirm": True}).status_code == 409
    client.post(f"/api/projects/{new}/development-version", json={"action": "archive", "confirm": True}).raise_for_status()
    client.post(control, json={"action": "restore", "confirm": True}).raise_for_status()


def test_docx_upload_preserves_body_tables_and_handles_broken_metadata(client):
    import io, zipfile
    from docx import Document

    p = make_project(client)
    doc = Document()
    doc.add_paragraph("requirements before table")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "interface"
    table.cell(0, 1).text = "POST /tasks"
    doc.add_paragraph("requirements after table")
    source = io.BytesIO()
    doc.save(source)
    damaged = io.BytesIO()
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(damaged, "w") as out:
        for entry in original.infolist():
            content = original.read(entry.filename)
            if entry.filename == "[Content_Types].xml":
                content = content.replace(
                    b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
                    b"application/vnd.openxmlformats-officedocument.themeManager+xml",
                )
            out.writestr(entry, content)
    for content in (source.getvalue(), damaged.getvalue()):
        uploaded = client.post(
            f"/api/projects/{p['id']}/documents",
            files={
                "file": (
                    "requirements.docx",
                    content,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        uploaded.raise_for_status()
        text = uploaded.json()["data"]["text"]
        assert (
            text.index("before table")
            < text.index("interface | POST /tasks")
            < text.index("after table")
        )
    invalid = client.post(
        f"/api/projects/{p['id']}/documents",
        files={"file": ("invalid.docx", b"not a zip")},
    )
    assert invalid.status_code == 422 and "DOCX" in invalid.json()["detail"]


def test_creation_conversations_are_isolated_from_old_workspace_history(client):
    from mas.assistant import scope_for

    module.store.create(
        "chat",
        {"role": "user", "content": "old-global-test-marker"},
        project_id="__workspace__",
    )
    scope = scope_for(module.store, None, "fresh-draft")
    module.store.create(
        "chat", {"role": "user", "content": "fresh-marker"}, project_id=scope
    )
    fresh = client.get(
        "/api/assistant/history", params={"conversation_id": "fresh-draft"}
    ).json()
    assert "fresh-marker" in str(fresh) and "old-global-test-marker" not in str(fresh)
    assert (
        client.get(
            "/api/assistant/history", params={"conversation_id": "another-draft"}
        ).json()
        == []
    )
    job = client.post(
        "/api/assistant/jobs",
        json={
            "kind": "chat",
            "payload": {"message": "new request", "conversation_id": "another-draft"},
        },
    ).json()
    assert module.store.get(job["id"])["data"]["scope"] == "__workspace__:another-draft"


def test_file_catalog_preserves_paths_and_reveal_is_scoped(client, monkeypatch):
    from mas.files import root_for

    p = make_project(client)
    root = root_for(p)
    for name in (
        "workspace/main.py",
        "workspace/tests/test_main.py",
        "workspace/docs/design.md",
        "runs/run1/report.md",
    ):
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("fixture", encoding="utf-8")
    files = client.get("/api/projects/" + p["id"] + "/files").json()
    by = {f["path"]: f for f in files}
    assert by["workspace/main.py"]["category"] == "code"
    assert by["workspace/tests/test_main.py"]["category"] == "tests"
    assert by["workspace/docs/design.md"]["category"] == "documents"
    assert by["runs/run1/report.md"]["report_type"] == "overall"
    called = []
    monkeypatch.setattr(
        module.subprocess, "Popen", lambda args, **kwargs: called.append(args)
    )
    response = client.post(
        "/api/projects/" + p["id"] + "/reveal", json={"path": "workspace/main.py"}
    )
    if os.name != "nt":
        # The file-manager reveal action is Windows-only by design.
        assert response.status_code == 422
        assert "不支持打开资源管理器" in response.json()["detail"]
        assert not called
    else:
        response.raise_for_status()
        assert called[0][0] == "explorer.exe" and called[0][-1] == str(
            root / "workspace/main.py"
        )
    assert (
        client.post(
            "/api/projects/" + p["id"] + "/reveal", json={"path": "../outside.txt"}
        ).status_code
        >= 400
    )


def test_revalidate_corrects_old_false_negative_without_model_or_graph_mutation(client):
    import copy
    from mas.graph import signature

    p = make_project(client)
    detail = client.get("/api/projects/" + p["id"]).json()
    candidate = copy.deepcopy(detail["graph"]["data"]["graph"])
    candidate["nodes"].append(
        {
            "id": "freeze",
            "kind": "document",
            "title": "Frozen evidence",
            "role": "Document completed implementation",
            "agent_id": "freeze",
            "depends_on": ["implementation"],
            "mode": "single",
            "owned_files": [],
        }
    )
    for n in candidate["nodes"]:
        if n["kind"] in ("review", "tests"):
            n["depends_on"] = ["freeze"]
    source = signature(p["data"], detail["graph"]["data"]["graph"])
    proposal = module.store.create(
        "proposal",
        {
            "status": "pending",
            "value": {"graph": candidate},
            "check": {"valid": False, "errors": ["old validator false negative"]},
            "source_signature": source,
        },
        project_id=p["id"],
    )
    response = client.post("/api/proposals/" + proposal["id"] + "/revalidate")
    response.raise_for_status()
    value = response.json()["data"]
    assert (
        value["check"]["valid"]
        and value["value"]["graph"] == candidate
        and value["source_signature"] == source
    )
    assert (
        module.store.get(detail["graph"]["id"])["version"] == detail["graph"]["version"]
    )
    assert not module.store.list("call") and not module.store.list("assistant_job")


def test_chat_attachments_are_scoped_and_enter_real_model_context(client, monkeypatch):
    import io, asyncio, json
    from PIL import Image
    from mas.assistant import Assistant
    from mas.providers import image_context, Providers

    p = make_project(client)
    other = make_project(client, "other")
    png = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(png, format="PNG")

    def upload(name, blob):
        r = client.post(
            "/api/assistant/attachments",
            params={"project_id": p["id"]},
            files={"file": (name, blob)},
        )
        r.raise_for_status()
        return r.json()

    image = upload("clipboard.png", png.getvalue())
    doc = upload("task.md", b"attachment-context-marker")
    assert client.get(image["url"]).content == png.getvalue()
    denied = client.post(
        "/api/assistant/jobs",
        json={
            "kind": "chat",
            "project_id": other["id"],
            "payload": {"message": "read", "attachment_ids": [image["id"]]},
        },
    )
    assert denied.status_code == 403
    seen = []

    async def generate(self, provider, model, system, prompt, **kwargs):
        seen.append((prompt, image_context.get()))
        return {"text": json.dumps({"answer": "fixture inspected", "actions": []})}

    monkeypatch.setattr(Providers, "generate", generate)
    job = client.post(
        "/api/assistant/jobs",
        json={
            "kind": "chat",
            "project_id": p["id"],
            "payload": {
                "message": "read attached materials",
                "attachment_ids": [image["id"], doc["id"]],
            },
        },
    ).json()
    asyncio.run(Assistant(module.store, job["id"]).run())
    assert module.store.get(job["id"])["data"]["status"] == "completed"
    assert (
        "attachment-context-marker" in seen[0][0]
        and seen[0][1][0]["mime"] == "image/png"
    )
    assert image_context.get() is None
    follow = client.post(
        "/api/assistant/jobs",
        json={"kind": "plan", "project_id": p["id"], "payload": {}},
    ).json()
    assert set(module.store.get(follow["id"])["data"]["attachment_ids"]) == {
        image["id"],
        doc["id"],
    }
    assert (
        client.post(
            "/api/assistant/attachments",
            params={"project_id": p["id"]},
            files={"file": ("bad.png", b"invalid")},
        ).status_code
        == 422
    )


def test_resume_prefers_progress_and_preserves_old_run(client):
    p = make_project(client)
    pid = p["id"]
    old = module.store.create_run(
        pid,
        {
            "status": "waiting_provider",
            "budget": {"max_calls": 1, "max_tokens": 5000, "max_rounds": 2},
            "calls_reserved": 1,
            "tokens_charged": 5000,
        },
        "recover-old",
    )
    newer = module.store.create_run(pid, {"status": "cancelled"}, "accidental-new")
    complete = module.store.create("node", {"status": "completed"}, parent_id=old["id"])
    blocked = module.store.create(
        "node", {"status": "waiting_provider"}, parent_id=old["id"]
    )
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["recommended_run_id"] == old["id"]
    assert (
        client.post(
            f"/api/projects/{pid}/runs", json={"request_id": "unconfirmed-restart"}
        ).status_code
        == 409
    )
    client.post(
        f"/api/runs/{old['id']}/budget",
        json={"confirm": True, "max_calls": None, "max_tokens": None, "resume": True},
    ).raise_for_status()
    module.store.reserve_call(old["id"], 8000)
    assert module.store.get(old["id"])["data"]["tokens_charged"] == 13000
    assert module.store.get(complete["id"])["data"]["status"] == "completed"
    assert module.store.get(blocked["id"])["data"]["status"] == "pending"
    assert module.store.get(newer["id"])["data"]["status"] == "cancelled"
    updated = client.get(f"/api/projects/{pid}").json()
    assert updated["project"]["data"]["status"] == "queued"
    assert updated["family"]["revisions"][0]["status"] == "queued"
    assert client.get("/api/projects").json()[0]["data"]["status"] == "queued"


def test_archive_one_run_keeps_active_run_and_usage(client):
    p = make_project(client)
    pid = p["id"]
    cancelled = module.store.create(
        "run", {"status": "cancelled", "tokens_charged": 5000}, project_id=pid
    )
    active = module.store.create("run", {"status": "running"}, project_id=pid)
    delivered = module.store.create("run", {"status": "passed"}, project_id=pid)
    call = module.store.create("call", {"output": "partial"}, parent_id=cancelled["id"])
    archive = {"confirm": True, "archive": True}
    for protected in (active, delivered):
        assert (
            client.post(
                f"/api/runs/{protected['id']}/archive", json=archive
            ).status_code
            == 409
        )

    run_id = cancelled["id"]
    client.post(f"/api/runs/{run_id}/archive", json=archive).raise_for_status()
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["recommended_run_id"] == active["id"]
    assert run_id not in {r["id"] for r in detail["runs"]}
    assert detail["archived_runs"][0]["id"] == run_id
    assert detail["project_telemetry"]["budget_tokens"] == 5000
    assert module.store.get(call["id"])["data"]["output"] == "partial"
    assert (
        client.post(
            f"/api/runs/{run_id}/control", json={"action": "resume"}
        ).status_code
        == 409
    )

    client.post(
        f"/api/runs/{run_id}/archive", json={"confirm": True, "archive": False}
    ).raise_for_status()
    detail = client.get(f"/api/projects/{pid}").json()
    assert not detail["archived_runs"]
    assert run_id in {r["id"] for r in detail["runs"]}


def test_node_metrics_accumulate_retries_without_counting_idle_time(client):
    run = module.store.create(
        "run", {"status": "waiting_provider", "tokens_charged": 950}
    )
    node = module.store.create(
        "node",
        {
            "status": "waiting_provider",
            "attempt": 2,
            "started_at": "2026-01-01T10:10:00+00:00",
            "ended_at": "2026-01-01T10:10:30+00:00",
        },
        parent_id=run["id"],
    )
    with module.store.connect() as db:
        db.executemany(
            "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,'{}')",
            [
                (run["id"], node["id"], event, f"2026-01-01T{at}+00:00")
                for event, at in (
                    ("node.started", "10:00:00"),
                    ("node.failed", "10:01:00"),
                    ("node.started", "10:10:00"),
                    ("node.failed", "10:10:30"),
                )
            ],
        )
    for data in (
        {
            "started_at": "2026-01-01T10:00:01+00:00",
            "usage_known": True,
            "usage": {"total_tokens": 150},
        },
        {
            "started_at": "2026-01-01T10:10:01+00:00",
            "usage_known": False,
            "reservation_tokens": 800,
        },
    ):
        module.store.create(
            "call", {**data, "node_id": node["id"]}, parent_id=run["id"]
        )

    telemetry = (
        client.get(f"/api/runs/{run['id']}")
        .raise_for_status()
        .json()["nodes"][0]["data"]["telemetry"]
    )
    assert telemetry["elapsed_seconds"] == 90
    assert telemetry["actual_tokens"] == 150
    assert telemetry["unknown_calls"] == 1
    assert telemetry["attempt_count"] == 2
    first, second = telemetry["attempts"]
    assert (first["calls"], first["actual_tokens"], first["elapsed_seconds"]) == (
        1,
        150,
        60,
    )
    assert (second["calls"], second["reserved_tokens"], second["elapsed_seconds"]) == (
        1,
        800,
        30,
    )


def test_permanent_run_delete_removes_only_confirmed_archived_run(client, tmp_path):
    root = tmp_path / "project"
    project = module.store.create("project", {"root": str(root), "name": "Fixture"})
    run = module.store.create("run", {"status": "cancelled"}, project_id=project["id"])
    other = module.store.create("run", {"status": "running"}, project_id=project["id"])
    rid = run["id"]
    route = f"/api/runs/{rid}/purge"
    output = root / "runs" / rid
    output.mkdir(parents=True)
    report = output / "report.md"
    report.write_text("test")
    sibling = root / "runs" / other["id"]
    sibling.mkdir()
    node = module.store.create("node", {}, parent_id=rid)
    artifact = module.store.create("artifact", {}, parent_id=node["id"])
    module.store.event(rid, "run.started", {})
    assert client.get(route + "-preview").status_code == 409
    module.store.archive_run(rid, True)
    preview = client.get(route + "-preview").raise_for_status().json()
    assert preview["path"] == str(output.resolve())
    assert (
        client.post(route, json={"confirm": True, "path": str(root)}).status_code == 409
    )
    assert report.exists()
    client.post(
        route, json={"confirm": True, "path": preview["path"]}
    ).raise_for_status()
    assert not output.exists() and sibling.is_dir()
    assert not module.store.events(rid) and not module.store.list("node", parent_id=rid)
    assert not module.store.list("artifact", parent_id=node["id"])
    assert client.get(f"/api/runs/{rid}").status_code == 404


def test_waiting_run_requires_an_answer_before_requeue(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = module.store.create("project", {"name": "Fixture"})
    run = module.store.create(
        "run", {"status": "needs_input"}, project_id=project["id"]
    )
    node = module.store.create(
        "node",
        {
            "status": "needs_input",
            "decision_request": {"question": "Which definition?"},
        },
        parent_id=run["id"],
    )
    route = f"/api/runs/{run['id']}/control"
    assert (
        client.post(route, json={"action": "resume", "instruction": " "}).status_code
        == 409
    )
    record = (
        client.post(
            route,
            json={"action": "resume", "instruction": "Confirmed expected behavior"},
        )
        .raise_for_status()
        .json()["data"]
    )
    assert record["status"] == "queued" and record["input_revision"] == 1
    assert record["confirmed_decisions"] == [
        {"questions": ["Which definition?"], "answer": "Confirmed expected behavior"}
    ]
    assert module.store.get(node["id"])["data"]["status"] == "pending"


def test_manual_import_rejects_snapshot_before_creating_workspace(client, tmp_path):
    from mas.files import snapshot
    from mas.git_objects import OBJECT_STORE

    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print(1)\n")
    frozen = tmp_path / "versions" / "run-example"
    snapshot(source, frozen, tmp_path / OBJECT_STORE)
    destination = tmp_path / "workspace"
    response = client.post(
        "/api/projects",
        json={
            "name": "Import snapshot",
            "task": "Import source",
            "source_directory": str(frozen),
            "output_directory": str(destination),
        },
    )
    assert response.status_code == 409
    assert "ZIP" in response.json()["detail"]
    assert not destination.exists()


def test_resume_only_unlocks_the_explicitly_reviewed_tool_step(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = module.store.create("project", {"name": "Fixture"})
    run = module.store.create(
        "run", {"status": "interrupted"}, project_id=project["id"]
    )
    node = module.store.create(
        "node",
        {
            "status": "interrupted",
            "interrupted_tool_step": {"id": "pending-check", "effects": ["draft:run"]},
        },
        parent_id=run["id"],
    )
    route = f"/api/runs/{run['id']}/control"
    assert (
        client.post(
            route, json={"action": "resume", "retry_unknown_tools": ["other-step"]}
        ).status_code
        == 409
    )
    assert (
        module.store.get(node["id"])["data"]["interrupted_tool_step"]["id"]
        == "pending-check"
    )
    client.post(
        route, json={"action": "resume", "retry_unknown_tools": ["pending-check"]}
    ).raise_for_status()
    assert module.store.get(node["id"])["data"]["interrupted_tool_step"] is None
    assert any(
        event["type"] == "node.tool_retry_authorized"
        for event in module.store.events(run["id"])
    )


def test_resume_rejects_unrecognized_fields_instead_of_ignoring_them(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    project = module.store.create("project", {"name": "Fixture"})
    run = module.store.create(
        "run", {"status": "interrupted"}, project_id=project["id"]
    )
    node = module.store.create(
        "node",
        {
            "status": "interrupted",
            "interrupted_tool_step": {"id": "pending-check", "effects": ["draft:run"]},
        },
        parent_id=run["id"],
    )
    route = f"/api/runs/{run['id']}/control"
    response = client.post(
        route,
        json={
            "action": "resume",
            "instruction": "允许重试",
            "retry_steps": ["pending-check"],
        },
    )
    assert response.status_code == 400
    assert "无法识别的字段" in response.json()["detail"]
    assert "retry_steps" in response.json()["detail"]
    assert (
        module.store.get(node["id"])["data"]["interrupted_tool_step"]["id"]
        == "pending-check"
    )
    assert module.store.get(run["id"])["data"]["status"] == "interrupted"


def test_reference_pdf_keeps_scanned_original_and_visual_pages(
    client, tmp_path, monkeypatch
):
    from PIL import Image
    from mas.providers import image_context
    import json

    project = (
        client.post(
            "/api/projects",
            json={
                "name": "PDF fixture",
                "task": "Read source",
                "output_directory": str(tmp_path / "project"),
            },
        )
        .raise_for_status()
        .json()
    )
    image = Image.new("RGB", (26, 18), "red")
    source = BytesIO()
    image.save(source, format="PDF")
    raw = source.getvalue()
    route = f"/api/projects/{project['id']}/documents"
    doc = (
        client.post(route, files={"file": ("scanned.pdf", raw)})
        .raise_for_status()
        .json()
    )
    pdf = f"{route}/{doc['id']}/pdf"
    assert client.get(pdf).raise_for_status().json() == {"pages": 1}
    assert client.get(pdf + "?download=true").content == raw
    assert client.get(pdf + "?page=2").status_code == 404
    assert client.get(pdf + "?page=1").content.startswith(b"\x89PNG")

    async def generate(*args, **kwargs):
        assert image_context.get()[0]["id"] == f"doc:{doc['id']}:page:1"
        return {
            "text": json.dumps({"markdown": "A scanned figure."}),
            "call_id": "fixture",
        }

    monkeypatch.setattr(module.providers, "generate", generate)
    assert (
        client.post(pdf + "/transcribe?page=1").raise_for_status().json()["markdown"]
        == "A scanned figure."
    )
    edited = (
        client.post(
            route + "/text",
            json={
                "name": "scanned.pdf",
                "text": "Reviewed transcript",
                "expected_hash": doc["data"]["hash"],
            },
        )
        .raise_for_status()
        .json()
    )
    assert client.get(f"{route}/{edited['id']}/pdf?download=true").content == raw


@pytest.mark.parametrize("numbered", [False, True])
def test_reply_attachments_resume_waiting_node(client, monkeypatch, tmp_path, numbered):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    monkeypatch.setattr(module.attachments, "DATA", tmp_path)
    project = module.store.create("project", {"name": "Fixture"})
    other = module.store.create("project", {"name": "Other"})
    run = module.store.create(
        "run", {"status": "needs_input"}, project_id=project["id"]
    )
    request = {"question": "Which definition?"}
    if numbered:
        request["id"] = "fixture-question"
    node = module.store.create(
        "node",
        {"status": "needs_input", "decision_request": request},
        parent_id=run["id"],
    )

    def reply(project_id):
        attachment = (
            client.post(
                "/api/assistant/attachments",
                params={"project_id": project_id},
                files={"file": ("evidence.md", b"evidence goes here")},
            )
            .raise_for_status()
            .json()
        )
        ids = [attachment["id"]]
        payload = (
            {"answers": {request["id"]: {"attachment_ids": ids}}}
            if numbered
            else {"attachment_ids": ids}
        )
        result = client.post(
            f"/api/runs/{run['id']}/control", json={"action": "resume", **payload}
        )
        return result, ids

    assert reply(other["id"])[0].status_code == 403
    assert module.store.get(node["id"])["data"]["status"] == "needs_input"
    result, ids = reply(project["id"])
    data = result.raise_for_status().json()["data"]
    assert data["status"] == "queued" and data["input_revision"] == 1
    assert data["confirmed_decisions"][0]["attachment_ids"] == ids
    assert module.store.get(node["id"])["data"]["status"] == "pending"


def test_revision_can_register_verified_historical_outputs_source_and_csv(client, monkeypatch, tmp_path):
    from mas.security import digest

    monkeypatch.setattr(module.attachments, "DATA", tmp_path)
    monkeypatch.setattr(module.execution_inputs, "DATA", tmp_path)
    root = tmp_path / "parent"
    p = module.store.create("project", {"name": "Parent", "root": str(root)})
    child = module.store.create("project", {"name": "Child", "root": str(tmp_path / "child"),
                                             "parent_project_id": p["id"]})
    csv = b"date,value\r\n2020-01-01,13\r\n"
    attachment = client.post("/api/assistant/attachments", params={"project_id": p["id"]},
                             files={"file": ("original.csv", csv)}).raise_for_status().json()
    binding = {"attachment_id": attachment["id"], "name": "original.csv", "sha256": digest(csv), "prefix": "STATION"}
    source = module.store.create("run", {"status": "passed"}, project_id=p["id"])
    frozen = root / "runs" / source["id"] / "snapshots" / "candidate"
    frozen.mkdir(parents=True)
    (frozen / "model.py").write_text("VALUE = 13\n")
    artifact = f"runs/{source['id']}/artifacts/outputs/metrics.json"
    output = root / artifact
    output.parent.mkdir(parents=True)
    output.write_bytes(b'{"value":13}')
    outputs = [{"path": "metrics.json", "artifact": artifact, "bytes": output.stat().st_size,
                "sha256": digest(output.read_bytes())}]
    module.store.patch(source["id"], {"candidate_snapshot": str(frozen), "candidate_version": "v1",
                                     "execution_input": binding,
                                     "delivery_check": {"passed": True, "code_version": "v1",
                                                        "execution_input": binding, "outputs": outputs}})
    r = module.store.create("run", {"status": "failed", "execution_mode": "trusted_local", "baseline_checked": True,
                                    "document_ids": ["frozen"], "budget": {"concurrency": 1}},
                            project_id=child["id"])
    payload = {"confirm": True, "source_run_id": source["id"], "reuse_csv": True}
    endpoint = f"/api/runs/{r['id']}/delivery-reference"
    other_project = module.store.create("project", {"name": "Unrelated"})
    other = module.store.create("run", {"status": "failed"}, project_id=other_project["id"])
    assert client.post(f"/api/runs/{other['id']}/delivery-reference", json=payload).status_code == 403
    data = client.post(endpoint, json=payload).raise_for_status().json()["data"]
    assert data["document_ids"] == ["frozen"] and not data["baseline_checked"]
    assert data["execution_input"] == binding
    from mas.resources import Resources

    resources = Resources()
    module.delivery_references.add_to_resources(module.store, module.store.get(r["id"]), resources)
    assert resources.items["historical-source:model.py"][1]().strip() == "VALUE = 13"
    assert resources.items["historical-output:metrics.json"][1]() == '{"value":13}'
    output.write_bytes(b'{"value":14}')
    assert client.post(endpoint, json=payload).status_code == 409


def test_confirmed_csv_can_bind_original_bytes_to_a_stopped_run(client, monkeypatch, tmp_path):
    import asyncio

    from mas.executors import execute
    from mas.security import digest

    monkeypatch.setattr(module.attachments, "DATA", tmp_path)
    monkeypatch.setattr(module.execution_inputs, "DATA", tmp_path)
    project = module.store.create("project", {"name": "Dataset fixture"})
    run = module.store.create(
        "run", {"status": "failed", "execution_mode": "trusted_local"},
        project_id=project["id"],
    )
    original = b"date,value\r\n2020-01-01,13\r\n"
    attachment = client.post(
        "/api/assistant/attachments", params={"project_id": project["id"]},
        files={"file": ("values.csv", original)},
    ).raise_for_status().json()
    body = {"confirm": True, "attachment_id": attachment["id"],
            "prefix": "STATION", "sha256": digest(original)}
    endpoint = f"/api/runs/{run['id']}/execution-input"
    assert client.post(endpoint, json=body).status_code == 409
    module.store.patch(run["id"], {"confirmed_decisions": [{"attachment_ids": [attachment["id"]]}]})
    assert client.post(endpoint, json={**body, "sha256": "0" * 64}).status_code == 409
    bound = client.post(endpoint, json=body).raise_for_status().json()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = module.execution_inputs.stage(module.store, bound["data"], scratch)
    assert Path(env["STATION_CSV"]).read_bytes() == original
    assert env["STATION_SHA256"] == digest(original)
    child = (
        "import hashlib, os, pathlib;"
        " blob = pathlib.Path(os.environ['STATION_CSV']).read_bytes();"
        " assert hashlib.sha256(blob).hexdigest() == os.environ['STATION_SHA256']"
    )
    result = asyncio.run(execute("python", scratch, "trusted_local", data_env=env,
                                 program=["python", "-c", child], protect_workspace=True))
    assert result["passed"] is True
    assert result["integrity_changes"] == []
    assert client.post(endpoint, json={**body, "prefix": "OTHER"}).status_code == 409


@pytest.mark.parametrize("mode", ["records", "files"])
def test_purge_trash_respects_file_mode_and_exact_confirmation(client, tmp_path, mode):
    root = tmp_path / "project-output"
    source = tmp_path / "source"
    source.mkdir()
    (source / "source.py").write_text("source")
    p = (
        client.post(
            "/api/projects",
            json={
                "name": "Purge fixture",
                "task": "Exercise local deletion options",
                "source_directory": str(source),
                "output_directory": str(root),
            },
        )
        .raise_for_status()
        .json()
    )
    pid = p["id"]
    record = module.store.create("chat", {"content": "fixture"}, project_id=pid)
    assert client.get(f"/api/projects/{pid}/purge-preview").status_code == 422
    client.request(
        "DELETE", f"/api/projects/{pid}", json={"confirm": True}
    ).raise_for_status()
    preview = client.get(f"/api/projects/{pid}/purge-preview").raise_for_status().json()
    assert preview["paths"] == [str(root.resolve())] and not preview["files_blocked"]
    body = {
        "mode": mode,
        "confirm": True,
        "confirm_name": preview["name"],
        "paths": preview["paths"],
        "attachment_paths": preview["attachment_paths"],
    }
    assert (
        client.post(
            f"/api/projects/{pid}/purge", json={**body, "confirm_name": "wrong"}
        ).status_code
        == 422
    )
    if mode == "files":
        assert (
            client.post(
                f"/api/projects/{pid}/purge", json={**body, "paths": [str(source)]}
            ).status_code
            == 409
        )
    client.post(f"/api/projects/{pid}/purge", json=body).raise_for_status()
    assert root.exists() == (mode == "records")
    assert (source / "source.py").is_file()
    assert not client.get("/api/projects/trash").json()
    assert not module.store.list("chat", project_id=pid)


def test_model_presentation_and_node_accounting_distinguish_usage(client):
    import json

    p = make_project(client)
    run = module.store.create_run(
        p["id"], {"status": "waiting_provider", "tokens_charged": 950}, "metrics-run"
    )
    node = module.store.create(
        "node",
        {
            "status": "completed",
            "started_at": "2026-01-01T10:00:00+00:00",
            "ended_at": "2026-01-01T10:01:00+00:00",
        },
        parent_id=run["id"],
    )
    member = module.store.create(
        "node", {"status": "completed", "member_of": node["id"]}, parent_id=run["id"]
    )
    call = module.store.create(
        "call",
        {
            "node_id": member["id"],
            "status": "completed",
            "output": json.dumps(
                {
                    "summary": "Ready",
                    "files": {"docs/spec.md": "# Requirements\n\nKeep this."},
                }
            ),
            "usage_known": True,
            "usage": {
                "input_tokens": 100, "output_tokens": 50, "total_tokens": 150,
                "input_tokens_details": {"cached_tokens": 35},
                "output_tokens_details": {"reasoning_tokens": 20},
            },
        },
        parent_id=run["id"],
    )
    module.store.create(
        "call",
        {
            "node_id": node["id"],
            "status": "failed",
            "usage_known": False,
            "reservation_tokens": 800,
        },
        parent_id=run["id"],
    )
    result = client.get(f"/api/runs/{run['id']}").raise_for_status().json()
    m = next(n["data"]["telemetry"] for n in result["nodes"] if n["id"] == node["id"])
    assert (
        m["actual_tokens"],
        m["reserved_tokens"],
        m["unknown_calls"],
        m["elapsed_seconds"],
    ) == (150, 800, 1, 60)
    assert result["telemetry"]["budget_tokens"] == 950
    assert (m["cached_input_tokens"], m["reasoning_tokens"]) == (35, 20)
    module.store.event(run["id"], "node.session_message",
                       {"call_id": call["id"], "kind": "response"}, member["id"])
    shown = (
        client.get(f"/api/calls/{call['id']}/presentation").raise_for_status().json()
    )
    assert (
        shown["summary"] == "Ready"
        and shown["files"][0]["content"] == "# Requirements\n\nKeep this."
    )


def test_custom_skill_can_be_deleted_without_changing_existing_snapshots(client):
    project = make_project(client)
    pid = project["id"]
    skill = client.post(
        "/api/skills",
        json={"name": "Temporary review", "roles": ["review"], "content": "Check evidence."},
    ).raise_for_status().json()
    module.store.patch(pid, {"skill_ids": [skill["id"]]})
    project = module.store.get(pid)
    graph = module.store.get(project["data"]["graph_id"])
    module.store.patch(graph["id"], {"approved": True, "signature": "old-signature"})
    snapshot = [{"id": skill["id"], **skill["data"]}]
    old_run = module.store.create("run", {"skill_snapshot": snapshot}, project_id=pid)

    deleted = client.request(
        "DELETE",
        f"/api/skills/{skill['id']}",
        json={"confirm": True, "version": skill["version"]},
    )
    assert deleted.status_code == 200
    assert skill["id"] not in {item["id"] for item in client.get("/api/skills").json()}
    assert module.store.get(pid)["data"]["skill_ids"] == []
    updated_graph = module.store.get(graph["id"])["data"]
    assert updated_graph["approved"] is False and updated_graph["signature"] == ""
    assert module.store.get(old_run["id"])["data"]["skill_snapshot"] == snapshot


def test_custom_skill_delete_requires_confirmation_and_current_version(client):
    skill = client.post(
        "/api/skills",
        json={"name": "Temporary review", "roles": ["review"], "content": "Check evidence."},
    ).raise_for_status().json()
    missing_confirmation = client.request(
        "DELETE", f"/api/skills/{skill['id']}", json={"version": skill["version"]}
    )
    stale_version = client.request(
        "DELETE", f"/api/skills/{skill['id']}", json={"confirm": True, "version": -1}
    )
    assert missing_confirmation.status_code == 422
    assert stale_version.status_code == 409


def test_planning_repair_uses_project_history_and_only_applies_graph_patch(
    client, monkeypatch
):
    import asyncio
    from mas.assistant import Assistant
    from mas.graph import template

    project = make_project(client)
    pid = project["id"]
    conversation_text = "Keep the public interface stable. " + "Detailed requirements. " * 100
    module.store.create(
        "chat",
        {"role": "user", "content": conversation_text},
        project_id=pid,
    )
    custom = (
        client.post(
            "/api/skills",
            json={
                "name": "Review fixture",
                "roles": ["review"],
                "content": "Require a concrete file and line.",
            },
        )
        .raise_for_status()
        .json()
    )
    module.store.patch(pid, {"skill_ids": [custom["id"]]})
    candidate = template(project["data"]["profile"])
    implementation = next(
        n for n in candidate["nodes"] if n["kind"] == "implementation"
    )
    old_dependencies = implementation["depends_on"]
    implementation["depends_on"] = []
    requests = []

    async def model(self, prompt, system, use_attachments=True):
        requests.append((prompt, system, use_attachments))
        return {
            "summary": "Restore implementation prerequisites.",
            "graph_patch": {
                "update_nodes": [
                    {"id": implementation["id"], "depends_on": old_dependencies}
                ]
            },
        }

    monkeypatch.setattr(Assistant, "model", model)
    job = (
        client.post(
            "/api/assistant/jobs",
            json={
                "kind": "plan",
                "project_id": pid,
                "payload": {"repair": True, "graph": candidate},
            },
        )
        .raise_for_status()
        .json()
    )
    asyncio.run(Assistant(module.store, job["id"]).run())
    job_data = module.store.get(job["id"])["data"]
    proposal = job_data["result"]["proposal"]["data"]
    assert proposal["check"]["valid"]
    assert (
        len(requests) == 1
        and conversation_text in requests[0][0]
        and requests[0][2] is False
    )
    assert (
        "拓扑设计与校验" in requests[0][0]
        and "Require a concrete file" not in requests[0][1]
    )
    assert proposal["value"]["graph"] == template(project["data"]["profile"])
    assert not job_data.get("skill_refs")


@pytest.mark.parametrize("status,parsed,terminal_output,shown", [
    ("running", False, '{"summary":"not-ready"}', ""),
    ("failed", False, '{"summary":"not-ready"}', ""),
    ("completed", False, '{"summary":"unparsed"}', ""),
    ("completed", True, '<tool_call>draft</tool_call>', ""),
    ("completed", True, '{"draft":{"action":"run","check":"regression"},"summary":"tool"}', ""),
    ("completed", True, '{"summary":"validated summary"}', "validated summary"),
])
def test_call_presentation_never_falls_back_to_partial_or_tool_payload(client, status, parsed, terminal_output, shown):
    project = make_project(client)
    run = module.store.create("run", {"status": "running"}, project_id=project["id"])
    node = module.store.create("node", {"status": "running"}, project_id=project["id"], parent_id=run["id"])
    call = module.store.create("call", {"status": status, "node_id": node["id"], "output": terminal_output},
                               project_id=project["id"], parent_id=run["id"])
    if parsed:
        module.store.event(run["id"], "node.session_message", {"call_id": call["id"], "kind": "response"}, node["id"])
    payload = client.get(f"/api/calls/{call['id']}/presentation").raise_for_status().json()
    assert payload["summary"] == shown and not payload["files"] and "output" not in payload
