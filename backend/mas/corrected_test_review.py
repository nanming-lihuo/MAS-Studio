"""Fresh, read-only requirement review after changing an added test."""

import json
from pathlib import Path

from .config import DomainError
from .files import file_entries
from .prompts import BASE
from .security import digest
from .store import now
from .test_conflicts import evidence_fingerprint
from .test_sources import test_sources


def scope(runner):
    state = runner.data()
    return digest(json.dumps({
        "candidate": state.get("candidate_version"),
        "candidate_bytes_hash": state.get("candidate_bytes_hash"),
        "suite": runner.suite_manifest(runner.work),
        "evidence": evidence_fingerprint(runner.project["data"], state, test_sources(runner)),
    }, sort_keys=True, ensure_ascii=False))


def pending_legacy_correction(runner):
    """Find a pre-upgrade correction that passed tests but has no fresh review."""
    state = runner.data()
    if state.get("corrected_test_review") or not state.get("candidate_version"):
        return None
    if (state.get("delivery_snapshot_id")
            and (state.get("delivery_check") or {}).get("passed")
            and (state.get("delivery_check") or {}).get("code_version")
            == state["candidate_version"]):
        return None
    candidates = []
    for record in reversed(runner.records()):
        node = record["data"]
        stage = node.get("stage_id", "")
        if (stage.startswith("test_correction_")
                and not stage.startswith("test_correction_review_")
                and node.get("status") == "completed"
                and node.get("code_version") == state["candidate_version"]
                and (node.get("test_result") or {}).get("passed")):
            candidates.append(record)
    if not candidates:
        return None
    suite_hash = digest(json.dumps(runner.suite_manifest(runner.work), sort_keys=True))
    for record in candidates:
        if record["data"].get("tests_hash") == suite_hash:
            return record
    return None


def accepted(runner):
    marker = runner.data().get("corrected_test_review")
    if not marker:
        return pending_legacy_correction(runner) is None
    if marker.get("candidate") != runner.data().get("candidate_version"):
        return True
    if marker.get("scope") != scope(runner) or not marker.get("review_id"):
        return False
    try:
        node = runner.store.get(marker["review_id"], "node")["data"]
    except DomainError:
        return False
    return (node.get("status") == "completed" and node.get("verdict") == "pass"
            and node.get("reviewed_scope") == marker["scope"]
            and node.get("reviewed_candidate") == marker["candidate"])


def validate(value, reads, paths, source_files, *, require_runtime):
    if (not isinstance(value, dict)
            or set(value) != {"verdict", "reason", "counterexample", "source_refs"}
            or value["verdict"] not in {"pass", "changes_requested"}
            or not all(isinstance(value[key], str) and 1 <= len(value[key].strip()) <= 4000
                       for key in ("reason", "counterexample"))
            or not isinstance(value["source_refs"], list)
            or len(value["source_refs"]) > 40
            or any(not isinstance(ref, str) for ref in value["source_refs"])):
        raise DomainError("纠正后复审须返回有效结论、具体依据、反例或检验点及已读引用")
    refs = set(value["source_refs"])
    required = {"evidence:original-task", "evidence:test-sources"}
    required.update("file:" + path for path in paths)
    if require_runtime:
        required.add("evidence:runtime")
    if not required <= refs or not refs <= reads:
        raise DomainError("纠正后复审必须实际读取原任务、来源和每个纠正后测试；补充要求也必须回读")
    if not refs.intersection("candidate-file:" + path for path in source_files):
        raise DomainError("纠正后复审必须实际读取当前冻结候选源码")
    return value


async def review(runner, correction, paths):
    state = runner.data()
    candidate = state["candidate_version"]
    reviewed_scope = scope(runner)
    marker = {"candidate": candidate, "scope": reviewed_scope, "review_id": None}
    runner.update(corrected_test_review=marker)
    identity = "test_correction_review_" + correction["id"]
    definition = {
        "id": identity, "kind": "report", "title": "纠正后独立复审原需求",
        "role": "核对纠正后的新增测试与原任务和冻结候选；只读，不修改文件",
        "agent_id": "independent-correction-reviewer", "mode": "single", "depends_on": [],
    }
    node = runner.ensure_node(definition, state.get("round", 1))
    current = runner.store.get(node["id"])["data"]
    if (current.get("status") == "completed" and current.get("reviewed_scope") == reviewed_scope
            and current.get("reviewed_candidate") == candidate):
        runner.update(corrected_test_review={**marker, "review_id": node["id"]})
        return current["verdict"] == "pass"
    runner.store.patch(node["id"], {"status": "running", "started_at": now(), "ended_at": None})
    try:
        value = await runner.guarded(node, runner.model(
            node, BASE, runner.context(node)
            + "\n本次是独立只读复审。前一轮新增测试已纠正并完成真实回归；旧评审早于测试变更，不能直接沿用。"
            + "先实际读取 evidence:original-task、evidence:test-sources、每个纠正后测试 file: 路径，"
            + "以及相关的 candidate-file: 冻结源码。若有补充要求，还须读取 evidence:runtime。"
            + "核对纠正是否保留原要求、断言强度和反例；测试通过不等于领域正确。"
            + "只返回 JSON {\"verdict\":\"pass|changes_requested\",\"reason\":\"具体依据\","
            + "\"counterexample\":\"可复核反例或通过时的检验点\",\"source_refs\":[\"实际已读引用\"]}。"
            + "不得提交 files、修改测试或要求旧评审代替本次结论。"
        ))
        current = runner.store.get(node["id"])["data"]
        documents = current.get("context_documents", [])
        reads = {item.get("ref") for item in documents
                 if item.get("characters", 0) > 0 and isinstance(item.get("ref"), str)}
        candidate_root = Path(state["candidate_snapshot"])
        source_files = {
            path for path in file_entries(candidate_root)
            if not path.startswith(("tests/", "src/test/", "docs/", "assets/"))
        }
        candidate_reads = {
            item["ref"] for item in documents
            if item.get("characters", 0) > 0 and item.get("candidate_version") == candidate
            and isinstance(item.get("ref"), str) and item["ref"].startswith("candidate-file:")
        }
        validate(value, reads, paths, source_files,
                 require_runtime=bool(state.get("confirmed_decisions") or state.get("instruction")))
        if not set(value["source_refs"]).intersection(candidate_reads):
            raise DomainError("纠正后复审引用的源码不是本次冻结候选的实际读取记录")
        if runner.data().get("candidate_version") != candidate or scope(runner) != reviewed_scope:
            raise DomainError("复审期间候选、测试或要求变化，须重新核对")
        runner.store.patch(node["id"], {
            "status": "completed", "verdict": value["verdict"], "summary": value["reason"],
            "counterexample": value["counterexample"], "source_refs": value["source_refs"],
            "reviewed_scope": reviewed_scope, "reviewed_candidate": candidate,
            "ended_at": now(),
        })
        runner.update(corrected_test_review={**marker, "review_id": node["id"]})
        runner.event("node.completed", value["reason"], node["id"])
        return value["verdict"] == "pass"
    except BaseException:
        runner.store.patch(node["id"], {"status": "interrupted", "ended_at": now()})
        raise
