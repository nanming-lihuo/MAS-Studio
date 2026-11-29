import asyncio
import json
import sys

import pytest

from mas import executors
from mas.config import DomainError
from mas.graph import signature, template, validate
from mas.resources import Resources


def test_long_and_many_short_lines_from_real_subprocess(tmp_path):
    script = tmp_path / "logging_check.py"
    script.write_text(
        "print('x' * 100_000)\nfor _ in range(20_000): print('line')\nprint('done')\n"
    )
    received = []
    result = asyncio.run(
        executors.execute(
            "python",
            tmp_path,
            "trusted_local",
            program=["python", script.name],
            on_output=received.append,
        )
    )
    assert result["passed"]
    assert result["log"] == "".join(received)
    lines = result["log"].splitlines()
    assert len(lines[0]) == 100_000
    assert len(lines) == 20_002 and lines[-1] == "done"


def test_source_under_mixed_case_cache_name_remains_protected(tmp_path):
    source = tmp_path / "Target"
    source.mkdir()
    (source / "service.py").write_text("result = 3 - 2\n")
    (tmp_path / "check.py").write_text(
        "from pathlib import Path\nfrom runpy import run_path\n"
        "Path('Target/service.py').write_text('result = 3 + 2\\n')\n"
        "assert run_path('Target/service.py')['result'] == 5\n"
    )
    result = asyncio.run(
        executors.execute(
            "python",
            tmp_path,
            "trusted_local",
            program=["python", "check.py"],
            protect_workspace=True,
        )
    )
    assert result["exit_codes"] == [0]
    assert not result["passed"]
    assert result["integrity_changes"] == ["Target/service.py"]


@pytest.mark.parametrize("cancel", [False, True])
def test_execution_stops_on_timeout_or_cancel(tmp_path, cancel):
    (tmp_path / "slow.py").write_text(
        "import time\nprint('running', flush=True)\ntime.sleep(60)\n"
    )

    async def run():
        ready = asyncio.Event()
        task = asyncio.create_task(
            executors.execute(
                "python",
                tmp_path,
                "trusted_local",
                timeout=3,
                on_output=lambda _: ready.set(),
                program=["python", "slow.py"],
            )
        )
        await asyncio.wait_for(ready.wait(), 3)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else asyncio.TimeoutError):
            await asyncio.wait_for(task, 10)

    asyncio.run(run())


@pytest.mark.parametrize(
    "report,passed",
    [
        ("", False),
        ("tests='3' skipped='0' errors='0'", True),
        ("tests='3' errors='1'", False),
    ],
)
def test_java_counts_only_tagged_reports(tmp_path, monkeypatch, report, passed):
    old = tmp_path / "target" / "surefire-reports"
    old.mkdir(parents=True)
    (old / "TEST-Stale.xml").write_text("<testsuite tests='999'/>")
    script = tmp_path / "test_adapter.py"
    script.write_text(
        "from pathlib import Path\nimport sys\n"
        "suffix = sys.argv[-1].split('=', 1)[1]\n"
        f"attrs = {report!r}\n"
        "if attrs: Path(f'target/surefire-reports/TEST-Current-{suffix}.xml').write_text(f'<testsuite {attrs}/>')\n"
    )

    async def ready(*_):
        return None

    monkeypatch.setattr(executors, "preflight", ready)
    monkeypatch.setattr(
        executors, "commands", lambda *_: [[sys.executable, str(script)]]
    )
    result = asyncio.run(executors.execute("java", tmp_path, "trusted_local"))
    assert result["passed"] is passed
    assert result["total"] == (3 if report else 0)


def test_nested_response_metadata_is_not_mistaken_for_a_file():
    resources = Resources()
    missing = []

    async def call(_):
        return {
            "files": {
                "docs/feasibility.md": "draft",
                "summary": "blocked",
                "required_unread": ["source"],
            }
        }

    with pytest.raises(DomainError, match="需要用户确认"):
        asyncio.run(
            resources.complete(call, "task", lambda *_: None, on_unread=missing.extend)
        )
    assert missing == ["source"]


def test_scoped_search_and_line_reads_have_a_budget():
    resources = Resources()
    resources.add(
        "file:contract.md", "contract.md", lambda: "Heading\nNeedle 4\nNOT INCLUDED"
    )
    resources.add("file:elsewhere.md", "elsewhere.md", lambda: "Needle 9")
    requests = iter(
        [
            {"search": {"query": "needle", "scope": "contract"}},
            {"read": [{"ref": "file:contract.md", "start_line": 2, "end_line": 2}]},
            {"files": {"done.md": "ok"}},
        ]
    )
    prompts, audit = [], []

    async def call(prompt):
        prompts.append(prompt)
        return next(requests)

    asyncio.run(
        resources.complete(
            call, "task", lambda *values: audit.append(values), char_budget=6, rounds=2
        )
    )
    assert json.loads(prompts[1].rsplit("（资料数据）：\n", 1)[-1].splitlines()[0]) == [
        {"matches": [{"ref": "file:contract.md", "line": 2}], "limited": False}
    ]
    assert audit[0][0]["lines"] == [2, 2] and audit[0][2:] == (6, True)
    assert "NOT INCLUDED" not in prompts[-1]


def test_model_declared_required_material_becomes_a_blocker():
    resources = Resources()
    resources.add("doc:ref", "ref.md", lambda: "example")
    noted = []

    async def call(_):
        return {"required_unread": ["客户提供的契约缺失"]}

    with pytest.raises(DomainError, match="必要资料尚未读取"):
        asyncio.run(
            resources.complete(call, "task", lambda *_: None, on_unread=noted.extend)
        )
    assert noted == ["客户提供的契约缺失"]


def test_patch_template_and_delivery_configuration_signature():
    graph = template("patch")
    assert [node["kind"] for node in validate(graph, "patch")] == [
        "implementation",
        "review",
        "tests",
    ]
    with pytest.raises(DomainError):
        validate(graph, "standard")
    assert signature({}, graph) != signature(
        {"delivery_entry": "run.py", "delivery_outputs": ["results.csv"]}, graph
    )
