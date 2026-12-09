"""Architecture selector API surface: create + switch + preview, default zero regression."""

import pytest

from mas import api as module
from test_api import client, make_project  # noqa: F401  (reuse fixtures)
from mas.graph import validate


def _graph_of(pid):
    p = module.store.get(pid)
    return module.graph_for(p)["data"]["graph"]


def test_create_project_on_demand_builds_main_agent_graph(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    response = client.post("/api/projects", json={
        "name": "按需调用项目",
        "task": "按需求写一份带证据的报告",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
    })
    response.raise_for_status()
    pid = response.json()["id"]
    assert module.store.get(pid)["data"]["orchestration"] == "on_demand"
    graph = _graph_of(pid)
    assert graph["on_demand"]["enabled"] is True
    assert [n["id"] for n in graph["nodes"]] == ["chief"]
    assert graph["nodes"][0]["kind"] == "document"
    assert validate(graph, "adaptive")


def test_on_demand_code_contract_uses_implementation_node(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    response = client.post("/api/projects", json={
        "name": "按需代码产物",
        "task": "创建一个 Python Hello World 程序",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "on_demand_output": "code",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
    })
    response.raise_for_status()
    project = module.store.get(response.json()["id"])
    graph = _graph_of(project["id"])

    assert project["data"]["on_demand_output"] == "code"
    assert graph["on_demand"]["output"] == "code"
    assert graph["nodes"][0]["kind"] == "implementation"
    assert validate(graph, "adaptive")


def test_changing_on_demand_output_rebuilds_graph_and_invalidates_approval(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    response = client.post("/api/projects", json={
        "name": "按需模式切换产物",
        "task": "创建一份交付文档",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "on_demand_output": "document",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
    }).raise_for_status().json()
    pid = response["id"]
    graph = module.graph_for(module.store.get(pid))
    client.post(f"/api/projects/{pid}/graph/approve", json={"version": graph["version"]}).raise_for_status()

    updated = client.put(f"/api/projects/{pid}", json={
        "version": module.store.get(pid)["version"],
        "name": "按需模式切换产物",
        "task": "创建一份交付文档",
        "standards": "",
        "executor": "python",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "on_demand_output": "code",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
        "budget": module.store.get(pid)["data"]["budget"],
    })
    updated.raise_for_status()
    new_graph = module.graph_for(module.store.get(pid))
    assert new_graph["data"]["graph"]["nodes"][0]["kind"] == "implementation"
    assert new_graph["data"]["approved"] is False
    assert new_graph["data"]["signature"] == ""


def test_on_demand_rejects_non_adaptive_project_profile(client):
    response = client.post("/api/projects", json={
        "name": "无效按需项目",
        "task": "不允许以完整文档模式使用按需编排",
        "profile": "standard",
        "orchestration": "on_demand",
        "provider_id": "fixture",
    })
    assert response.status_code == 422


def test_create_project_default_keeps_preplanned_topology(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    pid = make_project(client)["id"]
    assert module.store.get(pid)["data"].get("orchestration", "preplanned") == "preplanned"
    graph = _graph_of(pid)
    assert "on_demand" not in graph
    assert len(graph["nodes"]) >= 1


def test_switch_orchestration_rebuilds_graph_and_invalidates_approval(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    pid = make_project(client)["id"]
    before = _graph_of(pid)
    assert "on_demand" not in before

    resp = client.put("/api/projects/" + pid, json={
        "version": module.store.get(pid)["version"],
        "name": "Control fixture",
        "task": "Build a validated addition module",
        "standards": "",
        "executor": "python",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
        "budget": before.get("budget", {}),
    })
    resp.raise_for_status()
    graph = _graph_of(pid)
    assert graph["on_demand"]["enabled"] is True
    assert [n["id"] for n in graph["nodes"]] == ["chief"]
    gnode = module.graph_for(module.store.get(pid))
    assert gnode["data"]["approved"] is False and gnode["data"]["signature"] == ""


def test_on_demand_fixed_graph_can_be_approved(client, monkeypatch):
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    response = client.post("/api/projects", json={
        "name": "按需确认入口回归",
        "task": "确认固定拓扑可签名",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
    })
    response.raise_for_status()
    pid = response.json()["id"]
    graph = module.graph_for(module.store.get(pid))
    assert graph["data"]["approved"] is False

    approved = client.post(f"/api/projects/{pid}/graph/approve", json={
        "version": graph["version"],
    })
    approved.raise_for_status()
    persisted = module.graph_for(module.store.get(pid))["data"]
    assert persisted["approved"] is True
    assert persisted["signature"]


def test_on_demand_requires_adaptive_is_enforced_by_validation():
    from mas.coordination import validate_on_demand
    from mas.config import DomainError
    from mas.graph import on_demand_template
    g = on_demand_template()
    with pytest.raises(DomainError):
        validate_on_demand(g, "standard")


def test_on_demand_graph_cannot_be_rewritten(client, monkeypatch):
    """Once on_demand is chosen, the fixed topology must not be mutable via API."""
    monkeypatch.setattr(module, "startup_worker", lambda: None)
    response = client.post("/api/projects", json={
        "name": "固定拓扑不可改",
        "task": "按需委派核查",
        "profile": "adaptive",
        "orchestration": "on_demand",
        "provider_id": "fixture",
        "execution_mode": "trusted_local",
    })
    response.raise_for_status()
    pid = response.json()["id"]
    g = module.graph_for(module.store.get(pid))
    before = g["data"]["graph"]
    altered = {"nodes": [{"id": "rogue", "kind": "document", "title": "x",
                          "role": "x", "agent_id": "x", "depends_on": [],
                          "owned_files": []}], "on_demand": {"enabled": False}}
    resp = client.put("/api/projects/" + pid + "/graph", json={
        "graph": altered, "version": g["version"],
    })
    assert resp.status_code == 409
    assert "固定拓扑" in resp.json().get("detail", "")
    assert _graph_of(pid) == before
