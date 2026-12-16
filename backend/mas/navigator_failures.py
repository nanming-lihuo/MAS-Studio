"""Typed, read-only facts for a manually requested Navigator diagnosis."""
import re

BLOCKED = {"failed", "interrupted", "waiting_provider", "environment_required", "budget_exhausted", "cancelled"}
CHECKS = {"short", "regression", "syntax"}
PROTOCOLS = {"chat", "responses", "anthropic", "gemini"}
FORMATS = {"json_object", "json_schema"}
CALL_STATES = {"failed", "interrupted", "completed", "running"}
PHASE_KINDS = {"implementation", "tests", "review", "artifact_review", "document", "report", "requirements", "planning"}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _enum(value, options):
    return value if isinstance(value, str) and value in options else None


def _id(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.-]{1,96}", value, flags=re.ASCII):
        return value
    return None


def _hash(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _receipts(data, node_id):
    checkpoint = _dict(data.get("draft_checkpoint"))
    guard = _dict(data.get("interrupted_edit_guard"))
    revision = _count(checkpoint.get("revision"))
    receipts = {}
    for kind in ("edit", "check"):
        r = _dict(checkpoint.get(f"last_{kind}_receipt"))
        if not r:
            receipts[kind] = {"state": "absent"}
            continue
        digest = _hash(r.get("draft_sha256"))
        receipt_revision = _count(r.get("revision"))
        matching_scope = r.get("node_id") == node_id and digest and receipt_revision == revision
        result = {"state": "matches_saved_revision" if matching_scope else "unverified_scope",
                  "revision": receipt_revision, "draft_sha256": digest}
        if kind == "edit":
            paths = r.get("changed_paths")
            if isinstance(paths, list):
                result["changed_path_count"] = len(paths)
        else:
            workspace = _hash(r.get("workspace_sha256"))
            result.update(
                check=_enum(r.get("check"), CHECKS), workspace_sha256=workspace,
                passed=r["passed"] if type(r.get("passed")) is bool else None,
            )
            if not workspace or not result["check"] or result["passed"] is None:
                result["state"] = "unverified_scope"
        receipts[kind] = result
    edit, check = receipts["edit"], receipts["check"]
    if (edit["state"] == check["state"] == "matches_saved_revision"
            and edit["draft_sha256"] != check["draft_sha256"]):
        check["state"] = "does_not_match_edit_hash"
    guard_revision = _count(guard.get("revision"))
    guard_hash = _hash(guard.get("files_hash"))
    if revision is not None and revision == guard_revision and guard_hash:
        for r in receipts.values():
            if r["state"] == "matches_saved_revision" and r["draft_sha256"] != guard_hash:
                r["state"] = "does_not_match_guard_baseline_hash"
    return {
        "saved_revision": revision,
        "guard_active": bool(guard),
        "guard_baseline_revision": guard_revision,
        "guard_baseline_sha256": guard_hash,
        "edit_receipt": edit,
        "check_receipt": check,
    }


def _read_call(db, project_id, run_id, node, attempt, guard_call):
    # Project, run, and node are checked together. Select metadata only, never prompt/output.
    rows = db.execute(
        """SELECT id, json_extract(data,'$.node_attempt'), json_extract(data,'$.status'),
                  json_extract(data,'$.protocol'), json_extract(data,'$.native_output_mode'),
                  json_extract(data,'$.error_category')
           FROM objects WHERE kind='call' AND parent_id=? AND project_id=?
             AND json_extract(data,'$.node_id')=?
             AND (json_extract(data,'$.node_attempt')=? OR id=?)
           ORDER BY created_at DESC LIMIT 12""",
        (run_id, project_id, node, attempt, guard_call),
    ).fetchall()
    return rows


def _stored_phase_map(db, run, node, eligible_calls):
    # A format retry may not carry a call ID. Associate the generated guidance only
    # with the immediately preceding invalid_response for an eligible call. Select
    # fixed markers, not original tool arguments or raw call text.
    if not eligible_calls:
        return {}
    events = db.execute(
        """SELECT json_extract(data,'$.kind'), json_extract(data,'$.call_id'),
             CASE WHEN json_extract(data,'$.kind')='format_retry'
                    AND json_extract(data,'$.role')='user'
                    AND substr(json_extract(data,'$.content'),1,length(?))=?
                  THEN CASE
                    WHEN instr(json_extract(data,'$.content'),?)>0 THEN 'short'
                    WHEN instr(json_extract(data,'$.content'),?)>0 THEN 'regression'
                    WHEN instr(json_extract(data,'$.content'),'Format example (draft edit:')>0 THEN 'edit'
                  END
             END
           FROM events WHERE run_id=? AND node_id=? AND type='node.session_message'
             AND json_extract(data,'$.kind') IN ('invalid_response','format_retry','response')
           ORDER BY seq DESC LIMIT 72""",
        ("\u5e73\u53f0\u4ea4\u4ed8\u6821\u9a8c\u5931\u8d25\uff1a", "\u5e73\u53f0\u4ea4\u4ed8\u6821\u9a8c\u5931\u8d25\uff1a",
         "\u77ed\u6d4b\u8bf7\u6c42\u672a\u6267\u884c\u3002", "\u56de\u5f52\u6807\u7b7e\u672a\u6267\u884c\u3002", run, node)
    ).fetchall()
    phases = {}
    previous = None
    for kind, call_id, phase in reversed(events):
        if kind == "invalid_response":
            previous = call_id if call_id in eligible_calls else None
            if previous:
                phases[previous] = None
        elif kind == "format_retry" and previous:
            phases[previous] = phase
            previous = None
        elif kind == "response":
            previous = None
    return phases


def _remaining(run_data):
    limits = _dict(run_data.get("budget"))
    result = {}
    for name, limit_key, used_key in (
        ("model_calls", "max_calls", "calls_reserved"),
        ("accounted_tokens", "max_tokens", "tokens_charged"),
    ):
        limit, used = _count(limits.get(limit_key)), _count(run_data.get(used_key))
        if limit is not None and used is not None:
            result[name] = max(0, limit - used)
    return result


def failure_context(store, project_id, run, nodes, selected_node=None):
    """Do not load files and never expose arbitrary stored event or error text."""
    if run.get("project_id") != project_id:
        return None
    run_id, run_data = run["id"], run["data"]
    verified_nodes = [n for n in nodes if n.get("project_id") == project_id and n.get("parent_id") == run_id]
    if selected_node and not any(n["id"] == selected_node for n in verified_nodes):
        return None
    blocked = [n for n in verified_nodes if n["data"].get("status") in BLOCKED
               or n["data"].get("interrupted_edit_guard")
               or n["data"].get("interrupted_tool_step")
               or (n["data"].get("status") == "needs_input" and n["data"].get("pending_tool_step"))]
    if not blocked and run_data.get("status") not in BLOCKED:
        return None
    failures = []
    ordered = sorted(reversed(blocked), key=lambda n: n["id"] != selected_node)
    with store.connect() as db:
        for node in ordered[:6]:
            d, ident = node["data"], node["id"]
            attempt = _count(d.get("attempt"))
            guard = _dict(d.get("interrupted_edit_guard"))
            trigger = _id(guard.get("trigger_call_id"))
            calls = _read_call(db, project_id, run_id, ident, attempt, trigger)
            phases = _stored_phase_map(db, run_id, ident, {row[0] for row in calls})
            trigger_matches = next((row for row in calls if row[0] == trigger), None)
            invalid = next((row for row in calls if row[0] in phases
                            and attempt is not None and row[1] == attempt), None)
            fault_call = invalid or trigger_matches or (calls[0] if calls else None)
            fault_id = fault_call[0] if fault_call else None
            phase = phases.get(fault_id)
            actual_category = _enum(fault_call[5], {"unknown_outcome", "provider_outcome_unknown", "unsupported_reasoning", "structured_output_unsupported"}) if fault_call else None
            uncertain = bool(d.get("pending_tool_step") or d.get("interrupted_tool_step"))
            if uncertain:
                category, recommendation = ("unsettled_tool",
                    "Verify the recorded tool outcome before considering any retry. Do not assume it ran or replay it.")
            elif actual_category in {"unknown_outcome", "provider_outcome_unknown"}:
                category, recommendation = ("provider_outcome_unknown",
                    "Reconcile the original provider outcome first; do not immediately resend an uncertain paid request.")
            elif phase in CHECKS:
                category, recommendation = ("rejected_check_format",
                    "A check request was rejected before execution. Verify the original authorized check and prerequisites, then suggest only that check, not a draft edit.")
            elif phase == "edit":
                category, recommendation = ("rejected_edit_format",
                    "The platform recorded a rejected edit shape, not a saved edit. Verify actual intended content and the current draft before suggesting a corrected submission; do not invent an edit.")
            elif guard or fault_id in phases:
                category, recommendation = ("ambiguous_output",
                    "The rejected operation is not established. Preserve the draft and compare existing receipts; ask for the missing intent/evidence or stop. Do not invent an edit or assume checks passed.")
            else:
                category = actual_category or _enum(d.get("status"), BLOCKED) or "unclassified"
                recommendation = "Explain this recorded status and check the missing prerequisite in the UI before considering a restart. The cause is not established by the available receipt."
            failures.append({
                "node_id": _id(ident), "stage": _id(d.get("stage_id")),
                "phase_kind": _enum(_dict(d.get("definition")).get("kind"), PHASE_KINDS),
                "node_attempt": attempt, "status": _enum(d.get("status"), BLOCKED | {"needs_input"}),
                "category": category, "recorded_rejected_phase": phase,
                "draft": _receipts(d, ident),
                "call": ({
                    "id": _id(fault_id), "node_attempt": _count(fault_call[1]),
                    "status": _enum(fault_call[2], CALL_STATES), "protocol": _enum(fault_call[3], PROTOCOLS),
                    "native_output_mode": _enum(fault_call[4], FORMATS),
                } if fault_call else None),
                "observed_unsettled_tool": uncertain, "guidance": recommendation,
            })
    return {
        "run_id": _id(run_id), "selected_node_id": _id(selected_node),
        "status": _enum(run_data.get("status"), BLOCKED | {"needs_input"}),
        "remaining_limits": _remaining(run_data), "failures": failures,
        "omitted_failure_count": max(0, len(blocked) - len(failures)),
        "receipt_limit": "A recorded check applies only to its own revision and workspace hash. A prior pass is not proof of a new edit or another check. Missing receipts are unknown, not evidence of success.",
    }

def recovery_card(store, project, run, nodes, diagnostic=None):
    """Deterministic presentation only; cannot mutate a run or make a model call."""
    project_id, run_id = project["id"], run["id"]
    project_data, data = project["data"], run["data"]
    if run.get("project_id") != project_id:
        return None
    scoped = [n for n in nodes if n.get("project_id") == project_id and n.get("parent_id") == run_id]
    if diagnostic is None:
        diagnostic = failure_context(store, project_id, run, scoped)
    failures = (diagnostic or {}).get("failures", [])
    categories = {f["category"] for f in failures}
    all_nodes = [n["data"] for n in scoped]
    with store.connect() as db:
        live = db.execute("SELECT 1 FROM jobs WHERE run_id=? AND state IN ('queued','running')", (run_id,)).fetchone()
        other_live = db.execute(
            """SELECT 1 FROM objects WHERE kind='run' AND project_id=?
               AND json_extract(data,'$.status') IN ('queued','running','paused') LIMIT 1""",
            (project_id,),
        ).fetchone()
    status = data.get("status")
    active = bool(live or other_live or status in {"queued", "running", "paused"})
    archived = bool(data.get("archived_at") or project_data.get("deleted") or project_data.get("archived_at"))
    unsettled = any(n.get("pending_tool_step") or n.get("interrupted_tool_step") for n in all_nodes)
    ambiguous = any(n.get("interrupted_edit_guard") for n in all_nodes) or "ambiguous_output" in categories
    pending_choice = any(n.get("status") == "needs_input" and _dict(n.get("decision_request")).get("id") for n in all_nodes)
    remaining = _remaining(data)
    finite = remaining.get("model_calls", 0) > 0 and remaining.get("accounted_tokens", 0) > 0
    eligible_node = any(n.get("status") in {"failed", "interrupted"} and not n.get("member_of")
                        and not _dict(n.get("definition")).get("read_only_expert")
                        for n in all_nodes)
    blocked, next_step = (
        "\u8fd0\u884c\u5df2\u505c\u6b62\uff0c\u539f\u6709\u9650\u989d\u4ecd\u6709\u4f59\u989d\u3002",
        "\u6253\u5f00\u6062\u590d\u786e\u8ba4\u6846\uff0c\u6838\u5bf9\u539f\u4efb\u52a1\u548c\u9650\u989d\u540e\u518d\u51b3\u5b9a\u3002",
    )
    code = "ready"
    if archived:
        code, blocked, next_step = "archived", "\u8fd0\u884c\u6216\u9879\u76ee\u5df2\u5f52\u6863\u3002", "\u4fdd\u7559\u5386\u53f2\u8bb0\u5f55\uff0c\u4e0d\u6062\u590d\u5f53\u524d\u8fd0\u884c\u3002"
    elif active:
        code, blocked, next_step = "active", "\u5f53\u524d\u9879\u76ee\u5df2\u6709\u6d3b\u52a8\u8fd0\u884c\u3002", "\u7b49\u5f85\u505c\u6b62\u540e\u518d\u6838\u5bf9\u3002"
    elif unsettled or "provider_outcome_unknown" in categories:
        code, blocked, next_step = "unknown_outcome", "\u4e0a\u6b21\u5de5\u5177\u6216\u4f9b\u5e94\u5546\u8c03\u7528\u7684\u7ed3\u679c\u672a\u80fd\u786e\u8ba4\u3002", "\u5148\u6838\u5bf9\u8bb0\u5f55\uff0c\u4e0d\u91cd\u653e\u672a\u77e5\u64cd\u4f5c\u3002"
    elif ambiguous or "rejected_edit_format" in categories:
        code, blocked, next_step = "unknown_edit", "\u672a\u80fd\u786e\u8ba4\u88ab\u62d2\u7edd\u7684\u539f\u64cd\u4f5c\u6216\u7f16\u8f91\u5185\u5bb9\u3002", "\u4fdd\u7559\u539f\u8bb0\u5f55\u548c\u8349\u7a3f\uff0c\u4ece\u786e\u8ba4\u8fc7\u7684\u4efb\u52a1\u51c6\u5907\u65b0\u7248\u672c\uff0c\u4e0d\u731c\u6d4b\u539f\u64cd\u4f5c\u3002"
    elif not finite:
        code, blocked, next_step = "budget", "\u6ca1\u6709\u53ef\u6838\u5bf9\u7684\u8c03\u7528\u6b21\u6570\u548c Token \u5269\u4f59\u9650\u989d\u3002", "\u5148\u6838\u5bf9\u6216\u4e3a\u65b0\u8fd0\u884c\u786e\u8ba4\u6709\u9650\u9650\u989d\uff0c\u4e0d\u4f7f\u7528\u4e0d\u9650\u989d\u7684\u6062\u590d\u3002"
    elif status not in {"failed", "interrupted"} or not eligible_node or pending_choice or data.get("delivery_supplement"):
        code, blocked, next_step = "not_resumable", "\u5f53\u524d\u72b6\u6001\u4e0d\u9002\u5408\u76f4\u63a5\u6062\u590d\u3002", "\u5148\u67e5\u770b\u8fd0\u884c\u8bb0\u5f55\u548c\u539f\u4efb\u52a1\u3002"
    options = []
    if code == "ready":
        options.append("resume_preview")
    elif not (active or archived):
        if code == "budget" or not finite:
            options.append("budget_preview")
        if code in {"unknown_edit", "budget", "not_resumable"}:
            options.append("revision_preview" if project_data.get("current_version") else "task_review")
            if project_data.get("current_version"):
                options.append("versions_review")
            next_step += " \u65b0\u8fd0\u884c\u524d\u8bf7\u5355\u72ec\u786e\u8ba4\u6709\u9650\u7684\u8c03\u7528\u6b21\u6570\u548c Token \u9650\u989d\u3002"
    if not (active or archived) and status in BLOCKED | {"needs_input"}:
        options.append("reanalysis_preview")
    return {
        "project_id": project_id, "run_id": run_id, "state": code,
        "blocker": blocked, "next_step": next_step, "options": options,
    }



def reanalysis_preview(store, project, run, nodes, expected_run_version=None):
    """Prepare a read-only advisory; it is neither a resume nor a new run."""
    from pathlib import Path

    from .config import DomainError
    from .files import root_for, workspace_hash

    project_id, run_id = project["id"], run["id"]
    if run.get("project_id") != project_id:
        raise DomainError("此运行不属于选中的项目。", 404)
    if expected_run_version is not None and expected_run_version != run["version"]:
        raise DomainError("运行状态已变化，请刷新后重新分析。", 409)
    status = run["data"].get("status")
    if status not in BLOCKED | {"needs_input"}:
        raise DomainError("只可重新分析已停止或等待输入的运行。", 409)
    scoped = [n for n in nodes if n.get("project_id") == project_id and n.get("parent_id") == run_id]
    diagnostic = failure_context(store, project_id, run, scoped)
    card = recovery_card(store, project, run, scoped, diagnostic=diagnostic)
    if card["state"] in {"archived", "active"}:
        raise DomainError("当前项目或运行不可重新分析，请刷新检查状态。", 409)
    failures = (diagnostic or {}).get("failures", [])
    last = failures[0] if failures else {}
    snapshot = {"state": "not_verified", "revision": None, "sha256": None}
    identifier = _id(project["data"].get("current_version"))
    if identifier:
        try:
            version = store.get(identifier, "version")
            data = version["data"]
            expected = _hash(data.get("delivery_snapshot_sha256"))
            if version["project_id"] == project_id and expected and isinstance(data.get("path"), str):
                path = Path(data["path"]).resolve()
                if path.parent == root_for(project).resolve() / "versions" and path.is_dir():
                    if workspace_hash(path, verify=True) == expected:
                        snapshot = {"state": "verified_delivery", "revision": identifier, "sha256": expected}
        except (DomainError, OSError, ValueError, KeyError):
            pass
    versions = [(run_id, "run", run["version"]), (project_id, "project", project["version"])]
    if last.get("node_id"):
        versions.extend((n["id"], "node", n["version"]) for n in scoped if n["id"] == last["node_id"])
    if any(store.get(i, kind)["version"] != v for i, kind, v in versions):
        raise DomainError("运行或项目状态已变化，请刷新后重新分析。", 409)
    return {
        "run_id": run_id, "status": status, "run_version": run["version"],
        "blocked_reason_code": card["state"], "snapshot": snapshot,
        "remaining_limits": _remaining(run["data"]),
        "unknown_effects": card["state"] == "unknown_outcome",
        "phase_kind": last.get("phase_kind"), "node_id": last.get("node_id"),
        "receipts": last.get("draft"), "execution_allowed": False,
        "prepared_instruction": (
            f"请只读重新分析选中的运行 {run_id}。以我确认的任务目标和当前获准查看的文件为准，"
            "先核对当前版本及同一版本的检查回执。缺少目标、文件或回执时直接指出；不猜测上次未执行的操作，"
            "不重放未知工具、不修改草稿、不恢复运行。请只给出一个结论：证据不足；"
            "确有必要且在授权范围内的修改建议；或有可核对证据证明目标已满足。"
            "任何执行、预算与范围变更均需另行人工确认。"
        ),
    }
