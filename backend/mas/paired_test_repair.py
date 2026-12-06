"""Correct a disputed new Python test against a specific saved repair draft."""

import ast
import json
import re
from .config import DomainError
from .files import file_bytes, file_entries, root_for, write_batch
from .node_draft import NodeDraft
from .prompts import BASE
from .providers import ProviderOutcomeUnknown
from .security import digest, safe_path
from .store import now
from .test_conflicts import evidence_fingerprint
from .test_sources import test_sources


def scope(runner, record, revision, files):
    state = runner.data()
    unchanged = {
        name: digest(file_bytes(runner.work, name))
        for name in file_entries(runner.work)
        if name not in files and not name.startswith(("tests/", "src/test/"))
    }
    return digest(json.dumps({
        "node": record["id"], "revision": revision,
        "draft_files": files, "input": state.get("execution_input"),
        "candidate": state.get("candidate_version"),
        "retry_instruction": state.get("retry_instruction"),
        "unchanged": unchanged,
        "suite": runner.suite_manifest(runner.work),
        "requirements": evidence_fingerprint(runner.project["data"], state, test_sources(runner)),
    }, ensure_ascii=False, sort_keys=True))


def reference_files(runner, definition, resources):
    if not (pair := definition.get("paired_test_evidence")):
        return
    implementation = runner.store.get(pair["implementation"], "node")
    if implementation["parent_id"] != runner.id:
        raise DomainError("配对复验引用不属于当前运行")
    draft = NodeDraft(runner, implementation, type(resources)())
    if scope(runner, implementation, draft.status()["revision"], draft.files) != pair["scope"]:
        raise DomainError("实现草稿、候选或测试版本已变化")
    for name, text in draft.files.items():
        resources.add("repair-draft:" + name, name, lambda text=text: text)
    if "change" in pair:
        resources.add("evidence:proposed-test-patch", "配对复验实际执行的测试差异",
                      lambda: json.dumps(pair["change"], ensure_ascii=False))


def failed_added_test(runner, record, validation):
    snapshot = runner.data().get("project_snapshot") or runner.project["data"]
    if (
        snapshot.get("auto_correct_added_tests") is not True
        or runner.project["data"].get("executor") != "python"
        or record["data"].get("definition", {}).get("mode", "single") != "single"
        or record["data"].get("round", 1) < 2
        or validation.get("action") != "regression"
        or validation.get("exit_codes") != [1]
        or not validation.get("total") or validation.get("integrity_changes")
        or validation.get("log_truncated") or not validation.get("log")
    ):
        return None
    try:
        log = file_bytes(root_for(runner.project), validation["log"]).decode("utf-8", errors="replace")
    except (DomainError, OSError):
        return None
    failures = re.findall(r"^FAIL: (test_\w+) \(", log, re.MULTILINE)
    if len(failures) != 1 or not re.search(r"^FAILED \(failures=1\)\s*$", log, re.MULTILINE):
        return None
    paths = re.findall(r'^\s*File "[^"\r\n]*[\\/](tests[\\/][^"\r\n]+\.py)", line \d+, in ' + failures[0] + r"\s*$", log, re.MULTILINE)
    origins = test_sources(runner)
    if len(paths) != 1 or not origins["baseline_available"]:
        return None
    path = paths[0].replace("\\", "/")
    if not any(item["path"] == path and item["origin"] == "added_after_baseline"
               and item["recorded_added_by"] and item["workspace_sha256"] for item in origins["items"]):
        return None
    return path, failures[0]


def patch_test(original, old, new, method):
    if not all(isinstance(x, str) and 0 < len(x) <= 8000 for x in (old, new)):
        raise DomainError("新增测试纠正须提供一处可唯一定位的局部替换")
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    if old == new or original.count(old) != 1:
        raise DomainError("新增测试纠正须提供一处可唯一定位的局部替换")
    revised = original.replace(old, new, 1)
    try:
        original_tree = ast.parse(original)
        revised_tree = ast.parse(revised)
    except SyntaxError as exc:
        raise DomainError("纠正后的测试语法无效") from exc
    assertions = []
    for tree in (original_tree, revised_tree):
        matches = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == method]
        if len(matches) != 1:
            raise DomainError("必须保留原失败测试方法")
        body = matches[0].body
        if any(isinstance(node, (ast.Try, ast.Return, ast.Raise)) or isinstance(node, ast.Attribute)
               and (node.attr == "skipTest" or node.attr.startswith("skip"))
               for statement in body for node in ast.walk(statement)):
            raise DomainError("测试纠正不得引入跳过、提前退出或吞掉失败的语句")
        assertions.append(sum(isinstance(node, ast.Assert) or isinstance(node, ast.Call)
                              and isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert")
                              for statement in body for node in ast.walk(statement)))
        matches[0].body = []
    if ast.dump(original_tree) != ast.dump(revised_tree) or not 0 < assertions[0] <= assertions[1]:
        raise DomainError("仅允许纠正该方法内部并保留其断言，其他测试和装饰器必须原样保留")
    return revised


def restore_pending_publication(runner, record):
    state = runner.store.get(record["id"], "node")["data"]
    if not (journal := state.get("paired_test_publication")):
        return
    path = journal["path"]
    current = safe_path(runner.work, path).read_text(encoding="utf-8")
    actual = digest(current)
    if actual == journal["after_sha256"]:
        write_batch(runner.work, {path: journal["before"]})
    elif actual != digest(journal["before"]):
        raise DomainError("中断后的测试文件已变化，未自动覆盖；请核查配对复验日志", 409)
    runner.store.patch(record["id"], {"paired_test_publication": None})
    runner.event("test.paired_publication_recovered", "已保留或恢复配对发布前的测试版本",
                 record["id"], path=path)


def prepare_publication(runner, record, pair):
    path = pair["path"]
    before = safe_path(runner.work, path).read_text(encoding="utf-8")
    runner.store.patch(record["id"], {"paired_test_publication": {
        "path": path, "before": before, "after_sha256": digest(pair["files"][path])
    }})


def proposal_record(runner, record):
    return runner.latest().get("test_correction_pair_" + record["id"])


async def propose(runner, record, draft, validation):
    target = failed_added_test(runner, record, validation)
    identity = "test_correction_pair_" + record["id"]
    if not target:
        return None
    path, method = target
    fingerprint = scope(runner, record, draft.status()["revision"], draft.files)
    previous = proposal_record(runner, record)
    if previous:
        state = previous["data"]
        saved = state.get("paired_test_proposal")
        if (state.get("status") != "completed" or not saved
                or saved["scope"] != fingerprint or saved["path"] != path
                or saved["method"] != method):
            return None
        original = safe_path(runner.work, path).read_text(encoding="utf-8")
        change = saved["change"]
        revised = patch_test(original, change["old"], change["new"], method)
        return {**saved, "files": {path: revised}, "expert": previous["id"]}
    definition = {
        "id": identity, "kind": "report", "title": "独立核查草稿与新增测试",
        "role": "只读核查断言与需求，提供有证据的单处测试修改建议",
        "agent_id": "independent-test-auditor", "mode": "single", "depends_on": [],
        "paired_test_evidence": {"implementation": record["id"], "scope": fingerprint},
    }
    expert = runner.new_node(definition, record["data"]["round"])
    runner.store.patch(expert["id"], {"status": "running", "attempt": 1, "started_at": now()})
    required = {"evidence:original-task", "evidence:test-sources", "file:" + path, "evidence:" + validation["log"]}
    if runner.data().get("instruction") or runner.data().get("confirmed_decisions"):
        required.add("evidence:runtime")
    try:
        value = await runner.guarded(expert, runner.model(
            expert, BASE, runner.context(expert)
            + "\n独立核查失败方法 " + method + "。须实际读取 " + json.dumps(sorted(required), ensure_ascii=False)
            + " 和相关 repair-draft: 源码。只有确认是新增断言与需求冲突才建议修正。"
            + '返回单个 JSON {"verdict":"correct_added_test|keep","reason":"依据与反例","source_refs":["已读证据"],'
            + '"old":"当前测试内唯一的原片段","new":"保持或加强原断言的精确替换"}。禁止修改产品、跳过测试或改变其他方法。'
        ))
        current = runner.store.get(expert["id"])["data"]
        observed = {item.get("ref") for item in current.get("context_documents", []) if item.get("characters", 0) > 0}
        references = value.get("source_refs")
        if value.get("verdict") != "correct_added_test":
            raise DomainError("独立专家未确认新增测试有误")
        if (not isinstance(value.get("reason"), str) or not value["reason"].strip()
                or not isinstance(references, list) or any(not isinstance(ref, str) for ref in references)
                or not required <= set(references) <= observed
                or not any(ref.startswith("repair-draft:") for ref in references)):
            raise DomainError("独立专家缺少已读的任务、失败日志、测试与草稿证据")
        if fingerprint != scope(runner, record, draft.status()["revision"], draft.files):
            raise DomainError("建议期间草稿或测试已失效")
        original = safe_path(runner.work, path).read_text(encoding="utf-8")
        revised = patch_test(original, value.get("old"), value.get("new"), method)
        runner.validate_draft_files({"kind": "tests", "test_correction_paths": [path]}, {path: revised})
    except ProviderOutcomeUnknown as exc:
        runner.store.patch(expert["id"], {"status": "waiting_provider", "error": str(exc), "ended_at": now()})
        raise
    except DomainError as exc:
        runner.store.patch(expert["id"], {"status": "failed", "error": str(exc), "ended_at": now()})
        return None
    except BaseException:
        runner.store.patch(expert["id"], {"status": "interrupted", "ended_at": now()})
        raise
    saved = {"scope": fingerprint, "revision": draft.status()["revision"], "path": path, "method": method,
             "change": {"path": path, "old": value["old"], "new": value["new"]}}
    runner.store.patch(expert["id"], {"status": "completed", "summary": value["reason"][:2000],
                                     "source_refs": references, "paired_test_proposal": saved, "ended_at": now()})
    return {**saved, "files": {path: revised}, "expert": expert["id"]}


async def review(runner, record, pair):
    definition = {
        "id": "test_correction_review_pair_" + record["id"], "kind": "report",
        "title": "独立复审配对复验的断言", "agent_id": "independent-correction-reviewer",
        "role": "只读核验测试修正是否保持原始要求和断言强度",
        "mode": "single", "depends_on": [],
        "paired_test_evidence": {"implementation": record["id"], "scope": pair["scope"],
                                 "change": pair["change"]},
    }
    reviewer = runner.ensure_node(definition, record["data"]["round"])
    state = reviewer["data"]
    if state.get("attempt"):
        if (state.get("status") == "completed" and state.get("paired_test_review") == {
            "scope": pair["scope"], "change": pair["change"]
        }):
            return reviewer["id"]
        return None
    runner.store.patch(reviewer["id"], {"status": "running", "attempt": 1, "started_at": now()})
    required = {"evidence:original-task", "evidence:proposed-test-patch", "file:" + pair["path"]}
    if runner.data().get("instruction") or runner.data().get("confirmed_decisions"):
        required.add("evidence:runtime")
    try:
        verdict = await runner.guarded(reviewer, runner.model(
            reviewer, BASE, runner.context(reviewer)
            + "\n请实际读取 " + json.dumps(sorted(required), ensure_ascii=False)
            + " 和相关 repair-draft: 源码，复审通过配对自检的测试补丁。"
            + "若断言被放松、依赖实现内部细节而丧失原要求，或无法核实，拒绝发布。"
            + '仅返回 {"verdict":"pass|changes_requested","reason":"证据与反例","source_refs":["实际已读引用"]}。'
        ))
        docs = runner.store.get(reviewer["id"])["data"].get("context_documents", [])
        reads = {item.get("ref") for item in docs if item.get("characters", 0) > 0}
        refs = verdict.get("source_refs")
        if (set(verdict) != {"verdict", "reason", "source_refs"} or verdict["verdict"] != "pass"
                or not isinstance(verdict["reason"], str) or not verdict["reason"].strip()
                or not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)
                or not required <= set(refs) <= reads or not any(ref.startswith("repair-draft:") for ref in refs)):
            raise DomainError("配对复验的新增测试未通过独立复审")
    except ProviderOutcomeUnknown as exc:
        runner.store.patch(reviewer["id"], {"status": "waiting_provider", "error": str(exc), "ended_at": now()})
        raise
    except DomainError as exc:
        runner.store.patch(reviewer["id"], {"status": "failed", "error": str(exc), "ended_at": now()})
        return None
    except BaseException:
        runner.store.patch(reviewer["id"], {"status": "interrupted", "ended_at": now()})
        raise
    runner.store.patch(reviewer["id"], {"status": "completed", "summary": verdict["reason"][:2000],
                                       "paired_test_review": {"scope": pair["scope"], "change": pair["change"]},
                                       "source_refs": refs, "ended_at": now()})
    return reviewer["id"]
