import asyncio

import pytest
from pydantic import ValidationError

from mas.execution_workspace import execution_workspace
from mas.executors import execute
from mas.run_config import ExecutionConfig, config_identity
from mas.store import Store
from test_core import build_runner, FixtureRunner


def test_evidence_workspace_is_retained_on_failure_and_plain_workspace_is_removed(tmp_path):
    with pytest.raises(RuntimeError):
        with execution_workspace(tmp_path, preserve=True) as persistent:
            (persistent / "history.csv").write_text("actual history")
            raise RuntimeError("failed experiment")
    assert (persistent / "history.csv").read_text() == "actual history"
    with execution_workspace(tmp_path) as temporary:
        (temporary / "result.txt").write_text("temp")
    assert not temporary.exists()


def test_empty_evidence_config_preserves_legacy_checkpoint_identity():
    legacy_fields = ExecutionConfig().model_dump(exclude={'evidence_directories'})
    assert config_identity(ExecutionConfig()) == legacy_fields
    assert config_identity(ExecutionConfig(evidence_directories=['records'])) != legacy_fields


@pytest.mark.parametrize("path", ["../records", "/records", "C:/records", "records/../source", "records\\source", "records//source"])
def test_evidence_directories_cannot_escape_workspace(path):
    with pytest.raises(ValidationError):
        ExecutionConfig(evidence_directories=[path])


@pytest.mark.parametrize("change_source", [False, True])
def test_declared_evidence_allows_new_ledger_but_never_changes_existing_source(tmp_path, change_source):
    folder = tmp_path / "records"
    folder.mkdir()
    original = folder / "protected.py"
    original.write_text("value = 1\n")
    script = (
        "from pathlib import Path\n"
        "Path('records/.budget.lock').write_bytes(b'')\n"
        "Path('records/history.bin').write_bytes(b'actual history')\n"
    )
    if change_source:
        script += "Path('records/protected.py').write_text('value = 2\\n')\n"
    (tmp_path / "run.py").write_text(script)
    result = asyncio.run(execute("python", tmp_path, "trusted_local", program=["python", "run.py"],
                                protect_workspace=True, allow_unlisted_results=False,
                                permitted_directories=["records"]))
    assert result["passed"] is (not change_source)
    if change_source:
        assert result["integrity_changes"] == ["records/protected.py"]


def test_undeclared_ledger_is_still_rejected(tmp_path):
    (tmp_path / "run.py").write_text("from pathlib import Path\nPath('unknown.bin').write_bytes(b'no')\n")
    result = asyncio.run(execute("python", tmp_path, "trusted_local", program=["python", "run.py"],
                                protect_workspace=True, allow_unlisted_results=False,
                                permitted_directories=["records"]))
    assert not result["passed"] and result["integrity_changes"] == ["unknown.bin"]


@pytest.mark.parametrize("fail_formal", [False, True])
def test_delivery_retains_real_experiment_records_on_success_and_failure(tmp_path, fail_formal):
    class EvidenceRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            result = await super().model(record, system, prompt)
            if record["data"]["definition"]["kind"] == "implementation":
                result["files"]["experiment.py"] = (
                    "from pathlib import Path\n"
                    "Path('records').mkdir()\n"
                    "Path('records/.budget.lock').write_bytes(b'')\n"
                    "Path('records/history.bin').write_bytes(b'actual recorded evaluation')\n"
                    "Path('results').mkdir()\n"
                    "Path('results/actual.csv').write_text('count\\n1\\n')\n"
                    + ("raise SystemExit(3)\n" if fail_formal else "")
                )
            return result

    store = Store(tmp_path / 'delivery.sqlite3')
    runner = build_runner(store, tmp_path, EvidenceRunner)
    runner.project["data"].update(delivery_mode="required", delivery_entry="experiment.py",
                                  delivery_outputs=["results/actual.csv"],
                                  execution_config={"evidence_directories": ["records"]})
    runner.update(project_snapshot=runner.project["data"])
    asyncio.run(runner.run_job())
    check = runner.data()["delivery_check"]
    workspace = runner.root.parent.parent / check["workspace_ref"]
    assert (workspace / 'records/history.bin').read_bytes() == b'actual recorded evaluation'
    assert check["passed"] is (not fail_formal)
    assert (runner.data()["status"] == 'passed') is (not fail_formal)
