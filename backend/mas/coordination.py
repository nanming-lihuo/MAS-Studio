"""Bounded handoffs to document workflow owners within a confirmed run."""

import asyncio
import json

from .config import DomainError
from .security import digest, redact
from .node_session import NodeSession
from .store import now, uid


UNREAD_PROJECT_EVIDENCE = "unread_project_evidence"
ON_DEMAND_DELEGATE = "on_demand_delegate"

# A failed read-only expert keeps its session, so transient failures deserve
# more recovery attempts than semantic/format failures.
RECOVERY_LIMITS = {
    "provider": 5,
    "unknown": 3,
    "limit": 5,
    "format": 2,
    "other": 1,
}
FAILURE_LABELS = {
    "provider": "供应商请求失败",
    "unknown": "结果未知",
    "limit": "额度或资源限制",
    "format": "输出格式",
    "other": "其他错误",
}


def _failure_class(error):
    name = type(error).__name__
    if name in {"CallTokenBudgetExceeded", "ResourceLimitExceeded", "OutputLimitReached"} or "预算" in str(error):
        return "limit"
    from .providers import ModelOutputError, ProviderFailure
    if getattr(error, "category", None) == "provider_outcome_unknown":
        return "unknown"
    if isinstance(error, ProviderFailure):
        return "provider"
    if isinstance(error, ModelOutputError):
        return "format"
    return "other"


def _recoverable(error, failure_class):
    """Budget exhaustion cannot be fixed by re-running the same expert node.

    A single call hitting its output cap may succeed on retry, but a node or
    run whose steps/tokens are already spent starts the recovery with zero
    remaining allowance and fails identically, so it must not be advertised
    as recoverable.
    """
    if failure_class != "limit":
        return True
    return type(error).__name__ == "OutputLimitReached"


EXHAUSTED_EXPERT = (
    "该专家已达到本次运行的步骤或额度上限，无法原地恢复；"
    "请调整运行预算后恢复运行，或调整问题重新委派"
)


def validate_on_demand(graph, profile="adaptive"):
    """Validate the optional main-agent delegation pool in a confirmed graph."""
    config = graph.get("on_demand")
    if config is None:
        return
    if profile != "adaptive" or not isinstance(config, dict) or set(config) - {
        "enabled", "experts", "max_delegates", "contract"
    }:
        raise DomainError("按需调用编排仅用于按任务规划模式，且只含已知字段")
    if config.get("contract", "mixed") != "mixed":
        raise DomainError("按需调用仅支持代码与配套文档的统一混合交付契约")
    if len(graph.get("nodes", [])) != 1 or graph["nodes"][0].get("kind") != "implementation":
        raise DomainError("按需调用须使用支持代码与文档联合交付的主节点")
    experts = config.get("experts")
    if not isinstance(experts, dict) or not 1 <= len(experts) <= 8:
        raise DomainError("按需调用需要 1–8 个已声明的只读专家")
    members = {n["agent_id"] for n in graph["nodes"]}
    for role, expert in experts.items():
        if (
            not isinstance(role, str) or not 1 <= len(role.strip()) <= 60
            or not isinstance(expert, dict) or set(expert) != {"agent_id", "role"}
            or any(not isinstance(v, str) or not v.strip() or len(v) > 300
                   for v in expert.values())
            or expert["agent_id"] in members
        ):
            raise DomainError("按需调用专家须有独立角色标识和已确认的职责")
    maximum = config.get("max_delegates", 6)
    if not isinstance(maximum, int) or not 1 <= maximum <= 12:
        raise DomainError("单个节点的按需委派次数须在 1–12 之间")


async def delegate(runner, owner, request, *, batch_id=None, batch_index=1, batch_size=1):
    """Run one bounded read-only consultation requested by the main agent.

    The main agent stays the owner: it reads evidence, decides what to delegate,
    and must verify the returned advice before submitting. The expert node is
    created inside the run for auditability but cannot write files or relax gates.
    """
    if not isinstance(request, dict):
        return {"error": "委派请求须包含 role、question 和 refs"}
    if set(request) == {"recover"}:
        return await recover(runner, owner, request.get("recover"))
    if set(request) != {"role", "question", "refs"}:
        return {"error": "委派请求须包含 role、question 和 refs"}
    role, question, refs = request["role"], request["question"], request["refs"]
    if not isinstance(role, str) or not role.strip():
        return {"error": "委派须指定已声明的专家角色"}
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1200:
        return {"error": "委派问题须在 1–1200 字之间"}
    if (not isinstance(refs, list) or not 1 <= len(refs) <= 8
            or any(not isinstance(ref, str) or not ref.strip() for ref in refs)):
        return {"error": "委派须附带 1–8 项本节点已读取的证据引用"}
    run = runner.data()
    config = run["graph"].get("on_demand") or {}
    if not config.get("enabled") or not isinstance(config.get("experts"), dict):
        return {"error": "本运行未启用按需调用编排"}
    expert = config["experts"].get(role)
    if not isinstance(expert, dict):
        return {"error": "该专家角色未在确认拓扑中声明：" + role[:60]}
    state = runner.store.get(owner["id"])["data"]
    observed = {item.get("ref") for item in state.get("context_documents", [])
                if item.get("characters")}
    missing = sorted(set(refs) - observed)
    if missing:
        return {"error": "只能委派本节点已读取的证据，未读引用：" + "、".join(missing[:4])}
    resources = runner.resources(owner, run)
    # Edit-capable owners read their current files through the draft overlay;
    # delegation must resolve the same references the owner just read instead
    # of only the files physically present in the workspace.
    if owner["data"]["definition"].get("kind") in {"implementation", "tests"}:
        from .node_draft import NodeDraft
        NodeDraft(runner, owner, resources)
    resource_refs = list(dict.fromkeys(refs))
    if any(ref not in resources.items for ref in resource_refs):
        return {"error": "委派引用不在本运行的授权资料范围内"}
    read_receipts = {}
    for item in state.get("context_documents", []):
        if item.get("ref") in resource_refs and item.get("characters"):
            read_receipts[item["ref"]] = item
    if any(ref not in read_receipts for ref in resource_refs):
        return {"error": "委派证据缺少本节点的有效读取记录，请先重新读取"}
    version = [run.get("candidate_version"), run.get("input_revision", 0),
               state.get("attempt", 1)]
    fingerprint = digest(json.dumps(
        [runner.id, owner["id"], version, ON_DEMAND_DELEGATE, role, question, refs],
        ensure_ascii=False, sort_keys=True,
    ))
    decisions = state.get("coordination_decisions", {})
    if fingerprint in decisions:
        previous = decisions[fingerprint]
        previous_status = previous.get("result", "pending")
        expert_node = next((node for node in runner.records()
                            if node["data"].get("delegation_fingerprint") == fingerprint), None)
        common = {
            "duplicate": True,
            "status": previous_status,
            "fingerprint": fingerprint,
            "expert_id": expert_node["id"] if expert_node else None,
        }
        if previous_status == "completed":
            return {**common, "summary": "相同证据与问题的委派已完成；请沿用现有建议核实后继续。"}
        if previous_status == "pending":
            return {**common, "error": "相同指纹的委派仍在处理中，未重复发起。"}
        node_data = expert_node["data"] if expert_node else {}
        failure_class = node_data.get("delegation_failure_class") or previous_status
        recovery_limit = int(
            node_data.get("delegation_recovery_limit")
            or RECOVERY_LIMITS.get(failure_class, 1)
        )
        recovered = int(node_data.get("delegation_recoveries") or 0)
        recoverable = (
            previous_status in {"failed", "unknown"}
            and node_data.get("delegation_recoverable") is not False
        )
        return {
            **common,
            "error": f"相同指纹的委派已以 {previous_status} 结束；平台未自动重放。"
                     + ("如需保留已读取的上下文，可恢复同一专家节点，或调整问题后重新委派。"
                        if recoverable else EXHAUSTED_EXPERT + "。"),
            "recoverable": recoverable,
            **({"recovery": {
                "expert_id": expert_node["id"],
                "failure_class": failure_class,
                "limit": recovery_limit,
                "used": recovered,
            }} if recoverable and expert_node else {}),
        }
    max_delegates = config.get("max_delegates", 6)
    used = sum(1 for d in decisions.values()
               if d.get("trigger") == ON_DEMAND_DELEGATE and d.get("owner") == owner["id"])
    if used >= max_delegates:
        return {"error": f"已达到本节点按需委派上限 {max_delegates} 次；请据已有建议完成本阶段"}

    # Experts receive only text the owner actually read, never the broader resource set.
    # Keep the prompt bounded and the durable audit ledger metadata-only.
    per_ref_limit, total_limit = 2000, 8000
    remaining = total_limit
    audit_evidence, prompt_evidence = [], []
    secrets = runner.providers.secrets()
    for ref in resource_refs:
        receipt = read_receipts[ref]
        offset, characters = receipt.get("offset", 0), receipt.get("characters")
        if (not isinstance(offset, int) or offset < 0
                or not isinstance(characters, int) or characters <= 0):
            return {"error": "委派证据的读取范围无效，请重新读取后再委派"}
        try:
            loaded = resources.items[ref][1]()
            if not isinstance(loaded, str):
                raise TypeError("evidence resource is not text")
            content = redact(loaded, secrets)
        except Exception:
            return {"error": "委派证据当前不可读取，请重新读取后再委派"}
        content_hash = digest(content)
        expected_hash = receipt.get("content_sha256")
        if expected_hash:
            valid_read = content_hash == expected_hash
        else:
            # Older receipts may only carry the hash of the exact fragment read.
            fragment = content[offset:offset + characters]
            valid_read = bool(receipt.get("sha256")) and digest(fragment) == receipt["sha256"]
        if not valid_read:
            return {"error": "委派证据版本已变化或读取记录无法核验，请重新读取后再委派"}
        excerpt_length = min(characters, per_ref_limit, remaining)
        excerpt = content[offset:offset + excerpt_length]
        if not excerpt:
            return {"error": "委派证据读取范围为空，请重新读取后再委派"}
        item = {"ref": ref, "sha256": content_hash}
        audit_evidence.append(item)
        prompt_evidence.append({**item, "excerpt": excerpt})
        remaining -= len(excerpt)
    advice = handoff(
        runner, owner, ON_DEMAND_DELEGATE, version,
        {"question": question, "evidence": audit_evidence, "role": role},
        "主智能体按需委派只读专家核查限定问题；建议由主智能体核实后继续。",
        during_tool=True, fingerprint=fingerprint,
    )
    if not advice:
        return {"error": "相同证据的委派正在进行或已完成，未重复发起"}
    definition = {
        **expert, "id": "delegate_" + fingerprint[:24], "kind": "report",
        "title": "按需委派 · " + expert["role"], "mode": "single", "depends_on": [],
    }
    created = runner.new_node(definition, state.get("round", 1))
    decision = runner.store.get(owner["id"])["data"]["coordination_decisions"][fingerprint]
    runner.store.patch(created["id"], {
        "status": "running", "attempt": 1, "started_at": now(),
        "delegated_by": owner["id"], "delegation_fingerprint": fingerprint,
        "delegation_batch_id": batch_id,
        "delegation_batch_index": batch_index,
        "delegation_batch_size": batch_size,
        "coordination_source": decision,
    })
    runner.event(
        "orchestration.delegate_started",
        "开始调用只读专家：" + expert["role"], owner["id"],
        expert_id=created["id"], expert_role=role,
        expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
        version=version, batch_id=batch_id, batch_index=batch_index,
        batch_size=batch_size,
    )
    record = runner.store.get(created["id"])
    system = (
        "你是只读专家，只能提出建议，不能提交或修改文件。职责为 " + expert["role"]
        + "。你可以用 read、find、search 只读查看本运行资料和主智能体当前草稿文件，"
        "需要核对原文时自行读取；不要请求编辑草稿、提交文件或运行命令。"
        "消息内已内联主智能体读取过的证据摘录，可作为起点。"
        "最终只返回一个 JSON 对象 {\"summary\":\"建议和依据\"}（可选 todos），"
        "不要在最终 JSON 中附带工具请求，也不要输出工具调用标签。"
    )
    prior = []
    for node in runner.records():
        data = node["data"]
        if (node["id"] != record["id"] and data.get("status") == "completed"
                and isinstance(data.get("summary"), str)
                and data.get("definition", {}).get("agent_id") == expert["agent_id"]):
            prior.append(data["summary"][:600])
    prompt = (
        "依据以下已授权证据回答限定问题，保留原权限、预算和验收契约。"
        "证据摘录已附在下方；需要完整文件或更多上下文时，可用 read、find、search 只读读取本运行资料"
        "（含主智能体当前草稿）。"
        '最终只返回一个 JSON 对象 {"summary":"建议和依据"}（若核查包含 2 个以上独立步骤，可附加 '
        '"todos":[{"content":"可验证的子任务","status":"pending|in_progress|completed"}]，最多一项 in_progress；'
        '简单核查 todos 返回空数组或省略），最终 JSON 中不要包含工具请求。\n'
        + json.dumps({"question": question, "evidence": prompt_evidence}, ensure_ascii=False)
    )
    if prior:
        # Reuse this expert's earlier conclusions as context so it does not
        # start from scratch; history is context only and must be re-verified.
        prompt += ("\n同一专家此前的结论（历史上下文，须以当前证据重新核实，"
                   "不得当作本次问题的答案）："
                   + json.dumps(prior[-3:], ensure_ascii=False))
    try:
        reason = ""
        try:
            value = await runner.model(record, system, prompt, opinion_only=True)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            from .providers import ModelOutputError
            if not isinstance(error, ModelOutputError):
                raise
            value = None
            reason = "未能通过平台解析（" + str(error)[:200] + "）"
        summary = value.get("summary") if isinstance(value, dict) else None
        if not isinstance(summary, str) or not summary.strip():
            # A recoverable format error stays inside this expert node: the
            # same session keeps its context, so one corrective request is
            # cheaper and more coherent than asking the owner to redelegate.
            runner.event(
                "orchestration.delegate_retry",
                "只读专家输出格式未通过，平台在同一上下文内请求一次纠正",
                owner["id"], expert_id=record["id"], expert_role=role,
                expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
                status="retrying",
            )
            correction = (
                "上次输出" + (reason or "没有提供有效结论")
                + "。请只返回一个 JSON 对象 {\"summary\":\"建议和依据\"}（todos 可省略），"
                "不要包含其他字段、工具请求或任何额外文字。"
            )
            # Record the correction as a user turn so the expert session does
            # not replay the rejected assistant response as a pending reply.
            NodeSession(
                runner.store, record, runner.providers.secrets()
            ).append(
                "user", "平台格式校验未通过：" + correction,
                kind="validation_error",
            )
            value = await runner.model(
                record, system, prompt + "\n" + correction,
                opinion_only=True,
            )
            summary = value.get("summary") if isinstance(value, dict) else None
        if not isinstance(summary, str) or not summary.strip():
            raise DomainError("只读专家缺少结论")
    except asyncio.CancelledError:
        runner.store.patch(record["id"], {
            "status": "interrupted", "error": "主节点或运行取消了该委派", "ended_at": now(),
        })
        _record_delegate_outcome(runner, owner["id"], fingerprint, "interrupted")
        runner.event(
            "orchestration.delegate_cancelled", "只读专家调用被取消", owner["id"],
            expert_id=record["id"], expert_role=role,
            expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
            version=version, batch_id=batch_id, batch_index=batch_index,
            batch_size=batch_size, status="cancelled",
        )
        raise
    except Exception as error:
        unknown = getattr(error, "category", None) == "provider_outcome_unknown"
        failure_class = _failure_class(error)
        recovery_limit = RECOVERY_LIMITS[failure_class]
        message = redact(str(error), runner.providers.secrets())[:800]
        recoverable = _recoverable(error, failure_class)
        node_status = "interrupted" if unknown else "failed"
        outcome_status = "unknown" if unknown else "failed"
        runner.store.patch(record["id"], {
            "status": node_status,
            "error": "专家调用结果未知，未自动重放" if unknown else message,
            "ended_at": now(),
            "delegation_failure_class": failure_class,
            "delegation_recovery_limit": recovery_limit,
            "delegation_recoverable": recoverable,
        })
        _record_delegate_outcome(runner, owner["id"], fingerprint, outcome_status)
        runner.event(
            "orchestration.delegate_failed",
            "只读专家结果未知" if unknown else "只读专家调用失败",
            owner["id"], expert_id=record["id"], expert_role=role,
            expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
            version=version, batch_id=batch_id, batch_index=batch_index,
            batch_size=batch_size, status="unknown" if unknown else "failed",
            failure_class=failure_class,
            recoverable=recoverable,
        )
        result = {
            "status": "unknown" if unknown else "failed",
            "error": "只读专家调用结果未知；未自动重放。请核对本节点建议并自行决定如何继续。"
                    if unknown else message or "只读专家调用失败",
            "expert": role, "expert_id": record["id"], "fingerprint": fingerprint,
            "recoverable": recoverable,
        }
        if recoverable:
            result["recovery"] = {
                "expert_id": record["id"], "failure_class": failure_class,
                "limit": recovery_limit, "used": 0,
            }
            result["note"] = (
                "该专家已读取本会话证据，可调用 {\"delegate\":{\"recover\":\""
                + record["id"] + "\"}} 恢复同一节点与会话（"
                + FAILURE_LABELS[failure_class] + "，最多 "
                + str(recovery_limit) + " 次）。"
                + ("上次结果未知，恢复可能产生重复计费。" if unknown
                   else "也可调整问题后重新委派。")
            )
        else:
            result["note"] = EXHAUSTED_EXPERT + "。"
        return result
    runner.store.patch(record["id"], {
        "status": "completed", "summary": summary, "ended_at": now(),
    })
    _record_delegate_outcome(runner, owner["id"], fingerprint, "completed")
    feedback = "按需委派只读专家建议（须由主智能体核实）：" + summary
    if state.get("session_id"):
        NodeSession(runner.store, owner, runner.providers.secrets()).append(
            "user", feedback, key="delegate:" + fingerprint, kind="validation_error",
        )
    runner.event(
        "orchestration.delegated", feedback, owner["id"],
        expert_id=record["id"], expert_role=role,
        expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
        version=version, batch_id=batch_id, batch_index=batch_index,
        batch_size=batch_size, status="completed",
    )
    return {"summary": summary, "expert": role, "expert_id": record["id"],
            "fingerprint": fingerprint, "note": "只读建议，须由你核实后再按原契约提交"}


async def recover(runner, owner, expert_id):
    """Re-run one failed read-only expert in its existing node and session.

    The main agent decides when the expert's already-read context is worth
    keeping. Only known failure/unknown results can be recovered, at most once
    per expert; unknown outcomes are audited as possibly billed twice.
    """
    if not isinstance(expert_id, str) or not expert_id.strip():
        return {"error": "恢复请求须提供失败结果中的 expert_id"}
    node = next((item for item in runner.records() if item["id"] == expert_id), None)
    if not node or node["data"].get("delegated_by") != owner["id"]:
        return {"error": "只能恢复本节点发起的只读专家"}
    data = node["data"]
    fingerprint = data.get("delegation_fingerprint")
    if not isinstance(fingerprint, str):
        return {"error": "该节点不是按需委派的只读专家"}
    failure_class = data.get("delegation_failure_class") or "other"
    recovery_limit = int(
        data.get("delegation_recovery_limit")
        or RECOVERY_LIMITS.get(failure_class, 1)
    )
    recovered_count = int(data.get("delegation_recoveries") or 0)
    if data.get("delegation_recoverable") is False:
        return {"error": EXHAUSTED_EXPERT}
    if recovered_count >= recovery_limit:
        return {"error": "该专家按「" + FAILURE_LABELS.get(failure_class, "错误")
                         + "」最多恢复 " + str(recovery_limit)
                         + " 次，已用完；如需继续，请调整问题或追加预算后重新委派"}
    if data.get("status") not in {"failed", "interrupted"}:
        return {"error": "只有失败或中断的只读专家可以恢复"}
    state = runner.store.get(owner["id"])["data"]
    decisions = state.get("coordination_decisions", {})
    decision = decisions.get(fingerprint)
    if not isinstance(decision, dict) or decision.get("result") not in {"failed", "unknown"}:
        return {"error": "该专家当前不是可恢复的失败或未知结果"}
    evidence = decision.get("evidence")
    role = evidence.get("role") if isinstance(evidence, dict) else None
    expert = (runner.data().get("graph", {}).get("on_demand") or {}).get("experts", {}).get(
        role if isinstance(role, str) else ""
    )
    if not isinstance(expert, dict):
        return {"error": "该专家角色已不在确认拓扑中"}
    previous_status = data.get("status")
    previous_error = redact(str(data.get("error") or ""), runner.providers.secrets())[:300]
    runner.store.patch(node["id"], {
        "status": "running",
        "attempt": int(data.get("attempt") or 1) + 1,
        "started_at": now(),
        "ended_at": None,
        "error": None,
        "delegation_recoveries": int(data.get("delegation_recoveries") or 0) + 1,
    })
    decisions[fingerprint] = {**decision, "result": "pending"}
    runner.store.patch(owner["id"], {"coordination_decisions": decisions})
    runner.event(
        "orchestration.delegate_retry",
        "主智能体请求恢复同一专家节点与会话"
        + ("（上次结果未知，可能重复计费）" if previous_status == "interrupted" else ""),
        owner["id"], expert_id=node["id"], expert_role=role,
        expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
        version=decision.get("version"), status="recovering",
        previous_status=previous_status,
    )
    record = runner.store.get(node["id"])
    system = (
        "你是只读专家，只能提出建议，不能提交或修改文件。职责为 " + expert["role"]
        + "。你可以用 read、find、search 只读查看本运行资料和主智能体当前草稿文件，"
        "需要核对原文时自行读取；不要请求编辑草稿、提交文件或运行命令。"
        "证据摘录已内联在上文。"
        "最终只返回一个 JSON 对象 {\"summary\":\"建议和依据\"}（可选 todos），"
        "不要在最终 JSON 中附带工具请求，也不要输出工具调用标签。"
    )
    note = (
        "平台按主智能体的请求恢复上一次未完成的调用；请沿用本会话中已经读取的证据和上文，"
        "如仍缺原文可用 read、find、search 只读核对，不必重复已有内容；"
        "只返回一个 JSON 对象 {\"summary\":\"建议和依据\"}（可选 todos 子任务清单），最终 JSON 中不要包含工具请求。"
    )
    if previous_error:
        note += " 上次失败原因：" + previous_error
    try:
        value = await runner.model(record, system, note, opinion_only=True)
        summary = value.get("summary") if isinstance(value, dict) else None
        if not isinstance(summary, str) or not summary.strip():
            raise DomainError("只读专家缺少结论")
    except asyncio.CancelledError:
        runner.store.patch(record["id"], {
            "status": "interrupted", "error": "主节点或运行取消了该委派", "ended_at": now(),
        })
        _record_delegate_outcome(runner, owner["id"], fingerprint, "interrupted")
        runner.event(
            "orchestration.delegate_cancelled", "只读专家恢复被取消", owner["id"],
            expert_id=record["id"], expert_role=role,
            expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
            version=decision.get("version"), status="cancelled",
        )
        raise
    except Exception as error:
        unknown = getattr(error, "category", None) == "provider_outcome_unknown"
        failure_class = _failure_class(error)
        recovery_limit = RECOVERY_LIMITS[failure_class]
        message = redact(str(error), runner.providers.secrets())[:800]
        recoverable = _recoverable(error, failure_class)
        node_status = "interrupted" if unknown else "failed"
        outcome_status = "unknown" if unknown else "failed"
        runner.store.patch(record["id"], {
            "status": node_status,
            "error": "专家调用结果未知，未自动重放" if unknown else message,
            "ended_at": now(),
            "delegation_failure_class": failure_class,
            "delegation_recovery_limit": recovery_limit,
            "delegation_recoverable": recoverable,
        })
        _record_delegate_outcome(runner, owner["id"], fingerprint, outcome_status)
        runner.event(
            "orchestration.delegate_failed",
            "只读专家恢复结果未知" if unknown else "只读专家恢复失败",
            owner["id"], expert_id=record["id"], expert_role=role,
            expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
            version=decision.get("version"), status=outcome_status, recovered=True,
            failure_class=failure_class,
            recoverable=recoverable,
        )
        result = {
            "status": outcome_status,
            "error": "只读专家恢复结果未知；未自动重放。" if unknown
                    else message or "只读专家恢复失败",
            "expert": role, "expert_id": record["id"], "fingerprint": fingerprint,
            "recovered": True,
            "recoverable": recoverable,
        }
        if recoverable:
            result["recovery"] = {
                "expert_id": record["id"], "failure_class": failure_class,
                "limit": recovery_limit,
                "used": int(record["data"].get("delegation_recoveries") or 0),
            }
            result["note"] = (
                "该专家按「" + FAILURE_LABELS[failure_class] + "」最多恢复 "
                + str(recovery_limit) + " 次；可继续恢复或调整问题重新委派。"
            )
        else:
            result["note"] = EXHAUSTED_EXPERT + "。"
        return result
    runner.store.patch(record["id"], {
        "status": "completed", "summary": summary, "ended_at": now(),
    })
    _record_delegate_outcome(runner, owner["id"], fingerprint, "completed")
    feedback = "按需委派只读专家建议（恢复同一会话，须由主智能体核实）：" + summary
    if state.get("session_id"):
        NodeSession(runner.store, owner, runner.providers.secrets()).append(
            "user", feedback, key="delegate:" + fingerprint + ":recover",
            kind="validation_error",
        )
    runner.event(
        "orchestration.delegated", feedback, owner["id"],
        expert_id=record["id"], expert_role=role,
        expert_agent_id=expert["agent_id"], fingerprint=fingerprint,
        version=decision.get("version"), status="completed", recovered=True,
    )
    return {
        "summary": summary, "expert": role, "expert_id": record["id"],
        "fingerprint": fingerprint, "recovered": True,
        "note": "只读建议（恢复自同一专家会话），须由你核实后再按原契约提交",
    }


async def delegate_many(runner, owner, request):
    """Run a requested batch concurrently and join before returning to the owner.

    A single request keeps the legacy result shape. A batch is explicit, bounded,
    and ordered in its returned results. Cancelling the owner cancels all experts;
    ordinary/unknown expert failures are returned as statuses and are never replayed.
    """
    if isinstance(request, dict) and set(request) == {"requests"}:
        requests = request["requests"]
        if not isinstance(requests, list) or not 1 <= len(requests) <= 6:
            return {"error": "并行委派批次须包含 1–6 个独立请求"}
        encoded = [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in requests]
        if len(encoded) != len(set(encoded)):
            return {"error": "并行委派批次中不能重复提交相同请求"}
    else:
        requests = [request]
    batch_id = uid()
    batch_size = len(requests)
    tasks = [
        asyncio.create_task(delegate(
            runner, owner, item, batch_id=batch_id,
            batch_index=index, batch_size=batch_size,
        ))
        for index, item in enumerate(requests, 1)
    ]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    normalized = []
    for result in results:
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            message = redact(str(result), runner.providers.secrets())[:800]
            normalized.append({"status": "failed", "error": message or "只读专家调用失败"})
        else:
            normalized.append(result)
    if len(requests) == 1 and not (isinstance(request, dict) and set(request) == {"requests"}):
        return normalized[0]
    return {
        "status": "joined",
        "results": normalized,
        "completed": sum(1 for result in normalized if result.get("summary")),
        "failed": sum(1 for result in normalized if result.get("status") in {"failed", "unknown"} or result.get("error")),
        "note": "本批委派已全部返回；请结合各项 status 与建议继续。本批失败/未知调用未自动重放。",
    }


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
        value = await runner.model(
            record,
            "你是只读专家，只能提出建议，不能提交或修改文件。职责为 " + expert["role"]
            + "。你可以用 read、find、search 只读查看本运行资料和当前草稿，需要核对原文时自行读取；"
            "不要请求编辑草稿、提交文件或运行命令。证据摘录已内联在下一条消息中。"
            "最终只返回一个 JSON 对象 {\"summary\":\"建议和依据\"}（可选 todos），"
            "不要在最终 JSON 中附带工具请求，也不要输出工具调用标签。",
            "依据以下运行证据给原负责人一项可检验建议。保留原权限、预算和提交契约。"
            "证据摘录已附在下方；需要更多上下文时可用 read、find、search 只读读取本运行资料。"
            '只返回一个 JSON 对象 {"summary":"建议和依据"}（核查步骤较多时可附加 todos 子任务清单，格式同上），'
            '最终 JSON 中不要包含工具请求。\n'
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


def handoff(runner, record, trigger, version, evidence, condition, *, during_tool=False,
            fingerprint=None):
    owner = runner.store.get(record["id"])
    state = owner["data"]
    if not during_tool and (
        state.get("pending_tool_step") or state.get("interrupted_tool_step")
    ):
        return None
    run = runner.data()
    if fingerprint is None:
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


def close_stale(runner, reason="运行已交付，早期失败轮次遗留的只读专家节点不再执行"):
    """A finished run must not leave an unstarted read-only expert pending.

    Only consult/delegate nodes are closed; the task topology and its verdicts
    stay as they are, so acceptance and archive evidence remain untouched.
    """
    closed = []
    for record in runner.records():
        state = record["data"]
        stage = str(state.get("stage_id", ""))
        if not (stage.startswith("consult_") or stage.startswith("delegate_")):
            continue
        if state.get("status") not in {"pending", "running"}:
            continue
        runner.store.patch(record["id"], {
            "status": "interrupted",
            "error": reason,
            "ended_at": now(),
        })
        closed.append(record["id"])
    if closed:
        runner.event(
            "coordination.stale_closed",
            "交付后关闭未启动的只读专家节点：" + "、".join(closed),
        )
    return closed


def _record_delegate_outcome(runner, owner_id, fingerprint, result):
    """Persist terminal delegate state so repeated fingerprints stay truthful."""
    owner = runner.store.get(owner_id)
    decisions = dict(owner["data"].get("coordination_decisions", {}))
    decision = decisions.get(fingerprint)
    if decision is None:
        return
    decisions[fingerprint] = {**decision, "result": result}
    runner.store.patch(owner_id, {"coordination_decisions": decisions})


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
