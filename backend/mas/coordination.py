"""Bounded handoffs to document workflow owners within a confirmed run."""

import json

from .config import DomainError
from .security import digest
from .node_session import NodeSession
from .store import now


UNREAD_PROJECT_EVIDENCE = "unread_project_evidence"


def validate_pool(graph):
    experts = graph.get("document_experts", {})
    if not isinstance(experts, dict) or set(experts) - {
        "format_exhausted", "missing_word_source", "ownership_dispute",
        UNREAD_PROJECT_EVIDENCE,
    }:
        raise DomainError("文档专家池只接受已知的异常类型")
    members = {n["agent_id"] for n in graph["nodes"]}
    for expert in experts.values():
        if (not isinstance(expert, dict) or set(expert) != {"agent_id", "role"}
                or any(not isinstance(v, str) or not v.strip() or len(v) > 300 for v in expert.values())
                or expert["agent_id"] in members):
            raise DomainError("拓扑外专家须有独立角色标识和已确认的职责")


async def consult(runner, owner, trigger, instruction):
    run = runner.data()
    expert = run["graph"].get("document_experts", {}).get(trigger)
    if not expert:
        return instruction
    state = runner.store.get(owner["id"])["data"]
    decision = next(d for d in reversed(list(state["coordination_decisions"].values()))
                    if d["trigger"] == trigger and d["result"] == "pending")
    definition = {**expert, "id": "consult_" + decision["fingerprint"][:24], "kind": "report",
                  "title": "只读核查 · " + expert["role"], "mode": "single", "depends_on": []}
    record = runner.new_node(definition, state["round"])
    runner.store.patch(record["id"], {"status": "running", "attempt": 1, "started_at": now(),
                                      "coordination_source": decision})
    try:
        value = await runner.model(record, "你是只读专家，只能提出建议。职责为 " + expert["role"],
            "依据以下运行证据给原负责人一项可检验建议。保留原权限、预算和提交契约。"
            '只返回 {"summary":"建议和依据"}。\n'
            + json.dumps(decision, ensure_ascii=False), opinion_only=True)
        summary = value.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise DomainError("只读专家缺少结论")
    except BaseException:
        runner.store.patch(record["id"], {"status": "interrupted", "ended_at": now()})
        raise
    runner.store.patch(record["id"], {"status": "completed", "summary": summary, "ended_at": now()})
    feedback = "只读专家建议（须由原负责人核实）：" + summary
    NodeSession(runner.store, owner, runner.providers.secrets()).append(
        "user", feedback, key="expert:" + record["id"], kind="validation_error",
    )
    runner.event("coordination.expert_returned", feedback, owner["id"], expert_id=record["id"],
                 fingerprint=decision["fingerprint"], version=decision["version"])
    return instruction + "\n" + feedback


def handoff(runner, record, trigger, version, evidence, condition):
    owner = runner.store.get(record["id"])
    state = owner["data"]
    if state.get("pending_tool_step") or state.get("interrupted_tool_step"):
        return None
    run = runner.data()
    fingerprint = digest(json.dumps(
        [runner.id, owner["id"], version, trigger, evidence], ensure_ascii=False, sort_keys=True
    ))
    decisions = state.get("coordination_decisions", {})
    if fingerprint in decisions:
        return None
    budget = run["budget"]
    remaining = {}
    for limit, used in (("max_calls", "calls_reserved"), ("max_tokens", "tokens_charged")):
        remaining[limit] = None if budget.get(limit) is None else budget[limit] - run.get(used, 0)
    decision = {
        "trigger": trigger, "fingerprint": fingerprint, "version": version,
        "owner": owner["id"], "stage": state["stage_id"], "status": state["status"],
        "evidence": evidence, "condition": condition, "remaining": remaining,
        "attempt": state["attempt"], "result": "pending",
    }
    decision["nodes"] = []
    for node in runner.records():
        current = node["data"]
        last_read = next((r for r in reversed(current.get("context_documents", [])) if r.get("characters")), {})
        decision["nodes"].append({
            "node": node["id"], "stage": current["stage_id"], "status": current["status"],
            "last_read": {k: last_read[k] for k in ("ref", "content_sha256") if k in last_read},
            "products": (current.get("produced_artifacts") or [])[:10],
            "version": current.get("artifact_version") or current.get("code_version"),
            "last_step": next((s.get("id") for s in reversed(current.get("tool_steps", []))
                               if s.get("status") == "succeeded"), None),
        })
    runner.store.patch(owner["id"], {"coordination_decisions": {**decisions, fingerprint: decision}})
    runner.event("coordination.handoff", condition, owner["id"], **decision)
    advice = condition + "\n" + json.dumps(evidence, ensure_ascii=False)
    if state.get("session_id"):
        NodeSession(runner.store, owner, runner.providers.secrets()).append(
            "user", advice, key="coordination:" + fingerprint, kind="validation_error",
        )
    return advice


def dispute(runner, owner, request):
    if not isinstance(request, dict) or set(request) != {"reason", "refs"}:
        raise DomainError("跨角色协调需要 reason 和已读取的 refs")
    reason, refs = request["reason"], request["refs"]
    if (not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 600
            or not isinstance(refs, list) or not 1 <= len(refs) <= 4
            or any(not isinstance(ref, str) for ref in refs)):
        raise DomainError("跨角色协调依据无效")
    state = runner.store.get(owner["id"])["data"]
    run = runner.data()
    reads = {r["ref"]: r for r in state.get("context_documents", []) if r.get("characters")}
    resources = runner.resources(owner, run)
    evidence = []
    for ref in sorted(set(refs)):
        if ref not in reads or ref not in resources.items:
            raise DomainError("协调仅可转交接手节点已读取的证据")
        _, load = resources.items[ref]
        content = load()
        checksum = digest(content)
        if checksum != reads[ref].get("content_sha256"):
            raise DomainError("协调所引证据的版本已变化")
        offset = reads[ref].get("offset") or 0
        excerpt = content[offset:offset + min(800, reads[ref]["characters"])]
        evidence.append({"ref": ref, "sha256": checksum, "excerpt": excerpt})
    from .security import redact
    return handoff(runner, owner, "ownership_dispute",
                   [run.get("candidate_version"), run.get("input_revision", 0)],
                   evidence, "请原负责人核对专家意见和证据后完成本阶段：" + redact(reason, runner.providers.secrets()))


def missing_reads(state, required):
    observed = {item.get("ref") for item in state.get("context_documents", [])
                if item.get("characters") and (not item.get("ref", "").lower().endswith(".png")
                                               or item.get("visual_page"))}
    return sorted(set(required) - observed)


def reading_focus(runner, owner, required):
    """Keep completed reads visible across context compression and worker restarts."""
    state = runner.store.get(owner["id"])["data"]
    missing = missing_reads(state, required)
    steps = len(state.get("tool_steps", []))
    previous = state.get("reading_progress", {})
    resumed = (state.get("attempt", 1) > 1 and missing and
               previous.get("attempt") != state["attempt"] and steps > 0)
    if previous.get("missing") != missing or resumed:
        runner.store.patch(owner["id"], {"reading_progress": {
            "steps": steps, "missing": missing, "attempt": state.get("attempt", 1)}})
    if resumed or previous.get("missing") == missing and steps == previous.get("steps", 0) + 2:
        handoff(runner, owner, "stalled_reads", runner.data().get("delivery_reference"), missing,
                "原节点按阅读回执接回。仅补读剩余引用，随后完成本阶段。")
    return ("已核验的项目阅读进度：" + str(len(required) - len(missing)) + "/" + str(len(required))
            + "。剩余引用：" + json.dumps(missing, ensure_ascii=False)
            + "。PNG 按原页查看。清单为空即按原契约提交。请保留此前结论。")


def _mounted_evidence(runner, owner, definition):
    """Refs the platform has already authorised and mounted for this node."""
    resources = runner.resources(owner, runner.data())
    state = runner.store.get(owner["id"])["data"]
    targets = state.get("artifact_targets") or {}
    refs = set(definition.get("required_historical_reads", []))
    if definition["kind"] == "artifact_review":
        refs.add("evidence:artifact-targets")
        for target in targets.get("targets", []):
            for file in target["files"]:
                refs.add("artifact:" + file["path"])
    for ref in resources.visual_sources:
        if ref.startswith(("historical-output:", "historical-source:")):
            refs.add(ref)
    return sorted(ref for ref in refs if ref in resources.items), resources, targets


def _covered_by_mounted(text, refs):
    lowered = text.lower()
    needles = set()
    for ref in refs:
        needles.add(ref.lower())
        name = ref.rsplit("/", 1)[-1].lower()
        if name:
            needles.add(name)
        if "." in name:
            needles.add(name.rsplit(".", 1)[0])
    if any(ref.lower().endswith(".png") for ref in refs):
        needles.update(("png", "原图", "图像", "图片"))
    return any(needle and needle in lowered for needle in needles)


def _versioned_evidence(resources, refs):
    from . import document_evidence

    evidence = []
    for ref in refs:
        item = {"ref": ref}
        path = resources.visual_sources.get(ref)
        if path:
            try:
                item["source_sha256"] = document_evidence.source_hash(path)
                item["visual_page"] = True
            except OSError:
                pass
        else:
            try:
                item["sha256"] = digest(resources.items[ref][1]())
            except Exception:
                pass
        evidence.append(item)
    return evidence


async def recover_unread(runner, owner, value, definition):
    """Hand a 'project already has this' needs_input back to the original owner.

    A human question is preserved when the node asks for evidence that is not in
    the run's authorised resources, or when it is a permission/business choice.
    """
    missing = value.get("required_unread")
    if not isinstance(missing, list) or not 1 <= len(missing) <= 12:
        return None
    if any(not isinstance(text, str) or not text.strip() for text in missing):
        return None
    decision = value.get("decision_request") or {}
    if not isinstance(decision, dict) or decision.get("permission") or decision.get("options"):
        return None
    refs, resources, targets = _mounted_evidence(runner, owner, definition)
    if not refs or not all(_covered_by_mounted(text, refs) for text in missing):
        return None
    version = [targets.get("version"), runner.data().get("delivery_reference")]
    advice = handoff(
        runner, owner, UNREAD_PROJECT_EVIDENCE, version,
        _versioned_evidence(resources, refs),
        "上述依据已挂载在本运行的授权资料索引中（引用及版本见下），不需要用户补充。"
        "请立即按引用发起 read；PNG 与 Word 用 view_document 按页查看，取得阅读回执后再按原契约提交独立判决和依据。"
        "未读材料不得当作已核实，不得要求重跑实验或重新划分数据。",
    )
    if not advice:
        return None
    if runner.data()["graph"].get("document_experts", {}).get(UNREAD_PROJECT_EVIDENCE):
        advice = await consult(runner, owner, UNREAD_PROJECT_EVIDENCE, advice)
    return advice


def close_stale(runner):
    """A delivered run must not leave an unstarted read-only expert pending.

    Only consult nodes are closed; the task topology and its verdicts stay as
    they are, so acceptance and archive evidence remain untouched.
    """
    closed = []
    for record in runner.records():
        state = record["data"]
        if not str(state.get("stage_id", "")).startswith("consult_"):
            continue
        if state.get("status") not in {"pending", "running"}:
            continue
        runner.store.patch(record["id"], {
            "status": "interrupted",
            "error": "运行已交付，早期失败轮次遗留的只读专家节点不再执行",
            "ended_at": now(),
        })
        closed.append(record["id"])
    if closed:
        runner.event(
            "coordination.stale_closed",
            "交付后关闭未启动的只读专家节点：" + "、".join(closed),
        )
    return closed


def finish(runner, record):
    state = runner.store.get(record["id"])["data"]
    decisions = state.get("coordination_decisions", {})
    pending = [key for key, decision in decisions.items()
               if decision["result"] == "pending" and decision["attempt"] == state["attempt"]]
    for key in pending:
        result = (state.get("verdict") or state["status"]) if state["status"] == "completed" else state["status"]
        decisions[key] = {**decisions[key], "result": result}
        runner.event("coordination.result", "接手结果：" + result, record["id"],
                     fingerprint=key, result=result)
    if pending:
        runner.store.patch(record["id"], {"coordination_decisions": decisions})
