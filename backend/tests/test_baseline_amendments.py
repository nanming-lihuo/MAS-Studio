import pytest

from mas.baseline_amendments import amend_test
from mas.config import DomainError
from mas.security import digest
from mas.store import Store


def test_baseline_amendment_is_explicit_hash_bound_and_never_marks_passed(tmp_path):
    store = Store(tmp_path / "amend.sqlite3")
    root = tmp_path / "project"
    project = store.create("project", {"root": str(root)})
    run = store.create("run", {"status": "failed", "candidate_version": "old-version"}, project_id=project["id"])
    work = root / "runs" / run["id"] / "workspace"
    path = work / "tests/test_formula.py"
    path.parent.mkdir(parents=True)
    original = b"assert f(3, 1) == 3.75\n"
    path.write_bytes(original)
    request = {"confirm": True, "candidate_version": "old-version", "path": "tests/test_formula.py",
               "old_sha256": digest(original), "content": "assert f(3, 1) == 1.9798164543160723\n",
               "reason": "Original formula independently verified", "evidence_refs": ["doc:original#page=17"]}
    for changes in ({"confirm": False}, {"old_sha256": "wrong"}, {"candidate_version": "new"}, {"path": "implementation.py"}):
        with pytest.raises(DomainError):
            amend_test(store, run, project, {**request, **changes})
        assert path.read_bytes() == original
    store.patch(run["id"], {"status": "running"})
    with pytest.raises(DomainError):
        amend_test(store, store.get(run["id"]), project, request)
    store.patch(run["id"], {"status": "failed"})
    receipt = amend_test(store, store.get(run["id"]), project, request)
    assert path.read_text() == request["content"]
    assert (root / receipt["data"]["original_ref"]).read_bytes() == original
    assert store.get(run["id"])["data"] == {"status": "failed", "candidate_version": "old-version"}
    assert receipt["data"]["requires_new_verification"] is True
    assert digest(path.read_bytes()) == receipt['data']['new_sha256']
    assert store.list("node", parent_id=run["id"]) == []


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_amendment_preserves_bytes_and_line_endings_for_a_single_call_change(tmp_path, newline):
    store = Store(tmp_path / 'bytes.sqlite3')
    project = store.create('project', {'root': str(tmp_path / 'project')})
    run = store.create('run', {'status': 'failed', 'candidate_version': 'version'}, project_id=project['id'])
    target = tmp_path / 'project' / 'runs' / run['id'] / 'workspace/tests/test_formula.py'
    target.parent.mkdir(parents=True)
    original = ("# 中文公式依据" + newline + "get_problem('levy')" + newline).encode('utf-8')
    target.write_bytes(original)
    content = original.decode('utf-8').replace("get_problem('levy')", "get_problem('levy', unblock_levy=False)")
    receipt = amend_test(store, run, project, {'confirm': True, 'candidate_version': 'version',
        'path': 'tests/test_formula.py', 'old_sha256': digest(original), 'content': content,
        'reason': 'Explicitly test the disabled branch', 'evidence_refs': ['approved:user']})
    assert target.read_bytes() == content.encode('utf-8')
    assert digest(target.read_bytes()) == receipt['data']['new_sha256']
