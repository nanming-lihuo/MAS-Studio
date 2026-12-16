"""Git-native version management: commits, branches and released workspaces."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from mas import api as module
from mas.config import DomainError
from mas.files import (
    file_bytes,
    root_for,
    snapshot,
    virtualize_workspace,
    workspace_hash,
)
from mas.git_objects import MARKER, OBJECT_STORE, commit, history, read_ref
from mas.providers import Providers
from mas.security import protect
from mas.store import Store


def test_commit_chain_matches_git_history(tmp_path):
    repository = tmp_path / OBJECT_STORE
    source = tmp_path / "workspace"
    source.mkdir()
    (source / "product.py").write_bytes(b"value = 1\n")
    first = tmp_path / "snapshots" / "first"
    second = tmp_path / "snapshots" / "second"
    snapshot(source, first, repository)
    (source / "product.py").write_bytes(b"value = 2\n")
    snapshot(source, second, repository)
    older = commit(repository, first, "first delivery", ref="refs/heads/versions/run-a")
    newer = commit(
        repository,
        second,
        "second delivery",
        parent=older,
        ref="refs/heads/versions/run-b",
    )
    assert older != newer
    chain = history(repository, "refs/heads/versions/run-b")
    assert [item["oid"] for item in chain] == [newer, older]
    assert chain[0]["parent"] == older and chain[1]["parent"] is None
    assert chain[0]["message"] == "second delivery"
    assert read_ref(repository, "refs/heads/versions/run-a") == older
    if git := shutil.which("git"):
        output = subprocess.check_output(
            [
                git,
                "--git-dir",
                str(repository),
                "log",
                "--format=%H %s",
                "refs/heads/versions/run-b",
            ],
            text=True,
        )
        lines = output.splitlines()
        assert lines[0].startswith(newer) and "second delivery" in lines[0]
        assert any(line.startswith(older) and "first delivery" in line for line in lines)
        kind = subprocess.check_output(
            [git, "--git-dir", str(repository), "cat-file", "-t", newer], text=True
        ).strip()
        assert kind == "commit"


def test_commit_rejects_invalid_refs_and_folders(tmp_path):
    repository = tmp_path / OBJECT_STORE
    source = tmp_path / "workspace"
    source.mkdir()
    (source / "product.py").write_bytes(b"value = 1\n")
    frozen = tmp_path / "snapshots" / "one"
    snapshot(source, frozen, repository)
    with pytest.raises(DomainError, match="引用名称无效"):
        commit(repository, frozen, "bad ref", ref="refs/heads/../../evil")
    with pytest.raises(DomainError, match="引用名称无效"):
        read_ref(repository, "refs/tags/bad name")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(DomainError, match="不是虚拟快照"):
        commit(repository, plain, "not a snapshot")


def test_virtualize_workspace_roundtrip(tmp_path):
    repository = tmp_path / OBJECT_STORE
    workspace = tmp_path / "run" / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "app.py").write_bytes(b"print(1)\n")
    (workspace / "notes.md").write_bytes(b"notes")
    fingerprint = workspace_hash(workspace)
    assert virtualize_workspace(workspace, repository) is True
    assert list(workspace.iterdir()) == [workspace / MARKER]
    assert file_bytes(workspace, "src/app.py") == b"print(1)\n"
    assert file_bytes(workspace, "notes.md") == b"notes"
    assert workspace_hash(workspace) == fingerprint
    assert virtualize_workspace(workspace, repository) is False


def test_virtualize_workspace_refuses_lossy_content(tmp_path):
    repository = tmp_path / OBJECT_STORE
    workspace = tmp_path / "run" / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "chart.png").write_bytes(b"\x89PNG-fixture-not-a-real-image")
    with pytest.raises(DomainError, match="无法无损封存"):
        virtualize_workspace(workspace, repository)
    assert (workspace / "chart.png").is_file()
    oversize = tmp_path / "oversize" / "workspace"
    oversize.mkdir(parents=True)
    (oversize / "big.csv").write_text("value\n" * 120_000, encoding="utf-8")
    with pytest.raises(DomainError, match="无法无损封存"):
        virtualize_workspace(oversize, repository)
    assert (oversize / "big.csv").is_file()


def test_runner_releases_terminal_workspace_into_git_objects(tmp_path):
    from mas.engine import Runner

    store = Store(tmp_path / "engine.sqlite3")
    project_root = tmp_path / "project"
    store.create(
        "project",
        {
            "name": "Fixture",
            "root": str(project_root),
            "task": "Release workspace",
            "profile": "light",
            "budget": {"concurrency": 1},
        },
        id="p-release",
    )
    run = store.create(
        "run",
        {
            "status": "failed",
            "message": "format retry exhausted",
            "budget": {"concurrency": 1},
            "graph": {"nodes": []},
        },
        project_id="p-release",
    )
    runner = Runner(store, run["id"], "worker")
    (runner.work / "src").mkdir()
    (runner.work / "src" / "app.py").write_bytes(b"print(1)\n")
    fingerprint = workspace_hash(runner.work)
    runner.release_workspace()
    assert list(runner.work.iterdir()) == [runner.work / MARKER]
    assert workspace_hash(runner.work) == fingerprint
    events = [e for e in store.events(run["id"]) if e["type"] == "workspace.archived"]
    assert events and "Git 对象快照" in events[-1]["data"]["message"]
    store.close()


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


def test_revise_creates_git_branch_for_new_development_version(client):
    from mas.git_objects import commit as git_commit

    created = client.post(
        "/api/projects",
        json={
            "name": "Git versioning",
            "task": "Build a validated module",
            "profile": "light",
            "provider_id": "fixture",
            "execution_mode": "trusted_local",
        },
    )
    created.raise_for_status()
    project = created.json()
    root = root_for(module.store.get(project["id"]))
    (root / "workspace").mkdir(exist_ok=True)
    (root / "workspace" / "product.py").write_bytes(b"value = 1\n")
    repository = root / OBJECT_STORE
    delivery = root / "versions" / "run-fixture"
    snapshot(root / "workspace", delivery, repository)
    base = git_commit(
        repository,
        delivery,
        "交付版本 fixture（运行 fixture-run）",
        ref="refs/heads/versions/run-fixture",
    )
    module.store.patch(
        project["id"],
        {
            "current_version": "fixture-version",
            "current_delivery_id": "run-fixture",
            "status": "ready",
            "git_head": base,
        },
    )
    revision = client.post(
        f"/api/projects/{project['id']}/revise",
        json={"feedback": "下一开发版本需求", "keep_task": True},
    )
    revision.raise_for_status()
    child = revision.json()
    branch = child["data"]["git_branch"]
    assert branch == f"refs/heads/revisions/{child['id']}"
    chain = history(repository, branch)
    assert chain[0]["parent"] == base
    assert child["data"]["git_head"] == chain[0]["oid"]
    workspace = root_for(module.store.get(child["id"])) / "workspace"
    assert list(workspace.iterdir()) == [workspace / MARKER]
    assert file_bytes(workspace, "product.py") == b"value = 1\n"
