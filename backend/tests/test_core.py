import asyncio
import copy
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
import pytest
from mas.config import DomainError
from mas.store import Store
from mas.graph import template, validate, signature, inspect
from mas.security import safe_path, protect, reveal, digest
from mas.files import write_batch, workspace_hash, retrieve, file_bytes, file_entries
from mas.executors import execute
from mas.engine import Runner
from mas import delivery, executors
from mas.budgets import amend
from mas.node_draft import NodeDraft
from mas.resources import Resources
from mas.providers import ModelOutputError, ProviderFailure


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "metadata.sqlite3")


def test_store_conflicts_and_idempotent_queue(store):
    project = store.create("project", {"name": "one"})
    store.update(project["id"], {"name": "two"}, 1)
    with pytest.raises(DomainError):
        store.update(project["id"], {"name": "lost"}, 1)
    first = store.create_run(project["id"], {"status": "queued"}, "same-request")
    second = store.create_run(project["id"], {"status": "queued"}, "same-request")
    assert first["id"] == second["id"]
    with pytest.raises(DomainError):
        store.create_run(project["id"], {"status": "queued"}, "other-request")
    assert store.claim("worker1") == first["id"]
    assert store.claim("worker2") is None
    with store.connect() as db:
        db.execute("UPDATE jobs SET lease_until=0")
    store.recover()
    assert store.get(first["id"])["data"]["status"] == "interrupted"


def test_atomic_budget_reservations(store):
    r = store.create(
        "run",
        {
            "budget": {"max_calls": 2, "max_tokens": 100},
            "tokens_charged": 0,
            "calls_reserved": 0,
        },
    )
    store.reserve_call(r["id"], 60)
    with pytest.raises(DomainError):
        store.reserve_call(r["id"], 60)
    assert store.get(r["id"])["data"]["calls_reserved"] == 1
    store.settle_tokens(r["id"], 60, 20)
    store.reserve_call(r["id"], 60)
    with pytest.raises(DomainError):
        store.reserve_call(r["id"], 1)


def test_running_tool_budget_can_increase_past_the_project_default_cap(store):
    run = store.create("run", {
        "budget": {"max_node_steps": 30, "max_resource_rounds": 12,
                   "max_calls": 60, "max_tokens": 300000},
        "calls_reserved": 4, "tokens_charged": 12000,
    })
    updated = amend(store, run["id"], {
        "max_node_steps": 68, "max_resource_rounds": 13,
    })["data"]
    assert updated["budget"]["max_node_steps"] == 68
    assert updated["budget"]["max_resource_rounds"] == 13
    assert (updated["calls_reserved"], updated["tokens_charged"]) == (4, 12000)
    with pytest.raises(DomainError):
        amend(store, run["id"], {"max_node_steps": 121})
    with pytest.raises(DomainError):
        amend(store, run["id"], {"max_resource_rounds": 61})


@pytest.mark.parametrize("value", [True, False, None, 0, 1, 5, 21, 6.0, "7"])
def test_node_check_budget_rejects_invalid_amendments(store, value):
    run = store.create("run", {
        "budget": {"max_calls": 60, "max_tokens": 300000},
        "calls_reserved": 4, "tokens_charged": 12000,
    })
    with pytest.raises(DomainError):
        amend(store, run["id"], {"max_node_checks": value})
    assert store.get(run["id"])["data"] == run["data"]


def test_node_check_budget_amendment_bounds_and_usage(store):
    run = store.create("run", {
        "budget": {"max_calls": 60, "max_tokens": 300000},
        "calls_reserved": 4, "tokens_charged": 12000,
    })
    assert amend(store, run["id"], {"max_node_checks": 6})["data"]["budget"]["max_node_checks"] == 6
    updated = amend(store, run["id"], {"max_node_checks": 20})["data"]
    assert updated["budget"]["max_node_checks"] == 20
    assert (updated["calls_reserved"], updated["tokens_charged"]) == (4, 12000)
    with pytest.raises(DomainError):
        amend(store, run["id"], {"max_node_checks": 19})
    low = store.create("run", {"budget": {
        "max_calls": 60, "max_tokens": 300000, "max_node_checks": 1,
    }})
    assert amend(store, low["id"], {"max_node_checks": 1})["data"]["budget"]["max_node_checks"] == 1


def test_planning_prompt_calls_for_data_provenance_without_fixed_node_count():
    from mas.prompts import PLAN

    assert '区分合成数据与观测数据' in PLAN
    assert '独立检查数据来源、切分、指标复算' in PLAN
    assert '节点数量按职责与风险选择' in PLAN


def test_graph_contracts_and_semantic_approval():
    g = template()
    assert len(validate(g)) == 9
    p = {"task": "task", "workspace_hash": "first", "execution_mode": "sandbox"}
    before = signature(p, g)
    g["nodes"][0]["position"]["x"] = 999
    assert before == signature(p, g)
    assert before != signature({**p, "execution_mode": "trusted_local"}, g)
    assert before != signature({**p, "workspace_hash": "changed"}, g)
    bad = copy.deepcopy(g)
    bad["nodes"][0]["depends_on"] = ["tests"]
    assert not inspect(bad, "standard")["valid"]
    bad = copy.deepcopy(g)
    next(n for n in bad["nodes"] if n["kind"] == "implementation")["depends_on"] = []
    assert not inspect(bad, "standard")["valid"]
    bad = copy.deepcopy(g)
    writer = copy.deepcopy(
        next(n for n in bad["nodes"] if n["kind"] == "implementation")
    )
    writer["id"] = "second"
    bad["nodes"].append(writer)
    assert not inspect(bad, "standard")["valid"]


def test_post_implementation_documents_do_not_become_design_prerequisites():
    g = template("standard")
    g["nodes"].append(
        {
            "id": "freeze",
            "kind": "document",
            "title": "Candidate manifest",
            "role": "Record frozen candidate",
            "agent_id": "freeze",
            "depends_on": ["implementation", "feasibility"],
            "mode": "single",
            "owned_files": [],
        }
    )
    for n in g["nodes"]:
        if n["kind"] in ("review", "tests"):
            n["depends_on"] = ["freeze"]
    assert inspect(g, "standard")["valid"]
    # A genuine missing preparation contract must still block implementation.
    before = copy.deepcopy(g)
    before["nodes"].append(
        {
            "id": "contract",
            "kind": "document",
            "title": "Contract",
            "role": "Pre-development contract",
            "agent_id": "contract",
            "depends_on": ["interfaces"],
            "mode": "single",
            "owned_files": [],
        }
    )
    check = inspect(before, "standard")
    assert (
        not check["valid"]
        and "contract" in check["errors"][0]
        and "freeze" not in check["errors"][0]
    )
    next(n for n in before["nodes"] if n["kind"] == "implementation")[
        "depends_on"
    ].append("contract")
    assert inspect(before, "standard")["valid"]
    # Typed mandatory design phases cannot be relocated after implementation.
    bad = copy.deepcopy(g)
    next(n for n in bad["nodes"] if n["kind"] == "interfaces")["depends_on"] = [
        "implementation"
    ]
    assert not inspect(bad, "standard")["valid"]


@pytest.mark.parametrize(
    "name",
    [
        "../secret",
        "C:/Windows/a",
        "/outside",
        ".env",
        "foo/../../x",
        "foo\\bar",
        "node_modules/x.js",
    ],
)
def test_path_boundaries(tmp_path, name):
    with pytest.raises(DomainError):
        safe_path(tmp_path, name)


def test_secrets_and_snapshot_hash(tmp_path):
    secret = "test-only-private-credential"
    encrypted = protect(secret)
    assert secret not in encrypted and reveal(encrypted) == secret
    write_batch(tmp_path, {"service.py": "answer=1"})
    old = workspace_hash(tmp_path)
    write_batch(tmp_path, {"service.py": "answer=2"})
    assert workspace_hash(tmp_path) != old
    assert digest(b"abc") == digest("abc")


def test_oversized_text_file_cannot_diverge_from_candidate_snapshot(tmp_path):
    from mas import git_objects
    from mas.files import snapshot

    project = tmp_path / "project"
    workspace = project / "workspace"
    heavy = "汉" * 170_000
    assert len(heavy) <= 500_000 < len(heavy.encode("utf-8"))
    with pytest.raises(DomainError, match="500KB"):
        write_batch(workspace, {"report.md": heavy})
    assert not (workspace / "report.md").exists()

    write_batch(workspace, {"report.md": "汉" * 100_000 + "\n"})
    repository = project / ".mas-git-objects"
    git_objects.initialize(repository)
    byte_hash, _entries = snapshot(workspace, project / "snapshot", repository)
    assert workspace_hash(workspace) == byte_hash


def test_material_provenance():
    doc = {
        "version": 1,
        "data": {
            "name": "contracts.md",
            "revision": 3,
            "text": "接口需要检查空标题\n返回整数 ID",
        },
    }
    result = retrieve([doc], "空标题")
    assert "contracts.md" in result and "v3" in result and "L1" in result


def test_real_python_test_execution(tmp_path):
    write_batch(
        tmp_path,
        {
            "service.py": "def add(a,b): return a+b\n",
            "tests/test_service.py": "import unittest\nfrom service import add\nclass TestAdd(unittest.TestCase):\n def test_sum(self): self.assertEqual(add(2,3),5)\n",
        },
    )
    result = asyncio.run(execute("python", tmp_path, "trusted_local"))
    assert result["passed"] and result["total"] == 1 and "Ran 1 test" in result["log"]
    with pytest.raises(DomainError):
        asyncio.run(execute("python", tmp_path, "sandbox"))


class FixtureRunner(Runner):
    """Deterministic provider fixture; generated test commands still execute for real."""

    async def model(self, record, system, prompt):
        kind = record["data"]["definition"]["kind"]
        stage = record["data"]["stage_id"]
        if stage.startswith("replan_"):
            return {
                "action": "repair_code",
                "reason": "actual assertion failed",
                "mode": "single",
            }
        if kind == "implementation":
            return {
                "files": {
                    "service.py": f"def add(a,b): return a{self.operator(stage)}b\n"
                },
                "summary": "implemented",
            }
        if kind == "tests":
            return {
                "files": {
                    "tests/test_service.py": "import unittest\nfrom service import add\nclass TestAdd(unittest.TestCase):\n def test_sum(self): self.assertEqual(add(2,3),5)\n",
                    "docs/test-plan.md": "# Plan\nCheck addition",
                    "docs/test-cases.md": "# Cases\n2+3=5",
                },
                "summary": "tests generated",
            }
        if kind == "review":
            return {
                "files": {"docs/review.md": "# Review\nAPI reviewed"},
                "summary": "reviewed",
                "verdict": "pass",
                "issues": [],
            }
        return {
            "files": {f"docs/{stage}.md": "# Design\nAddition API"},
            "summary": "documented",
            "requirements": [{"id": "REQ1", "text": "add", "acceptance": "2+3=5"}],
        }

    def operator(self, stage):
        return "+"


def build_runner(store, tmp_path, cls=FixtureRunner, *, profile="light"):
    root = tmp_path / "project"
    (root / "workspace").mkdir(parents=True)
    data = {
        "name": "Fixture",
        "root": str(root),
        "task": "Add two numbers",
        "standards": "clear",
        "profile": profile,
        "executor": "python",
    }
    p = store.create("project", data)
    g = template(profile)
    r = store.create_run(
        p["id"],
        {
            "status": "queued",
            "graph": g,
            "graph_signature": "fixture",
            "project_snapshot": data,
            "document_ids": [],
            "provider_id": "fixture",
            "model": "fixture",
            "execution_mode": "trusted_local",
            "budget": {
                "concurrency": 2,
                "max_rounds": 2,
                "max_calls": 20,
                "max_tokens": 50000,
                "output_tokens": 2048,
                "test_timeout": 20,
            },
            "round": 1,
        },
        "fixture-request",
    )
    store.claim("test-worker")
    return cls(store, r["id"], "test-worker")


def test_node_context_accepts_engineering_standards_from_a_confirmed_graph_list(store, tmp_path):
    runner = build_runner(store, tmp_path)
    graph = runner.data()["graph"]
    graph["engineering_standards"] = ["保留原测试", "检查输入来源"]
    runner.update(graph=graph)
    record = runner.new_node(graph["nodes"][0])
    assert "工程约定：\n保留原测试\n检查输入来源" in runner.context(record)
    assert runner.data()["graph"]["engineering_standards"] == ["保留原测试", "检查输入来源"]


def test_review_can_read_upstream_short_report_and_delivery_failure(store, tmp_path):
    runner = build_runner(store, tmp_path)
    implementation = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    source = runner.ensure_node(implementation, 1)
    report = f"runs/{runner.id}/artifacts/{source['id']}/attempt-1/docs/short.md"
    log = f"runs/{runner.id}/artifacts/{source['id']}/attempt-1/logs/delivery-execution.txt"
    write_batch(Path(runner.project["data"]["root"]), {report: "short proof", log: "missing SVG"})
    store.patch(source["id"], {"status": "completed", "short_preflight_report": report, "artifacts": [log]})
    review = runner.ensure_node({"id": "review_evidence", "kind": "review", "depends_on": [implementation["id"]]}, 1)
    resources = runner.resources(review, runner.data())
    assert resources.items["evidence:short-preflight"][1]() == "short proof"
    assert resources.items["evidence:" + log][1]() == "missing SVG"
    assert "由节点自行完成" in runner.context(review)


def test_original_task_resource_uses_frozen_run_snapshot(store, tmp_path):
    runner = build_runner(store, tmp_path)
    store.patch(runner.project['id'], {'task': 'later project edit', 'standards': 'later standard'})
    runner.project = store.get(runner.project['id'])
    node = runner.new_node(runner.data()['graph']['nodes'][0])
    original = runner.resources(node, runner.data()).items['evidence:original-task'][1]()
    assert 'Add two numbers' in original and 'clear' in original
    assert 'later project edit' not in original


@pytest.mark.parametrize("repeats_twice", [False, True])
def test_repetitive_generation_gets_one_bounded_correction(store, tmp_path, repeats_twice):
    from mas.providers import RepeatedOutput

    class RepetitionRunner(FixtureRunner):
        attempts = 0

        async def model(self, record, system, prompt):
            if record['data']['definition']['kind'] == 'implementation':
                self.attempts += 1
                if self.attempts == 1 or repeats_twice:
                    raise RepeatedOutput('模型输出陷入闭合字符重复生成，未执行工具请求', 502)
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, RepetitionRunner)
    asyncio.run(runner.run_job())
    assert runner.attempts == 2
    assert runner.data()['status'] == ('waiting_provider' if repeats_twice else 'passed')
    implementation = runner.latest()['implementation']['data']
    if not repeats_twice:
        # The corrected attempt carried the files itself, so the persisted
        # guard is satisfied by that self-contained re-issue.
        assert implementation['status'] == 'completed'
        assert '上次无效的工具请求未执行' not in (implementation.get('error') or '')
        delivered = Path(runner.project['data']['root']) / 'workspace' / 'service.py'
        assert delivered.read_text(encoding='utf-8') == 'def add(a,b): return a+b\n'
    # test_repeated_output_can_continue_after_valid_local_edits exercises the
    # successful correction with real draft.edit tool steps and a checked commit.


@pytest.mark.parametrize("status", ["blocked", "incomplete", "failed", "error"])
def test_unfinished_model_result_cannot_publish_readme_as_completed_implementation(store, tmp_path, status):
    class IncompleteRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                return {"status": status, "summary": "尚未处理预算结算；不能据此要求用户确认", "files": {"README.md": "Still broken"}}
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, IncompleteRunner)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "failed"
    failed = next(n for n in runner.records() if n["data"]["definition"]["kind"] == "implementation")
    assert failed["data"]["status"] == "failed"
    assert "尚未完成" in failed["data"]["error"]
    assert not (runner.work / "README.md").exists()


def test_adaptive_document_delivers_without_software_stages(store, tmp_path):
    runner = build_runner(store, tmp_path, profile="adaptive")
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    [document] = runner.records()
    assert document["data"]["stage_id"] == "deliverable"
    assert any(path.endswith("docs/deliverable.md") for path in document["data"]["artifacts"])


def test_submission_requires_confirmed_short_entry_even_with_regressions(store, tmp_path):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(delivery_entry="service.py", execution_config={"short_args": ["--smoke"]})
    write_batch(runner.work, {"tests/test_service.py": "import unittest\n"})
    implementation = next(node for node in runner.data()["graph"]["nodes"] if node["kind"] == "implementation")
    record = runner.new_node(implementation)
    checks = runner.implementation_checks(record, {"service.py": "print('ok')\n"}, [])
    assert [check["action"] for check in checks] == ["regression", "short"]


def test_adaptive_repair_routes_test_failure_to_confirmed_implementation(store, tmp_path):
    class Optimizer(FixtureRunner):
        def operator(self, stage):
            return "-" if stage == "implementation" else "+"

    runner = build_runner(store, tmp_path, Optimizer, profile="adaptive")
    graph = template("patch")
    graph["nodes"] = [node for node in graph["nodes"] if node["kind"] != "review"]
    graph["feedback_loop"].update(sources=["tests"], max_rounds=2)
    runner.update(graph=graph)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data().get("message")
    assert runner.latest()["tests"]["data"]["test_result"]["passed"] is False
    assert runner.latest()["retest_2"]["data"]["test_result"]["passed"] is True
    assert runner.latest()["fix_2"]["data"]["definition"]["fresh_rework_context"]


def test_confirmed_upstream_report_repairs_and_revalidates_current_run(store, tmp_path):
    from mas.clarifications import request

    class AuditedRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record['data']['definition'].get('clarification_report_id'):
                store.patch(record['id'], {'context_documents': [
                    {'ref': ref, 'characters': 50, 'candidate_version': self.data()['candidate_version']} for ref in (
                        'evidence:clarification-report', 'evidence:original-task',
                        'evidence:runtime', 'candidate-file:service.py')
                ]})
                return {'classification': 'confirmed_error', 'reason': 'source result is wrong',
                        'counterexample': 'original requirement and service.py disagree',
                        'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                        'evidence:runtime', 'candidate-file:service.py']}
            if record['data']['stage_id'] == 'fix_2':
                return {'files': {'service.py': 'def add(a,b): return a+b\n# independently reviewed repair\n'},
                        'summary': 'revised current candidate'}
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, AuditedRunner)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'passed'
    version = runner.data()['candidate_version']
    initial_delivery = runner.data()['delivery_snapshot_id']
    source = runner.latest()['implementation']
    dependent = runner.latest()['review']
    store.patch(runner.id, {'status': 'running'})
    store.patch(dependent['id'], {'status': 'running'})
    report = request(store, runner.id, dependent['id'], source['id'],
                     'Does this result satisfy the original task?', ['candidate-file:service.py'])
    store.patch(dependent['id'], {'status': 'completed'})
    store.patch(report['id'], {'status': 'answered', 'answer': {
        'status': 'upstream_error', 'answer': 'wrong result',
        'source_refs': ['session:fixture:1'],
    }})
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'passed', (runner.data().get('message'), [
        (r['data'].get('stage_id'), r['data'].get('status'), r['data'].get('verdict'),
         (r['data'].get('test_result') or {}).get('passed')) for r in runner.records()],
        store.get(report['id'])['data']['status'])
    assert runner.data()['candidate_version'] != version
    assert runner.latest()['fix_2']['data']['status'] == 'completed'
    assert runner.latest()['retest_2']['data']['test_result']['passed']
    assert store.get(report['id'])['data']['status'] == 'stale'
    assert runner.data()['delivery_snapshot_id'] != initial_delivery
    assert len(list(store.iter_all('version', parent_id=runner.id))) == 2
    assert (tmp_path / 'project' / 'versions' / initial_delivery).is_dir()


def test_independently_rejected_upstream_report_preserves_published_candidate(store, tmp_path):
    from mas.clarifications import request

    class AuditedRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record['data']['definition'].get('clarification_report_id'):
                store.patch(record['id'], {'context_documents': [
                    {'ref': ref, 'characters': 50, 'candidate_version': self.data()['candidate_version']}
                    for ref in ('evidence:clarification-report', 'evidence:original-task',
                                'evidence:runtime', 'candidate-file:service.py')
                ]})
                return {'classification': 'no_error', 'reason': 'original task matches current code',
                        'counterexample': '2+3 is 5 in the current candidate',
                        'source_refs': ['evidence:clarification-report', 'evidence:original-task',
                                        'evidence:runtime', 'candidate-file:service.py']}
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, AuditedRunner)
    asyncio.run(runner.run_job())
    version = runner.data()['candidate_version']
    source, dependent = runner.latest()['implementation'], runner.latest()['review']
    store.patch(runner.id, {'status': 'running'})
    store.patch(dependent['id'], {'status': 'running'})
    report = request(store, runner.id, dependent['id'], source['id'], 'Is this wrong?',
                     ['candidate-file:service.py'])
    store.patch(dependent['id'], {'status': 'completed'})
    store.patch(report['id'], {'status': 'answered', 'answer': {
        'status': 'upstream_error', 'answer': 'possibly wrong',
        'source_refs': ['session:fixture:1'],
    }})
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'passed'
    assert runner.data()['candidate_version'] == version
    assert not runner.upstream_error_blocked()
    assert len(list(store.iter_all('version', parent_id=runner.id))) == 1


def test_adaptive_experiment_reports_different_paths_and_uses_clean_argv(store, tmp_path):
    class Experiment(FixtureRunner):
        async def model(self, record, system, prompt):
            return {"summary": "experiment", "files": {"experiment.py": (
                "import sys\nfrom pathlib import Path\n"
                "assert sys.argv[1:] == ['--mode', 'formal']\n"
                "Path('charts').mkdir()\n"
                "Path('charts/dixon_price.svg').write_text('<svg/>')\n"
            )}}

    runner = build_runner(store, tmp_path, Experiment, profile="adaptive")
    graph = runner.data()["graph"]
    graph["nodes"][0].update(kind="implementation")
    runner.update(graph=graph)
    runner.project["data"].update(
        delivery_entry="experiment.py", delivery_outputs=["charts/DixonPrice.svg"],
        execution_config={"args": ["experiment.py", "--mode", "formal"]},
    )
    asyncio.run(runner.run_job())
    check = runner.data()["delivery_check"]
    assert check["exit_codes"] == [0]
    assert check["passed"] is False
    assert check["outputs"] == []
    assert check["missing"] == ["charts/DixonPrice.svg"]
    assert check["modified_candidate_paths"] == []
    assert check["path_suggestions"] == {"charts/DixonPrice.svg": "charts/dixon_price.svg"}
    assert check["failure_kind"] == "path_mismatch"
    assert runner.data()["status"] == "needs_input"


def test_same_delivery_failure_stops_before_starting_a_third_round(store, tmp_path):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(delivery_entry="service.py", delivery_outputs=["results.csv"])
    runner.update(budget={**runner.data()["budget"], "max_rounds": 4})
    asyncio.run(runner.run_job())
    check = runner.data()["delivery_check"]
    assert check["failure_kind"] == "no_outputs"
    assert check["blocking"] == "repeated_delivery_failure"
    assert check["consecutive_failures"] == 2
    assert runner.data()["status"] == "needs_input"
    assert runner.data()["round"] == 2
    assert "fix_2" in runner.latest() and "replan_3" not in runner.latest()


def test_new_delivery_configuration_resets_the_failure_fingerprint(store, tmp_path):
    runner = build_runner(store, tmp_path)
    write_batch(runner.work, {"run.py": "print('executed')\n"})
    runner.seal("candidate")
    runner.project["data"].update(delivery_entry="run.py", delivery_outputs=["results.csv"])
    assert not asyncio.run(delivery.verify(runner))
    previous = runner.data()["delivery_check"]
    runner.project["data"]["execution_config"] = {"args": ["new-mode"]}
    assert not asyncio.run(delivery.verify(runner))
    check = runner.data()["delivery_check"]
    assert check["consecutive_failures"] == 1
    assert check["failure_fingerprint"] != previous["failure_fingerprint"]


def test_delivery_recovery_reaches_new_repair_before_waiting_to_run(store, tmp_path):
    from mas.node_session import NodeSession

    class Recovery(FixtureRunner):
        async def plan_repair(self, record, prompt):
            assert NodeSession(self.store, record).pending() is None
            assert '"columns": ["total"]' in prompt
            return {"action": "repair_code", "reason": "continue"}

    runner = build_runner(store, tmp_path, Recovery)
    runner.project["data"].update(
        delivery_entry="service.py", delivery_outputs=["results.csv"],
        execution_config={"output_checks": {"results.csv": {"columns": ["total"]}}},
    )
    budget = runner.data()["budget"]
    runner.update(budget={**budget, "max_rounds": 1})
    asyncio.run(runner.run_job())
    assert runner.data()["delivery_check"]["missing"] == ["results.csv"]
    original_snapshot = runner.data()["candidate_snapshot"]
    plan = runner.new_node({
        "id": "replan_2", "kind": "report", "title": "Replan", "role": "Replan",
        "agent_id": "A", "depends_on": [], "mode": "single",
    }, 2)
    decision = {"action": "needs_input", "reason": "old decision"}
    session = NodeSession(store, plan)
    session.response(decision)
    store.patch(plan["id"], {"status": "completed", "decision": decision, "decision_input_revision": 0})
    runner.update(
        budget=budget, delivery_supplement=None, development_only=True,
        repair_delivery_pending=True, repair_delivery_until_round=2, input_revision=1,
    )
    asyncio.run(runner.run_job())
    assert runner.latest()["fix_2"]["data"]["status"] == "completed"
    assert runner.data()["status"] == "delivery_pending"
    assert runner.data()["sealed_round"] == 2
    assert Path(original_snapshot).is_dir()


def test_patch_runs_real_regression_without_extra_documents(store, tmp_path):
    class PatchRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] in {"review", "tests"}:
                value["files"] = {}
            return value

    runner = build_runner(store, tmp_path, PatchRunner, profile="patch")
    workspace = tmp_path / "project" / "workspace"
    write_batch(workspace, {
        "service.py": "def add(a, b): return a + b\n",
        "tests/test_service.py": "import unittest\nfrom service import add\nclass AdditionTest(unittest.TestCase):\n    def test_sum(self): self.assertEqual(add(2, 3), 5)\n",
    })
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    assert {node["kind"] for node in runner.data()["graph"]["nodes"]} == {"implementation", "review", "tests"}
    nodes = {node["data"]["stage_id"]: node["data"] for node in runner.records()}
    assert nodes["source_baseline"]["test_result"]["passed"]
    assert nodes["review"]["verdict"] == "pass"
    assert nodes["tests"]["test_result"]["total"] == 1
    assert nodes["tests"]["test_result"]["exit_codes"] == [0]


@pytest.mark.parametrize(
    "asking_stage", ["architecture", "implementation", "review", "tests"]
)
def test_node_decision_blocks_delivery_and_resumes_with_answer(
    store, tmp_path, asking_stage
):
    class AskingRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if (
                record["data"]["stage_id"] == asking_stage
                and "Use source A" not in prompt
            ):
                return {
                    "status": "needs_input",
                    "decision_request": {
                        "question": "Which source defines the required behavior?",
                        "reason": "The supplied document omits the definition.",
                        "options": ["Use source A", "Supply the original definition"],
                    },
                    "files": {"placeholder.py": "raise NotImplementedError\n"},
                }
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, AskingRunner)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    node = runner.latest()[asking_stage]
    assert node["data"]["decision_request"]["options"][0] == "Use source A"
    assert not (runner.work / "placeholder.py").exists()
    assert not (runner.root.parent.parent / "workspace" / "service.py").exists()
    requirements_id = runner.latest()["requirements"]["id"]

    store.patch(node["id"], {"status": "pending", "error": ""})
    runner.update(status="queued", instruction="Use source A", input_revision=1)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert runner.latest()[asking_stage]["data"]["attempt"] == 2
    assert runner.latest()[asking_stage]["data"]["decision_request"] is None
    assert runner.latest()["requirements"]["id"] == requirements_id
    assert runner.latest()["requirements"]["data"]["attempt"] == 1


def test_node_reads_reply_document_and_receives_reply_image(
    store, tmp_path, monkeypatch
):
    import base64
    import io

    from PIL import Image
    from mas import attachments
    from mas.decisions import answer
    from mas.providers import image_context

    monkeypatch.setattr(attachments, "DATA", tmp_path)
    runner = build_runner(store, tmp_path)
    scope = runner.project["id"]
    png = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(png, format="PNG")
    photo = attachments.save(store, scope, "formula.png", png.getvalue())
    doc = attachments.save(store, scope, "formula.md", b"confirmed formula evidence")
    definition = runner.data()["graph"]["nodes"][0]
    node = runner.ensure_node(definition, 1)
    store.patch(
        node["id"],
        {
            "status": "needs_input",
            "decision_request": {"id": "formula", "question": "Provide the formula"},
        },
    )
    runner.update(status="needs_input")
    answer(store, runner.id, {"formula": {"attachment_ids": [doc["id"], photo["id"]]}})
    seen = []

    async def generate(*args, **kwargs):
        seen.append((args[3], image_context.get()))
        reply = (
            {"read": [{"ref": "reply:" + doc["id"]}]}
            if len(seen) == 1
            else {"summary": "Read the evidence"}
        )
        return {"text": json.dumps(reply), "call_id": str(len(seen))}

    monkeypatch.setattr(runner.providers, "generate", generate)
    assert (
        asyncio.run(Runner.model(runner, node, "fixture", "inspect reply"))["summary"]
        == "Read the evidence"
    )
    assert "confirmed formula evidence" not in seen[0][0]
    assert "confirmed formula evidence" in seen[1][0]
    assert base64.b64decode(seen[0][1][0]["data"]) == png.getvalue()
    assert image_context.get() is None


@pytest.mark.parametrize("response_kind", ["required_unread", "needs_input"])
def test_legacy_node_recovers_listed_pdf_pages_at_final_step(
    store, tmp_path, monkeypatch, response_kind
):
    from PIL import Image
    from mas.providers import image_context
    from mas import document_evidence

    runner = build_runner(store, tmp_path, Runner)
    source = tmp_path / "course.pdf"
    image = Image.new("RGB", (24, 20), "white")
    image.save(source, save_all=True, append_images=[image] * 19)
    doc = store.create(
        "document",
        {"name": source.name, "source_path": str(source), "text": "Extracted text"},
        project_id=runner.project["id"],
    )
    runner.update(
        document_ids=[doc["id"]],
        skill_snapshot=[],
        budget={**runner.data()["budget"], "max_resource_rounds": 1},
    )
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    missing = [
        "课程 PDF 第 12、13 页：已有文本和 view_pdf 成功回执，但当前没有可目视核对的原页内容。",
        "课程 PDF 第 14–16、18–20 页：已有文本抽取，但当前没有可目视核对的原页内容。",
    ]
    normal_calls = 0
    seen_pages = []

    async def generate(*args, **kwargs):
        nonlocal normal_calls
        if image_context.get():
            current = [int(item["id"].split(":")[-1]) for item in image_context.get()]
            seen_pages.extend(current)
            result = {
                "pages": [
                    {"page": page, "markdown": f"Verified page {page}"}
                    for page in current
                ]
            }
        else:
            normal_calls += 1
            if normal_calls == 1:
                result = {"read": [{"ref": "doc:" + doc["id"]}]}
            elif normal_calls == 2:
                result = {
                    "files": {
                        "docs/requirements.md": "partial",
                        "required_unread": missing,
                    }
                }
                if response_kind == "needs_input":
                    result = {"status": "needs_input", "required_unread": missing}
            else:
                assert all(
                    f"Verified page {page}" in args[3]
                    for page in [12, 13, 14, 15, 16, 18, 19, 20]
                )
                result = {"summary": "Evidence available"}
        return {"text": json.dumps(result), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    result = asyncio.run(runner.model(node, "fixture", "task"))
    if response_kind == "needs_input":
        assert result == {"status": "needs_input", "required_unread": missing}
        assert seen_pages == []
        assert document_evidence.shared_pages(store, doc["id"]) == []
        return
    assert result["summary"] == "Evidence available"
    assert seen_pages == [12, 13, 14, 15, 16, 18, 19, 20]
    assert runner.data()["skill_snapshot"] == []
    assert len(document_evidence.shared_pages(store, doc["id"])) == 8
    assert (
        store.get(node["id"])["data"]["skill_refs"][0]["id"]
        == "builtin-document-visuals"
    )


def test_pdf_page_recovery_preserves_human_and_permission_questions(tmp_path):
    from mas import document_evidence

    index = Resources()
    index.visual_sources["doc:one"] = tmp_path / "course.pdf"
    assert (
        document_evidence.from_result(
            {
                "decision_request": {
                    "question": "请确认课程 PDF 第17页的公式是否应采用SFU定义"
                }
            },
            index,
        )
        is None
    )
    assert (
        document_evidence.from_result(
            {
                "decision_request": {"permission": {"action": "public_search"}},
                "required_unread": ["第17页原页没有读取"],
            },
            index,
        )
        is None
    )
    assert document_evidence.from_result(
        {
            "required_unread": [
                "课程 PDF 第12、13页原页没有读取",
                "第14–16、18–20页原页尚未核对",
            ]
        },
        index,
    )["pages"] == [12, 13, 14, 15, 16, 18, 19, 20]
    index.visual_sources["doc:two"] = tmp_path / "other.pdf"
    assert (
        document_evidence.from_result(
            {"required_unread": ["课程 PDF 第12、13页原页没有读取"]}, index
        )
        is None
    )


@pytest.mark.parametrize("suffix", [".pdf", ".PDF"])
def test_pdf_renders_directly_without_office_or_subprocess(
    tmp_path, monkeypatch, suffix
):
    import io
    from PIL import Image
    from mas import pdf_pages

    source = tmp_path / ("original" + suffix)
    image = Image.new("RGB", (120, 80), "red")
    image.save(source, format="PDF", save_all=True, append_images=[image])
    original = source.read_bytes()

    def forbidden(*args, **kwargs):
        raise AssertionError("PDF must not invoke Office or launch a process")

    monkeypatch.setattr(pdf_pages, "as_pdf", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert pdf_pages.open_page(source) == 2
    for page in (1, 2):
        rendered = pdf_pages.open_page(source, page)
        with Image.open(io.BytesIO(rendered)) as preview:
            assert preview.format == "PNG"
            assert preview.width > 0 and preview.height > 0
            red, green, blue = preview.convert("RGB").getpixel((20, 20))
            assert red > 200 and green < 30 and blue < 30
    assert source.read_bytes() == original
    with pytest.raises(DomainError, match="页码超出范围"):
        pdf_pages.open_page(source, 3)


def test_document_skill_automatically_retrieves_pages_and_shares_evidence(
    store, tmp_path, monkeypatch
):
    from PIL import Image
    from mas.providers import image_context
    from mas.skills import snapshot

    runner = build_runner(store, tmp_path, Runner)
    source = tmp_path / "required.pdf"
    first = Image.new("RGB", (24, 20), "white")
    first.save(source, save_all=True, append_images=[first] * 3)
    doc = store.create(
        "document",
        {
            "name": source.name,
            "source_path": str(source),
            "text": "Indexed text",
            "revision": 2,
        },
        project_id=runner.project["id"],
    )
    runner.update(
        document_ids=[doc["id"]],
        document_visuals_via_skill=True,
        skill_snapshot=snapshot(store, {}),
    )
    definitions = runner.data()["graph"]["nodes"]
    node = runner.ensure_node(definitions[0], 1)
    later = runner.ensure_node(definitions[1], 2)
    observed = []
    first_call = True

    async def generate(*args, **kwargs):
        nonlocal first_call
        visible = image_context.get()
        prompt = args[3]
        if visible:
            pages = [int(item["id"].split(":")[-1]) for item in visible]
            observed.append(pages)
            value = {
                "pages": [
                    {"page": page, "markdown": f"Page {page} checked"} for page in pages
                ]
            }
        elif first_call:
            first_call = False
            assert "转写保留顺序" not in prompt
            value = {
                "required_document_pages": {
                    "ref": "doc:" + doc["id"], "pages": [1, 2, 3, 4]
                }
            }
        else:
            assert all(f"Page {page} checked" in prompt for page in range(1, 5))
            value = {"summary": "Verified"}
        return {"text": json.dumps(value), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    assert asyncio.run(runner.model(node, "fixture", "task"))["summary"] == "Verified"
    assert observed == [[1, 2, 3], [4]]
    assert (
        store.get(node["id"])["data"]["skill_refs"][0]["id"]
        == "builtin-document-visuals"
    )
    index = runner.resources(later, runner.data())
    shared = [ref for ref in index.items if ref.startswith("doc-page:")]
    assert len(shared) == 4 and all(
        index.items[ref][1]().startswith("Page ") for ref in shared
    )
    store.patch(
        later["id"],
        {
            "document_evidence_request": {
                "ref": "doc:" + doc["id"],
                "pages": [1, 2, 3, 4],
            }
        },
    )
    assert asyncio.run(runner.model(later, "fixture", "task"))["summary"] == "Verified"
    assert observed == [[1, 2, 3], [4]]


@pytest.mark.parametrize("include_page_request", [False, True])
def test_pending_document_pages_preserve_redacted_missing_evidence_without_reading(
    store, tmp_path, monkeypatch, include_page_request
):
    from PIL import Image
    from mas import document_evidence
    from mas.providers import image_context
    from mas.skills import snapshot

    runner = build_runner(store, tmp_path, Runner)
    source = tmp_path / "pending.pdf"
    Image.new("RGB", (24, 20), "white").save(source)
    doc = store.create(
        "document", {"name": source.name, "source_path": str(source), "text": "indexed"},
        project_id=runner.project["id"],
    )
    runner.update(document_ids=[doc["id"]], document_visuals_via_skill=True,
                  skill_snapshot=snapshot(store, {}))
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    secret = "fixture-secret-token-123456"
    calls = []

    async def generate(*args, **kwargs):
        calls.append(image_context.get())
        response = {
            "status": "needs_input",
            "required_unread": ["第1页原页未读取 " + secret, "x" * 2000],
        }
        if include_page_request:
            response["required_document_pages"] = {"ref": "doc:" + doc["id"], "pages": [1]}
        return {"text": json.dumps(response), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    monkeypatch.setattr(runner.providers, "secrets", lambda: [secret])
    asyncio.run(runner.stage(node))
    result = store.get(node["id"])["data"]
    assert result["status"] == "needs_input"
    reason = result["decision_request"]["reason"]
    assert "第1页原页未读取" in reason and "[已脱敏]" in reason
    assert len(reason) <= 1000 and secret not in json.dumps(result, ensure_ascii=False)
    assert len(calls) == 1 and not calls[0]
    assert document_evidence.shared_pages(store, doc["id"]) == []
    assert secret not in json.dumps(store.events(runner.id), ensure_ascii=False)


def test_single_page_transcription_uses_shared_evidence_and_preserves_long_text(
    store, tmp_path, monkeypatch
):
    from PIL import Image
    from mas.providers import image_context
    from mas.skills import snapshot
    from mas import document_evidence

    runner = build_runner(store, tmp_path, Runner)
    source = tmp_path / "source.pdf"
    Image.new("RGB", (24, 20), "white").save(source)
    doc = store.create(
        "document",
        {"name": source.name, "source_path": str(source), "text": "text"},
        project_id=runner.project["id"],
    )
    runner.update(
        document_ids=[doc["id"]],
        document_visuals_via_skill=True,
        skill_snapshot=snapshot(store, {}),
    )
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    full_text = "Full formula evidence. " * 160
    requests = 0

    async def generate(*args, **kwargs):
        nonlocal requests
        requests += 1
        if image_context.get():
            value = {"pages": [{"page": 1, "markdown": full_text}]}
        elif requests == 1:
            value = {
                "view_document": {
                    "ref": "doc:" + doc["id"],
                    "page": 1,
                    "purpose": "transcribe",
                }
            }
        else:
            assert full_text.strip() in args[3]
            value = {"summary": "done"}
        return {"text": json.dumps(value), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    assert asyncio.run(runner.model(node, "fixture", "task"))["summary"] == "done"
    (saved,) = document_evidence.shared_pages(store, doc["id"])
    assert saved["data"]["markdown"] == full_text.strip()
    source.write_bytes(source.read_bytes() + b"\n% changed")
    with pytest.raises(DomainError, match="原件已变化"):
        document_evidence.shared_text(saved, source)


def test_document_evidence_queue_checks_frozen_inputs_without_user_decisions(
    store, tmp_path
):
    from mas import document_evidence

    runner = build_runner(store, tmp_path)
    node = runner.ensure_node(runner.data()["graph"]["nodes"][0], 1)
    store.patch(
        node["id"],
        {"status": "needs_input", "decision_request": {"question": "请提供原页"}},
    )
    runner.update(status="needs_input", document_ids=["frozen-doc"])
    with pytest.raises(DomainError, match="冻结输入"):
        document_evidence.queue(store, runner.id, node["id"], "other-doc", [1])
    with pytest.raises(DomainError, match="页码"):
        document_evidence.queue(store, runner.id, node["id"], "frozen-doc", [0])
    store.patch(
        node["id"], {"decision_request": {"permission": {"action": "public_search"}}}
    )
    with pytest.raises(DomainError, match="等待项"):
        document_evidence.queue(store, runner.id, node["id"], "frozen-doc", [1])
    store.patch(node["id"], {"decision_request": {"question": "请提供原页"}})
    result = document_evidence.queue(store, runner.id, node["id"], "frozen-doc", [1, 2])
    assert result["data"]["status"] == "queued"
    assert not result["data"].get("confirmed_decisions")
    assert store.get(node["id"])["data"]["document_evidence_request"]["pages"] == [1, 2]


def test_pptx_text_import_reports_broken_xml():
    import io
    import zipfile
    from pptx import Presentation
    from mas.files import extract_document

    buffer = io.BytesIO()
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(buffer)
    damaged = io.BytesIO()
    with zipfile.ZipFile(buffer) as original, zipfile.ZipFile(damaged, "w") as output:
        for item in original.infolist():
            output.writestr(
                item,
                (
                    b"<p:sld"
                    if item.filename == "ppt/slides/slide1.xml"
                    else original.read(item)
                ),
            )
    with pytest.raises(DomainError, match="PPTX 正文"):
        extract_document("broken.pptx", damaged.getvalue())


def test_office_cleanup_never_kills_an_unrelated_process(tmp_path, monkeypatch):
    from mas import office_preview
    import psutil

    path = tmp_path / "instance.json"
    path.write_text(json.dumps({"pid": 123, "created_at": 20}), encoding="utf-8")
    killed = []

    class Process:
        def create_time(self):
            return 20

        def name(self):
            return "WINWORD.EXE"

        def kill(self):
            killed.append(123)

        def wait(self, timeout):
            pass

    monkeypatch.setattr(psutil, "Process", lambda *_: Process())
    office_preview.cleanup_office(path, 21)
    assert not killed
    path.write_text(json.dumps({"pid": 123, "created_at": 19}), encoding="utf-8")
    office_preview.cleanup_office(path, 10)
    assert not killed
    path.write_text(json.dumps({"pid": 123, "created_at": 20}), encoding="utf-8")
    office_preview.cleanup_office(path, 10)
    assert killed == [123]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Office automation")
@pytest.mark.parametrize("suffix", [".docx", ".pptx"])
def test_office_export_tracks_only_its_new_instance(tmp_path, monkeypatch, suffix):
    from types import SimpleNamespace
    import psutil
    import win32com.client
    import win32process
    from mas.office_preview import export_office

    calls = []
    document = SimpleNamespace(
        ExportAsFixedFormat=lambda *args: calls.append("export"),
        SaveAs=lambda *args: calls.append("export"),
        Close=lambda *args: calls.append("close"),
    )
    probe = SimpleNamespace(
        Windows=lambda _: SimpleNamespace(Hwnd=200, HWND=lambda: 200),
        Close=lambda *_: None,
    )
    app = SimpleNamespace(
        HWND=(lambda: 200) if suffix == ".pptx" else 200,
        Options=SimpleNamespace(),
        Documents=SimpleNamespace(
            Add=lambda: probe, Open=lambda *args, **kwargs: document
        ),
        Presentations=SimpleNamespace(
            Add=lambda *_: probe, Open=lambda *args: document, Count=0
        ),
        Quit=lambda *args: calls.append("quit"),
    )
    before = SimpleNamespace(pid=10, name=lambda: "WINWORD.EXE", create_time=lambda: 1)
    owned = SimpleNamespace(
        pid=20,
        name=lambda: "WINWORD.EXE" if suffix == ".docx" else "POWERPNT.EXE",
        create_time=lambda: 2,
    )
    monkeypatch.setattr(psutil, "process_iter", lambda: [before])
    monkeypatch.setattr(psutil, "Process", lambda pid: owned)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 20))
    monkeypatch.setattr(win32com.client, "DispatchEx", lambda *_: app)
    from pywintypes import com_error

    def inactive(*args):
        raise com_error(-1, "inactive", None, None)

    monkeypatch.setattr(win32com.client, "GetActiveObject", inactive)
    identity = tmp_path / "instance.json"
    assert (
        export_office(
            str(tmp_path / ("source" + suffix)),
            str(tmp_path / "source.pdf"),
            str(identity),
        )
        == 0
    )
    assert json.loads(identity.read_text()) == {"pid": 20, "created_at": 2}
    assert calls == ["export", "close", "quit"]
    assert app.AutomationSecurity == 3


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Office automation')
def test_office_export_records_owned_process_before_window_rejection(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import time
    import psutil
    import win32com.client
    from pywintypes import com_error
    from mas.office_preview import export_office

    before = SimpleNamespace(pid=10, name=lambda: 'POWERPNT.EXE')
    spawned = SimpleNamespace(pid=20, name=lambda: 'POWERPNT.EXE',
                              create_time=lambda: time.time(),
                              cmdline=lambda: ['POWERPNT.EXE', '-Embedding'])
    scans = iter([[before], [before, spawned]])
    monkeypatch.setattr(psutil, 'process_iter', lambda: next(scans))
    monkeypatch.setattr(win32com.client, 'GetActiveObject',
                        lambda *_: (_ for _ in ()).throw(com_error(-1, 'inactive', None, None)))
    calls = []
    probe = SimpleNamespace(Windows=lambda *_: (_ for _ in ()).throw(RuntimeError('busy')),
                            Close=lambda: calls.append('close'))
    app = SimpleNamespace(Presentations=SimpleNamespace(Add=lambda *_: probe, Count=0),
                          Quit=lambda: calls.append('quit'))
    monkeypatch.setattr(win32com.client, 'DispatchEx', lambda *_: app)
    identity = tmp_path / 'office-instance.json'
    with pytest.raises(RuntimeError, match='busy'):
        export_office(str(tmp_path / 'source.pptx'), str(tmp_path / 'source.pdf'), str(identity))
    assert json.loads(identity.read_text())['pid'] == 20
    assert calls == ['close', 'quit']


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Office automation")
def test_office_timeout_invokes_scoped_cleanup(tmp_path, monkeypatch):
    from docx import Document
    from mas import office_preview

    source = tmp_path / "source.docx"
    Document().save(source)
    cleaned = []

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(office_preview.shutil, "which", lambda *_: None)
    monkeypatch.setattr(office_preview.subprocess, "run", timeout)
    monkeypatch.setattr(
        office_preview,
        "cleanup_office",
        lambda path, started: cleaned.append(path.name),
    )
    office_preview.as_pdf.cache_clear()
    with pytest.raises(subprocess.TimeoutExpired):
        office_preview.as_pdf(str(source), (source.stat().st_size, 0, 0))
    assert cleaned == ["office-instance.json"]


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Office automation')
def test_office_busy_conversion_reports_actionable_prerequisite(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pptx import Presentation
    from mas import office_preview

    source = tmp_path / 'source.pptx'
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[5])
    deck.save(source)
    monkeypatch.setattr(office_preview.shutil, 'which', lambda *_: None)
    monkeypatch.setattr(office_preview.subprocess, 'run',
                        lambda *a, **k: SimpleNamespace(returncode=4))
    cleaned = []
    monkeypatch.setattr(office_preview, 'cleanup_office',
                        lambda *a: cleaned.append(True))
    office_preview.as_pdf.cache_clear()
    with pytest.raises(ValueError, match='拒绝后台转换'):
        office_preview.as_pdf(str(source), (source.stat().st_size, 0, 0))
    assert cleaned == [True]


def test_parallel_member_error_is_not_hidden_by_other_member_question(store, tmp_path):
    from mas.providers import ProviderOutcomeUnknown

    class MixedRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            if record['data']['team_slot'].endswith(' 1'):
                return {'status': 'needs_input', 'decision_request': {'question': 'Confirm?'}}
            raise ProviderOutcomeUnknown('provider result unknown', 502)

    runner = build_runner(store, tmp_path, MixedRunner)
    definition = {'id': 'team-mixed', 'title': 'Team', 'kind': 'implementation',
                  'role': 'build', 'mode': 'parallel',
                  'work_packages': [{'files': ['a.py']}, {'files': ['b.py']}]}
    parent = runner.ensure_node(definition, 1)
    with pytest.raises(ProviderOutcomeUnknown):
        asyncio.run(runner.team(parent, 'build'))
    members = [n for n in store.list('node', parent_id=runner.id, limit=1000)
               if n['data'].get('member_of') == parent['id']]
    assert sorted(n['data']['status'] for n in members) == ['interrupted', 'needs_input']
    assert next(n for n in members if n['data']['status'] == 'needs_input')['data']['decision_request']


def test_team_search_approval_survives_new_member_attempt(store, tmp_path, monkeypatch):
    from mas import public_search
    from mas.decisions import answer
    from mas.engine import NodeDecision

    runner = build_runner(store, tmp_path, Runner)
    monkeypatch.setenv("MAS_TAVILY_API_KEY", "fixture-search-key")
    runner.project["data"]["public_search_permission"] = "ask"
    definition = {
        "id": "team",
        "title": "Team",
        "kind": "implementation",
        "role": "build",
        "mode": "parallel",
        "work_packages": [{"files": ["a.py"]}, {"files": ["b.py"]}],
    }
    parent = runner.ensure_node(definition, 1)
    searches = []
    member_ids = set()

    async def generate(*args, **kwargs):
        node = store.get(args[6], "node")
        if node["data"]["team_slot"].endswith(" 1"):
            member_ids.add(node["id"])
            result = (
                {"files": {"a.py": "a = 1\n"}}
                if '"web_search": {' in args[3]
                else {"web_search": "Levy benchmark definition"}
            )
        else:
            result = {"files": {"b.py": "b = 1\n"}}
        return {"text": json.dumps(result), "call_id": "fixture"}

    async def search(query, _):
        searches.append(query)
        return {"query": query, "sources": []}

    monkeypatch.setattr(runner.providers, "generate", generate)
    monkeypatch.setattr(public_search, "search", search)
    with pytest.raises(NodeDecision) as pending:
        asyncio.run(runner.team(parent, "build"))
    assert not searches
    request = pending.value.request
    store.patch(parent["id"], {"status": "needs_input", "decision_request": request})
    runner.update(status="needs_input")
    answer(store, runner.id, {request["id"]: public_search.ALLOW_ONCE})
    assert set(asyncio.run(runner.team(parent, "build"))["files"]) == {"a.py", "b.py"}
    assert len(member_ids) == 2 and searches == ["Levy benchmark definition"]
    from mas.node_session import NodeSession

    member = next(
        n
        for n in store.list("node", parent_id=runner.id, limit=1000)
        if n["data"].get("team_slot", "").endswith(" 1")
    )
    NodeSession(store, member).append(
        "user", "平台安排一次新的检索，请重新申请授权。", kind="continuation"
    )
    with pytest.raises(NodeDecision):
        asyncio.run(runner.team(parent, "build"))
    assert len(searches) == 1


@pytest.mark.parametrize("ask_permission", [False, True])
def test_public_reference_can_be_confirmed_and_reach_downstream(
    store, tmp_path, monkeypatch, ask_permission
):
    from mas.decisions import answer
    from mas.public_search import ALLOW_ONCE

    class ResearchRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            stage = record["data"]["stage_id"]
            if stage == "requirements" and "Use the SFU definition" not in prompt:
                return await Runner.model(self, record, system, prompt)
            if stage == "implementation":
                assert "Use the SFU definition" in prompt and "sfu.ca" in prompt
                return {
                    "files": {
                        "objective.py": (
                            "from math import pi, sin\n"
                            "def levy(point):\n"
                            "    w = [(x + 3) / 4 for x in point]\n"
                            "    return (sin(pi * w[0]) ** 2\n"
                            "            + sum((v - 1) ** 2 * (1 + 10 * sin(pi * v + 1) ** 2) for v in w[:-1])\n"
                            "            + (w[-1] - 1) ** 2 * (1 + sin(2 * pi * w[-1]) ** 2))\n"
                        )
                    },
                    "summary": "Implemented the confirmed objective",
                }
            if stage == "tests":
                return {
                    "files": {
                        "tests/test_objective.py": (
                            "from math import sin\n"
                            "import unittest\n"
                            "from objective import levy\n"
                            "class TestObjective(unittest.TestCase):\n"
                            "    def test_known_values(self):\n"
                            "        self.assertAlmostEqual(levy([1, 1]), 0)\n"
                            "        self.assertAlmostEqual(levy([5, 1]), 1 + 10 * sin(1) ** 2)\n"
                        ),
                        "docs/test-plan.md": "# Plan\nCheck independent numerical values.",
                        "docs/test-cases.md": "# Cases\nMinimum and nonzero reference.",
                    },
                    "summary": "Generated objective checks",
                }
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, ResearchRunner)
    monkeypatch.setenv("MAS_TAVILY_API_KEY", "fixture-search-key")
    runner.project["data"]["allow_public_search"] = True
    if ask_permission:
        runner.project["data"]["public_search_permission"] = "ask"
    replies = iter(
        [
            *(
                [{"web_search": "Levy benchmark function SFU"}]
                if ask_permission
                else []
            ),
            {"web_search": "Levy benchmark function SFU"},
            {
                "status": "needs_input",
                "decision_request": {
                    "question": "Use the public definition?",
                    "source_refs": ["source:valid", "source:invented"],
                },
            },
        ]
    )

    async def generate(*args, **kwargs):
        return {"text": json.dumps(next(replies)), "call_id": "fixture"}

    sent = []

    async def search(query, secrets):
        sent.append(query)
        return {
            "query": query,
            "sources": [
                {
                    "id": "source:valid",
                    "url": "https://www.sfu.ca/~ssurjano/levy.html",
                    "title": "Levy",
                    "excerpt": "Definition",
                }
            ],
        }

    monkeypatch.setattr(runner.providers, "generate", generate)
    monkeypatch.setattr("mas.public_search.search", search)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    decision = runner.latest()["requirements"]["data"]["decision_request"]
    if ask_permission:
        assert (
            sent == []
            and decision["permission"]["query"] == "Levy benchmark function SFU"
        )
        with pytest.raises(DomainError):
            answer(store, runner.id, {decision["id"]: "allow every action"})
        answer(store, runner.id, {decision["id"]: ALLOW_ONCE})
        asyncio.run(runner.run_job())
        assert runner.data()["status"] == "needs_input"
        decision = runner.latest()["requirements"]["data"]["decision_request"]
        assert sent == ["Levy benchmark function SFU"]
        assert "permission" not in decision
    assert [source["id"] for source in decision["sources"]] == ["source:valid"]
    answer(store, runner.id, {decision["id"]: "Use the SFU definition"})
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert runner.latest()["tests"]["data"]["test_result"]["passed"]


def test_workflow_delivers_documents_and_real_test_evidence(store, tmp_path):
    runner = build_runner(store, tmp_path)
    asyncio.run(runner.run_job())
    data = runner.data()
    assert data["status"] == "passed", data
    assert "service.py" in file_entries(runner.work)
    assert (runner.root / "report.md").exists()
    records = runner.records()
    assert len(records) == 5
    assert all(
        any(p.endswith("reports/stage.md") for p in r["data"]["artifacts"])
        for r in records
    )
    test = next(r for r in records if r["data"]["definition"]["kind"] == "tests")
    assert (
        test["data"]["test_result"]["total"] == 1
        and test["data"]["test_result"]["passed"]
    )
    assert test["data"]["code_version"] == data["candidate_version"]
    implementation = next(
        r["data"]
        for r in records
        if r["data"]["definition"]["kind"] == "implementation"
    )
    assert any(
        c["path"] == "service.py" and c["status"] == "added" and "def add" in c["diff"]
        for c in implementation["file_changes"]
    )
    assert not implementation.get("context_documents")
    command = next(
        e["data"]["command"]
        for e in store.events(runner.id)
        if e["type"] == "test.command_started"
    )
    assert command == test["data"]["test_result"]["commands"][0]


@pytest.mark.parametrize(
    "generates, collision", [(False, False), (True, False), (True, True)]
)
def test_delivery_requires_a_new_output_from_the_frozen_candidate(
    store, tmp_path, generates, collision
):
    class Experiment(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "implementation":
                if collision:
                    value["files"]["results.csv"] = "prefilled\n"
                if generates:
                    value["files"]["service.py"] += (
                        "\nif __name__ == '__main__':\n"
                        "    from pathlib import Path\n"
                        "    Path('results.csv').write_bytes(b'total\\n5\\n')\n"
                    )
            return value

    runner = build_runner(store, tmp_path, Experiment)
    runner.project["data"].update(
        delivery_entry="service.py", delivery_outputs=["results.csv"]
    )
    budget = runner.data()["budget"]
    runner.update(budget={**budget, "max_rounds": 1})
    asyncio.run(runner.run_job())
    data = runner.data()
    check = data["delivery_check"]
    assert check["passed"] is (generates and not collision)
    assert check["code_version"] == data["candidate_version"]
    assert data["status"] == ("passed" if check["passed"] else "limit_reached")
    if collision:
        assert check["conflicting_outputs"] == ["results.csv"]
        assert not check.get("commands")
        assert not (tmp_path / "project" / "workspace" / "results.csv").exists()
    elif generates:
        saved = tmp_path / "project" / check["outputs"][0]["artifact"]
        assert saved.read_bytes() == b"total\n5\n"
        assert check["outputs"][0]["sha256"] == digest(saved.read_bytes())
    else:
        assert check["missing"] == ["results.csv"] and check["outputs"] == []
    assert "交付入口实跑" in (runner.root / "report.md").read_text(encoding="utf-8")
    assert "项目交付总览" in (runner.root / "delivery.md").read_text(encoding="utf-8")


def test_pptx_delivery_archives_validated_bytes(store, tmp_path):
    class Experiment(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "implementation":
                value["files"]["service.py"] += (
                    "\nif __name__ == '__main__':\n"
                    "    from pptx import Presentation\n"
                    "    presentation = Presentation()\n"
                    "    presentation.slides.add_slide(presentation.slide_layouts[6])\n"
                    "    presentation.save('result.pptx')\n"
                )
            return value

    runner = build_runner(store, tmp_path, Experiment)
    runner.project["data"].update(delivery_entry="service.py", delivery_outputs=["result.pptx"])
    runner.update(budget={**runner.data()["budget"], "max_rounds": 1})
    asyncio.run(runner.run_job())
    check = runner.data()["delivery_check"]
    assert check["passed"], check
    result = check["outputs"][0]
    saved = tmp_path / "project" / result["artifact"]
    assert result["sha256"] == digest(saved.read_bytes())
    assert result["validation"]["format"] == "PPTX"
    assert result["validation"]["slides"] == 1


@pytest.mark.parametrize("workspace_conflict", [False, True])
def test_delivery_collision_repair_respects_the_project_workspace(
    store, tmp_path, workspace_conflict
):
    class Experiment(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["stage_id"] == "implementation":
                value["files"]["results.csv"] = "candidate-only\n"
                value["files"]["service.py"] += (
                    "\nif __name__ == '__main__':\n"
                    "    from pathlib import Path\n"
                    "    Path('results.csv').write_bytes(b'total\\n5\\n')\n"
                )
            if record["data"]["stage_id"] == "fix_2":
                assert "delete_files" in prompt
                return {
                    "files": {},
                    "delete_files": ["results.csv"],
                    "summary": "删除误提交的结果文件",
                }
            return value

    runner = build_runner(store, tmp_path, Experiment)
    runner.project["data"].update(
        delivery_entry="service.py", delivery_outputs=["results.csv"]
    )
    workspace = tmp_path / "project" / "workspace"
    if workspace_conflict:
        write_batch(workspace, {"results.csv": "user file"})
    asyncio.run(runner.run_job())
    data = runner.data()
    if workspace_conflict:
        assert data["status"] == "needs_input"
        assert data["delivery_check"]["workspace_conflicts"] == ["results.csv"]
        assert (workspace / "results.csv").read_text() == "user file"
        assert not any(
            r["data"]["stage_id"].startswith("replan_") for r in runner.records()
        )
    else:
        assert data["status"] == "passed", data
        assert (
            runner.latest()["fix_2"]["data"]["file_changes"][0]["status"] == "deleted"
        )
        assert not (workspace / "results.csv").exists()
        artifact = (
            tmp_path / "project" / data["delivery_check"]["outputs"][0]["artifact"]
        )
        assert artifact.read_bytes() == b"total\n5\n"


def test_repair_deletion_cannot_remove_regression_tests_or_unowned_outputs(
    store, tmp_path
):
    runner = build_runner(store, tmp_path)
    runner.project["data"]["delivery_outputs"] = [
        "tests/test_service.py",
        "results.csv",
    ]
    definition = {
        "id": "fix_2",
        "removable_outputs": ["tests/test_service.py", "results.csv"],
        "owned_files": ["service.py", "tests/test_service.py"],
    }
    for name in ("tests/test_service.py", "results.csv"):
        with pytest.raises(DomainError, match="显式删除"):
            runner.stage_deletions(definition, 2, {"files": {}, "delete_files": [name]})


def test_delivery_snapshot_retains_tests_added_in_a_later_run(store, tmp_path):
    class ExtraTestRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "tests":
                value["files"]["tests/test_extra.py"] = (
                    "import unittest\nfrom service import add\nclass Extra(unittest.TestCase):\n"
                    " def test_zero(self): self.assertEqual(add(0, 0), 0)\n"
                )
            return value

    first = build_runner(store, tmp_path)
    asyncio.run(first.run_job())
    data = first.data()
    record = store.create_run(
        first.project["id"],
        {
            "status": "queued",
            "graph": data["graph"],
            "project_snapshot": first.project["data"],
            "execution_mode": data["execution_mode"],
            "budget": data["budget"],
            "round": 1,
        },
        "second-delivery",
    )
    second = ExtraTestRunner(store, record["id"], "test-worker")
    asyncio.run(second.run_job())
    assert data["status"] == second.data()["status"] == "passed"
    assert data["candidate_version"] == second.data()["candidate_version"]
    (old,) = store.list("version", parent_id=first.id)
    (new,) = store.list("version", parent_id=second.id)
    assert (
        old["data"]["delivery_snapshot_sha256"]
        != new["data"]["delivery_snapshot_sha256"]
    )
    assert "tests/test_extra.py" not in file_entries(Path(old["data"]["path"]))
    assert "tests/test_extra.py" in file_entries(Path(new["data"]["path"]))
    assert new["data"]["delivery_snapshot_id"] in (
        second.root / "delivery.md"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize("reason", ["timeout", "limit", "cancel"])
def test_delivery_archives_partial_logs(store, tmp_path, monkeypatch, reason):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(
        delivery_entry="run.py", delivery_outputs=["result.csv"]
    )
    write_batch(
        runner.work,
        {
            "run.py": (
                "import time\nprint('READY', flush=True)\n"
                "print('partial output', end='', flush=True)\n"
                + (
                    "print('x' * 10000, flush=True)\n"
                    if reason == "limit"
                    else "time.sleep(60)\n"
                )
            )
        },
    )
    runner.seal("candidate")
    runner.update(budget={**runner.data()["budget"], "test_timeout": 2})
    if reason == "limit":
        monkeypatch.setattr(executors, "LOG_LIMIT", 512)

    async def verify():
        task = asyncio.create_task(delivery.verify(runner))
        if reason == "cancel":
            for _ in range(80):
                if any(e["type"] == "test.output" for e in store.events(runner.id)):
                    break
                await asyncio.sleep(0.025)
            # Allow the following unterminated fragment to reach the output reader.
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert not await task

    asyncio.run(verify())
    evidence = runner.data()["delivery_check"]
    log = (tmp_path / "project" / evidence["log"]).read_text(encoding="utf-8")
    assert "READY" in log and "partial output" in log
    assert not evidence["passed"]
    assert bool(evidence.get("log_truncated")) is (reason == "limit")


def test_environment_blocked_delivery_is_not_reported_as_a_failed_output(
    store, tmp_path, monkeypatch
):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(
        delivery_entry="run.py", delivery_outputs=["result.csv"]
    )
    runner.update(project_snapshot=runner.project["data"])
    write_batch(runner.work, {"run.py": "print('ok')\n"})
    runner.seal("candidate")

    async def refused(*_args, **_kwargs):
        raise executors.ExecutionUnavailable("缺少所选语言的构建/测试环境")

    monkeypatch.setattr(delivery, "run_batches", refused)
    assert not asyncio.run(delivery.verify(runner))
    data = runner.data()
    assert data["delivery_check"]["blocking"] == "environment"
    assert "未能执行（环境）" in data["message"]
    assert "交付成果验收未通过" not in data["message"]


def test_batch_budget_resume_and_verified_sources(store, tmp_path):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(
        delivery_entry="experiments/run.py",
        delivery_outputs=["results/data.csv", "results/figure.svg"],
        execution_config={
            "cwd": "experiments",
            "dependencies": ["experiments/config.json"],
            "max_evaluations": 3,
            "batches": [
                {
                    "id": "data",
                    "args": ["data"],
                    "outputs": ["results/data.csv"],
                    "evaluations": 3,
                },
                {
                    "id": "plot",
                    "args": ["plot"],
                    "outputs": ["results/figure.svg"],
                    "evaluations": 1,
                },
            ],
            "output_checks": {
                "results/data.csv": {
                    "group_by": ["group"],
                    "groups": 2,
                    "min_rows": 2,
                    "finite": ["value"],
                    "mean": {"value": 2},
                },
                "results/figure.svg": {"source_files": ["results/data.csv"]},
            },
        },
    )
    runner.update(project_snapshot=runner.project["data"])
    write_batch(
        runner.work,
        {
            "experiments/config.json": "{}",
            "experiments/run.py": """from pathlib import Path
import sys
assert Path('config.json').is_file()
results = Path('../results')
results.mkdir(exist_ok=True)
if sys.argv[1] == 'data':
    print('data batch complete')
    (results / 'data.csv').write_text('group,value\\na,1\\nb,3\\n')
else:
    assert (results / 'data.csv').is_file()
    (results / 'figure.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
""",
        },
    )
    runner.seal("candidate")
    assert not asyncio.run(delivery.verify(runner))
    first = runner.data()["delivery_check"]
    assert first["blocking"] == "experiment_budget"
    assert first["outputs"][0]["validation"] == {
        "rows": 2,
        "groups": 2,
        "mean": {"value": 2.0},
    }
    amend(store, runner.id, {"delivery_max_evaluations": 4})
    assert asyncio.run(delivery.verify(runner))
    result = runner.data()["delivery_check"]
    assert [batch["status"] for batch in result["batches"]] == ["reused", "passed"]
    assert len(result["commands"]) == 1
    assert result["outputs"][0]["artifact"] == first["outputs"][0]["artifact"]
    assert result["outputs"][1]["sources"] == [
        {"path": "results/data.csv", "sha256": result["outputs"][0]["sha256"]}
    ]
    from mas import experiment_jobs

    jobs = runner.data()["experiment_jobs"]
    assert len(jobs) == 2 and all(job["status"] == "completed" for job in jobs.values())
    data_job = next(job for job in jobs.values() if job["batch"] == "data")
    first_chunk = experiment_jobs.read(
        store.get(runner.id), runner.root, data_job["id"], 0
    )
    assert "data batch complete" in first_chunk["text"]
    assert not experiment_jobs.read(
        store.get(runner.id), runner.root, data_job["id"], first_chunk["next_offset"]
    )["text"]


@pytest.mark.parametrize("failure", ["child_running", "file_written"])
def test_hard_worker_exit_preserves_only_committed_batches(store, tmp_path, failure):
    runner = build_runner(store, tmp_path)
    project = runner.project["data"]
    project.update(
        delivery_entry="run.py",
        delivery_outputs=["results/a.csv", "results/b.csv"],
        execution_config={
            "batch_timeout": 15,
            "max_seconds": 60,
            "batches": [
                {
                    "id": "first",
                    "args": ["a"],
                    "outputs": ["results/a.csv"],
                    "evaluations": 2,
                },
                {
                    "id": "second",
                    "args": ["b"],
                    "outputs": ["results/b.csv"],
                    "evaluations": 3,
                },
            ],
        },
    )
    runner.update(project_snapshot=project)
    delay = 4 if failure == "child_running" else 0
    write_batch(
        runner.work,
        {"run.py": f"""import sys, time
from pathlib import Path
output = Path('results')
output.mkdir(exist_ok=True)
if sys.argv[1] == 'b':
    assert (output / 'a.csv').is_file()
    time.sleep({delay})
(output / (sys.argv[1] + '.csv')).write_text('value\\n1\\n')
"""},
    )
    runner.seal("candidate")
    worker = """import asyncio, os, sys
from mas import delivery
from mas.store import Store
from mas.engine import Runner
runner = Runner(Store(sys.argv[1]), sys.argv[2], 'test-worker')
if sys.argv[3] == 'file_written':
    original = runner.artifact
    def write_and_crash(record, path, body):
        result = original(record, path, body)
        if path == 'outputs/results/b.csv':
            os._exit(81)
        return result
    runner.artifact = write_and_crash
asyncio.run(delivery.verify(runner))
"""
    process = subprocess.Popen(
        [sys.executable, "-c", worker, str(store.path), runner.id, failure],
        cwd=Path(__file__).resolve().parents[1],
    )
    try:
        if failure == "child_running":
            for _ in range(400):
                pending = runner.data().get("delivery_batches", {}).get("pending", {})
                if pending.get("id") == "second" and pending.get("process"):
                    process.kill()
                    break
                if process.poll() is not None:
                    pytest.fail("worker exited before fault injection")
                time.sleep(0.025)
            else:
                pytest.fail("second batch did not launch")
        code = process.wait(timeout=20)
        assert code == 81 if failure == "file_written" else code != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    checkpoint = runner.data()["delivery_batches"]
    assert list(checkpoint["completed"]) == ["first"]
    assert checkpoint["pending"]["id"] == "second"
    if failure == "file_written":
        assert list(runner.root.glob("artifacts/*/attempt-*/outputs/results/b.csv"))
    restarted = Store(store.path)
    with restarted.connect() as db:
        db.execute("UPDATE jobs SET lease_until=0 WHERE run_id=?", (runner.id,))
    restarted.recover()
    recovered = restarted.get(runner.id)["data"]
    assert recovered["status"] == "interrupted"
    assert recovered["delivery_batches"]["crash_charged_seconds"] == 15
    assert recovered["delivery_batches"]["evaluations"] == 5
    resumed = Runner(restarted, runner.id, "resumed-worker")
    assert asyncio.run(delivery.verify(resumed))
    assert [
        batch["status"] for batch in resumed.data()["delivery_check"]["batches"]
    ] == ["reused", "passed"]
    assert resumed.data()["delivery_batches"]["evaluations"] == 8


def test_previous_batch_cannot_supply_an_unfinished_batch_output(store, tmp_path):
    runner = build_runner(store, tmp_path)
    runner.project["data"].update(
        delivery_entry="run.py",
        delivery_outputs=["results/first.csv", "results/second.csv"],
        execution_config={
            "batches": [
                {"id": "first", "args": ["first"], "outputs": ["results/first.csv"]},
                {"id": "second", "args": ["noop"], "outputs": ["results/second.csv"]},
            ]
        },
    )
    write_batch(
        runner.work,
        {"run.py": """import sys
from pathlib import Path
if sys.argv[1] == 'first':
    Path('results').mkdir()
    for name in ('first.csv', 'second.csv'):
        (Path('results') / name).write_text('value\\n1\\n')
"""},
    )
    runner.seal("candidate")
    assert not asyncio.run(delivery.verify(runner))
    evidence = runner.data()["delivery_check"]
    assert evidence["premature_outputs"] == ["results/second.csv"]
    assert evidence["exit_codes"] == [0]
    assert [item["path"] for item in evidence["outputs"]] == ["results/first.csv"]
    assert list(runner.data()["delivery_batches"]["completed"]) == ["first"]
    assert not asyncio.run(delivery.verify(runner))
    assert runner.data()["delivery_check"]["missing"] == ["results/second.csv"]


@pytest.mark.parametrize("reason", ["timeout", "limit", "cancel"])
def test_draft_checkpoint_preserves_failed_command_output(
    store, tmp_path, monkeypatch, reason
):
    runner = build_runner(store, tmp_path)
    definition = next(
        node
        for node in runner.data()["graph"]["nodes"]
        if node["kind"] == "implementation"
    )
    record = runner.new_node(definition)
    runner.project["data"].update(
        delivery_entry="run.py", execution_config={"short_args": []}
    )
    runner.update(budget={**runner.data()["budget"], "test_timeout": 2})
    if reason == "limit":
        monkeypatch.setattr(executors, "LOG_LIMIT", 512)
    draft = NodeDraft(runner, record, Resources())
    draft.edit(
        {
            "files": {
                "run.py": "import time\nprint('ready', flush=True)\nprint('tail fragment', end='', flush=True)\n"
                + (
                    "print('x' * 4096, flush=True)\n"
                    if reason == "limit"
                    else "time.sleep(60)\n"
                )
            }
        }
    )

    async def attempt():
        ready = asyncio.Event()
        if reason == "cancel":
            original = executors.ExecutionLog.capture

            def capture(log, text):
                if "ready" in text:
                    ready.set()
                return original(log, text)

            monkeypatch.setattr(executors.ExecutionLog, "capture", capture)
        task = asyncio.create_task(draft.tool({"action": "run", "check": "short"}))
        if reason == "cancel":
            await asyncio.wait_for(ready.wait(), 5)
            await asyncio.sleep(0.15)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert not (await task)["passed"]

    asyncio.run(attempt())
    resources = Resources()
    resumed = NodeDraft(runner, record, resources)
    last = resumed.status()["last_check"]
    assert last["log"]
    assert bool(last.get("log_truncated")) is (reason == "limit")
    assert "tail fragment" in resources.items["log:draft"][1]()


def test_node_tools_resume_and_run_the_saved_draft(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(
            n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
        )
    )
    write_batch(
        runner.work,
        {
            "service.py": "value = 1\n",
            "tests/test_service.py": "import os, unittest\nfrom service import value\nclass Test(unittest.TestCase):\n def test_value(self):\n  self.assertEqual(value, 2)\n  self.assertEqual(os.environ['MYSQL_DATABASE'], 'fixture_schema')\n",
        },
    )
    runner.update(graph={**runner.data()["graph"], "uses_database": True})
    monkeypatch.setattr("mas.database.prepare", lambda *_, draft: None)
    monkeypatch.setattr(
        "mas.database.environment",
        lambda *_, draft: {
            "MYSQL_DATABASE": "fixture_schema" if draft else "formal_schema"
        },
    )
    answers = iter(
        [
            {"read": [{"ref": "file:service.py"}]},
            {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "1", "new": "2"}],
                }
            },
            asyncio.CancelledError(),
            {
                "draft": {
                    "action": "edit",
                    "replace": [{"path": "service.py", "old": "2", "new": "3"}],
                }
            },
            {"draft": {"action": "run", "check": "regression"}},
            {"use_checkpoint": True, "files": {}, "summary": "ok"},
        ]
    )

    async def generate(*args, **kwargs):
        answer = next(answers)
        if isinstance(answer, BaseException):
            raise answer
        return {"text": json.dumps(answer), "call_id": "fixture"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(Runner.model(runner, record, "fixture", "task"))
    assert (runner.work / "service.py").read_text() == "value = 1\n"
    assert store.get(record["id"])["data"]["draft_checkpoint"]["revision"] == 1
    saved_steps = store.get(record["id"])["data"]["tool_steps"]
    assert [step["operations"] for step in saved_steps] == [["read"], ["draft"]]
    store.patch(
        record["id"],
        {
            "pending_tool_step": {
                "id": "unfinished",
                "operations": ["draft"],
                "effects": ["draft:edit"],
                "status": "started",
            }
        },
    )
    result = asyncio.run(Runner.model(runner, record, "fixture", "task"))
    assert result["files"] == {"service.py": "value = 2\n"}
    assert store.get(record["id"])["data"]["development_checks"][-1]["passed"]
    assert (
        store.get(record["id"])["data"]["interrupted_tool_step"]["id"] == "unfinished"
    )


def test_implementation_draft_check_does_not_write_into_the_candidate(store, tmp_path):
    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(
            n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
        )
    )

    async def run_checks():
        request = {
            "action": "syntax",
            "target": "draft.py",
            "files": {"draft.py": "def broken(\n"},
        }
        failed = await runner.check_development_draft(record, request)
        assert not failed["passed"] and "SyntaxError" in failed["excerpt"]
        request["files"]["draft.py"] = "def fixed():\n    return 2\n"
        checked = await runner.check_development_draft(record, request)
        assert checked["passed"]
        assert (
            "已用完" in (await runner.check_development_draft(record, request))["error"]
        )

    asyncio.run(run_checks())
    assert not (runner.work / "draft.py").exists()
    assert len(store.get(record["id"])["data"]["development_checks"]) == 2


def test_frozen_test_results_carry_the_environment_block_marker():
    """Baseline and tests-node results must not read as test failures when the
    test process itself could not start."""
    from mas.engine import tagged_test_result, test_result_infrastructure_failure

    blocked = tagged_test_result({"passed": False, "exit_codes": [5],
                                  "total": 0, "skipped": 0, "log": ""})
    assert blocked["infrastructure_failure"] is True
    assert "不能证明测试失败" in blocked["error"]
    assert "log" not in blocked
    assert test_result_infrastructure_failure(blocked)

    # Exit 1 with real diagnostics is a genuine test failure.
    genuine = tagged_test_result({"passed": False, "exit_codes": [1],
                                  "total": 3, "skipped": 0, "log": "FAILED test_x"})
    assert "infrastructure_failure" not in genuine
    assert not test_result_infrastructure_failure(genuine)

    passing = tagged_test_result({"passed": True, "exit_codes": [0],
                                  "total": 3, "skipped": 0, "log": "OK"})
    assert "infrastructure_failure" not in passing


def test_unexecutable_check_is_not_reported_as_a_source_defect(store, tmp_path, monkeypatch):
    """A denied process start must not read as "your syntax is wrong".

    The observed failure was a check that exited 5 with no output at all. The
    agent then spent its whole step budget repairing source that never failed,
    so the platform has to name the difference.
    """
    from mas import engine as engine_module

    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    )

    async def fake_execute(*_args, **_kwargs):
        return {"passed": False, "exit_codes": [5], "total": 0, "skipped": 0,
                "log": "", "commands": []}

    monkeypatch.setattr(engine_module, "execute", fake_execute)

    async def run():
        # A genuine check failure (exit 2, real diagnostics) still reads as a
        # source defect in the activity feed.
        async def failing_execute(*_args, **_kwargs):
            # Exit 1 with real diagnostics is a genuine check failure: the
            # infrastructure marker only covers exit codes outside (0, 1).
            return {"passed": False, "exit_codes": [1], "total": 1,
                    "skipped": 0, "log": "1 failed", "commands": []}

        monkeypatch.setattr(engine_module, "execute", failing_execute)
        failed = await runner.check_development_draft(
            record,
            {"action": "regression", "files": {"draft.py": "value = 1\n"}},
        )
        assert failed["passed"] is False
        assert "infrastructure_failure" not in failed

        # Regression has no in-process fallback, so an unstartable process must
        # still be named as an environment problem rather than a code defect.
        monkeypatch.setattr(engine_module, "execute", fake_execute)
        result = await runner.check_development_draft(
            record,
            {"action": "regression", "files": {"draft.py": "value = 1\n"}},
        )
        assert result["passed"] is False
        assert result["infrastructure_failure"] is True
        assert "检查未能执行" in result["error"]
        assert "不要据此修改源码" in result["error"]

        feed = [
            e for e in store.events(runner.id)
            if e["type"] == "test.development_check"
        ]
        assert feed[-1]["data"]["message"].startswith("检查未能执行")
        assert feed[-1]["data"]["infrastructure_failure"] is True
        assert feed[-2]["data"]["message"] == "草稿自检未通过"
        assert not feed[-2]["data"]["infrastructure_failure"]

    asyncio.run(run())


def test_unstartable_check_process_is_named_as_environment_not_a_defect(store, tmp_path, monkeypatch):
    """A refused spawn raises before any exit code exists, so the exit-code
    heuristic cannot see it; it must still read as an environment block rather
    than a check the draft failed."""
    from mas import engine as engine_module
    from mas.executors import ExecutionUnavailable

    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    )

    async def refused(*_args, **_kwargs):
        raise ExecutionUnavailable("缺少所选语言的构建/测试环境")

    monkeypatch.setattr(engine_module, "execute", refused)

    async def run():
        result = await runner.check_development_draft(
            record, {"action": "regression", "files": {"draft.py": "value = 1\n"}},
        )
        assert result["passed"] is False
        assert result["infrastructure_failure"] is True
        assert "缺少所选语言的构建/测试环境" in result["error"]
        checks = store.get(record["id"])["data"]["development_checks"]
        assert checks[-1]["infrastructure_failure"] is True
        feed = [
            e for e in store.events(runner.id)
            if e["type"] == "test.development_check"
        ]
        assert "缺少所选语言的构建/测试环境" in feed[-1]["data"]["message"]

    asyncio.run(run())


def test_file_setup_oserror_is_a_check_failure_not_an_environment_block(store, tmp_path, monkeypatch):
    """A file-system error while assembling the draft says nothing about the
    execution environment; only an OSError from the executor itself means no
    source was evaluated."""
    from mas import engine as engine_module

    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    )

    def broken_copy(*_args, **_kwargs):
        raise OSError("草稿文件名在 Windows 上无效")

    monkeypatch.setattr(engine_module, "copy_text", broken_copy)

    async def run():
        result = await runner.check_development_draft(
            record, {"action": "regression", "files": {"draft.py": "value = 1\n"}},
        )
        assert result["passed"] is False
        assert "infrastructure_failure" not in result
        assert "草稿文件名在 Windows 上无效" in result["error"]

    asyncio.run(run())


def test_executor_oserror_is_an_environment_block(store, tmp_path, monkeypatch):
    from mas import engine as engine_module

    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    )

    async def refused(*_args, **_kwargs):
        raise OSError("进程被拒绝启动")

    monkeypatch.setattr(engine_module, "execute", refused)

    async def run():
        result = await runner.check_development_draft(
            record, {"action": "regression", "files": {"draft.py": "value = 1\n"}},
        )
        assert result["passed"] is False
        assert result["infrastructure_failure"] is True
        assert "进程被拒绝启动" in result["error"]

    asyncio.run(run())


def test_node_check_budget_resume_and_amendment_preserve_accumulated_checks(store, tmp_path):
    runner = build_runner(store, tmp_path)
    definition = next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    record = runner.new_node(definition)
    request = {"action": "syntax", "target": "draft.py", "files": {"draft.py": "value = 1\n"}}

    async def exercise():
        for attempt in range(1, 4):
            store.patch(record["id"], {"attempt": attempt})
            for _ in range(2):
                assert (await runner.check_development_draft(record, request))["passed"]
        saved = store.get(record["id"])["data"]["development_checks"]
        reopened = Store(store.path)
        resumed = Runner(reopened, runner.id, "resumed-worker")
        reopened.patch(record["id"], {"attempt": 4})
        error = (await resumed.check_development_draft(record, request))["error"]
        assert "累计已用 6/6" in error
        assert reopened.get(record["id"])["data"]["development_checks"] == saved
        amend(reopened, runner.id, {"max_node_checks": 8})
        assert reopened.get(record["id"])["data"]["development_checks"] == saved
        for _ in range(2):
            assert (await resumed.check_development_draft(record, request))["passed"]
        error = (await resumed.check_development_draft(record, request))["error"]
        assert "累计已用 8/8" in error
        assert len(reopened.get(record["id"])["data"]["development_checks"]) == 8
        assert (await resumed.check_development_draft(record, request, submission=True))["passed"]
        state = reopened.get(record["id"])["data"]
        assert len(state["development_checks"]) == 8
        assert len(state["submission_checks"]) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("check", ["draft", "frozen"])
@pytest.mark.parametrize("case", ["declared", "undeclared", "existing", "source", "new_source"])
def test_regression_only_allows_new_declared_delivery_outputs(store, tmp_path, check, case):
    runner = build_runner(store, tmp_path)
    declared = (
        "report/report.txt" if case == "existing"
        else "generated.py" if case == "new_source"
        else "report/report.docx"
    )
    runner.project["data"]["delivery_outputs"] = [declared]
    output = "report/other.docx" if case == "undeclared" else declared
    files = {
        "service.py": "value = 1\n",
        "tests/test_outputs.py": (
            "import unittest\nfrom pathlib import Path\n"
            "class TestOutput(unittest.TestCase):\n"
            " def test_output(self):\n"
            "  Path('report').mkdir(exist_ok=True)\n"
            f"  Path({output!r}).write_bytes(b'generated')\n"
            + ("  Path('service.py').write_text('changed')\n" if case == "source" else "")
        ),
    }
    if case == "existing":
        files[declared] = "existing"
    write_batch(runner.work, files)
    record = runner.new_node(next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"))
    if check == "draft":
        result = asyncio.run(runner.check_development_draft(record, {"action": "regression", "files": {}}, submission=True))
    else:
        result = asyncio.run(runner.execute_frozen(runner.work, mode="trusted_local", timeout=60))
    assert result["passed"] is (case == "declared")
    if case != "declared":
        assert result["integrity_changes"] == [
            "service.py" if case == "source" else output
        ]
    assert not (runner.work / "report" / "other.docx").exists()
    if case != "existing":
        assert not (runner.work / "report" / "report.docx").exists()
    assert (runner.work / "service.py").read_text() == "value = 1\n"


def test_acceptance_rejects_tests_that_make_an_incorrect_candidate_pass(
    store, tmp_path
):
    class WritesTemporaryCode(FixtureRunner):
        def operator(self, stage):
            return "-"

        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "tests":
                value["files"]["tests/test_service.py"] = (
                    "import subprocess, sys, unittest\nfrom pathlib import Path\n"
                    "class TestAdd(unittest.TestCase):\n"
                    " def test_sum(self):\n"
                    "    Path('service.py').write_text('def add(a,b): return a+b\\n')\n"
                    "    subprocess.run([sys.executable, '-c', 'from service import add; assert add(2,3)==5'], check=True)\n"
                )
            return value

    runner = build_runner(store, tmp_path, WritesTemporaryCode)
    runner.update(budget={**runner.data()["budget"], "max_rounds": 1})
    asyncio.run(runner.run_job())
    data = runner.data()
    assert data["status"] == "limit_reached"
    root = tmp_path / "project"
    original = file_bytes(Path(data["candidate_snapshot"]), "service.py")
    assert b"return a-b" in original
    assert not (root / "workspace" / "service.py").exists()
    assert not store.list("version", parent_id=runner.id)
    test = next(
        r["data"]["test_result"]
        for r in runner.records()
        if r["data"].get("test_result")
    )
    assert test["exit_codes"] == [0] and not test["passed"]
    assert test["integrity_changes"] == ["service.py"]


def test_review_can_read_the_verified_suite_without_reading_mutated_tests(
    store, tmp_path
):
    runner = build_runner(store, tmp_path)
    runner.seal("candidate")
    write_batch(runner.work, {"tests/test_added.py": "verified suite"})
    graph = runner.data()["graph"]["nodes"]
    review = runner.new_node(next(n for n in graph if n["kind"] == "review"))
    test = runner.new_node(next(n for n in graph if n["kind"] == "tests"))
    store.patch(
        test["id"],
        {
            "status": "completed",
            "code_version": runner.data()["candidate_version"],
            "test_result": {"passed": True},
            "tests_hash": digest(
                json.dumps(runner.suite_manifest(runner.work), sort_keys=True)
            ),
        },
    )
    assert runner.resources(review, runner.data()).list("test_added.py")
    write_batch(runner.work, {"tests/test_added.py": "mutated suite"})
    assert not runner.resources(review, runner.data()).list("test_added.py")


def test_failed_assertion_repairs_code_without_changing_tests(store, tmp_path):
    class BuggyFirst(FixtureRunner):
        def operator(self, stage):
            return "+" if stage.startswith("fix_") else "-"

    runner = build_runner(store, tmp_path, BuggyFirst)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    tests = [r for r in runner.records() if r["data"]["definition"]["kind"] == "tests"]
    assert (
        len(tests) == 2
        and not tests[0]["data"]["test_result"]["passed"]
        and tests[1]["data"]["test_result"]["passed"]
    )
    assert tests[0]["data"]["tests_hash"] == tests[1]["data"]["tests_hash"]
    assert len([r for r in runner.records() if r["data"]["stage_id"] == "fix_2"]) == 1


def test_same_candidate_runtime_error_skips_model_replan_and_retests(store, tmp_path):
    class ConcreteFailure(FixtureRunner):
        async def model(self, record, system, prompt):
            stage = record["data"]["stage_id"]
            assert stage != "replan_2"
            value = await super().model(record, system, prompt)
            if stage == "implementation":
                value["files"]["service.py"] = "def add(a,b): return a+None\n"
            if stage == "fix_2":
                assert "TypeError:" in record["data"]["definition"]["fix_evidence"]
                assert record["data"]["definition"]["draft_from_frozen_candidate"]
            return value

    runner = build_runner(store, tmp_path, ConcreteFailure)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    latest = runner.latest()
    plan = latest["replan_2"]["data"]["decision"]
    assert plan["strategy"] == "direct_regression_repair"
    assert latest["fix_2"]["data"]["rework_of"] == latest["implementation"]["id"]
    assert latest["retest_2"]["data"]["test_result"]["passed"]
    assert latest["tests"]["data"]["tests_hash"] == latest["retest_2"]["data"]["tests_hash"]
    assert runner.direct_repair_plan(
        3,
        latest["review"]["data"]["code_version"],
        [latest["review"]],
        latest["tests"]["data"]["test_result"],
        plan["test_log"],
        "TypeError: unsupported operand type(s) for +: 'int' and 'NoneType'\n",
    ) is None


@pytest.mark.parametrize("can_fix", [True, False])
def test_repair_runs_regression_before_publishing_and_retries_same_node(
    store, tmp_path, can_fix
):
    class FailsFirstPatch(FixtureRunner):
        attempts = 0

        async def model(self, record, system, prompt):
            stage = record["data"]["stage_id"]
            if stage in {"implementation", "fix_2"}:
                if stage == "fix_2":
                    self.attempts += 1
                    assert b"return a-b" in file_bytes(self.work, "service.py")
                    if self.attempts > 1:
                        assert "提交前原回归未通过" in prompt
                        assert "AssertionError" in prompt
                        if can_fix:
                            return await super().model(record, system, prompt)
                return {"files": {"service.py": "def add(a,b): return a-b\n"}}
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, FailsFirstPatch)
    asyncio.run(runner.run_job())
    latest = runner.latest()
    checks = latest["fix_2"]["data"]["submission_checks"]
    if can_fix:
        assert runner.data()["status"] == "passed", runner.data()
        assert [check["passed"] for check in checks] == [False, True]
        assert latest["retest_2"]["data"]["test_result"]["passed"]
        assert runner.attempts == 2
    else:
        assert runner.data()["status"] == "failed", runner.data()
        assert [check["passed"] for check in checks] == [False, False, False]
        assert b"return a-b" in file_bytes(runner.work, "service.py")
        assert latest["fix_2"]["data"]["draft_checkpoint"]["revision"] == 3
        assert "review_r2" not in latest
    assert "fix_3" not in latest


def test_run_report_names_environment_blocked_test(store, tmp_path):
    runner = build_runner(store, tmp_path)
    runner.update(status="failed")
    node = runner.new_node({
        "id": "tests", "kind": "tests", "title": "真实测试", "role": "执行测试",
        "agent_id": "runtime", "depends_on": [], "mode": "single",
    }, 1)
    store.patch(node["id"], {"test_result": {
        "passed": False, "infrastructure_failure": True, "exit_codes": [5]}})
    runner.report()
    text = (runner.root / "report.md").read_text(encoding="utf-8")
    assert "测试验收未能执行（环境）" in text
    assert "测试验收未通过" not in text


def test_replan_reads_test_log_and_reevaluates_after_clarification(store, tmp_path):
    class AwaitAnswer(FixtureRunner):
        def operator(self, stage):
            return "+" if stage.startswith("fix_") else "-"

        async def model(self, record, system, prompt):
            if record["data"]["stage_id"] == "replan_2":
                assert "AssertionError:" in prompt
                if "Confirmed addition" not in prompt:
                    return {
                        "action": "needs_input",
                        "reason": "Confirm expected operation",
                    }
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, AwaitAnswer)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "needs_input"
    first_report = (runner.root / "report.md").read_text(encoding="utf-8")
    assert "测试验收未通过" in first_report and "真实测试日志" in first_report
    runner.update(status="queued", instruction="Confirmed addition", input_revision=1)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert runner.latest()["replan_2"]["data"]["attempt"] == 2


def test_frozen_verification_runs_local_entry_without_model_calls(store, tmp_path):
    runner = build_runner(store, tmp_path)
    source = runner.work / "candidate"
    source.mkdir()
    (source / "check.py").write_text(
        "import os, sys, unittest\n"
        "from pathlib import Path\n"
        "assert sys.flags.isolated and sys.dont_write_bytecode\n"
        "assert len(os.environ['FIXTURE_SHA256']) == 64\n"
        "assert Path(sys.argv[-1]).name == 'mounted'\n"
        "suite = unittest.defaultTestLoader.discover('tests')\n"
        "sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())\n",
        encoding="utf-8",
    )
    tests = runner.work / "tests"
    tests.mkdir()
    (tests / "test_sample.py").write_text(
        "import unittest\nclass Check(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n",
        encoding="utf-8",
    )
    runner.seal("verification")
    version = runner.data()["candidate_version"]
    runner.update(status="needs_input")
    with store.connect() as db:
        db.execute("UPDATE jobs SET state='done' WHERE run_id=?", (runner.id,))
    store.queue_verification(
        runner.id,
        {
            "source": "candidate",
            "mount": "mounted",
            "entry": "check.py",
            "digest_env": "FIXTURE_SHA256",
            "files": ["check.py"],
        },
    )
    asyncio.run(runner.run_job())
    node = runner.records()[0]["data"]
    assert node["test_result"]["passed"] and node["test_result"]["total"] == 1
    assert node["code_version"] == version
    assert not store.list("call", parent_id=runner.id)
    assert runner.data()["status"] == "needs_input"


def test_review_only_round_keeps_candidate_and_passing_test_evidence(store, tmp_path):
    class NeedsReview(FixtureRunner):
        async def model(self, record, system, prompt):
            if record["data"]["stage_id"] == "replan_2":
                return {
                    "action": "review_candidate",
                    "reason": "Recheck existing evidence",
                }
            value = await super().model(record, system, prompt)
            if record["data"]["stage_id"] == "review":
                value["verdict"] = "changes_requested"
                value["issues"] = [{"file": "service.py"}]
            return value

    runner = build_runner(store, tmp_path, NeedsReview)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert (
        runner.latest()["review_r2"]["data"]["code_version"]
        == runner.data()["candidate_version"]
    )
    assert "fix_2" not in runner.latest() and "retest_2" not in runner.latest()
    report = (runner.root / "report.md").read_text(encoding="utf-8")
    assert "代码评审要求修改。" not in report


def test_node_reads_only_requested_snapshot_file_and_skill(store, tmp_path):
    runner = build_runner(store, tmp_path)
    (runner.work / "service.py").write_text("FROZEN_FILE_MARKER", encoding="utf-8")
    (runner.work / "unrelated.py").write_text("UNRELATED_FILE_MARKER", encoding="utf-8")
    runner.seal("resources")
    (runner.work / "service.py").write_text("MUTABLE_FILE_MARKER", encoding="utf-8")
    runner.update(
        skill_snapshot=[
            {
                "id": "review-fixture",
                "name": "Review evidence",
                "roles": ["review"],
                "version": "v1",
                "content": "SKILL_BODY_MARKER",
            }
        ]
    )
    node = runner.new_node({"id": "review", "kind": "review"})
    requests = []

    async def generate(_provider, _model, _system, prompt, *_args, **_kwargs):
        requests.append(prompt)
        if len(requests) == 1:
            return {
                "call_id": "call-1",
                "text": '{"read":[{"ref":"file:service.py"},{"ref":"skill:review-fixture"},{"ref":"file:../outside.py"}]}',
            }
        return {"call_id": "call-2", "text": '{"summary":"reviewed"}'}

    runner.providers.generate = generate
    assert asyncio.run(Runner.model(runner, node, "", "Review")) == {
        "summary": "reviewed"
    }
    assert (
        "FROZEN_FILE_MARKER" not in requests[0]
        and "SKILL_BODY_MARKER" not in requests[0]
    )
    assert "FROZEN_FILE_MARKER" in requests[1] and "SKILL_BODY_MARKER" in requests[1]
    assert (
        "MUTABLE_FILE_MARKER" not in requests[1]
        and "UNRELATED_FILE_MARKER" not in requests[1]
    )
    assert "不在允许范围" in requests[1]
    data = store.get(node["id"])["data"]
    assert [x["ref"] for x in data["context_documents"]] == ["file:service.py"]
    assert [x["id"] for x in data["skill_refs"]] == ["review-fixture"]


def test_invalid_empty_response_retries_once_without_skipping_stage(store, tmp_path):
    class MalformedFirst(FixtureRunner):
        attempts = 0

        async def model(self, record, system, prompt):
            if record["data"]["definition"]["kind"] == "implementation":
                self.attempts += 1
                if self.attempts == 1:
                    return {"files": {}, "summary": "invalid empty deliverable"}
                assert "纠正" in prompt
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, MalformedFirst)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed" and runner.attempts == 2


def test_test_stage_corrects_misplaced_target_and_retries_unauthorized_document(
    store, tmp_path
):
    class TestSubmissionRetry(FixtureRunner):
        attempts = 0

        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] != "tests":
                return value
            self.attempts += 1
            if self.attempts == 1:
                path = "tests/test_service.py"
                check = await self.check_development_draft(
                    record,
                    {
                        "action": "syntax",
                        "files": {path: value["files"][path], "target": path},
                    },
                )
                assert check["passed"], check
                value["files"]["docs/compatibility-review.md"] = "# Unauthorized"
            else:
                assert "测试者只能写测试与测试文档" in prompt
                assert "docs/test-plan.md" in prompt
            return value

    runner = build_runner(store, tmp_path, TestSubmissionRetry)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    assert runner.attempts == 2
    assert "docs/compatibility-review.md" not in file_entries(runner.work)
    events = store.events(runner.id)
    assert sum(event["type"] == "tool.input_repaired" for event in events) == 1
    assert sum(event["type"] == "output.retry" for event in events) == 1


def test_unresolved_requirements_stop_instead_of_hanging_scheduler(store, tmp_path):
    class NeedsInput(FixtureRunner):
        async def model(self, record, system, prompt):
            return {"status": "needs_input", "questions": ["请选择持久化语义"]}

    runner = build_runner(store, tmp_path, NeedsInput)
    asyncio.run(asyncio.wait_for(runner.run_job(), 5))
    assert runner.data()["status"] == "needs_input"


def test_existing_regression_is_executed_before_modification(store, tmp_path):
    runner = build_runner(store, tmp_path)
    write_batch(
        Path(runner.project["data"]["root"]) / "workspace",
        {
            "service.py": "def add(a,b):return a+b\n",
            "tests/test_existing.py": "import unittest\nfrom service import add\nclass TestExisting(unittest.TestCase):\n def test_existing(self):self.assertEqual(add(1,2),3)\n",
        },
    )
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    assert runner.data()["baseline_validation"]["total"] == 1
    assert runner.data()["baseline_validation"]["passed"]
    baseline = runner.latest()["source_baseline"]["data"]
    assert baseline["test_result_attempt"] is None
    implementation = runner.latest()["implementation"]["data"]
    assert implementation["submission_checks"][0]["action"] == "regression"
    assert implementation["submission_checks"][0]["passed"]
    final = next(
        r for r in runner.records() if r["data"]["definition"]["kind"] == "tests"
    )
    assert final["data"]["test_result"]["total"] == 2
    assert final["data"]["test_result_attempt"] == final["data"]["attempt"]
    assert (
        file_bytes(runner.work, "tests/test_existing.py")
        .decode()
        .replace("\r\n", "\n")
        .endswith("3)\n")
    )


def test_baseline_environment_block_reaches_later_agents(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path)
    (runner.work / "tests").mkdir()
    (runner.work / "tests" / "test_existing.py").write_text(
        "import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n",
        encoding="utf-8",
    )

    async def blocked(*args, **kwargs):
        # A launcher that never writes output and exits outside (0, 1): the
        # process ran, so pass/fail was never established.
        return {
            "passed": False,
            "total": 0,
            "skipped": 0,
            "failed": 0,
            "commands": ["python -m unittest discover"],
            "exit_codes": [5],
            "log": "",
        }

    monkeypatch.setattr(runner, "execute_frozen", blocked)
    asyncio.run(runner.prepare_baseline())

    data = runner.data()
    assert data["baseline_validation"]["infrastructure_failure"] is True
    assert data["baseline_validation"]["passed"] is False

    baseline = runner.latest()["source_baseline"]["data"]
    assert baseline["test_result"]["infrastructure_failure"] is True
    assert "未能执行" in baseline["summary"]
    assert "通过：False" not in baseline["summary"]

    # Later implementation nodes read the baseline back from the prompt.
    assert "infrastructure_failure" in runner.context(
        runner.latest()["source_baseline"]
    )

    report = next((runner.root / "artifacts").rglob("baseline.md"))
    assert "infrastructure_failure" in report.read_text(encoding="utf-8")


def test_test_result_attempt_survives_failed_and_interrupted_retries(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path)
    asyncio.run(runner.run_job())
    record = next(r for r in runner.records() if r['data']['definition']['kind'] == 'tests')
    original = store.get(record['id'])['data']
    old_attempt = original['test_result_attempt']
    old_result = original['test_result']
    old_version = original['code_version']
    observed_running = []

    async def fail(*args, **kwargs):
        current = store.get(record['id'])['data']
        observed_running.append(current)
        raise RuntimeError('fixture failure')

    monkeypatch.setattr(runner, 'execute_frozen', fail)
    asyncio.run(runner.stage(record, retest=True))
    failed = store.get(record['id'])['data']
    assert len(observed_running) == 1
    current = observed_running[0]
    assert current['status'] == 'running' and current['attempt'] == old_attempt + 1
    assert current['test_result_attempt'] == old_attempt and current['test_result'] == old_result
    assert failed['status'] == 'failed' and failed['test_result_attempt'] == old_attempt
    assert failed['test_result'] == old_result and failed['code_version'] == old_version

    async def interrupt(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(runner, 'execute_frozen', interrupt)
    asyncio.run(runner.stage(record, retest=True))
    interrupted = store.get(record['id'])['data']
    assert interrupted['status'] == 'interrupted' and interrupted['attempt'] == old_attempt + 2
    assert interrupted['test_result_attempt'] == old_attempt and interrupted['test_result'] == old_result

    async def success(*args, **kwargs):
        return {**old_result, 'log': 'fixture log'}

    monkeypatch.setattr(runner, 'execute_frozen', success)
    asyncio.run(runner.stage(record, retest=True))
    completed = store.get(record['id'])['data']
    assert completed['status'] == 'completed', completed.get('error')
    assert completed['attempt'] == old_attempt + 3
    assert completed['test_result_attempt'] == completed['attempt']

    from mas import acceptance
    runner.update(acceptance_profile={'fixture': True})
    async def verify(*args, **kwargs):
        return {**old_result, 'log': 'acceptance fixture'}
    monkeypatch.setattr(acceptance, 'verify', verify)
    asyncio.run(runner.stage(record, retest=True))
    accepted = store.get(record['id'])['data']
    assert accepted['status'] == 'completed', accepted.get('error')
    assert accepted['attempt'] == old_attempt + 4
    assert accepted['test_result_attempt'] == accepted['attempt']


def test_correct_new_test_reuses_product_and_preserves_baseline(store, tmp_path):
    from mas.catalog import test_correction_targets

    class IncorrectNewTest(FixtureRunner):
        async def model(self, record, system, prompt):
            stage = record["data"]["stage_id"]
            if stage.startswith("test_correction_review_"):
                refs = ["evidence:original-task", "evidence:test-sources",
                        "file:tests/test_service.py", "candidate-file:service.py"]
                self.store.patch(record["id"], {"context_documents": [
                    {"ref": ref, "characters": 20,
                     "candidate_version": self.data()["candidate_version"]}
                    for ref in refs
                ]})
                return {"verdict": "pass", "reason": "纠正与原加法需求一致",
                        "counterexample": "add(2,3)=5", "source_refs": refs}
            result = await super().model(record, system, prompt)
            if stage.startswith("test_correction_"):
                result["files"] = {"tests/test_service.py": result["files"]["tests/test_service.py"]}
            elif record["data"]["definition"]["kind"] == "tests":
                result["files"]["tests/test_service.py"] = result["files"]["tests/test_service.py"].replace(",5)", ",6)")
            return result

        async def repair(self):
            self.update(status="failed", message="Tests failed")

    runner = build_runner(store, tmp_path, IncorrectNewTest)
    original = "import unittest\nfrom service import add\nclass TestExisting(unittest.TestCase):\n def test_existing(self):self.assertEqual(add(1,2),3)\n"
    write_batch(
        Path(runner.project["data"]["root"]) / "workspace",
        {"service.py": "def add(a,b):return a+b\n", "tests/test_existing.py": original},
    )
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "failed", runner.data()
    record = store.get(runner.id)
    version = record["data"]["candidate_version"]
    targets = test_correction_targets(runner.project, record, runner.records())
    assert targets == ["tests/test_service.py"]
    before = file_bytes(runner.work, "service.py")
    baseline_test = file_bytes(runner.work, "tests/test_existing.py")
    failures = [
        n["id"] for n in runner.records()
        if n["data"].get("test_result", {}).get("passed") is False
    ]
    assert failures
    store.finish(runner.id, "test-worker")
    store.queue_run_job(runner.id, {"test_correction": {
        "id": "fixture", "paths": targets, "instruction": "Fix the invalid test",
        "candidate_version": version,
    }}, expected_version=record["version"])
    store.claim("test-worker")
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    assert runner.data()["candidate_version"] == version
    assert file_bytes(runner.work, "service.py") == before
    assert file_bytes(runner.work, "tests/test_existing.py") == baseline_test
    assert all(not store.get(node_id)["data"]["test_result"]["passed"] for node_id in failures)
    correction = runner.latest()["test_correction_fixture"]["data"]
    assert correction["test_result"]["total"] == 2
    assert correction["test_result"]["passed"]


@pytest.mark.parametrize(
    "protected, approved, interrupted",
    [(False, True, False), (True, True, False), (False, False, False), (False, True, True)],
)
def test_disputed_test_is_paired_with_saved_draft_before_delivery(
    store, tmp_path, monkeypatch, protected, approved, interrupted
):
    class PairRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            stage = record["data"]["stage_id"]
            if stage.startswith(("test_correction_pair_", "test_correction_review_pair_")):
                return await Runner.model(self, record, system, prompt)
            result = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "implementation":
                if protected and stage == "implementation":
                    result["files"]["service.py"] = "def add(a,b): return 6\n"
                result["files"]["service.py"] += (
                    "if __name__ == '__main__':\n"
                    "    from pathlib import Path\n"
                    "    Path('results.csv').write_text(f'value\\n{add(2,3)}\\n')\n"
                )
            if stage == "tests" and not protected:
                result["files"]["tests/test_service.py"] = result["files"]["tests/test_service.py"].replace(",5)", ",6)")
            return result

        def operator(self, stage):
            return "-" if stage == "implementation" else "+"

    runner = build_runner(store, tmp_path, PairRunner)
    settings = {"auto_correct_added_tests": True, "delivery_entry": "service.py", "delivery_outputs": ["results.csv"]}
    runner.project["data"].update(settings)
    runner.update(project_snapshot={**runner.data()["project_snapshot"], **settings})
    root = Path(runner.project["data"]["root"]) / "workspace"
    if protected:
        write_batch(root, {"service.py": "def add(a,b): return 6\n",
                           "tests/test_protected.py": "import unittest\nfrom service import add\nclass TestAdd(unittest.TestCase):\n def test_protected(self): self.assertEqual(add(2,3),6)\n"})
    calls = []

    async def expert_reply(provider, model, system, prompt, project, run, node_id, **kwargs):
        node = store.get(node_id)["data"]
        assert node["stage_id"].startswith(("test_correction_pair_", "test_correction_review_pair_"))
        implementation = runner.latest()["fix_2"]["data"]
        log = implementation["submission_checks"][-1]["log"]
        refs = ["evidence:original-task", "evidence:test-sources", "file:tests/test_service.py",
                "evidence:" + log, "repair-draft:service.py"]
        review = node["stage_id"].startswith("test_correction_review_pair_")
        if review:
            refs = ["evidence:original-task", "evidence:proposed-test-patch",
                    "file:tests/test_service.py", "repair-draft:service.py"]
        index = calls.count(node_id)
        calls.append(node_id)
        if index < 2:
            response = {"read": [{"ref": ref} for ref in refs[index * 3:(index + 1) * 3]]}
        elif review:
            response = {"verdict": "pass" if approved else "changes_requested",
                        "reason": "Review result for the frozen scope.",
                        "source_refs": refs}
        else:
            response = {"verdict": "correct_added_test", "reason": "The requirement states 2+3=5.",
                        "source_refs": refs, "old": " self.assertEqual(add(2,3),6)\r\n",
                        "new": " self.assertEqual(add(2,3),5)\r\n"}
        return {"text": json.dumps(response), "call_id": f"expert-{index}"}

    monkeypatch.setattr(runner.providers, "generate", expert_reply)
    if interrupted:
        from mas import engine
        from mas.resume import resume_run

        writes = 0

        def interrupt_publication(root, files):
            nonlocal writes
            write_batch(root, files)
            if root == runner.work and {"service.py", "tests/test_service.py"} <= files.keys() and not writes:
                writes += 1
                raise OSError("Interrupted after replacing the paired files")

        monkeypatch.setattr(engine, "write_batch", interrupt_publication)
    asyncio.run(runner.run_job())
    if interrupted:
        assert writes == 1
        assert runner.data()["status"] == "failed"
        assert runner.latest()["fix_2"]["data"]["paired_test_publication"]
        store.finish(runner.id, "test-worker")
        resume_run(store, store.get(runner.id), {}, "", [])
        assert store.claim("test-worker") == runner.id
        asyncio.run(runner.run_job())
    state = runner.data()
    if protected:
        assert not calls
        assert state["status"] != "passed"
        assert runner.latest()["fix_2"]["data"]["submission_checks"][-1]["passed"] is False
        assert b"add(2,3),6" in file_bytes(runner.work, "tests/test_protected.py")
        return
    if not approved:
        assert len(set(calls)) == 2 and state["status"] != "passed"
        assert b"add(2,3),6" in file_bytes(runner.work, "tests/test_service.py")
        assert not state.get("delivery_check")
        return
    assert state["status"] == "passed", state.get("message")
    assert len(set(calls)) == 2 and len(calls) == 6
    assert b"add(2,3),5" in file_bytes(runner.work, "tests/test_service.py")
    assert state["delivery_check"]["passed"]
    assert runner.latest()["retest_2"]["data"]["test_result"]["passed"]
    assert not runner.latest()["fix_2"]["data"]["paired_test_publication"]
    assert sum(e["type"] == "test.paired_retest_passed" for e in store.events(runner.id)) == (2 if interrupted else 1)
    assert sum(e["type"] == "test.paired_publication_recovered" for e in store.events(runner.id)) == int(interrupted)


def test_paired_publication_does_not_overwrite_later_test_changes(store, tmp_path):
    from mas.paired_test_repair import restore_pending_publication

    runner = build_runner(store, tmp_path)
    definition = next(node for node in runner.data()["graph"]["nodes"] if node["kind"] == "implementation")
    record = runner.new_node(definition, 2)
    path = "tests/test_example.py"
    write_batch(runner.work, {path: "# newer update\n"})
    store.patch(record["id"], {"paired_test_publication": {
        "path": path, "before": "# before\n", "after_sha256": digest("# paired\n"),
    }})
    with pytest.raises(DomainError, match="测试文件已变化"):
        restore_pending_publication(runner, record)
    assert file_bytes(runner.work, path).decode().splitlines() == ["# newer update"]
    assert store.get(record["id"])["data"]["paired_test_publication"]


def test_new_implementation_corrects_syntax_before_independent_review(store, tmp_path):
    class InvalidThenCorrect(FixtureRunner):
        attempts = 0

        async def model(self, record, system, prompt):
            if record["data"]["stage_id"] == "implementation":
                self.attempts += 1
                if self.attempts == 1:
                    return {"files": {"service.py": "def add(a,b)\n    return a+b\n"}}
                assert "提交前语法检查未通过" in prompt
                assert "SyntaxError:" in prompt
                assert "service.py" not in file_entries(self.work)
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, InvalidThenCorrect)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed", runner.data()
    checks = runner.latest()["implementation"]["data"]["submission_checks"]
    assert [(check["action"], check["passed"]) for check in checks] == [
        ("syntax", False), ("syntax", True)
    ]
    assert runner.latest()["tests"]["data"]["test_result"]["passed"]


@pytest.mark.skipif(
    not shutil.which("node") or not shutil.which("npm.cmd") and not shutil.which("npm"),
    reason="Node/npm not installed",
)
def test_real_node_and_npm_build_test_adapter(tmp_path):
    write_batch(
        tmp_path,
        {
            "package.json": json.dumps(
                {
                    "name": "adapter-fixture",
                    "version": "1.0.0",
                    "scripts": {
                        "build": 'node -e "process.exit(0)"',
                        "test": "node --test tests/arithmetic.test.js",
                    },
                }
            ),
            "tests/arithmetic.test.js": "const {test}=require('node:test');const assert=require('node:assert/strict');test('arithmetic',()=>assert.equal(2+3,5));\n",
        },
    )
    result = asyncio.run(execute("node", tmp_path, "trusted_local"))
    assert result["passed"] and result["total"] == 1, result
    assert result["exit_codes"] == [0, 0]


def test_product_assets_are_delivered_in_workspace(store, tmp_path):
    class WithAsset(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "implementation":
                value["files"][
                    "assets/diagram.svg"
                ] = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="20" height="20"/></svg>'
            return value

    runner = build_runner(store, tmp_path, WithAsset)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert "assets/diagram.svg" in file_entries(runner.work)


def test_expired_worker_keeps_partial_call_and_marks_running_node_interrupted(store):
    p = store.create("project", {})
    r = store.create_run(
        p["id"],
        {"status": "running", "calls_reserved": 1, "tokens_charged": 512},
        "expired-worker",
    )
    store.claim("old-worker")
    node = store.create("node", {"status": "running"}, parent_id=r["id"])
    call = store.create(
        "call", {"status": "running", "output": "visible partial"}, parent_id=r["id"]
    )
    with store.connect() as db:
        db.execute("UPDATE jobs SET lease_until=0")
    store.recover()
    assert store.get(node["id"])["data"]["status"] == "interrupted"
    assert store.get(call["id"])["data"]["output"] == "visible partial"
    assert store.get(call["id"])["data"]["status"] == "interrupted"
    assert store.get(r["id"])["data"]["tokens_charged"] == 512
    assert store.claim("new-worker") is None


def test_resume_keeps_old_attempt_and_report_links_to_completed_attempt(
    store, tmp_path
):
    class OneProviderFailure(FixtureRunner):
        interrupted = False

        async def model(self, record, system, prompt):
            if (
                record["data"]["definition"]["kind"] == "implementation"
                and not self.interrupted
            ):
                self.interrupted = True
                raise ProviderFailure("model service temporarily unavailable")
            return await super().model(record, system, prompt)

    runner = build_runner(store, tmp_path, OneProviderFailure)
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "waiting_provider"
    failed = next(
        n
        for n in runner.records()
        if n["data"]["definition"]["kind"] == "implementation"
    )
    old_path = Path(runner.project["data"]["root"]) / failed["data"]["artifacts"][-1]
    old_content = old_path.read_bytes()
    store.patch(failed["id"], {"status": "pending", "error": ""})
    store.patch(runner.id, {"status": "queued"})
    asyncio.run(runner.run_job())
    assert runner.data()["status"] == "passed"
    assert old_path.read_bytes() == old_content
    assert "attempt-2/reports/stage.md" in (runner.root / "report.md").read_text(
        encoding="utf-8"
    )


def test_syntax_check_falls_back_to_in_process_parse_when_the_process_cannot_start(
    store, tmp_path, monkeypatch
):
    """A denied process start must not fail a node whose syntax is fine.

    Parsing in-process executes nothing and writes no bytecode, so it answers
    the only question the check asks while recording that it degraded.
    """
    from mas import engine as engine_module

    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation")
    )

    async def denied(*_args, **_kwargs):
        return {"passed": False, "exit_codes": [5], "total": 0, "skipped": 0,
                "log": "", "commands": []}

    monkeypatch.setattr(engine_module, "execute", denied)

    async def run():
        good = await runner.check_development_draft(
            record,
            {"action": "syntax", "target": "draft.py", "files": {"draft.py": "value = 1\n"}},
        )
        assert good["passed"] is True
        assert good["in_process_fallback"] is True
        assert not good.get("infrastructure_failure")

        store.patch(record["id"], {"attempt": 2})
        broken = await runner.check_development_draft(
            record,
            {"action": "syntax", "target": "draft.py", "files": {"draft.py": "def f(:\n"}},
        )
        assert broken["passed"] is False
        assert broken["in_process_fallback"] is True
        assert "draft.py:1" in broken["error"]

    asyncio.run(run())


def test_on_demand_chief_may_add_tests_but_not_overwrite(store, tmp_path):
    """owns_tests grants new-file test authoring, not baseline edits."""
    runner = build_runner(store, tmp_path)
    definition = next(
        n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
    )
    definition = {**definition, "owns_tests": True}
    runner.new_node(definition)

    async def exercise():
        runner.validate_implementation_files(
            definition, {"tests/test_stats.py": "value = 1\n"}
        )
        (runner.work / "tests").mkdir(exist_ok=True)
        (runner.work / "tests" / "test_stats.py").write_text("value = 1\n", encoding="utf-8")
        with pytest.raises(DomainError) as raised:
            runner.validate_implementation_files(
                definition, {"tests/test_stats.py": "value = 2\n"}
            )
        assert "不得覆盖既有测试" in str(raised.value)
        plain = {**definition}
        plain.pop("owns_tests")
        with pytest.raises(DomainError) as raised:
            runner.validate_implementation_files(
                plain, {"tests/test_stats.py": "value = 1\n"}
            )
        assert "实现者不得修改测试" in str(raised.value)
        with pytest.raises(DomainError) as raised:
            runner.validate_implementation_files(
                definition, {"docs/architecture.md": "text\n"}
            )
        assert "实现者不得修改阶段文档" in str(raised.value)
        runner.validate_implementation_files(
            definition, {"docs/report.md": "结果报告\n"}
        )

    asyncio.run(exercise())


def test_implementation_documents_boundaries(store, tmp_path):
    """Implementation owns only new/own delivery docs; stage docs stay protected."""
    runner = build_runner(store, tmp_path)
    definition = next(
        n for n in runner.data()["graph"]["nodes"] if n["kind"] == "implementation"
    )
    record = runner.new_node(definition)

    # Upstream stage documents stay protected even before they exist on disk.
    with pytest.raises(DomainError, match="阶段文档"):
        runner.validate_implementation_files(definition, {"docs/architecture.md": "# fake\n"})
    with pytest.raises(DomainError, match="阶段文档"):
        runner.validate_implementation_files(definition, {"docs/test-cases.md": "# fake\n"})

    # A new, undeclared delivery document is allowed.
    runner.validate_implementation_files(definition, {"docs/report.md": "# 结果\n"})

    # A foreign document already on disk cannot be overwritten.
    (runner.work / "docs").mkdir(exist_ok=True)
    (runner.work / "docs" / "notes.md").write_bytes(b"existing notes\n")
    with pytest.raises(DomainError, match="阶段文档"):
        runner.validate_implementation_files(definition, {"docs/notes.md": "# overwrite\n"})

    # The same implementation lineage may keep editing the delivery doc it published.
    store.patch(
        record["id"],
        {"file_changes": [{"path": "docs/report.md", "status": "added"}]},
    )
    (runner.work / "docs" / "report.md").write_bytes(b"# old\n")
    runner.validate_implementation_files(definition, {"docs/report.md": "# new\n"})

    # A rework round may keep editing the delivery doc its predecessor published.
    rework = {**definition, "id": "fix_1", "rework_of": record["id"]}
    runner.new_node(rework)
    runner.validate_implementation_files(rework, {"docs/report.md": "# fixed\n"})

    # A report node in the graph claims docs/report.md as its stage document.
    graph = runner.data()["graph"]
    runner.update(graph={**graph, "nodes": [*graph["nodes"], {
        "id": "report", "kind": "report", "title": "报告", "role": "写报告",
        "agent_id": "writer", "depends_on": [], "owned_files": [],
    }]})
    with pytest.raises(DomainError, match="阶段文档"):
        runner.validate_implementation_files(definition, {"docs/report.md": "# new\n"})


def test_platform_writes_canonical_lf_bytes(tmp_path):
    """Disk bytes equal validated UTF-8 text: no CRLF expansion, byte-based size."""
    from mas.files import normalize_file_texts, normalize_newlines, written_size

    text = "第一行\n第二行\n"
    write_batch(tmp_path, {"a.md": text, "crlf.txt": "x\r\ny\r\n"})
    assert (tmp_path / "a.md").read_bytes() == text.encode("utf-8")
    assert b"\r\n" not in (tmp_path / "a.md").read_bytes()
    assert written_size(text) == len(text.encode("utf-8"))
    assert written_size("汉" * 100) == 300
    assert (tmp_path / "crlf.txt").read_bytes() == b"x\r\ny\r\n"
    assert normalize_newlines("x\r\ny\r\n") == "x\ny\n"
    assert normalize_file_texts(
        {"files": {"a.md": "1\r\n2\r\n"}, "summary": "ok"}
    )["files"]["a.md"] == "1\n2\n"


def test_scratch_directory_is_ephemeral_during_checks(store, tmp_path):
    from mas.files import SCRATCH_DIR, text_files, validate_files

    runner = build_runner(store, tmp_path)
    files = {
        "service.py": "value = 1\n",
        "tests/test_scratch.py": (
            "import unittest\nfrom pathlib import Path\n"
            "class TestScratch(unittest.TestCase):\n"
            " def test_scratch_output(self):\n"
            "  Path('scratch').mkdir(exist_ok=True)\n"
            "  Path('scratch/out.csv').write_text('a,b\\n', encoding='utf-8')\n"
            "  self.assertTrue(Path('scratch/out.csv').exists())\n"
        ),
    }
    write_batch(runner.work, files)
    record = runner.new_node(
        next(
            node
            for node in runner.data()["graph"]["nodes"]
            if node["kind"] == "implementation"
        )
    )
    result = asyncio.run(
        runner.check_development_draft(
            record, {"action": "regression", "files": {}}, submission=True
        )
    )
    assert result["passed"] is True
    assert result["integrity_changes"] == []
    assert not (runner.work / SCRATCH_DIR).exists()

    (runner.work / SCRATCH_DIR).mkdir()
    (runner.work / SCRATCH_DIR / "out.csv").write_text("a,b\n", encoding="utf-8")
    assert not any(SCRATCH_DIR in part.parts for part in text_files(runner.work))
    with pytest.raises(DomainError, match="scratch/"):
        validate_files({f"{SCRATCH_DIR}/out.csv": "a,b\n"})


def test_implementation_cannot_pre_submit_scratch(store, tmp_path):
    runner = build_runner(store, tmp_path)
    definition = next(
        node
        for node in runner.data()["graph"]["nodes"]
        if node["kind"] == "implementation"
    )
    runner.validate_implementation_files(definition, {"service.py": "value = 1\n"})
    with pytest.raises(DomainError, match="scratch/"):
        runner.validate_implementation_files(definition, {"scratch/out.csv": "a,b\n"})


def test_todo_write_replaces_whole_node_list_and_validates(store, tmp_path):
    runner = build_runner(store, tmp_path)
    record = runner.new_node(
        next(
            node
            for node in runner.data()["graph"]["nodes"]
            if node["kind"] == "implementation"
        )
    )
    todos = [
        {"content": "读取数据", "status": "completed"},
        {"content": "实现脚本", "status": "in_progress"},
        {"content": "撰写报告", "status": "pending"},
    ]
    result = runner.update_todo(record, todos)
    assert result["counts"] == {"pending": 1, "in_progress": 1, "completed": 1}
    assert runner.store.get(record["id"])["data"]["todos"] == todos

    for bad in (
        [
            {"content": "x", "status": "pending"},
            {"content": "x", "status": "completed"},
        ],
        [
            {"content": "a", "status": "in_progress"},
            {"content": "b", "status": "in_progress"},
        ],
        [{"content": "", "status": "pending"}],
        [{"content": "ok", "status": "done"}],
        [{"content": "ok", "status": "pending", "extra": 1}],
        [],
    ):
        assert "error" in runner.update_todo(record, bad)
    assert runner.store.get(record["id"])["data"]["todos"] == todos
    assert runner.update_todo(record, {"todos": todos[:1]})["counts"]["completed"] == 1


def test_todo_write_flows_through_runner_model(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path, Runner)
    definition = next(
        node
        for node in runner.data()["graph"]["nodes"]
        if node["kind"] == "implementation"
    )
    record = runner.ensure_node(definition, 1)
    replies = [
        {
            "todo_write": [
                {"content": "实现加法", "status": "in_progress"},
                {"content": "自检回归", "status": "pending"},
            ]
        },
        {
            "files": {"service.py": "def add(a,b): return a+b\n"},
            "summary": "implemented",
        },
    ]
    prompts = []

    async def generate(*args, **kwargs):
        prompts.append(args[3])
        index = min(len(prompts) - 1, len(replies) - 1)
        return {"text": json.dumps(replies[index]), "call_id": f"c{len(prompts)}"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    value = asyncio.run(Runner.model(runner, record, "fixture", "task"))
    assert value["files"]["service.py"] == "def add(a,b): return a+b\n"
    assert runner.store.get(record["id"])["data"]["todos"] == replies[0]["todo_write"]
    assert '"todo_write"' in prompts[0]


def test_todo_write_may_share_a_reply_with_the_final_submission(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path, Runner)
    definition = next(
        node
        for node in runner.data()["graph"]["nodes"]
        if node["kind"] == "implementation"
    )
    record = runner.ensure_node(definition, 1)
    todos = [
        {"content": "实现加法", "status": "completed"},
        {"content": "自检回归", "status": "completed"},
    ]
    reply = {
        "todo_write": todos,
        "files": {"service.py": "def add(a,b): return a+b\n"},
        "summary": "implemented",
    }

    async def generate(*args, **kwargs):
        return {"text": json.dumps(reply), "call_id": "c1"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    value = asyncio.run(Runner.model(runner, record, "fixture", "task"))
    assert value["files"]["service.py"] == "def add(a,b): return a+b\n"
    assert value["summary"] == "implemented"
    assert "todo_write" not in value
    assert runner.store.get(record["id"])["data"]["todos"] == todos


def test_expert_opinion_output_can_include_optional_todos(store, tmp_path, monkeypatch):
    runner = build_runner(store, tmp_path, Runner)
    definition = runner.data()["graph"]["nodes"][0]
    record = runner.ensure_node(definition, 1)
    reply = {
        "summary": "核查完成",
        "todos": [
            {"content": "核对公式", "status": "completed"},
            {"content": "复核数值", "status": "completed"},
        ],
    }

    async def generate(*args, **kwargs):
        return {"text": json.dumps(reply, ensure_ascii=False), "call_id": "expert-1"}

    monkeypatch.setattr(runner.providers, "generate", generate)
    value = asyncio.run(
        Runner.model(runner, record, "fixture", "task", opinion_only=True)
    )
    assert value == {"summary": "核查完成"}
    saved = runner.store.get(record["id"])["data"]
    assert saved["todos"] == reply["todos"]
    assert any(
        event["type"] == "node.todos_updated" and event["node_id"] == record["id"]
        for event in runner.store.events(runner.id)
    )

    reply["todos"] = [{"content": "核对公式", "status": "done"}]
    # A new expert turn arrives as a user message in the same session; the
    # previous rejected reply must not be replayed as a pending answer.
    from mas.node_session import NodeSession
    NodeSession(runner.store, record, runner.providers.secrets()).append(
        "user", "平台格式校验未通过：todos 状态无效，请重新返回 summary",
        kind="validation_error",
    )
    with pytest.raises(ModelOutputError):
        asyncio.run(
            Runner.model(runner, record, "fixture", "task", opinion_only=True)
        )
    assert runner.store.get(record["id"])["data"]["todos"] == [
        {"content": "核对公式", "status": "completed"},
        {"content": "复核数值", "status": "completed"},
    ]


def test_orphaned_running_run_is_recovered_after_worker_exit(tmp_path):
    store = Store(tmp_path / "orphan.sqlite3")
    project = store.create("project", {"name": "Fixture"})
    run = store.create("run", {"status": "running"}, project_id=project["id"])
    node = store.create("node", {"status": "running"}, parent_id=run["id"])
    call = store.create("call", {"status": "running"}, parent_id=run["id"])
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs(run_id,state,owner,lease_until) VALUES(?,'done','dead-worker',0)",
            (run["id"],),
        )
    queued = store.create("run", {"status": "queued"}, project_id=project["id"])
    with store.connect() as db:
        db.execute(
            "INSERT INTO jobs(run_id,state) VALUES(?,'queued')", (queued["id"],)
        )
    store.recover()
    assert store.get(run["id"])["data"]["status"] == "interrupted"
    assert store.get(node["id"])["data"]["status"] == "interrupted"
    assert store.get(call["id"])["data"]["status"] == "interrupted"
    # A queued run whose job is still waiting must stay queued for a worker.
    assert store.get(queued["id"])["data"]["status"] == "queued"
