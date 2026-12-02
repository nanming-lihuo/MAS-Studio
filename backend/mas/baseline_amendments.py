"""Explicit, hash-bound human corrections to an erroneous baseline test."""

from pathlib import Path

from .config import DomainError
from .files import root_for, validate_files
from .security import digest, safe_path
from .store import uid


def amend_test(store, run, project, request):
    if request.get("confirm") is not True:
        raise DomainError("纠正冻结基线测试需要明确确认", 409)
    if run["data"].get("status") in {"running", "queued", "paused"}:
        raise DomainError("请在运行停止后纠正基线测试", 409)
    if request.get("candidate_version") != run["data"].get("candidate_version"):
        raise DomainError("候选版本已变化，请重新核对纠正依据", 409)
    path, text = request.get("path", ""), request.get("content")
    reason, evidence = request.get("reason", ""), request.get("evidence_refs")
    if (not isinstance(path, str) or not path.startswith(("tests/", "src/test/"))
            or not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 500000
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 3000
            or not isinstance(evidence, list) or not 1 <= len(evidence) <= 8
            or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 1000 for ref in evidence)):
        raise DomainError("仅可纠正一份明确的测试文件，须提供内容、原因及原始依据")
    root = root_for(project)
    work = root / "runs" / run["id"] / "workspace"
    target = safe_path(work, path)
    if not target.is_file():
        raise DomainError("待纠正的测试不存在", 404)
    original = target.read_bytes()
    if digest(original) != request.get("old_sha256"):
        raise DomainError("测试内容已变化，未执行纠正", 409)
    validate_files({path: text})
    amendment_id = uid()
    backup = f"runs/{run['id']}/artifacts/baseline-amendments/{amendment_id}/original-test.txt"
    saved = safe_path(root, backup)
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_bytes(original)
    receipt = {
        "path": path, "old_sha256": digest(original), "new_sha256": digest(text.encode("utf-8")),
        "candidate_version": request["candidate_version"], "reason": reason,
        "evidence_refs": evidence, "original_ref": backup,
        "authorization": "explicit_human_confirmation", "requires_new_verification": True,
    }
    # This operation changes no frozen snapshot, candidate identity, node result,
    # or acceptance status. A subsequent candidate must run the corrected suite.
    # Preserve exact bytes: Windows newline conversion must not invalidate the receipt hash.
    temporary = target.with_name(target.name + '.stage')
    temporary.write_bytes(text.encode('utf-8'))
    temporary.replace(target)
    try:
        record = store.create("baseline_test_amendment", receipt, id=amendment_id,
                              project_id=run["project_id"], parent_id=run["id"])
        store.event(run["id"], "test.baseline_amended", {"amendment_id": amendment_id, **receipt})
    except BaseException:
        target.write_bytes(original)
        raise
    return record
