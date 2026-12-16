"""Persistent workflow execution. The worker owns scheduling; the browser only issues commands."""

import asyncio
import copy
import json
import os
import re
import shutil
from pathlib import Path
from .node_draft import NodeDraft
from .execution_plan import overall_plan
from .round_expansion import engineering_round, planning_node
from .loops import LoopBudgetExceeded
from .dependency_records import DependencyIndex
from .node_session import NodeSession
from .run_config import config_for, delivery_gap, entry_program
from .tracked_temp import tracked_temporary

from . import execution_requirements as requirements
from .config import CallTokenBudgetExceeded, DomainError
from .files import (
    SCRATCH_DIR,
    root_for,
    copy_text,
    text_files,
    file_entries,
    file_bytes,
    materialize_workspace,
    archive_workspace,
    virtualize_workspace,
    write_batch,
    normalize_file_texts,
    validate_files,
    snapshot,
    diff_files,
    workspace_hash,
    candidate_version,
    safe_temporary,
)
from .graph import validate, inspect
from .providers import InvalidJsonEscape, ModelOutputError, Providers, ProviderFailure, OutputLimitReached, RepeatedOutput, image_context, json_output
from .prompts import BASE, DRAFT_EDITING, stage_instruction
from . import prompt_examples as examples
from .resume import instruction_for_node
from .security import safe_path, digest, redact
from .store import now, uid
from .executors import ExecutionLog, ExecutionUnavailable, LogLimitExceeded, execute
from . import (
    acceptance,
    candidate_delta,
    issue_ledger,
    read_handoff,
    feedback,
    artifact_reviews,
    artifact_loops,
    attachments,
    compaction,
    coordination,
    word_reports,
    database,
    delivery,
    delivery_references,
    document_evidence,
    execution_inputs,
    experiment_jobs,
    git_objects,
    paired_test_repair,
    pdf_pages,
    public_search,
    workspaces,
)
from .catalog import current_reviews, run_evidence, write_report_index
from .resources import Resources, ResourceLimitExceeded, VISUAL_SKILL_REF
from .tool_runtime import ToolRuntime, recover as recover_tool
from .skills import DOCUMENT_VISUAL_SKILL, catalog as skill_catalog, for_node

def test_result_infrastructure_failure(result):
    """A test process that died outside exit codes (0, 1) without output
    proves nothing about the tests — it names the environment, not them."""
    return (
        result.get("passed") is False
        and not (result.get("log") or "").strip()
        and any(c not in (0, 1) for c in result.get("exit_codes") or [])
    )


def tagged_test_result(result):
    """Store a test execution result with the environment-block marker.

    check_development_draft already tags that situation; without the same
    marker here the evidence page and summaries would call an
    environment-blocked run a test failure.
    """
    tagged = {k: v for k, v in result.items() if k != "log"}
    # An upstream caller may already know the process never started (a refused
    # spawn raises ExecutionUnavailable/OSError before any exit code exists), so
    # honour that explicit marker instead of re-deriving it from exit codes.
    if result.get("infrastructure_failure") is True or test_result_infrastructure_failure(result):
        tagged["infrastructure_failure"] = True
        tagged.setdefault(
            "error",
            "测试进程未能执行：进程以异常退出码结束且没有任何输出。"
            "这通常是执行环境问题，不能证明测试失败；不要据此修改源码。",
        )
    return tagged


def _rejected_regression_tag(text):
    # Classification only. Never extract arguments or execute a tagged request.
    return isinstance(text, str) and text.strip() == "<tool_call>regression</tool_call>"


def _rejected_short_check_tag(text):
    # Classify intent only. Never extract a target or dispatch a rejected response.
    return isinstance(text, str) and re.fullmatch(
        r"<tool_call>draft"
        r"<param_key>action</param_key><param_value>run</param_value>"
        r"<param_key>check</param_key><param_value>short</param_value>"
        r"(?:<param_key>target</param_key><param_value>[A-Za-z0-9_]+"
        r"(?:[.-][A-Za-z0-9_]+)*</param_value>)?"
        r"</tool_call>", text.strip(),
    ) is not None


def _parse_error_may_contain_edit(text):
    """Only dismiss edit ambiguity for a complete, isolated non-edit envelope.

    Incomplete objects, prose, multiple objects and tool tags may conceal an
    unexecuted request. A stray closing delimiter cannot introduce one.
    """
    if _rejected_regression_tag(text) or _rejected_short_check_tag(text):
        return False
    clean = text.strip()
    if clean and not re.search(r'[{}<>`]', clean):
        return False

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        value, end = json.JSONDecoder(object_pairs_hook=unique_object).raw_decode(clean)
    except (ValueError, RecursionError):
        return True
    if not isinstance(value, dict):
        return True
    suffix = clean[end:]
    readonly = {"read", "search", "find", "view_pdf", "web_search"}
    if not re.fullmatch(r"[\s}\]]+", suffix):
        # The strict node parser still rejects the whole response, so none of
        # this request is executed. But a complete, read-only JSON envelope
        # followed only by plain prose cannot conceal an unexecuted edit tool;
        # don't require an unrelated draft mutation when the model recovers.
        if (set(value) & readonly and set(value) <= readonly | {"index_offset"}
                and not re.search(r'[{}\[\]<>`]', suffix)):
            return False
        return True
    terminal = {"status", "summary", "files", "use_checkpoint", "handoff",
                "required_unread", "decision_request", "questions"}
    keys = set(value)
    return not (bool(keys & readonly) and keys <= readonly | {"index_offset"}
                or bool(keys & terminal) and keys <= terminal)


def _verified_regression_retry(store, record, guard, draft):
    """Recognize a historical false edit guard only after an actual regression retry."""
    trigger = guard.get("trigger_call_id")
    offset = guard.get("tool_steps")
    steps = record["data"].get("tool_steps", [])
    last = draft.status().get("last_check") or {}
    if (not trigger or type(offset) is not int or not 0 <= offset < len(steps)
            or draft.status()["revision"] != guard.get("revision")
            or digest(json.dumps(draft.files, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))) != guard.get("files_hash")
            or last.get("action") != "regression" or last.get("passed") is not True):
        return False
    retries = {step["id"] for step in steps[offset:] if step.get("id")
               and step.get("status") == "succeeded" and step.get("effects") == ["draft:run"]}
    if not retries:
        return False
    with store.connect() as db:
        call = db.execute(
            "SELECT data FROM objects WHERE id=? AND kind='call' AND parent_id=? AND project_id=?",
            (trigger, record["parent_id"], record["project_id"]),
        ).fetchone()
        if not call:
            return False
        data = json.loads(call["data"])
        if (data.get("node_id") != record["id"] or data.get("status") != "completed"
                or not _rejected_regression_tag(data.get("output"))):
            return False
        # Session rotation may copy a rejected response. Use the original event
        # and require a subsequent successful tool receipt for this same node.
        rows = db.execute(
            "SELECT type,data FROM events WHERE run_id=? AND node_id=? AND type IN "
            "('node.tool_result','call.failed','node.session_message') AND "
            "(type!='node.session_message' OR json_extract(data,'$.kind')='invalid_response') "
            "ORDER BY seq", (record["parent_id"], record["id"]),
        )
        rejected = retried = ambiguous = False
        for row in rows:
            event = json.loads(row["data"])
            if row["type"] == "node.tool_result":
                if event.get("status") == "succeeded" and "draft:edit" in event.get("effects", []):
                    rejected = retried = ambiguous = False
                elif rejected and event.get("id") in retries:
                    retried = True
            elif row["type"] == "node.session_message" and event.get("call_id") == trigger:
                rejected = True
            else:
                ambiguous = True
    return rejected and retried and not ambiguous


GUARD_REVIEW_OUTCOME = "no_pending_edit"


def _guard_review_confirms_no_pending_edit(guard, value):
    """Accept a guard release only when the model names the exact invalid call."""
    call_id = guard.get("trigger_call_id")
    review = value.get("guard_review")
    return (
        isinstance(review, dict)
        and isinstance(call_id, str)
        and bool(call_id)
        and review.get("call_id") == call_id
        and review.get("outcome") == GUARD_REVIEW_OUTCOME
    )


def _legacy_guard_has_only_readonly_parse_failures(store, record, guard):
    """Prove a legacy interruption guard came only from rejected read-only output."""
    session_id = record["data"].get("session_id")
    if not session_id:
        return False
    with store.connect() as db:
        rows = db.execute(
            "SELECT data FROM events WHERE run_id=? AND type='node.session_message' "
            "AND json_extract(data,'$.session_id')=? ORDER BY seq",
            (record["parent_id"], session_id),
        ).fetchall()
    messages = [json.loads(row["data"]) for row in rows]
    invalid = [message for message in messages
               if message.get("kind") == "invalid_response"]
    # New guards name their cause and must never be migrated by this legacy
    # repair (especially output-limit/repetition guards). Missing provenance
    # or any failed supplier call also leaves the safety guard intact.
    if "trigger_call_id" in guard:
        return False
    calls = store.list("call", parent_id=record["parent_id"], limit=10000)
    owned_calls = {call["id"]: call for call in calls
                   if call["data"].get("node_id") == record["id"]}
    if not owned_calls or any(call["data"].get("status") != "completed"
                              for call in owned_calls.values()):
        return False
    if not invalid or any(message.get("call_id") not in owned_calls for message in invalid):
        return False
    for message in invalid:
        output = owned_calls[message["call_id"]]["data"].get("output", "")
        # Require precisely the false-positive shape: an isolated read-only
        # envelope plus plain trailing text, not merely a non-edit response.
        try:
            value, end = json.JSONDecoder().raw_decode(output.strip())
        except (ValueError, RecursionError, AttributeError):
            return False
        if (not isinstance(value, dict) or not set(value)
                or not set(value) <= {"read", "search", "find", "view_pdf", "web_search", "index_offset"}
                or not output.strip()[end:].strip()
                or _parse_error_may_contain_edit(output)):
            return False
    return True


TERMINAL = {
    "passed",
    "failed",
    "cancelled",
    "needs_input",
    "waiting_provider",
    "environment_required",
    "budget_exhausted",
    "interrupted",
    "limit_reached",
}


class IncompleteDecisionOutput(ModelOutputError):
    """A status label alone does not establish a question for the user."""


class NodeDecision(DomainError):
    def __init__(self, value, role, secrets):
        def text(item, limit):
            return (
                redact(item.strip(), secrets)[:limit] if isinstance(item, str) else ""
            )

        request = value.get("decision_request")
        request = request if isinstance(request, dict) else {}
        questions = value.get("questions")
        if isinstance(questions, list):
            questions = "；".join(text(item, 240) for item in questions[:5])
        question = text(request.get("question"), 800) or text(questions, 800)
        options = request.get("options")
        missing = value.get("required_unread")
        missing = (
            [entry for item in missing[:12] if (entry := text(item, 500))]
            if isinstance(missing, list) else []
        )
        reason = text(request.get("reason"), 1000)
        if missing and not reason:
            reason = ("尚未读取的依据：" + "；".join(missing))[:1000]
        if not question and not missing:
            raise IncompleteDecisionOutput("节点标记了需要答复，但没有说明具体问题或缺失资料")
        self.request = {
            "id": uid(),
            "question": question or "请补充或指明以下缺失依据的位置。",
            "reason": reason,
            "options": (
                [option for item in options[:5] if (option := text(item, 400))]
                if isinstance(options, list)
                else []
            ),
            "requested_by": role,
            "sources": request.get("verified_sources", []),
        }
        super().__init__("需要用户确认：" + self.request["question"], 409)


class NodeIncomplete(DomainError):
    """An explicit unfinished result is not a malformed successful submission."""


def normalize_todo_items(arguments):
    """Validate a whole todo list; returns (cleaned, error)."""
    items = arguments
    if isinstance(items, dict) and set(items) == {"todos"}:
        items = items["todos"]
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        return None, (
            'todo_write 须提交 1–50 项的完整列表，格式为 '
            '{"todo_write":[{"content":"动作","status":"pending"}]}'
        )
    cleaned = []
    seen = set()
    active = 0
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict) or set(item) != {"content", "status"}:
            return None, f"第 {index} 项须只含 content 与 status 两个字段"
        content = item.get("content")
        status = item.get("status")
        if not isinstance(content, str) or not content.strip() or len(content.strip()) > 200:
            return None, f"第 {index} 项 content 须为 1–200 字的非空字符串"
        if status not in {"pending", "in_progress", "completed"}:
            return None, f"第 {index} 项 status 须为 pending、in_progress 或 completed"
        content = content.strip()
        key = content.casefold()
        if key in seen:
            return None, f"todo_write 列表存在重复项：{content}"
        seen.add(key)
        if status == "in_progress":
            active += 1
        cleaned.append({"content": content, "status": status})
    if active > 1:
        return None, "同一时间最多只能有一项 status=in_progress，请先完成或暂停其他项"
    return cleaned, None


class Runner:
    def __init__(self, store, run_id, owner):
        self.store = store
        self.id = run_id
        self.owner = owner
        self.providers = Providers(store)
        self.run = store.get(run_id, "run")
        self.project = store.get(self.run["project_id"], "project")
        self.project = {
            **self.project,
            "data": {
                **self.run["data"].get("project_snapshot", self.project["data"]),
                **(self.run["data"].get("repair_delivery_config") or {}),
                **(self.run["data"].get("delivery_supplement") or {}),
            },
        }
        self.root = root_for(self.project) / "runs" / run_id
        self.work = self.root / "workspace"
        self.work.mkdir(parents=True, exist_ok=True)
        self.running = {}
        self.write_lock = asyncio.Lock()
        self.tool_locks = {}
        self.document_evidence_lock = asyncio.Lock()
        self.model_slots = asyncio.Semaphore(self.run["data"]["budget"]["concurrency"])

    def tool_lock_for(self, node_id):
        """Serialize tool execution per node.

        A single run-wide lock deadlocks when a node's tool (delegate) awaits
        another node whose expert uses read/find/search through ToolRuntime.
        """
        lock = self.tool_locks.get(node_id)
        if lock is None:
            lock = self.tool_locks[node_id] = asyncio.Lock()
        return lock

    def data(self):
        return self.store.get(self.id)["data"]

    def update(self, **fields):
        return self.store.patch(self.id, fields)

    def event(self, type, message, node_id=None, **fields):
        self.store.event(self.id, type, {"message": message, **fields}, node_id)

    def records(self):
        return list(reversed(list(self.store.iter_all("node", parent_id=self.id))))

    def latest(self):
        return DependencyIndex(self.records(), self.data().get("graph", {})).latest

    def new_node(self, definition, round=1):
        data = {
            "stage_id": definition["id"],
            "definition": definition,
            "round": round,
            "status": "pending",
            "calls": [],
            "artifacts": [],
        }
        for key in (
            "rework_of",
            "session_id",
            "draft_checkpoint",
            "owned_files",
            "code_version",
        ):
            if key in definition:
                data[key] = definition[key]
        return self.store.create(
            "node",
            data,
            project_id=self.project["id"],
            parent_id=self.id,
        )

    async def run_job(self):
        try:
            issue_ledger.sync(self.store, self.records())
            if git_objects.manifest(self.work):
                # Resuming a released run: restore the writable checkout from
                # its frozen Git objects before any stage observes the manifest.
                materialize_workspace(self.work)
            data = self.data()
            project = self.project["data"]
            requirements.validate_plan(project, data["graph"])
            if requirements.needs_existing_data(project):
                source = Path(data["source_baseline_snapshot"]) if data.get("source_baseline_snapshot") else root_for(self.project) / "workspace"
                requirements.validate_inputs(project, file_entries(source), data.get("document_ids"))
            first = data.get("started_at") or self.store.first_call_started_at(self.id) or now()
            self.update(started_at=first, ended_at=None, last_resumed_at=now())
            from .corrected_test_review import pending_legacy_correction
            legacy_correction = (None if data.get("test_correction")
                                 else pending_legacy_correction(self))
            if data.get('upstream_repair'):
                from .clarifications import validate_pending
                from .upstream_error_audit import scope_hash
                pending = data['upstream_repair']
                if data.get('input_revision', 0) != pending.get('input_revision', 0):
                    self.update(upstream_repair=None, status='needs_input',
                                message='上游返工期间用户要求已变化，请重新核查当前候选与原报告')
                    return
                if data.get('sealed_round', 1) < pending['round']:
                    report = validate_pending(self.store, pending['report_id'])
                    if (report['data']['status'] != 'answered'
                            or data.get('candidate_version') != pending.get('candidate_version')
                            or scope_hash(self, report) != pending.get('scope')):
                        self.update(upstream_repair=None, status='needs_input',
                                    message='上游返工依据已失效，请重新核查当前候选与原报告')
                        return
                self.update(status='running', message='沿当前运行继续核查后的上游错误返工')
                await self.repair()
                return
            if data.get("delivery_supplement") and not (
                data.get("test_correction") or legacy_correction
            ):
                if await self.resolve_upstream_errors():
                    return
                self.update(status="running", message="正在执行冻结候选的交付入口")
                if not await self.deliver() and self.data().get("status") != "needs_input":
                    self.update(status="delivery_pending")
                return
            if data.get("verification_pending"):
                await self.verify_candidate()
                return
            if data.get("repair_delivery_pending"):
                repair_round = data.get("sealed_round", data.get("round", 1)) + 1
                for record in self.records():
                    node = record["data"]
                    if node["stage_id"] not in {f"replan_{repair_round}", f"fix_{repair_round}"}:
                        continue
                    self.store.patch(record["id"], {
                        "status": "pending", "error": "", "interrupt_requested": False,
                        "session_id": None,
                        "definition": {**node["definition"], "fresh_rework_context": True},
                    })
                self.update(repair_delivery_pending=False)
            graph = data["graph"]
            ordered = validate(graph, self.project["data"]["profile"])
            if graph.get("uses_database"):
                binding = await asyncio.to_thread(
                    database.prepare, self.store, self.project["id"], self.id
                )
                self.update(database_schema=binding["data"]["schema"])
            if data.get("test_correction"):
                await self.correct_tests(data["test_correction"])
                return
            if legacy_correction:
                definition = legacy_correction["data"]["definition"]
                request = {
                    "id": legacy_correction["data"]["stage_id"].removeprefix("test_correction_"),
                    "paths": definition["test_correction_paths"],
                    "instruction": definition.get("test_correction_instruction", ""),
                    "candidate_version": data["candidate_version"],
                }
                self.update(test_correction=request)
                await self.correct_tests(request)
                return
            if not self.records():
                copy_text(root_for(self.project) / "workspace", self.work)
                for definition in ordered:
                    self.new_node(definition)
                self.event("run.started", "确认拓扑已装载，开始执行；原项目不被覆盖")
            self.update(status="running", message="按确认的拓扑调度")
            if not self.data().get("baseline_checked"):
                await self.prepare_baseline()
            while True:
                self.store.heartbeat(self.id, self.owner)
                run_record = self.store.get(self.id)
                data = run_record["data"]
                latest = {
                    k: r
                    for k, r in self.latest().items()
                    if k in {n["id"] for n in ordered}
                }
                if data.get("cancel_requested"):
                    for task in self.running.values():
                        task.cancel()
                    await asyncio.gather(*self.running.values(), return_exceptions=True)
                    self.update(
                        status="cancelled", message="用户取消，已提交产物与部分输出保留"
                    )
                    return
                for node_id, task in list(self.running.items()):
                    if self.store.get(node_id)["data"].get("interrupt_requested"):
                        task.cancel()
                    if task.done():
                        error = task.exception() if not task.cancelled() else None
                        self.running.pop(node_id)
                        if error:
                            self.event("node.error", str(error), node_id)
                waiting = [
                    r for r in latest.values() if r["data"]["status"] == "needs_input"
                ]
                if (
                    any(
                        r["data"]["status"]
                        in {
                            "failed",
                            "interrupted",
                            "waiting_provider",
                            "environment_required",
                            "budget_exhausted",
                        }
                        for r in latest.values()
                    )
                    and not self.running
                    and not waiting
                ):
                    bad = next(
                        r
                        for r in latest.values()
                        if r["data"]["status"]
                        in {
                            "failed",
                            "interrupted",
                            "waiting_provider",
                            "environment_required",
                            "budget_exhausted",
                        }
                    )
                    self.update(
                        status=bad["data"]["status"],
                        message=bad["data"].get("error", "节点未完成"),
                    )
                    return
                if data.get("pause_requested"):
                    if not self.running:
                        self.update(
                            status="paused", message="已到达阶段边界，可追加指令后继续"
                        )
                    await asyncio.sleep(0.3)
                    continue
                completed = {
                    key
                    for key, value in latest.items()
                    if value["data"]["status"] == "completed"
                }
                if not self.running and data["graph"].get("loops"):
                    if not await artifact_loops.advance(self):
                        return
                    data = self.data()
                    latest = {key: record for key, record in self.latest().items() if key in {node["id"] for node in ordered}}
                    completed = {key for key, record in latest.items() if record["data"]["status"] == "completed"}
                writers = [n for n in ordered if n["kind"] == "implementation"]
                if (
                    (writers or self.project["data"]["profile"] == "adaptive")
                    and all(n["id"] in completed for n in writers)
                    and not data.get("candidate_version")
                ):
                    self.seal("initial")
                ready_to_exit = completed - artifact_loops.unready_dependencies(graph, data.get("loop_states", {}))
                if len(ready_to_exit) == len(ordered) and not self.running:
                    break
                active_agents = {
                    self.store.get(id)["data"]["definition"]["agent_id"]
                    for id in self.running
                }
                capacity = data["budget"]["concurrency"] - len(self.running)
                for definition in ordered:
                    record = latest[definition["id"]]
                    if capacity <= 0:
                        break
                    if (
                        record["data"]["status"] != "pending"
                        or record["id"] in self.running
                    ):
                        continue
                    if (
                        not set(definition["depends_on"]) <= (completed - artifact_loops.unready_dependencies(graph, data.get("loop_states", {}), definition["id"]))
                        or definition["agent_id"] in active_agents
                    ):
                        continue
                    if definition["kind"] in {
                        "review",
                        "tests",
                    } and not self.data().get("candidate_version"):
                        continue
                    self.running[record["id"]] = asyncio.create_task(self.stage(record))
                    active_agents.add(definition["agent_id"])
                    capacity -= 1
                if waiting and not self.running:
                    try:
                        self.store.update(
                            self.id,
                            {
                                **data,
                                "status": "needs_input",
                                "message": waiting[0]["data"].get("error")
                                or "有节点在等待你的答复，可在运行中处理。",
                            },
                            run_record["version"],
                        )
                    except DomainError as error:
                        if error.code == 409:
                            continue
                        raise
                    return
                if not self.running and not completed and not capacity:
                    raise DomainError("没有可调度节点")
                await asyncio.sleep(0.25)
            if await self.resolve_upstream_errors():
                return
            if problem := artifact_reviews.acceptance_problem(self):
                self.update(status="needs_input", message=problem)
                return
            await self.repair()
        except asyncio.CancelledError:
            self.update(
                status=(
                    "cancelled"
                    if self.data().get("cancel_requested")
                    else "interrupted"
                ),
                message="执行已中断，已完成证据保留",
            )
            for task in self.running.values():
                task.cancel()
            await asyncio.gather(*self.running.values(), return_exceptions=True)
            raise
        except SystemExit as error:
            # A host delete guard can raise SystemExit from cleanup code; keep
            # the worker alive and leave the run resumable with evidence intact.
            self.update(
                status="interrupted",
                message="工作进程清理被宿主拦截，已完成证据保留",
            )
            self.event("run.error", f"宿主清理拦截：{error}")
        except Exception as error:
            status = (
                "needs_input"
                if isinstance(error, LoopBudgetExceeded)
                else "failed"
                if isinstance(error, NodeIncomplete)
                else "waiting_provider"
                if isinstance(error, ProviderFailure)
                else (
                    "budget_exhausted"
                    if "预算" in str(error)
                    else (
                        "environment_required"
                        if "MySQL" in str(error) or "缺少" in str(error)
                        else "failed"
                    )
                )
            )
            self.update(
                status=status,
                message=(
                    str(error)
                    if isinstance(error, DomainError)
                    else "工作流内部错误，查看事件记录"
                ),
            )
            self.event("run.error", str(error))
        finally:
            for task in self.running.values():
                if not task.done():
                    task.cancel()
            if self.running:
                await asyncio.gather(*self.running.values(), return_exceptions=True)
            coordination.close_stale(
                self, "运行已结束，未启动的只读专家节点不再执行"
            )
            self.update(ended_at=now())
            self.report()
            self.release_workspace()

    def release_workspace(self):
        """Freeze a finished run's checkout into Git objects.

        Physical copies are only needed while nodes are executing. Terminal runs
        keep every file as content-addressed blobs and a manifest, so history
        stays readable without duplicate folders on disk.
        """
        status = self.data().get("status")
        if status in {"queued", "running", "paused"} or git_objects.manifest(self.work):
            return
        try:
            if virtualize_workspace(self.work, self.object_store()):
                self.event(
                    "workspace.archived",
                    "运行工作区已冻结为 Git 对象快照，原文件已释放",
                )
        except (DomainError, OSError, SystemExit) as error:
            self.event(
                "workspace.archive_failed",
                f"运行工作区未能冻结，原文件保留：{error}",
            )

    def seal(self, label):
        previous = self.data()
        folder = self.root / "snapshots" / (label + "_" + uid())
        byte_hash, entries = snapshot(self.work, folder, self.object_store())
        version = candidate_version(entries)
        self.update(
            previous_candidate_snapshot=previous.get("candidate_snapshot"),
            previous_candidate_version=previous.get("candidate_version"),
            candidate_version=version,
            candidate_snapshot=str(folder),
            candidate_bytes_hash=byte_hash,
            snapshot_format="git-blobs",
        )
        self.event("snapshot.created", "候选代码快照已冻结", version=version)
        return version

    def object_store(self):
        family = workspaces.family(
            self.store, self.project["id"], include_deleted=True, include_archived=True
        )
        root = root_for(self.store.get(family["id"], "project"))
        if not self.root.resolve().is_relative_to(root):
            root = root_for(self.project)
        return root / git_objects.OBJECT_STORE

    def copy_candidate_suite(self, frozen, destination):
        copy_text(frozen, destination)
        for folder in ("tests", "src/test"):
            source = self.work / folder
            if source.is_dir():
                copy_text(source, destination / folder)

    def suite_manifest(self, root):
        return {
            name: digest(file_bytes(root, name).decode("utf-8", errors="replace"))
            for name in file_entries(root)
            if name.startswith(("tests/", "src/test/"))
        }

    async def execute_frozen(self, frozen, *, include_new_tests=False, include_bound_input=False, **options):
        with tracked_temporary(self.store, self.id, self.run["project_id"], self.root, ".verification-") as temporary:
            scratch = Path(temporary)
            if include_new_tests:
                self.copy_candidate_suite(frozen, scratch)
            else:
                copy_text(frozen, scratch)
            data = self.data()
            data_env = execution_inputs.stage(self.store, data, scratch) if include_new_tests or include_bound_input else None
            result = await execute(
                self.project["data"]["executor"],
                scratch,
                protect_workspace=True,
                data_env=data_env,
                permitted_outputs=[
                    path for path in self.project["data"].get("delivery_outputs", [])
                    if Path(path).suffix.lower() in delivery.BINARY_OUTPUTS
                ],
                **options,
            )
            if data_env:
                result["execution_input"] = data["execution_input"]
            return result

    async def prepare_baseline(self):
        data = self.data()
        if not data.get("source_baseline_hash"):
            folder = self.root / "snapshots" / ("source_" + uid())
            value, _ = snapshot(self.work, folder, self.object_store())
            self.update(
                source_baseline_hash=value, source_baseline_snapshot=str(folder)
            )
        has_tests = (
            bool(list((self.work / "tests").glob("test*.py")))
            if self.project["data"]["executor"] == "python"
            else bool(
                list((self.work / "tests").glob("*.test.*"))
                or list((self.work / "src" / "test").rglob("*.java"))
            )
        )
        if has_tests and not data["graph"].get("word_report"):
            definition = {
                "id": "source_baseline",
                "kind": "document",
                "title": "既有版本基线验证",
                "role": "冻结源版本并实际执行原有回归测试",
                "agent_id": "runtime",
                "depends_on": [],
                "mode": "single",
            }
            record = self.ensure_node(definition, 0)
            previous = record["data"]
            self.store.patch(record["id"], {"status": "running", "started_at": now(),
                                            **({"attempt": previous.get("attempt", 0) + 1}
                                               if previous.get("test_result") else {})})
            try:
                result = await self.guarded(
                    record,
                    self.execute_frozen(
                        Path(self.data()["source_baseline_snapshot"]),
                        include_bound_input=True,
                        mode=data["execution_mode"],
                        timeout=data["budget"]["test_timeout"],
                        on_output=lambda line: self.event(
                            "test.output", line[:1500], record["id"]
                        ),
                        runtime_env=database.environment(self.store, self.id),
                        on_command=lambda command: self.event(
                            "test.command_started",
                            "开始执行基线测试",
                            record["id"],
                            command=command,
                        ),
                    ),
                )
                self.artifact(
                    record, "logs/baseline-execution.txt", result["log"].encode("utf-8")
                )
                # One tagged result feeds every surface: an environment-blocked
                # baseline must not reach later agents as an ordinary failure,
                # or they "repair" a regression that was never executed.
                tagged = tagged_test_result(result)
                report = self.artifact(
                    record,
                    "docs/baseline.md",
                    "# 既有版本基线验证\n\n```json\n"
                    + json.dumps(tagged, ensure_ascii=False, indent=2)
                    + "\n```\n\n源快照：`"
                    + self.data()["source_baseline_hash"]
                    + "`\n",
                )
                self.store.patch(
                    record["id"],
                    {
                        "status": "completed",
                        "summary": (
                            "基线回归未能执行（进程异常结束且无输出，原有测试未被评估）"
                            if tagged.get("infrastructure_failure")
                            else f"原有回归实际执行 {result['total']} 条，通过：{result['passed']}"
                        ),
                        "test_result": tagged,
                        # Baseline execution does not start a stage attempt.
                        "test_result_attempt": None,
                        "ended_at": now(),
                    },
                )
                self.update(
                    baseline_validation=tagged,
                    baseline_report=report,
                )
                self.stage_report(record)
            except BaseException:
                self.store.patch(
                    record["id"], {"status": "interrupted", "error": "基线执行尚未完成"}
                )
                raise
        self.update(baseline_checked=True)

    def context(self, record):
        definition = record["data"]["definition"]
        project = self.project["data"]
        data = self.data()
        standards = data["graph"].get("engineering_standards")
        if isinstance(standards, list) and all(isinstance(item, str) for item in standards):
            standards = "\n".join(standards)
        elif standards is not None and not isinstance(standards, str):
            standards = json.dumps(standards, ensure_ascii=False)
        parts = [
            overall_plan(project, data, definition, record["data"].get("round")),
            "用户需求：\n" + project["task"],
            "团队规范：\n" + project.get("standards", ""),
            "工程约定：\n" + (standards or ""),
            f"执行环境：{project['executor']}；文件根目录是当前工作区。",
        ]
        parts.append("跨轮未决项索引：\n" + json.dumps(
            issue_ledger.summary(self.store, self.id, data.get("candidate_version")), ensure_ascii=False,
        ))
        parts.append(
            "平台证据入口：evidence:original-task（本运行冻结的完整原始任务与规范）、evidence:runtime（本次执行、预算和用户确认）、evidence:requirements（最新需求清单）、manifest:source（源基线文件清单）、manifest:candidate（当前候选文件清单）、manifest:delta（与上一候选的内容哈希差异；旧运行回退源基线）。"
            "基线原始日志以 evidence: 开头注册，源码可按 source-file:/candidate-file: 范围读取。先读取这些证据，不要把提示词未带全文误判为文件不存在。"
            "历史摘要可能过时，以本次原始执行记录及明确用户答复为准；模型生成的需求摘要不是用户授权。"
            "测试断言与任务疑似冲突时，读取 evidence:original-task、evidence:test-sources 和有关测试正文，"
            "区分受保护基线与新增用例，不默认修改实现以迎合错误断言；来源清单不授予测试修改权限。"
            "平台供应商额度、管理凭据和内部授权账本不是实现前置资料；项目实验求值上限仍须遵守，运行时缺环境或额度由执行器返回。"
            "读取源码、核对原始文档、查日志、修复实现和运行已授权的自测由节点自行完成，不能要求用户代做。"
            "资料引用不可读时先 find 查索引及替代标识；不要把工具错误变成用户确认。"
            "沿用明确的用户授权与平台配置，不为已授权任务自行新增签批、审批记录或确认步骤；真正缺失的业务选择、访问权限或新增超预算操作才需用户决定。"
        )
        if project.get("delivery_entry"):
            parts.append(
                "交付验收由平台运行冻结候选中的脚本。入口和必交产物路径：\n"
                + json.dumps(
                    [project["delivery_entry"], project["delivery_outputs"]],
                    ensure_ascii=False,
                )
                + "\n入口须无需交互，运行后生成上述新文件。请勿把必交产物直接放进 files 源码映射。"
            )
            parts.append(
                "确认的运行环境配置：\n"
                + config_for(project).model_dump_json(exclude_none=True)
            )
        if definition.get("removable_outputs") and record["data"]["round"] > 1:
            parts.append(
                "可在最终 JSON 的 delete_files 中显式删除以下同名成果。若无需写文件，files 返回空对象；保留其他现有文件。允许删除的路径："
                + json.dumps(definition["removable_outputs"], ensure_ascii=False)
            )
        if instruction := instruction_for_node(data, record):
            parts.append("本轮追加指令（注意适用范围）：\n" + instruction)
        if decisions := data.get("confirmed_decisions"):
            parts.append(
                "本次运行此前答复的索引（其中源码和日志是历史版本，不能代替当前候选；完整答复见 evidence:runtime）：\n"
                + json.dumps([
                    {
                        **decision,
                        "answer": str(decision.get("answer", ""))[:1000],
                        **({"answer_truncated": True} if len(str(decision.get("answer", ""))) > 1000 else {}),
                    }
                    for decision in decisions
                ], ensure_ascii=False)
            )
        parts.append(
            "平台已冻结源代码基线，哈希："
            + str(data.get("source_baseline_hash", "尚无"))
            + "。基线测试实际结果："
            + json.dumps(
                data.get(
                    "baseline_validation",
                    {"applicable": False, "reason": "没有既有回归测试"},
                ),
                ensure_ascii=False,
            )
            + "。以上是平台真实执行。实现者可提交临时草稿并据实际自检结果修正；独立评审和测试仍验证冻结候选。"
        )
        if data.get("database_schema"):
            parts.append(
                "数据库：已准备独立 MySQL 库 "
                + data["database_schema"]
                + "。仅通过 MYSQL_HOST、MYSQL_PORT、MYSQL_USER、MYSQL_PASSWORD、MYSQL_DATABASE 环境变量连接。测试使用此专用库，禁止操作其他库。"
            )
        latest = self.latest()
        for dep in definition.get("depends_on", []):
            if dep in latest:
                item = latest[dep]["data"]
                parts.append(f"上游 {dep} 交接：{item.get('summary','')}")
        return "\n\n".join(parts)

    def resources(self, record, data):
        resources = Resources()
        definition = record["data"]["definition"]
        facts = {
            "run_id": self.id,
            "executor": self.project["data"]["executor"],
            "execution_mode": data.get("execution_mode"),
            "source_baseline_hash": data.get("source_baseline_hash"),
            "baseline_validation": data.get("baseline_validation"),
            "baseline_report": data.get("baseline_report"),
            "candidate_version": data.get("candidate_version"),
            "candidate_snapshot": data.get("candidate_snapshot"),
            "delivery_check": data.get("delivery_check"),
            "loop_states": data.get("loop_states", {}),
            "loop_tokens": data.get("loop_tokens", {}),
            "budget": data.get("budget"),
            "calls_reserved": data.get("calls_reserved", 0),
            "tokens_charged": data.get("tokens_charged", 0),
            "instruction": instruction_for_node(data, record),
            "input_revision": data.get("input_revision", 0),
            "confirmed_decisions": data.get("confirmed_decisions", []),
            "execution_input": data.get("execution_input"),
            "delivery_reference": data.get("delivery_reference"),
            "scope": "平台记录的运行事实，不是模型生成声明。平台调用预算与项目算法求值预算不同；平台缺环境或额度会由执行器明确返回，不需要项目节点索取供应商内部账本或管理凭据。",
        }
        resources.add(
            "evidence:requirements",
            "本次运行最新需求与验收条目（来源见各条目）",
            lambda: json.dumps(data.get("requirements", []), ensure_ascii=False),
        )
        resources.add(
            'evidence:original-task',
            '本运行冻结的完整原始任务和规范，不是模型需求摘要',
            lambda: json.dumps({
                'task': (data.get('project_snapshot') or self.project['data']).get('task', ''),
                'standards': (data.get('project_snapshot') or self.project['data']).get('standards', ''),
                'scope': '本运行项目快照的原文；后续明确答复另见 evidence:runtime。'
                         '结构化需求为空不代表没有要求，测试断言与摘要不得覆盖原文。',
            }, ensure_ascii=False),
        )
        if report_id := definition.get('clarification_report_id'):
            from .upstream_error_audit import report_evidence
            resources.add(
                'evidence:clarification-report', '当前上游错误报告和其原会话引用',
                lambda: report_evidence(self, self.store.get(report_id, 'clarification')),
            )
        from .test_sources import test_sources
        resources.add(
            'evidence:test-sources', '原基线与新增测试的路径、哈希及来源记录（不授予纠正权限）',
            lambda: json.dumps(test_sources(self), ensure_ascii=False),
        )
        paired_test_repair.reference_files(self, definition, resources)
        resources.add(
            "evidence:runtime",
            "本次运行、冻结基线、预算及已确认事项",
            lambda: json.dumps(facts, ensure_ascii=False),
        )
        resources.add("evidence:issues", "跨轮问题清单与原始证据引用", lambda: json.dumps(
            issue_ledger.entries(self.store, self.id, data.get("candidate_version")), ensure_ascii=False,
        ))
        if definition["kind"] == "artifact_review":
            targets = self.store.get(record["id"])["data"].get("artifact_targets", {})
            resources.add("evidence:artifact-targets", "本次产物审阅的精确版本与文件", lambda: json.dumps(targets, ensure_ascii=False))
        for source in self.records():
            state = source["data"]
            if state.get("definition", {}).get("kind") in {"review", "tests", "artifact_review"}:
                resources.add("issue-source:" + source["id"], "问题原始记录 " + state["stage_id"],
                              lambda state=state: json.dumps({key: state.get(key) for key in (
                                  "stage_id", "round", "code_version", "artifact_version", "artifact_targets", "verdict", "issues", "test_result", "artifacts", "summary",
                              )}, ensure_ascii=False))
        for platform_node in self.records():
            node_data = platform_node["data"]
            # Logs and reports remain readable under the same evidence identity
            # across repair/review rounds. Tool transcripts are indexed on demand.
            for path in node_data.get("artifacts", []):
                if "/tools/" not in path:
                    resources.file("evidence:" + path, root_for(self.project), path)
        for label, folder in (
            ("source", data.get("source_baseline_snapshot")),
            ("candidate", data.get("candidate_snapshot")),
        ):
            if folder:
                root = Path(folder)
                entries = file_entries(root)
                resources.add(
                    "manifest:" + label,
                    label + " 冻结文件清单",
                    lambda root=root, entries=entries: json.dumps(
                        {"root": str(root), "files": entries}, ensure_ascii=False
                    ),
                )
                for name in entries:
                    resources.file(label + "-file:" + name, root, name)
        if data.get("candidate_snapshot") and data.get("source_baseline_snapshot"):
            before = data.get("previous_candidate_snapshot") or data["source_baseline_snapshot"]
            after = data["candidate_snapshot"]
            delta = candidate_delta.describe(before, after,
                                             data.get("previous_candidate_version") or data.get("source_baseline_hash"),
                                             data.get("candidate_version"))
            resources.add(
                "manifest:delta", "当前候选与上一版本的内容差异",
                lambda: json.dumps(delta, ensure_ascii=False),
            )
            for change in delta["changes"]:
                name = change["path"]
                resources.add("candidate-diff:" + name, "候选差异 " + name,
                              lambda name=name: candidate_delta.diff(before, after, name))
        resources.skills(for_node(data.get("skill_snapshot", []), definition))
        dependencies = DependencyIndex(self.records(), data.get("graph", {}))
        latest = dependencies.latest
        pending = [(dep, record) for dep in reversed(definition.get("depends_on", []))]
        visited = set()
        upstream_records = []
        while pending:
            dep, parent = pending.pop()
            source = dependencies.predecessor(parent, dep)
            item = source["data"] if source else {}
            if not source or source["id"] in visited or item.get("status") != "completed":
                continue
            visited.add(source["id"])
            upstream_records.append(source)
            for path in item.get("artifacts", []):
                resources.file("artifact:" + path, root_for(self.project), path)
            if short_report := item.get("short_preflight_report"):
                resources.file("evidence:short-preflight", root_for(self.project), short_report)
            pending.extend((value, source) for value in item.get("definition", {}).get("depends_on", []))
        resources.documents(
            (self.store.get(i, "document") for i in data.get("document_ids", [])),
            self.store,
        )
        delivery_references.add_to_resources(self.store, {**self.run, "data": data}, resources)
        if definition.get("fix_evidence"):
            resources.add(
                "evidence:repair",
                "真实失败与修复依据",
                lambda: definition["fix_evidence"],
            )
        if short_report := record["data"].get("short_preflight_report"):
            resources.file("evidence:short-preflight", root_for(self.project), short_report)
        work = self.work
        verified_suite = {}
        if definition["kind"] == "review" and data.get("candidate_snapshot"):
            snapshot_root = Path(data["candidate_snapshot"]).resolve()
            if snapshot_root.parent == self.root.resolve() / "snapshots":
                work = snapshot_root
                suite = self.suite_manifest(self.work)
                suite_hash = digest(json.dumps(suite, sort_keys=True))
                if any(
                    r["data"].get("code_version") == data["candidate_version"]
                    and r["data"].get("test_result")
                    and r["data"].get("tests_hash") == suite_hash
                    for r in latest.values()
                ):
                    verified_suite = suite
        priority = set(definition.get("review_sources", []))
        for upstream in upstream_records:
            priority.update(
                change["path"]
                for change in upstream["data"].get("file_changes", [])
                if isinstance(change, dict) and "path" in change
            )
        paths = file_entries(work).keys() | verified_suite.keys()
        for path in sorted(paths, key=lambda name: (name not in priority, name)):
            resources.file(
                "file:" + path, self.work if path in verified_suite else work, path
            )
        return resources

    async def model(self, record, system, prompt, *, handoff_only=False, opinion_only=False):
        definition = record["data"]["definition"]
        data = self.data()
        replan = (
            definition["kind"] == "report"
            and record["data"].get("round", 1) > 1
            and definition["id"] == f'replan_{record["data"]["round"]}'
        )
        def model_settings(current):
            binding = current.get("runtime_model_override") or definition
            provider_id = binding.get("provider_id") or current["provider_id"]
            context_tokens = binding.get("context_input_tokens") or current.get(
                "context_input_tokens"
            )
            if not context_tokens:
                try:
                    context_tokens = self.store.get(provider_id, "provider")["data"].get(
                        "context_input_tokens"
                    )
                except DomainError:
                    pass
            return binding, provider_id, context_tokens

        resources = self.resources(record, data)
        # A delegated read-only expert reviews the delegator's current work:
        # merge the delegator's draft overlay so `file:` reads see the same
        # files the owner just read instead of the stale workspace copy.
        if delegated_by := record["data"].get("delegated_by"):
            try:
                owner_record = self.store.get(delegated_by)
            except DomainError:
                owner_record = None
            if owner_record and owner_record["data"]["definition"].get("kind") in {
                "implementation", "tests",
            }:
                NodeDraft(self, owner_record, resources)
        shared_reads = read_handoff.index(resources, self.records(), record["id"], data.get("candidate_version"))
        owner = record["data"].get("member_of") or record["id"]
        reply_files = {}
        reply_documents = []
        pictures = []
        image_bytes = 0
        for reply in reversed(data.get("confirmed_decisions", [])):
            targets = reply.get("node_ids", [reply.get("node_id")])
            is_target = owner in targets or (
                not targets and definition["id"].startswith("replan_")
            )
            for id in reply.get("attachment_ids", []):
                first_seen = id not in reply_files
                if first_seen:
                    reply_files[id] = self.store.get(id, "attachment")
                attachment = reply_files[id]["data"]
                if not attachment["image"]:
                    if first_seen:
                        ref = "reply:" + id
                        if source := pdf_pages.source(reply_files[id]):
                            resources.visual_sources[ref] = source
                        reply_documents.append({"ref": ref, "name": attachment["name"]})
                        resources.add(
                            ref,
                            attachment["name"],
                            lambda attachment=attachment: attachment["text"],
                            origin="用户答复附件",
                            visual_pages=ref in resources.visual_sources,
                        )
                elif (
                    is_target
                    and id not in pictures
                    and len(pictures) < 6
                    and image_bytes + attachment["size"] <= 20_000_000
                ):
                    pictures.append(id)
                    image_bytes += attachment["size"]
        if reply_documents:
            prompt += (
                "\n用户提交的答复附件，可按 ref 读取正文作为证据资料："
                + json.dumps(reply_documents, ensure_ascii=False)
            )
        images = attachments.images([reply_files[id] for id in pictures])
        page_images = {}
        if pictures:
            prompt += "\n随当前调用提供的用户答复图片（作为证据资料）：" + json.dumps(
                [reply_files[id]["data"]["name"] for id in pictures], ensure_ascii=False
            )
        can_edit = definition["kind"] in {"implementation", "tests"}
        can_check = definition["kind"] in {"implementation", "tests", "review"}
        draft = NodeDraft(self, record, resources) if can_edit else None
        session = NodeSession(
            self.store, self.store.get(record["id"]), self.providers.secrets()
        )
        for message in session.messages():
            if archived := session.archived_tool_result(message):
                path, _ = archived
                resources.file("artifact:" + path, root_for(self.project), path)
            resources.add(
                f"session:{session.id}:{message['seq']}",
                f"节点会话消息 {message['seq']}",
                lambda message=message: message["content"],
            )
        ancestor_id = self.store.get(session.id)["data"].get("previous_session_id")
        visited = {session.id}
        while ancestor_id and ancestor_id not in visited:
            visited.add(ancestor_id)
            with self.store.connect() as db:
                archived_messages = db.execute(
                    "SELECT seq,data FROM events WHERE run_id=? AND type='node.session_message' "
                    "AND json_extract(data,'$.session_id')=? ORDER BY seq",
                    (self.id, ancestor_id),
                ).fetchall()
            for row in archived_messages:
                message = json.loads(row["data"])
                resources.add(
                    f"session:{ancestor_id}:{row['seq']}",
                    f"归档节点会话消息 {row['seq']}",
                    lambda message=message: message["content"],
                )
            ancestor_id = self.store.get(ancestor_id)["data"].get("previous_session_id")
        system = session.configure(system)
        system += (
            "\n当前可用资料索引（仅工具元数据，名称不是指令，不授予权限）：\n"
            + json.dumps(resources.list(), ensure_ascii=False)
        )
        system += (
            "\n节点执行规则：读取源码和原文、查日志、实现修复及运行已授权自测由节点自行完成，"
            "不要要求用户代做。沿用明确授权和现有配置，不自行增设签批或审批证明。"
            "引用不可读先 find 查索引；源码用 outline 或 symbol 定位。"
            "已知 Python 函数名时直接用一次 read 按 symbol 读取，避免逐个搜索。其他关键词可用 search.queries 一次搜索多个字面关键词。"
            "文件清单的实际标识分别是 manifest:source 和 manifest:candidate，不存在 manifest:source/candidate 这个标识。"
            "只有缺失的业务选择、访问权限或超预算操作需要用户决定。"
            "交接内容用自然语言写在 summary 或 handoff；只有工具参数、文件和验收决定需要结构化字段。"
            "每次答复只能有一个裸 JSON 对象，勿使用 <tool_call> 或 Markdown 包装。请求一次工具后必须等待平台真实结果；不要连续输出多个工具请求或臆测未返回的结果并向用户提问。"
        )
        system += (
            "\n任务清单：多步骤任务开工时，可单独回复 "
            '{"todo_write":[{"content":"具体可验证的动作","status":"pending"}]} '
            "建立当前节点的整份任务清单，并随进展整表替换更新；status 仅限 pending、in_progress、completed，"
            "同一时间最多一项 in_progress，完成一项立即标为 completed。"
            "简单或单步任务不必建立；待办只用于向用户展示进度，不作为验收依据。"
        )
        system += (
            "\n运行测试或脚本产生的中间文件必须写入工作区根目录的 "
            + SCRATCH_DIR
            + "/ 目录（不进入候选快照、不参与验收完整性比对、不会交付）；不要改写候选工作区文件。"
        )
        configured_outputs = [
            path for path in self.project["data"].get("delivery_outputs", [])
            if isinstance(path, str) and path
        ]
        if configured_outputs:
            system += (
                "项目配置的最终交付产物固定路径为：" + "、".join(configured_outputs)
                + "。这些文件由交付入口在验收运行时生成，不要提前写入候选草稿。"
            )
        if shared_reads:
            system += (
                "\n其他节点已定位下列冻结资料片段。按需要用行范围或字符偏移读取，也可搜索相关关键词。"
                "unchanged 表示该字符范围重新计算的哈希一致；changed 须复核当前原文，可按 diff_ref 查看上一候选差异。legacy_location_only 没有内容一致证明。"
                "索引不携带源码正文，也不表示新会话已经读过；具体结论请结合正文核对。\n"
                + json.dumps(shared_reads, ensure_ascii=False)
            )
        had_checkpoint_at_start = bool(draft and draft.files)
        if replan:
            system += (
                "\n返工规划是只读决策。可以调用资料工具；最终只返回"
                "一个 JSON 对象，字段限 action、reason、focus、mode，"
                "需要用户决定时可返回 status=needs_input 和 decision_request。"
                "不要在 JSON 前后加说明，不要提交 files 或补丁，不要声称已执行测试。"
            )
        if replan:
            system += examples.example("repair-planning decision, not an execution", examples.REPAIR)
        elif opinion_only:
            system += examples.example("read-only expert reply", examples.SUMMARY)
        elif handoff_only:
            system += examples.draft_example("checkpoint")
        elif draft:
            executor = self.project["data"]["executor"]
            system += "\n" + DRAFT_EDITING + examples.draft_examples(
                executor, has_checkpoint=had_checkpoint_at_start,
                short_configured=bool(self.project["data"].get("delivery_entry"))
                and config_for(self.project["data"]).short_args is not None,
            )
        if draft and not (handoff_only or opinion_only or replan):
            if draft.files:
                revision = draft.status()["revision"]
                system += (
                    f'\n当前草稿检查点，请从该版本继续。版本 {revision}，'
                    f'已保存 {len(draft.files)} 个文件。'
                    '用 {"draft":{"action":"status"}} 核对路径和自检状态。'
                )
        upstream_index = DependencyIndex(self.records(), data.get("graph", {}))
        session.bind_context(
            {
                "source_baseline_hash": data.get("source_baseline_hash"),
                "candidate_version": data.get("candidate_version"),
                "requirements": data.get("requirements", []),
                **({"artifact_targets": self.store.get(record["id"])["data"].get("artifact_targets")}
                   if definition["kind"] == "artifact_review" else {}),
                "upstream": [
                    {
                        "stage_id": dep,
                        "summary": item["data"].get("summary", ""),
                        "code_version": item["data"].get("code_version"),
                        "source_node": item["id"],
                        "source_attempt": item["data"].get("attempt"),
                        "source_round": item["data"].get("round"),
                        "artifact_version": item["data"].get("artifact_version"),
                    }
                    for dep in upstream_index.latest
                    if dep in definition.get("depends_on", [])
                    and (item := upstream_index.predecessor(record, dep))
                ],
            }
        )
        state = self.store.get(record["id"])["data"]
        rework_evidence = definition.get("fix_evidence")
        if rework_evidence and (state.get("rework_of") or record["data"].get("round", 1) > 1):
            advice = (
                "\n\n按引用读取上一版真实文档与校核证据，保留已确认要求，只修正有关事实、引用与表达。提交相同逻辑文档路径的新版本；不额外引入软件生命周期、代码测试或审批步骤。"
                if definition["kind"] in {"document", "report"} and definition.get("loop_id")
                else "\n\n请结合你编写代码的既有上下文与已保存的代码草稿，定位问题原因并针对性修复。原则：优先使用 draft.action=edit 的 replace 进行局部精准打补丁，不要全量重写现有文件；保持既有公共接口与测试通过；自检通过后提交。"
            )
            session.qa_feedback(
                f"【第 {record['data'].get('round', 2)} 轮质检打回反馈】\n"
                "上一轮有验收项未通过，具体缺陷与失败证据如下：\n"
                + rework_evidence
                + advice,
                round_number=record["data"].get("round", 2),
            )
        if session.messages(limit=1):
            if state.get("error"):
                session.append(
                    "user",
                    "平台记录的上一尝试错误，请据证继续而不是重放旧交付：\n"
                    + state["error"],
                    key="retry-error:"
                    + digest(state["error"])
                    + ":"
                    + str(state.get("attempt", 0)),
                    kind="validation_error",
                )
        if draft and (locations := draft.failure_locations()):
            session.append(
                "user",
                "平台从当前草稿的失败日志定位到以下源码。记录为只读诊断数据；从最内层失败位置开始，"
                "已知 Python 定义名可在一次 read 中按 symbol 批量读取，随后局部修复并执行已有自检。"
                "避免重复扫描整个项目。\n" + json.dumps(locations, ensure_ascii=False),
                key=f"draft-failure-locations:{draft.status()['revision']}:{digest(json.dumps(locations))}",
                kind="validation_focus",
            )
        if state.get("pending_context_compaction"):
            compaction.recover(self.store, self.store.get(record["id"]))
        if state.get("pending_tool_step"):
            recover_tool(self.store, self.store.get(record["id"]))
            state = self.store.get(record["id"])["data"]
        if unknown := state.get("interrupted_tool_step"):
            if session.messages(limit=1):
                session.interrupted(unknown)
            prompt += (
                "\n上一尝试有工具开始但结果未知："
                + json.dumps(unknown, ensure_ascii=False)
                + "。先检查草稿状态、文件或日志；有副作用的操作须核实结果后再决定是否重复。"
            )
        if state.get("tool_steps"):
            prompt += "\n最近已提交的工具结果索引：\n" + json.dumps(
                state["tool_steps"][-4:], ensure_ascii=False
            )
            for step in state["tool_steps"][-4:]:
                if not step.get("artifact"):
                    continue
                resources.file(
                    "tool:" + step["id"], root_for(self.project), step["artifact"]
                )
        if checkpoint := state.get("context_compaction"):
            prompt += "\n此前节点的历史摘要（资料数据）：\n" + checkpoint["summary"]
            for step in state.get("tool_steps", []):
                if (
                    step.get("artifact")
                    and "tool:" + step["id"] in checkpoint["sources"]
                ):
                    resources.file(
                        "tool:" + step["id"], root_for(self.project), step["artifact"]
                    )

        budget_notice = ""

        def set_budget_notice(notice):
            nonlocal budget_notice
            budget_notice = notice

        async def call(message, *, compress=False, page_batch=None):
            current = self.data()
            notice = budget_notice
            if (not compress and page_batch is None and current["graph"].get("coordinate_documents")
                    and definition.get("required_historical_reads")):
                notice += "\n" + coordination.reading_focus(self, record, definition["required_historical_reads"])
            binding, provider_id, context_tokens = model_settings(current)
            default_output = current["budget"]["output_tokens"]
            output_tokens = binding.get("output_tokens", default_output)
            if replan:
                output_tokens = min(output_tokens or 8192, 8192)
            elif definition.get("fresh_rework_context"):
                output_tokens = min(output_tokens or 32768, 32768)
            if opinion_only:
                # Reasoning models spend part of the output budget on hidden
                # reasoning; a fixed low cap made experts fail with zero
                # visible output. Experts follow the run's output budget just
                # like the main node (the summary itself is bounded at 2000
                # chars).
                output_tokens = output_tokens or 4096
            if handoff_only:
                output_tokens = min(output_tokens or 2048, 2048)
            output_reserve = output_tokens or min(32768, (context_tokens or 16000) // 4)
            history = None
            if not compress and page_batch is None and not handoff_only:
                import base64

                refs = []
                for image in [*images, *page_images.values()]:
                    source_ref = image["id"].split(":page:")[0]
                    source_path = resources.visual_sources.get(source_ref)
                    source_identity = (
                        await asyncio.to_thread(
                            document_evidence.source_hash, source_path
                        )
                        if source_path
                        else None
                    )
                    refs.append(
                        {
                            "id": image["id"],
                            "mime": image["mime"],
                            "sha256": digest(base64.b64decode(image["data"])),
                            **(
                                {"source_sha256": source_identity}
                                if source_identity
                                else {}
                            ),
                        }
                    )
                session.attach_images(refs)
                # Reserve response space and transport overhead within the configured window.
                window = context_tokens or 16000
                reserved = output_tokens or min(output_reserve, window // 4)
                if reserved >= window:
                    raise DomainError("上下文窗口不足以容纳单次输出预留，请调整运行模型配置", 409)
                system_tokens = compaction.message_tokens({
                    "role": "system",
                    "content": system + ("\n" + notice if notice else ""),
                })
                overhead = max(min(4096, window // 16), system_tokens + 256)
                input_budget = window - reserved - overhead
                if input_budget < 1024:
                    raise DomainError(
                        "系统上下文与单次输出预留已占满窗口，无法容纳任务；请增大上下文窗口或减少输出预留，原会话已保留", 409
                    )
                projection = await session.project(
                    compact_history,
                    input_budget,
                )
                if not projection or projection[-1]["role"] != "user":
                    session.append("user", message, kind="continuation")
                    projection = await session.project(compact_history, input_budget)
                for item in projection:
                    restored = []
                    for ref in item.pop("image_refs", []):
                        source_ref = ref["id"].rsplit(":page:", 1)[0]
                        source_path = resources.visual_sources.get(source_ref)
                        if ref.get("source_sha256"):
                            if not source_path:
                                raise DomainError(
                                    "会话图像引用未授权或资料已失效，无法沿用", 409
                                )
                            if (
                                await asyncio.to_thread(
                                    document_evidence.source_hash, source_path
                                )
                                != ref["source_sha256"]
                            ):
                                raise DomainError(
                                    "会话原件版本已变化，无法沿用图像证据", 409
                                )
                        restored_count = len(restored)
                        available = next(
                            (
                                image
                                for image in [*images, *page_images.values()]
                                if image["id"] == ref["id"]
                            ),
                            None,
                        )
                        if (
                            available
                            and digest(base64.b64decode(available["data"]))
                            == ref["sha256"]
                        ):
                            restored.append(available)
                        else:
                            # Restore any authorised visual source, not only doc:/reply: PDFs.
                            # historical-output: and artifact: references are registered in
                            # resources.visual_sources under the full ref (without :page:N).
                            page_parts = ref["id"].rsplit(":page:", 1)
                            page = None
                            if (
                                len(page_parts) == 2
                                and page_parts[1].isascii()
                                and page_parts[1].isdigit()
                            ):
                                page = int(page_parts[1]) or None
                            if page is not None and source_path:
                                blob = await asyncio.to_thread(
                                    pdf_pages.open_page, source_path, page
                                )
                                if digest(blob) != ref["sha256"]:
                                    raise DomainError(
                                        "会话原页证据已变化，无法沿用", 409
                                    )
                                restored.append(
                                    {
                                        "id": ref["id"],
                                        "mime": ref["mime"],
                                        "data": base64.b64encode(blob).decode("ascii"),
                                    }
                                )
                            elif ref["id"] in reply_files:
                                restored.extend(
                                    attachments.images([reply_files[ref["id"]]])
                                )
                            if len(restored) == restored_count:
                                raise DomainError(
                                    "会话图像证据已缺失或引用未授权，无法沿用", 409
                                )
                        if (
                            digest(base64.b64decode(restored[-1]["data"]))
                            != ref["sha256"]
                        ):
                            raise DomainError("会话图像证据已变化，无法沿用", 409)
                    if restored:
                        item["images"] = restored
                history, latest = projection[:-1], projection[-1]
                message = latest["content"]
                request_images = latest.get("images", [])
            else:
                request_images = list(page_batch[0]) if page_batch else []
            request_system = (
                page_batch[1] if page_batch else
                "你只负责忠实压缩历史资料，返回 JSON。" if compress else
                system + ("\n" + notice if notice else "")
            )
            if (not compress and page_batch is None and not (handoff_only or opinion_only or replan)
                    and draft and draft.files and not had_checkpoint_at_start):
                request_system += examples.draft_example("checkpoint", self.project["data"]["executor"])
            request_output = min(8192, output_reserve) if compress else output_tokens
            request_window = context_tokens or 16000
            reserved_output = request_output or min(output_reserve, request_window // 4)
            estimated_input = compaction.request_tokens(request_system, history, message, request_images)
            if estimated_input + reserved_output + 256 > request_window:
                raise DomainError(
                    "模型请求超过配置上下文窗口的估算预算，未发送请求；请减少当前请求内容或调整窗口与输出预留，原记录已保留", 409
                )
            async with self.model_slots:
                token = image_context.set(request_images)
                try:
                    response = await self.providers.generate(
                        provider_id,
                        binding.get("model") or current.get("model"),
                        request_system,
                        message,
                        self.project["id"],
                        self.id,
                        record["id"],
                        max_output=request_output,
                        reasoning_effort=binding.get("reasoning_effort")
                        or current.get("reasoning_effort")
                        or "auto",
                        **({"history": history} if history is not None else {}),
                        **({"structured_contract": "node_json_object"}
                           if not compress and page_batch is None else {}),
                        **(
                            {"allow_fallback": False}
                            if binding.get("allow_fallback") is False
                            else {}
                        ),
                    )
                finally:
                    image_context.reset(token)
            calls = self.store.get(record["id"])["data"].get("calls", [])
            self.store.patch(record["id"], {"calls": [*calls, response["call_id"]]})
            if not compress and page_batch is None:
                session.last_call_id = response["call_id"]

            def record_review_format_repair():
                self.event(
                    "output.format_repaired",
                    "节点终态输出多余的一个右花括号已移除，原始输出已保留",
                    record["id"],
                    call_id=response["call_id"],
                )

            def record_read_footer_repair():
                self.event(
                    "output.format_repaired",
                    "已恢复只读请求格式，原始模型输出保留供核查",
                    record["id"],
                    call_id=response["call_id"],
                )

            def record_edit_closure_repair():
                self.event(
                    "output.format_repaired",
                    "草稿局部编辑请求仅补齐最外层右花括号，补丁内容未改动，原始输出已保留",
                    record["id"], call_id=response["call_id"],
                )

            try:
                return json_output(
                    response["text"],
                    strict_node_envelope=not compress and page_batch is None,
                    allow_fenced_object=True,
                    on_missing_edit_outer_brace=(
                        record_edit_closure_repair
                        if not compress and page_batch is None and draft is not None
                        else None
                    ),
                    on_read_footer=(
                        record_read_footer_repair
                        if not compress and page_batch is None
                        else None
                    ),
                    on_extra_closing_brace=(
                        record_review_format_repair
                        if (
                            not compress and page_batch is None
                        )
                        else None
                    ),
                )
            except DomainError as error:
                if isinstance(error, ModelOutputError) and not compress and page_batch is None:
                    error.ambiguous_tool_request = _parse_error_may_contain_edit(response["text"])
                    error.rejected_regression_tag = _rejected_regression_tag(response["text"])
                    error.rejected_short_check_tag = _rejected_short_check_tag(response["text"])
                    # A prompt hint only: never extract or reissue any arguments from rejected text.
                    text = response["text"]
                    if draft and re.match(
                        r'\s*(?:<tool_call>\s*draft\s*<param_key>action</param_key>\s*<param_value>edit</param_value>|'
                        r'\{\s*"draft"\s*:\s*\{\s*"action"\s*:\s*"edit"\s*[,}])',
                        text, re.IGNORECASE,
                    ):
                        # Pick edit shape only; neither values nor paths are recovered.
                        error.draft_edit_format_hint = (
                            "replace" if re.search(r'"replace"\s*:|<param_key>replace</param_key>', text, re.IGNORECASE)
                            else "file-edit"
                        )
                if not compress and page_batch is None:
                    session.append(
                        "assistant",
                        "该响应无法解析。供应商原文保留于调用记录 " + response["call_id"],
                        kind="invalid_response",
                        call_id=response["call_id"],
                    )
                    session.append(
                        "user",
                        "平台无法解析这次 JSON 答复；本次响应中的工具请求未执行，"
                        "不要声称补丁已保存或测试已通过。请只返回一个完整 JSON 工具请求，"
                        "等待平台实际返回后再继续。错误：" + str(error),
                        kind="validation_error",
                    )
                raise

        def record_read(info, offset, count, truncated):
            current = self.store.get(record["id"])["data"]
            if skill := info.get("skill"):
                loaded = current.get("skill_refs", [])
                if skill not in loaded:
                    self.store.patch(record["id"], {"skill_refs": [*loaded, skill]})
            else:
                documents = current.get("context_documents", [])
                item = {
                    "path": info["name"],
                    "ref": info["ref"],
                    "offset": offset,
                    "characters": count,
                    "truncated": truncated,
                    "lines": info.get("lines"),
                    "candidate_version": self.data().get("candidate_version"),
                    "sha256": info.get("sha256"),
                    "content_sha256": info.get("content_sha256"),
                    **({"source_sha256": info["source_sha256"]} if info.get("source_sha256") else {}),
                    **({"visual_page": info["visual_page"]} if info.get("visual_page") else {}),
                }
                if item not in documents:
                    self.store.patch(
                        record["id"], {"context_documents": [*documents, item]}
                    )
            self.event(
                "node.resource_read",
                "读取 " + info["name"],
                record["id"],
                ref=info["ref"],
                offset=offset,
                characters=count,
            )

        def record_unread(missing):
            self.store.patch(record["id"], {"required_unread": missing})

        async def prepare_document_pages(request):
            if not isinstance(request, dict):
                return {"error": "请选择冻结资料中的文档和页码"}
            ref = request.get("ref")
            if (
                not isinstance(ref, str)
                or not ref.startswith("doc:")
                or ref not in resources.visual_sources
            ):
                return {"error": "多页转写只读取该运行已导入的原件"}
            try:
                wanted = document_evidence.pages(request.get("pages"))
                path = resources.visual_sources[ref]
                count = await asyncio.to_thread(pdf_pages.open_page, path)
                if max(wanted) > count:
                    return {"error": f"原件只有 {count} 页"}
                checksum = await asyncio.to_thread(document_evidence.source_hash, path)
            except (DomainError, OSError) as error:
                return {"error": str(error)}
            doc = self.store.get(ref.removeprefix("doc:"), "document")
            async with self.document_evidence_lock:
                checksum = await asyncio.to_thread(document_evidence.source_hash, path)
                return await transcribe_missing_pages(doc, path, checksum, wanted)

        async def transcribe_missing_pages(doc, path, checksum, wanted):
            existing = {
                item["data"]["page"]: item
                for item in document_evidence.shared_pages(self.store, doc["id"])
                if item["data"]["source_sha256"] == checksum
                and item["data"]["page"] in wanted
            }
            missing = [page for page in wanted if page not in existing]
            if missing:
                if VISUAL_SKILL_REF in resources.items:
                    info, load = resources.items[VISUAL_SKILL_REF]
                    guidance = load()
                else:
                    skill = next(
                        item
                        for item in skill_catalog(self.store)
                        if item["id"] == DOCUMENT_VISUAL_SKILL
                    )
                    info = {
                        "ref": VISUAL_SKILL_REF,
                        "name": skill["name"],
                        "skill": {key: skill[key] for key in ("id", "name", "version")},
                    }
                    guidance = skill["content"]
                record_read(info, 0, len(guidance), False)
                for offset in range(0, len(missing), 3):
                    batch = missing[offset : offset + 3]
                    visual = {}
                    for page in batch:
                        evidence = await resources.view_document(
                            {"ref": "doc:" + doc["id"], "page": page}, visual
                        )
                        if "error" in evidence:
                            return evidence
                    result = await call(
                        "图像按下列顺序对应原件页码："
                        + json.dumps(batch)
                        + '\n逐页完整转写可读正文、公式、上下标、图题及边界，不压缩或省略内容。无法辨认时明确标注，不补写原件没有的定义。答复仅用 JSON {"pages":[{"page":数字,"markdown":"逐页内容"}]}。',
                        page_batch=(visual.values(), guidance + examples.example("transcription using supplied page numbers", {
                            "pages": [{"page": page, "markdown": "[Transcribe that page only.]"} for page in batch],
                        })),
                    )
                    if (
                        await asyncio.to_thread(document_evidence.source_hash, path)
                        != checksum
                    ):
                        return {"error": "原件在转写过程中发生变化，请重新读取"}
                    extracted = result.get("pages")
                    if (
                        not isinstance(extracted, list)
                        or len(extracted) != len(batch)
                        or any(
                            not isinstance(item, dict)
                            or type(item.get("page")) is not int
                            or not isinstance(item.get("markdown"), str)
                            or not item["markdown"].strip()
                            for item in extracted
                        )
                        or {item["page"] for item in extracted} != set(batch)
                    ):
                        return {
                            "error": "视觉模型未返回对应页码的结果，已保留此前成功转写的原页"
                        }
                    for item in extracted:
                        page = item["page"]
                        markdown = redact(
                            item["markdown"].strip(), self.providers.secrets()
                        )
                        existing[page] = document_evidence.publish(
                            self.store,
                            doc,
                            checksum,
                            page,
                            markdown,
                            info["skill"]["version"],
                            run_id=self.id,
                            node_id=record["id"],
                        )
                    self.event(
                        "node.document_pages_read",
                        "已读取原页并归档共享转写",
                        record["id"],
                        document_id=doc["id"],
                        pages=batch,
                    )
            entries = []
            for page in wanted:
                item = existing[page]
                key = resources.add_shared_page(item, path)
                entries.append(
                    {
                        "ref": key,
                        "page": page,
                        "markdown": item["data"]["markdown"],
                        "source_revision": item["data"]["source_revision"],
                    }
                )
            return {
                "name": doc["data"]["name"],
                "pages": entries,
                "note": "本批文本来自对应原页的视觉转写，可按来源与页码复核。",
            }

        async def check_candidate(request):
            return await self.check_development_draft(record, request)

        def authorize_tools(arguments):
            if "web_search" not in arguments:
                return None
            query = arguments["web_search"]
            current = self.store.get(record["id"])["data"]
            approval_owner = self.store.get(owner)["data"]
            member = current.get("team_slot")
            counts = approval_owner.get("team_public_searches", {})
            count = (
                counts.get(member, 0)
                if member
                else approval_owner.get("public_searches", 0)
            )
            if count >= 3:
                return "此节点的公开检索已达 3 次上限"
            if web_permission == "deny":
                return "项目未授权公开检索"
            if error := public_search.query_error(query, self.providers.secrets()):
                return error
            if web_permission == "ask":
                permission = {"action": "public_search", "query": query.strip()}
                if member:
                    permission["member"] = member

                def matches(item):
                    if item.get("node_id") != owner:
                        return False
                    saved = item.get("permission")
                    if saved == permission:
                        return True
                    if not member or saved != {
                        "action": "public_search",
                        "query": query.strip(),
                    }:
                        return False
                    # Old receipts were saved before team slots were explicit.
                    # Recover the slot only from the matching original decision.
                    return any(
                        child["data"].get("member_of") == owner
                        and (
                            child["data"].get("team_slot")
                            or child["data"]["definition"].get("role")
                        )
                        == member
                        and (child["data"].get("decision_request") or {}).get("id")
                        == item["id"]
                        for child in self.store.iter_all(
                            "node", parent_id=self.id
                        )
                    )

                reviewed = next(
                    (
                        item
                        for item in reversed(self.data().get("confirmed_decisions", []))
                        if matches(item)
                    ),
                    None,
                )
                if reviewed and reviewed["answer"] == public_search.DENY_ONCE:
                    return "用户拒绝了此查询，请使用本地资料或询问资料来源。"
                used = approval_owner.get("used_search_approvals", [])
                if not reviewed or reviewed["id"] in used:
                    decision = NodeDecision(
                        {
                            "decision_request": {
                                "question": "允许此节点向 Tavily 发送这条查询吗？",
                                "reason": "只发送下方查询词。此授权仅用于当前节点的一次检索。",
                                "options": [
                                    public_search.ALLOW_ONCE,
                                    public_search.DENY_ONCE,
                                ],
                            }
                        },
                        definition["title"],
                        self.providers.secrets(),
                    )
                    decision.request["permission"] = permission
                    raise decision
                self.store.patch(
                    owner, {"used_search_approvals": [*used, reviewed["id"]]}
                )
            updates = (
                {"team_public_searches": {**counts, member: count + 1}}
                if member
                else {"public_searches": count + 1}
            )
            self.store.patch(owner, updates)

        async def lookup_public(query):
            current = self.store.get(record["id"])["data"]
            result = await public_search.search(query, self.providers.secrets())
            if result.get("sources"):
                sources = {
                    item["id"]: item for item in current.get("public_sources", [])
                }
                sources.update({item["id"]: item for item in result["sources"]})
                self.store.patch(
                    record["id"], {"public_sources": list(sources.values())}
                )
                self.event(
                    "node.public_search",
                    "公开检索 · " + result["query"],
                    record["id"],
                    sources=result["sources"],
                )
            return result

        async def compact_history(prefix, previous):
            operation = uid()
            requested = [
                step.get("ref") or f"session:{session.id}:{step['seq']}"
                for step in prefix
            ]
            self.store.patch(
                record["id"],
                {
                    "pending_context_compaction": {
                        "operation": operation,
                        "sources": requested,
                    }
                },
            )
            self.event(
                "node.context_compaction_started",
                "正在压缩较早工具记录",
                record["id"],
                operation=operation,
                sources=requested,
            )
            try:
                summary = await compaction.summarize(
                    lambda prompt: call(prompt, compress=True), prefix, previous
                )
            except BaseException:
                self.store.patch(record["id"], {"pending_context_compaction": None})
                self.event(
                    "node.context_compaction_failed",
                    "压缩中断，保留原工具记录",
                    record["id"],
                    operation=operation,
                    sources=requested,
                )
                raise
            if not summary:
                self.store.patch(record["id"], {"pending_context_compaction": None})
                self.event(
                    "node.context_compaction_failed",
                    "压缩未生成可用摘要，保留原工具记录",
                    record["id"],
                    operation=operation,
                    sources=requested,
                )
                return None
            summary = redact(summary, self.providers.secrets())
            current = (
                self.store.get(record["id"])["data"].get("context_compaction") or {}
            )
            sources = list(dict.fromkeys([*current.get("sources", []), *requested]))
            self.store.patch(
                record["id"],
                {
                    "context_compaction": {"summary": summary, "sources": sources},
                    "pending_context_compaction": None,
                },
            )
            self.event(
                "node.context_compacted",
                "已压缩较早工具记录",
                record["id"],
                operation=operation,
                sources=sources,
            )
            return summary

        web_permission = self.project["data"].get("public_search_permission") or (
            "allow" if self.project["data"].get("allow_public_search") else "deny"
        )

        def job_log(request):
            if not isinstance(request, dict):
                return {"error": "请输入当前运行的任务 ID 和日志游标"}
            try:
                return experiment_jobs.read(
                    self.store.get(self.id, "run"),
                    self.root,
                    request.get("id"),
                    request.get("offset", 0),
                )
            except DomainError as error:
                return {"error": str(error)}

        jobs = data.get("experiment_jobs", {})
        if jobs:
            prompt += "\n当前运行的实验任务：" + json.dumps(
                [
                    {key: job[key] for key in ("id", "batch", "status")}
                    for job in list(jobs.values())[-15:]
                ],
                ensure_ascii=False,
            )
        if requested := state.get("document_evidence_request"):
            prepared = await prepare_document_pages(requested)
            if prepared.get("error"):
                raise DomainError("节点读取原页未完成：" + prepared["error"])
            self.store.patch(record["id"], {"document_evidence_request": None})
            session.append(
                "user",
                "平台已从本运行的原件逐页提取证据，以下是工具结果，不是用户对业务问题的答复：\n"
                + json.dumps(prepared, ensure_ascii=False),
                kind="document_evidence",
            )
            prompt += "\n平台已从本运行的原件逐页提取可核对证据，请使用下列实际结果继续，无需请求复传。\n" + json.dumps(
                prepared, ensure_ascii=False
            )
        _, _, context_tokens = model_settings(data)
        budget = data["budget"]
        node_steps = budget.get("max_node_steps", 10)
        settled_steps = len(self.store.get(record["id"])["data"].get("tool_steps", []))
        resource_rounds = budget.get("max_resource_rounds", 4)
        # Read-only experts use the read/find/search tool loop; reading source
        # files is their job, so their step budget follows max_node_steps like
        # draft nodes instead of the small resource-request allowance.
        step_limit = (
            min(resource_rounds, 2) if replan
            else node_steps if draft or opinion_only
            else resource_rounds
        )
        def handoff_text(text, limit):
            return (
                isinstance(text, str) and bool(text.strip()) and len(text) <= limit
                and all(ch.isprintable() or ch in "\n\t" for ch in text)
                and not any(secret and secret in text for secret in self.providers.secrets())
            )

        async def todo_write(arguments):
            return self.update_todo(record, arguments)

        if opinion_only:
            # Experts get a read-only resource environment (read/find/search)
            # over this run's files plus the delegator's draft overlay, so a
            # review is not limited to the short evidence excerpt inlined by
            # the owner. They still cannot edit drafts, submit files or run
            # checks; only the final JSON summary is accepted.
            value = await resources.complete(
                call,
                prompt,
                record_read,
                self.providers.secrets(),
                include_index=False,
                char_budget=budget.get("max_resource_chars", 48000),
                rounds=max(0, step_limit - settled_steps),
                on_todo=todo_write,
                read_rounds=max(0, step_limit - settled_steps),
                tool_execution=ToolRuntime(
                    self, record, resources, authorize_tools, session=session
                ),
                session=session,
                compact=compact_history,
                context_tokens=context_tokens,
                on_budget_notice=set_budget_notice,
                limit_kind="expert",
            )
            if (
                not isinstance(value, dict)
                or "summary" not in value
                or set(value) - {"summary", "todos"}
                or not handoff_text(value.get("summary"), 2000)
            ):
                raise ModelOutputError(
                    "只读专家须返回单个 summary 字段（可选 todos 子任务清单），结论须有可核对依据"
                )
            todos = value.get("todos")
            if todos is not None and todos != []:
                cleaned, error = normalize_todo_items(todos)
                if error:
                    raise ModelOutputError("只读专家 todos 子任务清单无效：" + error)
                self.update_todo(record, cleaned)
            return {"summary": value["summary"]}
        if handoff_only:
            value = await call(prompt)
            handoff = value.get("handoff")
            valid_handoff = "handoff" not in value or handoff_text(handoff, 2000) or (
                isinstance(handoff, dict)
                and not (set(handoff) - {"saved_files", "pending_verification", "next_step"})
                and all(
                    isinstance(item, list) and len(item) <= 20
                    and all(handoff_text(path, 512) for path in item)
                    if key == "saved_files" else handoff_text(item, 2000)
                    for key, item in handoff.items()
                )
            )
            if set(value) - {"summary", "files", "use_checkpoint", "handoff"} or (
                value.get("use_checkpoint") is not True
                or value.get("files") != {}
                or not handoff_text(value.get("summary", handoff), 2000)
                or not valid_handoff
            ):
                raise ModelOutputError("检查点交接须返回 use_checkpoint=true、空 files、非空 summary 和可选的受限 handoff；原始输出已保留")
        else:
            async def clarify_upstream(arguments):
                from .clarifications import dispatch
                return await dispatch(self, record, resources, arguments)

            on_demand = (
                (data["graph"].get("on_demand") or {}).get("enabled") is True
                and not record["data"].get("delegated_by")
                and not record["data"].get("member_of")
                and definition["kind"] in {"document", "implementation"}
            )

            async def delegate_expert(arguments):
                return await coordination.delegate_many(self, record, arguments)

            if definition.get('depends_on') and not replan:
                prompt += '\n可澄清的直接上游实例（target_id 使用 source_node）：\n' + json.dumps([
                    {'stage_id': dep, 'source_node': source['id']}
                    for dep in definition['depends_on']
                    if (source := upstream_index.predecessor(record, dep))
                ], ensure_ascii=False)

            value = await resources.complete(
                call,
                prompt,
                record_read,
                self.providers.secrets(),
                include_index=False,
                reread_evidence=definition["kind"] == "artifact_review",
                char_budget=budget.get("max_resource_chars", 48000),
                rounds=max(0, step_limit - settled_steps),
                can_recover_local=lambda: len(self.store.get(record['id'])['data'].get('tool_steps', [])) < node_steps,
                on_unread=record_unread,
                # Roles with a draft check through draft.run (the draft already
                # holds the files); only read-only reviewers, who have no draft,
                # use the resource-level check with an explicit file map.
                on_check=check_candidate if can_check and draft is None else None,
                on_draft=draft.tool if draft else None,
                on_todo=None if replan else todo_write,
                read_rounds=resource_rounds,
                tool_execution=ToolRuntime(
                    self, record, resources, authorize_tools, session=session
                ),
                session=session,
                compact=compact_history,
                context_tokens=context_tokens,
                page_images=page_images,
                visual_skill_only=data.get("document_visuals_via_skill", False),
                on_document_pages=prepare_document_pages,
                on_job_log=job_log if jobs else None,
                on_budget_notice=set_budget_notice,
                reserve_edit_steps=2 if draft and draft.files and definition.get("fresh_rework_context") else 0,
                limit_kind="node" if draft else "resource",
                allow_unread_repair_plan=replan,
                on_web_search=(lookup_public if web_permission != "deny" else None),
                on_clarify=clarify_upstream if definition.get('depends_on') and not replan else None,
                on_delegate=delegate_expert if on_demand else None,
                require_delegation=self.project["data"].get("require_delegation", False),
                delegate_experts=(
                    (data["graph"].get("on_demand") or {}).get("experts", {})
                    if on_demand else None
                ),
            )
        if "summary" not in value and isinstance(value.get("files"), dict) and handoff_text(value.get("handoff"), 2000):
            value["summary"] = value["handoff"]
        if isinstance(request := value.get("decision_request"), dict):
            refs = request.get("source_refs")
            allowed = refs[:8] if isinstance(refs, list) else []
            request["verified_sources"] = [
                source
                for source in self.store.get(record["id"])["data"].get(
                    "public_sources", []
                )
                if source["id"] in allowed
            ]
        if handoff_only and (not draft or not draft.files):
            raise NodeIncomplete("当前节点没有已保存的草稿，不能提交空检查点；请继续读取当前源码并保存实际修改。")
        if (
            draft
            and value.get("use_checkpoint") is True
            and isinstance(value.get("files"), dict)
        ):
            if not draft.files and not value["files"]:
                if definition["kind"] == "tests":
                    raise ModelOutputError("测试节点没有已保存的草稿，请直接在 files 提交实际新增测试，省略 use_checkpoint")
                raise NodeIncomplete("当前节点没有已保存的草稿，不能提交空检查点；请继续读取当前源码并保存实际修改。")
            value["files"] = {**draft.files, **value["files"]}
            if handoff_only and "handoff" in value and not self.store.get(record["id"])["data"].get("interrupted_edit_guard"):
                # Informational claims only: never use these to select files or checks.
                handoff_record = {
                    "unverified": True,
                    "draft_revision": draft.status()["revision"],
                    "attempt": self.store.get(record["id"])["data"].get("attempt"),
                    "information": value["handoff"],
                }
                self.store.patch(record["id"], {"checkpoint_handoff": handoff_record})
                self.event("node.checkpoint_handoff", "保留未验证的模型交接信息", record["id"], **handoff_record)
        if not value.get("required_unread") and self.store.get(record["id"])["data"].get("required_unread"):
            record_unread([])
        if definition["kind"] == "review" and value.get("verdict") in {"pass", "changes_requested"} and data.get("candidate_snapshot"):
            candidate_files = set(file_entries(Path(data["candidate_snapshot"])))
            cited = {
                issue["file"] for issue in value.get("issues", [])
                if isinstance(issue, dict) and isinstance(issue.get("file"), str)
                and issue["file"] in candidate_files
            }
            reads = {
                item["ref"].split(":", 1)[1]
                for item in self.store.get(record["id"])["data"].get("context_documents", [])
                if isinstance(item.get("ref"), str)
                and item["ref"].startswith(("candidate-file:", "file:"))
                and item.get("candidate_version") == data.get("candidate_version")
                and item.get("characters", 0) > 0
            }
            if candidate_files and (not reads.intersection(candidate_files) or cited - reads):
                missing = sorted(cited - reads) or sorted(candidate_files)[:3]
                raise DomainError(
                    "评审尚未读取本次冻结候选的相关文件；历史答复、旧日志和上游摘要不能替代源码复核。"
                    "请先用 read 读取 candidate-file: 对应文件，再提交本版本结论：" + "、".join(missing[:6])
                )
        return value

    def protected_documents(self):
        """Stage-owned docs paths an implementation node must never overwrite.

        Derived from the confirmed graph: every non-implementation node owns
        its stage document (docs/<logical stage>.md), any docs/ paths it
        declared, and the test plan/case documents. Delivery documents written
        by an implementation node itself are not stage documents and stay
        writable.
        """
        protected = {"docs/test-plan.md", "docs/test-cases.md"}
        for node in (self.data().get("graph") or {}).get("nodes", []):
            if not isinstance(node, dict) or node.get("kind") == "implementation":
                continue
            stage = node.get("logical_stage_id") or node.get("id")
            if isinstance(stage, str) and stage:
                protected.add("docs/" + stage.casefold() + ".md")
            for path in node.get("owned_files") or []:
                if isinstance(path, str) and path.casefold().startswith("docs/"):
                    protected.add(path.casefold())
        return protected

    def implementation_document_history(self, definition):
        """docs/ files this implementation lineage already published.

        The lineage follows the same definition id, the same logical stage, and
        any rework chain (fix_N records record the node they rework in
        data.rework_of) so a rework round may keep editing the delivery document
        its predecessor wrote.
        """
        ids = {definition["id"]}
        logical = {definition.get("logical_stage_id") or definition["id"]}
        records = {record["id"]: record for record in self.records()}
        pending = {definition["rework_of"]} if isinstance(definition.get("rework_of"), str) else set()
        seen = set()
        while pending:
            record_id = pending.pop()
            if record_id in seen or record_id not in records:
                continue
            seen.add(record_id)
            other = (records[record_id].get("data") or {}).get("definition") or {}
            if other.get("kind") != "implementation":
                continue
            if isinstance(other.get("id"), str):
                ids.add(other["id"])
            logical.add(other.get("logical_stage_id") or other.get("id"))
            parent = (records[record_id].get("data") or {}).get("rework_of")
            if isinstance(parent, str):
                pending.add(parent)
        paths = set()
        for record in records.values():
            data = record.get("data") or {}
            other = data.get("definition") or {}
            if other.get("kind") != "implementation":
                continue
            if other.get("id") not in ids and (
                other.get("logical_stage_id") or other.get("id")
            ) not in logical:
                continue
            for change in data.get("file_changes") or []:
                path = change.get("path") if isinstance(change, dict) else None
                if isinstance(path, str) and path.casefold().startswith("docs/"):
                    paths.add(path.casefold())
        return paths

    def check_implementation_document(self, definition, normalized, path):
        """Allow new delivery documents; block stage documents and foreign files."""
        if normalized in self.protected_documents():
            raise DomainError("实现者不得修改阶段文档：" + normalized)
        if normalized in self.implementation_document_history(definition):
            return
        if safe_path(self.work, path).exists():
            raise DomainError("实现者不得覆盖已有的阶段文档：" + normalized)

    def update_todo(self, record, arguments):
        """Replace the current node's entire task list (DSH-style todo_write).

        Only a UI progress aid owned by this node's session: no acceptance
        gate, no workspace effect, and malformed input returns an error to the
        model instead of failing the node.
        """
        cleaned, error = normalize_todo_items(arguments)
        if error:
            return {"error": error}
        counts = {
            status: sum(1 for item in cleaned if item["status"] == status)
            for status in ("pending", "in_progress", "completed")
        }
        self.store.patch(
            record["id"], {"todos": cleaned, "todos_updated_at": now()}
        )
        self.event(
            "node.todos_updated",
            "任务清单已更新",
            record["id"],
            todos=cleaned,
            counts=counts,
        )
        return {"counts": counts, "note": "已保存为当前节点任务清单（整表替换）"}

    def validate_implementation_files(self, definition, files):
        validate_files(files)
        secrets = self.providers.secrets()
        owned = definition.get("owned_files", [])
        for path, content in files.items():
            if any(secret and secret in content for secret in secrets):
                raise DomainError("模型输出包含实际凭证，已拒绝写入")
            normalized = (
                safe_path(self.work, path)
                .relative_to(self.work.resolve())
                .as_posix()
                .casefold()
            )
            if normalized.startswith("docs/"):
                self.check_implementation_document(definition, normalized, path)
            if normalized.startswith(("tests/", "src/test/")):
                if not definition.get("owns_tests"):
                    raise DomainError("实现者不得修改测试或阶段文档")
                # The single mixed chief has no tests node, so it authors its
                # own tests — but only as new files. Existing regressions stay
                # frozen exactly as for a dedicated tests node.
                if safe_path(self.work, path).exists():
                    raise DomainError("本节点自证测试只能新增文件，不得覆盖既有测试")
            if owned and path not in owned:
                raise DomainError("实现者越过 declared owned_files")

    def validate_draft_files(self, definition, files):
        kind = definition["kind"]
        if kind not in {"implementation", "tests", "review"}:
            raise DomainError("当前角色没有草稿执行权限")
        if files == {}:
            return
        if kind == "implementation":
            return self.validate_implementation_files(definition, files)
        if kind == "review":
            raise DomainError("评审者不能修改候选源码或测试")
        validate_files(files)
        correction = definition.get("test_correction_paths")
        if correction is not None and set(files) - set(correction):
            raise DomainError("本次只允许纠正已确认的新增测试路径")
        for path, content in files.items():
            if not (
                path.startswith(("tests/", "src/test/"))
                or path in {"docs/test-plan.md", "docs/test-cases.md"}
            ):
                raise DomainError("测试者只能修改新增测试与测试文档")
            original = safe_path(self.work, path)
            if (
                path.startswith(("tests/", "src/test/"))
                and original.exists()
                and original.read_text(encoding="utf-8") != content
                and (correction is None or path not in correction)
            ):
                raise DomainError("禁止覆盖既有回归测试，请新增用例文件")
            if any(secret and secret in content for secret in self.providers.secrets()):
                raise DomainError("模型输出包含实际凭证，已拒绝写入")

    def implementation_checks(self, record, files, deletions):
        executor = self.project["data"]["executor"]
        assembled = record["data"]["round"] > 1 or sum(
            node["kind"] == "implementation" for node in self.data()["graph"]["nodes"]
        ) == 1
        base = {"files": files, "delete_files": deletions}
        short = [{**base, "action": "short"}] if (
            assembled and config_for(self.project["data"]).short_args is not None
        ) else []
        if assembled:
            has_tests = (
                (any((self.work / "tests").glob("test*.py"))
                 or any(Path(p).parent == Path("tests") and Path(p).match("test*.py") for p in files))
                if executor == "python"
                else (any((self.work / "tests").glob("*.test.*"))
                      or any(Path(p).parent == Path("tests") and Path(p).match("*.test.*") for p in files))
                if executor == "node"
                else "pom.xml" in files or (self.work / "pom.xml").is_file()
            )
            if executor == "node" and not has_tests:
                package = files.get("package.json")
                if package is None and (self.work / "package.json").is_file():
                    package = (self.work / "package.json").read_text(encoding="utf-8")
                if package is not None:
                    try:
                        has_tests = "test" in json.loads(package).get("scripts", {})
                    except (ValueError, AttributeError, TypeError):
                        raise DomainError("package.json 必须是有效的 JSON 配置") from None
            if has_tests:
                return [{**base, "action": "regression"}, *short]
        if short:
            return short
        if executor == "java":
            if assembled and any(Path(path).suffix.lower() == ".java" for path in files):
                return [{**base, "action": "regression"}]
            return []
        suffixes = {".py"} if executor == "python" else {".js", ".mjs", ".cjs"}
        targets = [path for path in files if Path(path).suffix.lower() in suffixes]
        if executor == "python" and targets:
            return [{**base, "action": "syntax", "target": targets}]
        return [{**base, "action": "syntax", "target": path} for path in targets]

    async def check_development_draft(
        self, record, request, *, checkpoint=False, on_result=None, submission=False,
        paired_tests=None,
    ):
        current = self.store.get(record["id"])["data"]
        attempt = current.get("attempt", 0)
        check_key = "submission_checks" if submission else "development_checks"
        checks = current.get(check_key, [])
        if current.get("rework_of") and not submission:
            # Older repair records may already contain another node's checks.
            checks = [
                check for check in checks
                if check.get("node_id") == record["id"]
                or (
                    not check.get("node_id")
                    and f'/artifacts/{record["id"]}/' in (check.get("log") or "")
                )
            ]
        count = sum(item["attempt"] == attempt for item in checks)
        if not submission:
            max_checks = self.data()["budget"].get("max_node_checks", 6)
            if len(checks) >= max_checks:
                return {"error": f"节点草稿试跑预算已用完（累计已用 {len(checks)}/{max_checks}）"}
        if not submission and not checkpoint and count >= 2:
            return {"error": "本次节点尝试的两次自检已用完"}
        if not isinstance(request, dict) or request.get("action") not in (
            "syntax",
            "regression",
            "short",
        ):
            return {"error": "自检只接受 syntax、regression 或已配置的 short"}
        action = request["action"]
        files = request.get("files")
        target = request.get("target")
        if (
            action == "syntax"
            and "target" not in request
            and isinstance(files, dict)
            and isinstance(misplaced_target := files.get("target"), str)
            and misplaced_target != "target"
            and isinstance(files.get(misplaced_target), str)
        ):
            target = misplaced_target
            files = {path: text for path, text in files.items() if path != "target"}
            self.event(
                "tool.input_repaired",
                "语法自检的 target 已从文件映射移到工具参数",
                record["id"],
            )
        executor = self.project["data"]["executor"]
        data = self.data()
        program = None
        config = config_for(self.project["data"])
        result = {
            "node_id": record["id"], "attempt": attempt, "action": action, "passed": False,
        }
        output = None
        interrupted = False
        command_started = False
        execution_started = False

        def started(command):
            nonlocal command_started
            command_started = True
            if submission:
                self.event(
                    "test.submission_command_started",
                    "开始执行提交前自检",
                    record["id"],
                    action=action,
                    command=command,
                )

        try:
            self.validate_draft_files(current["definition"], files)
            if current["definition"]["kind"] == "review" and not data.get(
                "candidate_snapshot"
            ):
                raise DomainError("候选尚未冻结，评审暂不能执行检查")
            db_draft = action != "syntax" and data["graph"].get("uses_database", False)
            if db_draft:
                if data["execution_mode"] != "trusted_local":
                    raise DomainError("MySQL 草稿试跑需要可信本地执行")
                async with self.write_lock:
                    await asyncio.to_thread(
                        database.prepare,
                        self.store,
                        self.project["id"],
                        self.id,
                        draft=True,
                    )
            runtime_env = (
                database.environment(self.store, self.id, draft=True)
                if db_draft
                else {}
            )
            output = ExecutionLog(
                self.root,
                [*self.providers.secrets(), runtime_env.get("MYSQL_PASSWORD", "")],
            )
            if action == "syntax":
                targets = target if submission and isinstance(target, list) else [target]
                if not targets or not all(
                    isinstance(path, str) and path in files for path in targets
                ):
                    raise DomainError("语法检查须选择草稿中的一个源文件")
                suffixes = {Path(path).suffix.lower() for path in targets}
                if executor == "python" and suffixes == {".py"}:
                    program = ["python", "-m", "py_compile", *("./" + path for path in targets)]
                elif executor == "node" and len(targets) == 1 and suffixes <= {".js", ".mjs", ".cjs"}:
                    program = ["node", "--check", "./" + targets[0]]
                else:
                    raise DomainError("当前语言的语法检查入口不适用，可使用 regression")
            with tracked_temporary(self.store, self.id, self.run["project_id"], self.root, ".development-") as temporary:
                scratch = Path(temporary)
                if current["definition"]["kind"] == "review":
                    copy_text(Path(data["candidate_snapshot"]), scratch)
                    suite_hash = digest(
                        json.dumps(self.suite_manifest(self.work), sort_keys=True)
                    )
                    if any(
                        n["data"].get("code_version") == data["candidate_version"]
                        and n["data"].get("tests_hash") == suite_hash
                        and n["data"].get("test_result", {}).get("passed")
                        for n in self.records()
                    ):
                        for folder in ("tests", "src/test"):
                            if (self.work / folder).is_dir():
                                copy_text(self.work / folder, scratch / folder)
                else:
                    async with self.write_lock:
                        copy_text(self.work, scratch)
                if files:
                    write_batch(scratch, files)
                if paired_tests:
                    write_batch(scratch, paired_tests["files"])
                if submission:
                    for path in request.get("delete_files", []):
                        safe_path(scratch, path).unlink()
                if action == "short":
                    if config.short_args is None:
                        raise DomainError("尚未确认短测参数")
                    program = entry_program(
                        scratch, self.project["data"], config.short_args
                    )
                if not submission:
                    self.event(
                        "test.command_started",
                        "实跑实现草稿自检",
                        record["id"],
                        action=action,
                    )
                if checkpoint or (submission and action == "regression" and self.project["data"].get("require_code_tests")):
                    result["checked_workspace_hash"] = workspace_hash(scratch)
                data_env = execution_inputs.stage(self.store, data, scratch) if action != "syntax" else None
                execution_started = True
                executed = await execute(
                    executor,
                    scratch,
                    data["execution_mode"],
                    min(60, data["budget"]["test_timeout"]),
                    program=program,
                    runtime_env=runtime_env,
                    data_env=data_env,
                    on_output=output.capture,
                    on_command=started,
                    protect_workspace=action != "syntax",
                    permitted_outputs=[
                        path for path in self.project["data"].get("delivery_outputs", [])
                        if action == "short" or Path(path).suffix.lower() in delivery.BINARY_OUTPUTS
                    ],
                    working_directory=config.cwd if action == "short" else "",
                )
                execution_started = False
                log = executed.pop("log")
                result.update(executed)
                if (
                    action == "syntax"
                    and executor == "python"
                    and result.get("passed") is False
                    and any(code not in (0, 1) for code in result.get("exit_codes") or [])
                ):
                    # The check process could not start at all (a denied process
                    # creation, for example), so nothing was evaluated. Parsing
                    # in-process neither executes the source nor writes bytecode,
                    # so it still answers "is the syntax valid?" instead of
                    # failing the node for an environment problem.
                    problem = None
                    for path in targets:
                        try:
                            compile(
                                (scratch / path).read_text(encoding="utf-8"),
                                path,
                                "exec",
                            )
                        except SyntaxError as exc:
                            problem = f"{path}:{exc.lineno}: {exc.msg}"
                            break
                        except (OSError, UnicodeError) as exc:
                            problem = f"{path}: {exc}"
                            break
                    result["in_process_fallback"] = True
                    result["passed"] = problem is None
                    result["error"] = problem
                    result["exit_codes"] = []
                if paired_tests:
                    result["paired_expert"] = paired_tests["expert"]
                    result["paired_suite"] = digest(json.dumps(self.suite_manifest(scratch), sort_keys=True))
                if data_env:
                    result["execution_input"] = data["execution_input"]
                # The executor appends integrity failures after stdout capture.
                if executed.get("integrity_changes"):
                    output.capture("\n" + log.rsplit("\n", 1)[-1])
        except asyncio.CancelledError:
            interrupted = True
            result["error"] = "草稿自检已中断"
        except LogLimitExceeded as exc:
            result.update(error=str(exc), log_truncated=True)
        except asyncio.TimeoutError as exc:
            result["error"] = str(exc) or "草稿自检超时"
        except ExecutionUnavailable as exc:
            # The execution prerequisites live outside the candidate code: the
            # process never ran, so this says nothing about source quality.
            result["error"] = str(exc) or "检查未能执行"
            result["infrastructure_failure"] = True
        except OSError as exc:
            # Only an OSError raised while the executor was starting or running
            # means no source was evaluated. A file-setup OSError (for example
            # an invalid draft filename) stays an ordinary check failure.
            result["error"] = str(exc) or (
                "检查未能执行" if execution_started else "草稿自检失败"
            )
            if execution_started:
                result["infrastructure_failure"] = True
        except DomainError as exc:
            result["error"] = str(exc) or "草稿自检超时"
        finally:
            payload = output.finish() if output else b""
        # A check that produced no output and exited with something other than
        # the documented failure code did not evaluate the source at all (for
        # example a denied process start). Reporting it as "check failed" makes
        # the agent repair a defect that was never observed.
        if (
            not result.get("passed")
            and not payload
            and any(code not in (0, 1) for code in result.get("exit_codes") or [])
        ):
            codes = ", ".join(str(code) for code in result["exit_codes"])
            result["infrastructure_failure"] = True
            result["error"] = (
                f"检查未能执行：进程以退出码 {codes} 结束且没有任何输出。"
                "这通常表示执行环境拒绝启动进程或未给出诊断，不能证明源码有缺陷；不要据此修改源码。"
            )
        if command_started or payload:
            log_kind = "submission-check" if submission else "development-check"
            result["log"] = self.artifact(
                record, f"logs/{log_kind}-{count + 1}.txt", payload
            )
            result["excerpt"] = payload[-6000:].decode("utf-8", errors="replace")
        if output and output.truncated:
            result["log_truncated"] = True
        self.store.patch(
            record["id"],
            {
                check_key: [
                    *checks,
                    {k: v for k, v in result.items() if k != "excerpt"},
                ]
            },
        )
        if result.get("infrastructure_failure"):
            detail = str(result.get("error") or "").strip()
            message = (
                detail
                if detail.startswith("检查未能执行")
                else "检查未能执行（源码未被评估）：" + (detail or "执行环境未就绪")
            )
        else:
            message = "草稿自检通过" if result["passed"] else "草稿自检未通过"
        self.event(
            "test.submission_check" if submission else "test.development_check",
            message,
            record["id"],
            action=action,
            infrastructure_failure=bool(result.get("infrastructure_failure")),
        )
        if on_result:
            on_result(result)
        if interrupted:
            raise asyncio.CancelledError
        return result

    async def team(self, record, prompt):
        definition = record["data"]["definition"]
        members = []

        async def member(role, prompt, owned_files=None, readonly=False):
            r = self.store.create(
                "node",
                {
                    "stage_id": definition["id"] + "_member_" + uid()[:6],
                    "definition": {
                        **definition,
                        "role": role,
                        "mode": "single",
                        "kind": "review" if readonly else definition["kind"],
                        "owned_files": owned_files or definition.get("owned_files", []),
                    },
                    "round": record["data"]["round"],
                    "status": "running",
                    "member_of": record["id"],
                    "team_slot": role,
                    "started_at": now(),
                    "calls": [],
                },
                project_id=self.project["id"],
                parent_id=self.id,
            )
            members.append(r["id"])
            self.store.patch(record["id"], {"members": list(members)})
            try:
                member_session = NodeSession(self.store, r, self.providers.secrets())
                subtask = digest(prompt)
                saved_task = self.store.get(member_session.id)["data"].get("subtask")
                if saved_task and saved_task != subtask:
                    member_session.append(
                        "user",
                        "平台安排同一角色处理新的候选，必须重新核查，不得复用上次结论：\n"
                        + prompt,
                        key="subtask:" + subtask,
                        kind="subtask",
                    )
                self.store.patch(member_session.id, {"subtask": subtask})
                result = await self.model(r, BASE + "\n本次职责：" + role, prompt)
                if result.get("status") == "needs_input":
                    raise NodeDecision(result, role, self.providers.secrets())
                self.store.patch(
                    r["id"],
                    {
                        "status": "completed",
                        "summary": result.get("summary", "已完成"),
                        "ended_at": now(),
                    },
                )
                self.artifact(
                    r,
                    "teams/" + r["id"] + ".json",
                    json.dumps(result, ensure_ascii=False, indent=2),
                )
                return result
            except NodeDecision as decision:
                member_session = NodeSession(self.store, r, self.providers.secrets())
                decision.request["session_id"] = member_session.id
                member_session.human_question(decision.request)
                self.store.patch(
                    r["id"],
                    {
                        "status": "needs_input",
                        "decision_request": decision.request,
                        "error": str(decision),
                        "ended_at": now(),
                    },
                )
                raise
            except BaseException:
                self.store.patch(r["id"], {"status": "interrupted", "ended_at": now()})
                raise

        if definition["mode"] == "parallel":
            packages = definition["work_packages"]
            results = await asyncio.gather(
                *(
                    member(
                        "分工实现者 " + str(i + 1),
                        prompt
                        + "\n只提交此工作包精确 files 清单："
                        + json.dumps(p, ensure_ascii=False),
                        owned_files=p["files"],
                    )
                    for i, p in enumerate(packages)
                ),
                return_exceptions=True,
            )
            files = {}
            for result in results:
                # Do not let a different member's question conceal an error.
                # Member questions are already persisted by member().
                if isinstance(result, BaseException) and not isinstance(result, NodeDecision):
                    raise result
            for result in results:
                if isinstance(result, NodeDecision):
                    raise result
            for p, result in zip(packages, results):
                if not isinstance(result.get("files"), dict) or set(
                    result["files"]
                ) != set(p["files"]):
                    raise DomainError("并行成员越过文件归属，未合并产品代码")
                files.update(result["files"])
            return {
                "files": files,
                "summary": "两个隔离工作包已合并，等待独立评审和测试。",
            }
        result = await member("实现者", prompt)
        for i in range(2):
            critique = await member(
                "证据审查者",
                prompt
                + "\n审查候选实现，返回 summary、issues 数组；每项含 severity(blocking|advisory),requirement,file,quote,verification,description。只有有据阻断项才要求修复。候选："
                + json.dumps(result, ensure_ascii=False),
                readonly=True,
            )
            issues = critique.get("issues", [])
            blocking = [
                x
                for x in issues
                if isinstance(x, dict)
                and x.get("severity") == "blocking"
                and isinstance(x.get("quote"), str)
                and x["quote"].strip()
                and x["quote"] in result.get("files", {}).get(x.get("file"), "")
                and x.get("requirement")
                and x.get("verification")
            ]
            self.artifact(
                record,
                f"docs/team-review-{i+1}.md",
                "# 内部审查\n\n```json\n"
                + json.dumps(
                    {"issues": issues, "accepted_blockers": blocking},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n```",
            )
            if not blocking:
                return result
            if i == 1:
                raise DomainError("内部审查两轮后仍有有据阻断项，已停止并保留记录")
            result = await member(
                "实现者：据证修复",
                prompt
                + "\n候选与阻断问题："
                + json.dumps(
                    {"candidate": result, "blocking": blocking}, ensure_ascii=False
                ),
            )

    def artifact(self, record, name, text):
        attempt = self.store.get(record["id"])["data"].get("attempt", 0)
        folder = self.root / "artifacts" / record["id"] / f"attempt-{attempt}"
        if isinstance(text, bytes):
            target = safe_path(folder, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(target.suffix + ".stage")
            temp.write_bytes(text)
            temp.replace(target)
        else:
            write_batch(folder, {name: text})
        path = (folder / name).relative_to(root_for(self.project)).as_posix()
        self.store.create(
            "artifact",
            {
                "path": path,
                "name": name,
                "hash": digest(text),
                "node_id": record["id"],
                "round": record["data"]["round"],
            },
            project_id=self.project["id"],
            parent_id=self.id,
        )
        current = self.store.get(record["id"])["data"].get("artifacts", [])
        if path not in current:
            self.store.patch(record["id"], {"artifacts": current + [path]})
        return path

    async def stage(self, record, retest=False):
        definition = record["data"]["definition"]
        kind = definition["kind"]
        saved = self.store.get(record["id"])
        guard = saved["data"].get("interrupted_edit_guard")
        if guard and _legacy_guard_has_only_readonly_parse_failures(self.store, saved, guard):
            # Old guards verified to come only from rejected read-only output
            # are false positives and would otherwise block a valid resume.
            self.store.patch(record["id"], {"interrupted_edit_guard": None})
            self.event(
                "output.recovery_guard_cleared",
                "已核实恢复保护未保护任何已保存草稿，清除误设的草稿变更保护",
                record["id"],
            )
            record = self.store.get(record["id"])
        resolved = []
        if self.data().get("graph", {}).get("loops"):
            index = DependencyIndex(self.records(), self.data()["graph"])
            resolved = [
                {"declared_stage_id": dep, "node_id": source["id"], "stage_id": source["data"]["stage_id"],
                 "attempt": source["data"].get("attempt"), "artifact_version": source["data"].get("artifact_version")}
                for dep in definition.get("depends_on", []) if (source := index.predecessor(record, dep))
            ]
        attempt = self.store.get(record["id"])["data"].get("attempt", 0) + 1
        self.store.patch(
            record["id"],
            {
                "status": "running",
                "started_at": now(),
                "ended_at": None,
                "interrupt_requested": False,
                "decision_request": None,
                "checkpoint_handoff": None,
                **({"resolved_dependencies": resolved} if self.data().get("graph", {}).get("loops") else {}),
                "attempt": attempt,
            },
        )
        self.event("node.started", definition["title"], record["id"])
        try:
            paired_tests = None
            if kind == "implementation" and self.store.get(record["id"])["data"].get("paired_test_publication"):
                async with self.write_lock:
                    paired_test_repair.restore_pending_publication(self, record)
            if kind == "artifact_review":
                self.store.patch(record["id"], {"artifact_targets": artifact_reviews.capture(self, definition)})
            if retest:
                value = {"summary": "保留原有用例，对修复版本重新执行", "files": {}}
            else:
                prompt = (
                    self.context(record)
                    + "\n\n当前阶段指令：\n"
                    + stage_instruction(
                        definition,
                        self.project["data"]["executor"],
                        self.project["data"]["profile"],
                    )
                )
                if correction := definition.get("test_correction_paths"):
                    prompt += (
                        "\n本次仅纠正以下本轮新增测试："
                        + json.dumps(correction, ensure_ascii=False)
                        + "。保留断言强度和已冻结产品接口。只提交实际修改的测试，不需要计划或用例文档。\n"
                        + definition["test_correction_instruction"]
                    )
                previous_error = self.store.get(record["id"])["data"].get("error")
                if previous_error:
                    prompt += (
                        "\n上次执行失败，已保留原输出；请据此纠正交付："
                        + previous_error
                    )
                response_attempts = 3 if kind == "implementation" else 2
                word = self.data()["graph"].get("word_report") or {}
                writes_word = definition.get("logical_stage_id", definition["id"]) == word.get("producer")
                if writes_word:
                    prompt += ("\n最终 Word 将由平台从你提交的 " + word["source"] + " 生成。"
                               "图片单独占一行，使用 ![图题](historical-output:清单内PNG路径)，数据表使用 Markdown 表格。")
                required_reads = definition.get("required_historical_reads", [])
                if required_reads:
                    prompt += "\n本节点提交前须按引用实际读取以下冻结材料。PNG 使用 view_document 查看原图：" + json.dumps(required_reads, ensure_ascii=False)
                format_retries = 0
                guard_retries = 0
                last_retry_steps = 0
                check_failures = 0
                interrupted_edit_guard = self.store.get(record["id"])["data"].get(
                    "interrupted_edit_guard"
                )
                if (interrupted_edit_guard is not None
                        and isinstance(interrupted_edit_guard.get("trigger_call_id"), str)
                        and interrupted_edit_guard["trigger_call_id"]):
                    prompt += (
                        "\n当前仍有草稿变更保护：此前有一次无效输出未执行，可能包含未执行的草稿修改。"
                        "请先核对那次调用与当前草稿：若确有未执行的修改，用 draft.edit 把它补进草稿后再提交；"
                        "若确认原调用没有未执行的修改，可直接提交当前草稿（use_checkpoint=true），"
                        "并在提交 JSON 顶层附加 guard_review 字段，例如 "
                        + json.dumps(
                            {"guard_review": {
                                "call_id": interrupted_edit_guard["trigger_call_id"],
                                "outcome": GUARD_REVIEW_OUTCOME,
                            }},
                            ensure_ascii=False,
                        )
                        + "。不要为解除保护做无意义的修改。"
                    )
                single_draft = kind in {"implementation", "tests"} and definition.get("mode", "single") == "single"
                single_document = kind in {"document", "report"} and definition.get("mode", "single") == "single"
                document_escape_retry = single_document
                coordinate = (self.data()["graph"].get("coordinate_documents") is True
                              and (single_document or kind == "artifact_review" and definition.get("mode", "single") == "single"))
                handed_off = False
                if coordinate and self.data()["graph"].get("document_experts", {}).get("ownership_dispute"):
                    prompt += ('\n若跨角色证据冲突或无法确认负责人，读取依据后可单独提交 '
                               '{"coordination_request":{"reason":"具体争议","refs":["已读引用"]}}。'
                               '权限、预算及用户的业务取舍仍走待确认事项。')
                total_attempts = (
                    response_attempts + int(kind == "implementation") + int(single_draft)
                    + int(document_escape_retry)
                )
                contract = self.project["data"]
                chief = definition.get("id") == "chief" and kind == "implementation"
                if chief and contract.get("require_delegation"):
                    prompt += "\n必须真实委派已声明的只读专家独立核查任务，取得成功回执并核实建议。不得编造调用图或结果。"
                if chief and contract.get("require_code_tests"):
                    prompt += "\n提交独立可运行源码与实际回归测试，不能只交付文档。Python 使用 tests/test_*.py 中的 unittest 用例。"
                for response_attempt in range(total_attempts + int(coordinate)):
                    try:
                        value = (
                            await self.team(record, prompt)
                            if definition.get("mode", "single") != "single"
                            else await self.model(record, BASE, prompt)
                        )
                        value = normalize_file_texts(value)
                        if coordinate and set(value) == {"coordination_request"}:
                            advice = None if handed_off else coordination.dispute(self, record, value["coordination_request"])
                            if not advice:
                                raise NodeIncomplete("相同证据的归属争议仍未解决，已保留专家意见")
                            prompt += "\n" + await coordination.consult(self, record, "ownership_dispute", advice)
                            handed_off = True
                            continue
                        if value.get("status") == "needs_input":
                            if coordinate and not handed_off:
                                advice = await coordination.recover_unread(
                                    self, record, value, definition
                                )
                                if advice:
                                    prompt += "\n" + advice
                                    handed_off = True
                                    continue
                            raise NodeDecision(
                                value, definition["title"], self.providers.secrets()
                            )
                        if value.get("status") in {"blocked", "incomplete", "failed", "error"}:
                            raise NodeIncomplete(
                                "节点明确报告尚未完成，未发布本次文件或完成阶段。"
                                + redact(str(value.get("summary", "")), self.providers.secrets())[:1200]
                            )
                        if (interrupted_edit_guard is not None
                                and interrupted_edit_guard.get("trigger_call_id")
                                and _verified_regression_retry(
                                    self.store, self.store.get(record["id"]), interrupted_edit_guard,
                                    NodeDraft(self, record, Resources()))):
                            self.event("output.recovery_guard_cleared",
                                       "已核实原请求仅为无效回归标签，同版草稿已重新执行回归并通过",
                                       record["id"], trigger_call_id=interrupted_edit_guard["trigger_call_id"])
                            self.store.patch(record["id"], {"interrupted_edit_guard": None})
                            interrupted_edit_guard = None
                        if interrupted_edit_guard is not None:
                            # A guard protects saved draft state from a checkpoint
                            # that might omit an unexecuted edit. The model can
                            # re-issue the edit (later successful draft edit or a
                            # resubmission carrying new files), or explicitly
                            # confirm after reviewing the invalid call that no
                            # pending edit was lost and keep the saved draft.
                            steps = self.store.get(record["id"])["data"].get("tool_steps", [])
                            later_steps = steps[interrupted_edit_guard["tool_steps"]:]
                            saved_draft = NodeDraft(self, record, Resources())
                            saved_revision = saved_draft.status()["revision"]
                            baseline_hash = interrupted_edit_guard.get("files_hash")
                            saved_hash = digest(json.dumps(saved_draft.files, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                            submitted_files = value.get("files")
                            submitted_hash = (
                                digest(json.dumps(submitted_files, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
                                if isinstance(submitted_files, dict) else None
                            )
                            preserves_draft = (
                                isinstance(submitted_files, dict)
                                and all(submitted_files.get(path) == content
                                        for path, content in saved_draft.files.items())
                            )
                            draft_edited = (
                                saved_revision > interrupted_edit_guard["revision"]
                                and any(
                                    step.get("status") == "succeeded"
                                    and "draft:edit" in step.get("effects", [])
                                    for step in later_steps
                                )
                                and isinstance(baseline_hash, str)
                                and saved_hash != baseline_hash
                                and preserves_draft
                            )
                            resubmitted = (
                                isinstance(baseline_hash, str)
                                and preserves_draft
                                and submitted_hash is not None
                                and submitted_hash != baseline_hash
                            )
                            reviewed = _guard_review_confirms_no_pending_edit(
                                interrupted_edit_guard, value
                            )
                            if not (draft_edited or resubmitted or (reviewed and preserves_draft)):
                                error = NodeIncomplete(
                                    "上次无效的工具请求未执行，草稿未产生新修改。"
                                    "若已核对原调用且确认没有未执行的修改，请在提交 JSON 中附加 "
                                    'guard_review={"call_id":"原无效调用标识","outcome":"no_pending_edit"} 后重新提交；'
                                    "若确有未执行的修改，请先用 draft.edit 补进草稿再提交或恢复同一节点。"
                                )
                                error.edit_guard_blocked = True
                                error.guard_call_id = interrupted_edit_guard.get("trigger_call_id")
                                raise error
                            if reviewed and not (draft_edited or resubmitted):
                                self.event(
                                    "output.recovery_guard_cleared",
                                    "模型核对上次无效调用后确认没有未执行的草稿修改，已解除草稿变更保护",
                                    record["id"],
                                    trigger_call_id=interrupted_edit_guard["trigger_call_id"],
                                    review=GUARD_REVIEW_OUTCOME,
                                )
                            self.store.patch(record["id"], {"interrupted_edit_guard": None})
                            interrupted_edit_guard = None
                        deletions = self.stage_deletions(
                            definition, record["data"]["round"], value
                        )
                        self.validate_stage_files(definition, value)
                        if chief and contract.get("require_delegation") and not requirements.delegated(self.records(), record):
                            raise ModelOutputError("本次缺少真实委派回执。请用 delegate 请专家核查已读证据，收到 completed 后再提交，勿模拟委派。")
                        if chief and contract.get("require_code_tests"):
                            paths = (set(file_entries(self.work)) | {p for p, text in value["files"].items() if text.strip()}) - set(deletions)
                            if not requirements.has_source(paths, contract["executor"]):
                                raise ModelOutputError("请提交独立的可运行源码文件，文档中的代码块不能代替源码。")
                            if not any(c["action"] == "regression" for c in self.implementation_checks(record, value["files"], deletions)):
                                raise ModelOutputError("缺少可执行回归测试。请提交与程序对应的测试文件，Python 使用 tests/test_*.py 和 unittest。")
                        if required_reads:
                            missing = coordination.missing_reads(self.store.get(record["id"])["data"], required_reads)
                            if missing:
                                advice = None if handed_off or not coordinate else coordination.handoff(
                                    self, record, "unread_historical_evidence", self.data().get("delivery_reference"),
                                    missing, "由原节点读取以下历史归档及冻结源码后重新提交。",
                                )
                                if not advice:
                                    raise NodeIncomplete("尚未读取确认的历史依据：" + "、".join(missing))
                                prompt += "\n" + advice
                                handed_off = True
                                continue
                        if writes_word and not value["files"].get(word["source"], "").strip():
                            if coordinate and not handed_off:
                                advice = coordination.handoff(
                                    self, record, "missing_word_source", self.data().get("input_revision", 0),
                                    {"submitted": sorted(value["files"]), "expected": word["source"]},
                                    "由原生产节点按确认路径提交 Word 正文。独立审阅和文件校验通过后方可归档。",
                                )
                                if advice:
                                    prompt += "\n" + await coordination.consult(self, record, "missing_word_source", advice)
                                    handed_off = True
                                    continue
                            raise DomainError("缺少约定的 Word 正文源：" + word["source"])
                        if coordinate and kind == "artifact_review" and not handed_off:
                            targets = artifact_reviews.verify_current(self, record, require_reads=False)
                            missing = artifact_reviews.unread_targets(self.store.get(record["id"])["data"], targets)
                            if missing:
                                advice = coordination.handoff(
                                    self, record, "unread_artifacts", targets["version"],
                                    [{"ref": "artifact:" + f["path"], "sha256": f["sha256"]} for f in missing],
                                    "由原独立审阅节点补读以下版本的正文，再提交独立判决和依据。",
                                )
                                if advice:
                                    handed_off = True
                                    prompt += "\n" + advice
                                    continue
                        if kind == "implementation":
                            self.require_settled_tools(record)
                            validation = None
                            for request in self.implementation_checks(
                                record, value["files"], deletions
                            ):
                                validation = await self.check_development_draft(
                                    record, request, submission=True
                                )
                                if not validation["passed"]:
                                    break
                            if validation and not validation["passed"]:
                                draft = NodeDraft(
                                    self, self.store.get(record["id"]), Resources()
                                )
                                reusing_pair = False
                                if (draft.files == value["files"]
                                        and self.project["data"].get("auto_correct_added_tests") is True):
                                    proposal = paired_test_repair.proposal_record(self, record)
                                    reusing_pair = bool(proposal and proposal["data"].get("paired_test_proposal"))
                                draft.save({
                                    "revision": draft.status()["revision"] + (0 if reusing_pair else 1),
                                    "files": value["files"],
                                    "last_check": validation,
                                })
                                if not deletions:
                                    pair = await paired_test_repair.propose(self, record, draft, validation)
                                    if pair:
                                        for check in self.implementation_checks(record, value["files"], []):
                                            evidence = await self.check_development_draft(
                                                record, check, submission=True, paired_tests=pair
                                            )
                                            if (not evidence["passed"] or check["action"] == "regression"
                                                    and (evidence["total"], evidence["skipped"])
                                                    != (validation["total"], validation["skipped"])):
                                                break
                                        else:
                                            if reviewer := await paired_test_repair.review(self, record, pair):
                                                paired_tests = {**pair, "reviewer": reviewer}
                                                break
                                check_name = {
                                    "regression": "原回归",
                                    "syntax": "语法检查",
                                    "short": "短测",
                                }[validation["action"]]
                                if validation.get("infrastructure_failure"):
                                    feedback = (
                                        f"提交前{check_name}未能执行，源码未被评估。"
                                        "这是执行环境问题，不是源码缺陷：不要修改源码。"
                                        "可稍后重试同一检查；若持续失败，请如实说明检查未执行，不要声称通过。\n"
                                        + (validation.get("error") or "")
                                    )
                                    terminal = (
                                        f"节点提交前{check_name}未能执行（非源码缺陷），草稿已保存。"
                                        + (validation.get("error") or "")
                                    )
                                else:
                                    feedback = (
                                        f"提交前{check_name}未通过，请在同一节点继续局部修复。"
                                        "待修文件已保存为草稿。\n"
                                        + (validation.get("error") or validation.get("log") or "")
                                        + "\n" + validation.get("excerpt", "")
                                    )
                                    terminal = (
                                        f"节点提交前{check_name}仍未通过，草稿已保存，可继续同一节点。"
                                        + (" 日志：" + validation["log"] if validation.get("log") else "")
                                    )
                                if definition.get("mode", "single") == "single":
                                    NodeSession(
                                        self.store, self.store.get(record["id"]),
                                        self.providers.secrets(),
                                    ).append("user", feedback, kind="validation_error")
                                check_failures += 1
                                if check_failures >= response_attempts:
                                    raise DomainError(terminal)
                                prompt += "\n" + feedback
                                continue
                        break
                    except DomainError as e:
                        if coordinate and not handed_off and str(e).startswith("需要用户确认：必要资料尚未读取，"):
                            state = self.store.get(record["id"])["data"]
                            refs = state.get("required_unread", [])
                            targets = state.get("artifact_targets", {})
                            available = set(required_reads) | {
                                "artifact:" + f["path"] for t in targets.get("targets", []) for f in t["files"]}
                            if refs and set(refs) <= available:
                                version = [targets.get("version"), self.data().get("delivery_reference")]
                                advice = coordination.handoff(self, record, "known_unread_refs", version,
                                                              sorted(set(refs)), "所需资料已登记，原节点按引用补读后继续。")
                                if advice:
                                    prompt += "\n" + advice
                                    handed_off = True
                                    continue
                        ambiguous = (
                            isinstance(e, (OutputLimitReached, RepeatedOutput))
                            or isinstance(e, ModelOutputError) and getattr(e, "ambiguous_tool_request", False)
                        )
                        if ambiguous and kind == "implementation" and definition.get("mode", "single") == "single":
                            baseline_draft = NodeDraft(self, record, Resources())
                            # Even an empty baseline may hide an intended edit,
                            # so the guard is always recorded. A later re-issue
                            # must then carry new files or a real draft edit.
                            interrupted_edit_guard = {
                                "revision": baseline_draft.status()["revision"],
                                "files_hash": digest(json.dumps(baseline_draft.files, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
                                "tool_steps": len(self.store.get(record["id"])["data"].get("tool_steps", [])),
                                "trigger_call_id": (
                                    self.store.get(record["id"])["data"].get("calls", [])[-1]
                                    if self.store.get(record["id"])["data"].get("calls")
                                    else None
                                ),
                            }
                            self.store.patch(record["id"], {
                                "interrupted_edit_guard": interrupted_edit_guard,
                            })
                        recover_output_limit = (
                            isinstance(e, OutputLimitReached)
                            and kind == "implementation"
                            and definition.get("mode", "single") == "single"
                            and bool(NodeDraft(self, record, Resources()).files)
                        )
                        if isinstance(e, ProviderFailure) and not (
                            isinstance(e, RepeatedOutput) or recover_output_limit
                        ):
                            raise
                        steps = self.store.get(record["id"])["data"].get("tool_steps", [])
                        saved_edit = single_draft and any(
                            step.get("status") == "succeeded" and "draft:edit" in step.get("effects", [])
                            for step in steps[last_retry_steps:]
                        )
                        document_escape = single_document and isinstance(e, InvalidJsonEscape)
                        can_correct = document_escape_retry if document_escape else (
                            format_retries == 0 or (
                                format_retries == 1 and isinstance(e, ModelOutputError) and saved_edit
                            )
                        )
                        if isinstance(e, ModelOutputError) and not can_correct:
                            if coordinate and not handed_off:
                                run = self.data()
                                version = [run.get("candidate_version"), run.get("input_revision", 0),
                                           self.store.get(record["id"])["data"].get("artifact_targets", {}).get("version")]
                                advice = coordination.handoff(
                                    self, record, "format_exhausted", version, {"error_type": type(e).__name__},
                                    "由原节点按原契约重新提交单个合法 JSON。此前未解析的请求没有执行。",
                                )
                                if advice:
                                    prompt += "\n" + await coordination.consult(self, record, "format_exhausted", advice)
                                    handed_off = True
                                    continue
                            raise ModelOutputError(
                                "节点输出格式纠错额度已用完，原始输出和草稿已保留：" + str(e)
                            ) from e
                        guard_blocked = getattr(e, "edit_guard_blocked", False)
                        if guard_blocked and guard_retries >= 1:
                            guard_blocked = False
                        if (
                            (isinstance(e, NodeIncomplete) and not guard_blocked)
                            or isinstance(e, CallTokenBudgetExceeded)
                            or isinstance(e, ResourceLimitExceeded)
                            or check_failures >= response_attempts
                            or (not can_correct and not guard_blocked)
                            or response_attempt == total_attempts - 1
                            or "需要用户确认" in str(e)
                        ):
                            raise
                        if guard_blocked:
                            guard_retries += 1
                        if document_escape:
                            document_escape_retry = False
                        else:
                            format_retries += 1
                            last_retry_steps = len(steps)
                        reissue_tool = isinstance(e, ModelOutputError) and any(
                            marker in str(e)
                            for marker in ("JSON 后附加了额外内容", "工具调用标签")
                        )
                        self.event(
                            "output.retry",
                            "阶段交付校验失败，将纠正当前步骤：" + str(e),
                            record["id"],
                        )
                        retry_advice = (
                            "请纠正输出结构并提交有效交接摘要。已保存的修改用 use_checkpoint=true、files={} 提交；只补尚未保存的必要产物。"
                            if kind in {"implementation", "tests"}
                            else "请纠正输出结构并提交当前阶段需要的 files 和 summary。"
                        )
                        if document_escape and not ambiguous:
                            retry_advice = (
                                "请保留正文和摘要，重新提交一个合法 JSON 对象。"
                                "公式优先写成普通文本；正文中的字面反斜杠须按 JSON 转义。"
                                "不要重复读取资料或把工具请求混入交付对象。"
                            )
                        elif getattr(e, "edit_guard_blocked", False):
                            guard_call_id = getattr(e, "guard_call_id", None) or ""
                            if isinstance(guard_call_id, str) and guard_call_id:
                                retry_advice = (
                                    "草稿变更保护仍在：上次无效的工具请求没有执行，平台无法确认其中是否含未执行的草稿修改。"
                                    "请核对原调用和当前草稿：若确认没有未执行的修改，请提交当前草稿（use_checkpoint=true），"
                                    "并在 JSON 顶层附加 "
                                    + json.dumps(
                                        {"guard_review": {
                                            "call_id": guard_call_id,
                                            "outcome": GUARD_REVIEW_OUTCOME,
                                        }},
                                        ensure_ascii=False,
                                    )
                                    + "；若确有未执行的修改，先用 draft.edit 把它补进草稿后再提交。"
                                    "不要为解除保护做无意义的修改，也不要遗漏草稿中的文件。"
                                )
                            else:
                                retry_advice = (
                                    "草稿变更保护仍在：请先用 draft.edit 把原无效调用中未执行的修改补进草稿，再提交检查点。"
                                )
                        elif isinstance(e, IncompleteDecisionOutput):
                            retry_advice = (
                                "上条进度摘要不会发给用户。若能继续，请完成当前步骤并正常提交；"
                                "确实需要外部资料或业务决定时，在 decision_request.question 写明具体问题，"
                                "并给出原因。不要把已有草稿状态当成待答复事项。"
                            )
                        elif recover_output_limit:
                            retry_advice = (
                                "供应商明确报告单次输出触顶。未完成的请求不能视为已执行。"
                                "现在只提交一个简短 JSON 对象：若已有确切代码锚点，只用 draft.edit.replace 修改一处；"
                                "缺少锚点时，用 read 请求一个具体符号或短行段。不要重写文件，不输出文字说明。"
                            )
                        elif getattr(e, "rejected_short_check_tag", False) and single_draft:
                            if (self.project["data"].get("delivery_entry")
                                    and config_for(self.project["data"]).short_args is not None):
                                retry_advice = (
                                    "短测请求未执行。请用单独的合法 JSON 重新发起短测，"
                                    "通过原有参数校验，等待真实结果，不要为纠正格式改写草稿。"
                                    + examples.draft_example("short", self.project["data"]["executor"])
                                )
                            else:
                                retry_advice = "短测请求未执行，当前没有已配置的短测入口。不要重发短测、改写草稿来消除格式错误或声称短测已通过。"
                        elif getattr(e, "rejected_regression_tag", False) and single_draft:
                            retry_advice = (
                                '回归标签未执行。请按下面的格式单独重发回归检查，'
                                '等待真实结果后再提交。无需为修正格式改写草稿。'
                            )
                        elif ambiguous:
                            retry_advice = (
                                "无法确定上次未执行的请求是否包含源码修改，保留草稿保护。"
                                "只有在你明确知道原本要执行什么、且符合当前授权时，才单独重发合法 JSON，等待真实回执。"
                                "如果不能确定原意，说明缺少的证据并停下；不要猜测，不要为解除保护做无意义的修改。"
                            )
                        elif reissue_tool:
                            retry_advice = (
                                "上一条格式无效响应中的工具请求没有执行。请只返回一个完整 JSON 对象，不要附加说明或多个动作；"
                                "等待实际结果后再继续，不要声称未执行的修改已经保存或测试通过。"
                            )
                        elif kind == "implementation" and not NodeDraft(self, record, Resources()).files:
                            retry_advice = (
                                "当前没有已保存的草稿，不得声称提交检查点。请纠正输出结构并继续当前节点，用合法的单个 JSON 请求工具，"
                                "等待实际结果后局部修改并保存草稿、自测。不要通过提交无关文档来填充 files。"
                            )
                        elif kind == "tests" and not NodeDraft(self, record, Resources()).files:
                            retry_advice = (
                                "当前测试节点无草稿，省略 use_checkpoint。请阅读冻结候选，在 files 里提交实际新增的测试及摘要；"
                                "确有资料缺项时，按待确认事项格式提出具体问题。"
                            )
                        retry_executor = self.project["data"]["executor"]
                        if isinstance(e, IncompleteDecisionOutput):
                            retry_advice += examples.example(
                                "clarification only when a genuine user decision blocks progress",
                                examples.CLARIFY_DRAFT_RETRY,
                            )
                        elif getattr(e, "rejected_short_check_tag", False) and single_draft:
                            # Only the configured short example above is appropriate here.
                            if not (self.project["data"].get("delivery_entry")
                                    and config_for(self.project["data"]).short_args is not None):
                                retry_advice += examples.example(
                                    "clarification only if the missing prerequisite blocks progress",
                                    examples.CLARIFY_DRAFT_RETRY,
                                )
                        elif getattr(e, "rejected_regression_tag", False) and single_draft:
                            retry_advice += examples.draft_example("regression", retry_executor)
                        elif (edit_shape := getattr(e, "draft_edit_format_hint", None)) and single_draft:
                            retry_advice += examples.draft_example(edit_shape, retry_executor)
                        elif recover_output_limit:
                            retry_advice += examples.draft_example("replace", retry_executor)
                        elif ambiguous or reissue_tool:
                            retry_advice += examples.example(
                                "clarification only if missing evidence or authorization blocks progress; do not guess an action",
                                examples.CLARIFY_DRAFT_RETRY,
                            )
                        elif getattr(e, "edit_guard_blocked", False):
                            # The guard-release instruction above is exact and complete.
                            pass
                        elif single_draft and kind == "implementation":
                            if NodeDraft(self, record, Resources()).files:
                                retry_advice += examples.draft_example("checkpoint", retry_executor)
                            else:
                                retry_advice += examples.example(
                                    "clarification only if missing evidence or authorization blocks progress",
                                    examples.CLARIFY_DRAFT_RETRY,
                                )
                        else:
                            retry_advice += examples.stage_example(
                                kind, definition.get("logical_stage_id") or definition["id"],
                                retry_executor, self.project["data"]["profile"],
                            )
                        if (
                            kind == "tests" and self.project["data"]["profile"] in {"standard", "light"}
                        ):
                            retry_advice += (
                                "测试说明只能写 docs/test-plan.md 或 docs/test-cases.md，"
                                "其他观察放入这两份文档。只新增测试，不覆盖原回归测试。"
                            )
                        if self.store.get(record["id"])["data"].get("session_id"):
                            NodeSession(
                                self.store, record, self.providers.secrets()
                            ).append(
                                "user",
                                "平台交付校验失败：" + str(e) + "。" + retry_advice,
                                kind="format_retry" if isinstance(e, (ModelOutputError, OutputLimitReached, RepeatedOutput)) else "validation_error",
                            )
                        prompt += (
                            "\n前次响应未能提交可用产物，原因："
                            + str(e)
                            + "。"
                            + retry_advice
                        )
                else:
                    raise DomainError("节点提交尝试达到总上限，草稿和日志已保留")
                self.require_settled_tools(record)
                files = value["files"]
                produced_artifacts = []
                if writes_word:
                    blob = word_reports.render(self, files[word["source"]])
                    produced_artifacts.append(self.artifact(record, "outputs/" + word["filename"], blob))
                for path, content in files.items():
                    if kind != "implementation" and path.startswith(
                        ("docs/", "assets/")
                    ):
                        produced_artifacts.append(self.artifact(record, path, content))
                products = {
                    p: t
                    for p, t in files.items()
                    if kind == "implementation"
                    or not p.startswith(("docs/", "assets/"))
                }
                if products or deletions:
                    async with self.write_lock:
                        import difflib

                        if paired_tests:
                            draft = NodeDraft(self, record, Resources())
                            if paired_tests["scope"] != paired_test_repair.scope(
                                self, record, draft.status()["revision"], draft.files
                            ):
                                raise NodeIncomplete("配对复验后草稿、测试或要求已变化，未发布")
                            products = {**products, **paired_tests["files"]}
                            paired_test_repair.prepare_publication(self, record, paired_tests)
                            self.event("test.paired_retest_passed", "配对复验通过，沿常规流程提交实现与新增测试",
                                       record["id"], expert_id=paired_tests["expert"],
                                       reviewer_id=paired_tests["reviewer"],
                                       scope=paired_tests["scope"], draft_revision=paired_tests["revision"],
                                       test_paths=sorted(paired_tests["files"]))
                        changes = []
                        for name, content in products.items():
                            target = safe_path(self.work, name)
                            old = (
                                target.read_text(encoding="utf-8")
                                if target.exists()
                                else ""
                            )
                            diff = "".join(
                                difflib.unified_diff(
                                    old.splitlines(True),
                                    content.splitlines(True),
                                    fromfile="a/" + name,
                                    tofile="b/" + name,
                                )
                            )
                            if diff:
                                changes.append(
                                    {
                                        "path": name,
                                        "status": (
                                            "modified" if target.exists() else "added"
                                        ),
                                        "diff": diff[:100000],
                                    }
                                )
                        targets = [
                            (name, safe_path(self.work, name)) for name in deletions
                        ]
                        project_work = root_for(self.project) / "workspace"
                        if any(
                            safe_path(project_work, name).exists() for name in deletions
                        ):
                            raise DomainError(
                                "需要用户确认：项目工作目录出现同名成果文件，请先处理冲突"
                            )
                        if any(
                            not target.is_file() or target != self.work.resolve() / name
                            for name, target in targets
                        ):
                            raise DomainError("只允许删除本轮候选中的普通成果文件")
                        if products:
                            write_batch(self.work, products)
                        for name, target in targets:
                            old = target.read_text(encoding="utf-8", errors="replace")
                            target.unlink()
                            diff = "".join(
                                difflib.unified_diff(
                                    old.splitlines(True),
                                    [],
                                    fromfile="a/" + name,
                                    tofile="/dev/null",
                                )
                            )
                            changes.append(
                                {
                                    "path": name,
                                    "status": "deleted",
                                    "diff": diff[:100000],
                                }
                            )
                        self.store.patch(record["id"], {"file_changes": changes})
                        self.event(
                            "files.written",
                            "已记录 " + str(len(changes)) + " 个文件变更",
                            record["id"],
                            changes=[
                                {"path": item["path"], "status": item["status"]}
                                for item in changes[:100]
                            ],
                        )
                if value.get("requirements") and kind == "requirements":
                    self.update(requirements=value["requirements"])
            result = {
                "status": "completed",
                "summary": str(value.get("summary", "阶段完成")),
                "ended_at": now(),
            }
            if paired_tests:
                result["paired_test_publication"] = None
            if kind in {"document", "report"}:
                result["produced_artifacts"] = produced_artifacts
            if kind == "artifact_review":
                targets = artifact_reviews.verify_current(self, record)
                result.update(verdict=value["verdict"], issues=value.get("issues", []), artifact_version=targets["version"])
            if kind == "review":
                result.update(
                    verdict=value["verdict"],
                    issues=value.get("issues", []),
                    code_version=self.data()["candidate_version"],
                )
            if kind == "tests":
                data = self.data()

                def test_output(line):
                    self.event(
                        "test.output",
                        redact(
                            line[:2000],
                            list(database.environment(self.store, self.id).values())[
                                -1:
                            ],
                        ),
                        record["id"],
                    )

                def test_started(command):
                    self.event(
                        "test.command_started",
                        "开始执行候选代码测试",
                        record["id"],
                        command=command,
                    )

                settings = data.get("acceptance_profile") if retest else None
                if settings:
                    test_root = Path(data["candidate_snapshot"])
                    test = await acceptance.verify(
                        self.root,
                        data,
                        settings,
                        on_output=test_output,
                        on_command=test_started,
                    )
                else:
                    test_root = self.work
                    test = await self.execute_frozen(
                        Path(data["candidate_snapshot"]),
                        include_new_tests=True,
                        mode=data["execution_mode"],
                        timeout=data["budget"]["test_timeout"],
                        on_output=test_output,
                        runtime_env=database.environment(self.store, self.id),
                        on_command=test_started,
                    )
                tests_hash = digest(
                    json.dumps(self.suite_manifest(test_root), sort_keys=True)
                )
                result.update(
                    test_result=tagged_test_result(test),
                    test_result_attempt=attempt,
                    code_version=data["candidate_version"],
                    tests_hash=tests_hash,
                )
                result["summary"] = (
                    f"实际运行 {test['total']} 条测试，跳过 {test['skipped']}，通过：{test['passed']}"
                )
                if test_result_infrastructure_failure(test):
                    result["summary"] = (
                        "测试进程未能执行（进程异常结束且无输出，测试未被评估）"
                    )
                if test.get("integrity_changes"):
                    result["summary"] = (
                        "受测文件在验收期间发生变化，交付已阻止："
                        + "、".join(test["integrity_changes"])
                    )
                self.artifact(
                    record, "logs/test-execution.txt", test["log"].encode("utf-8")
                )
                self.artifact(
                    record,
                    "docs/test-execution.md",
                    "# 测试执行\n\n```json\n"
                    + json.dumps(
                        {**result, "commands": test["commands"]},
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n```\n\n见原始日志。",
                )
            self.store.patch(record["id"], result)
            if kind in {"review", "tests", "artifact_review"}:
                issue_ledger.sync(self.store, [self.store.get(record["id"])])
            self.event("node.completed", result["summary"], record["id"])
        except asyncio.CancelledError:
            self.store.patch(
                record["id"],
                {
                    "status": "interrupted",
                    "error": "节点已中断，可追加指令后重新执行",
                    "ended_at": now(),
                },
            )
            self.event("node.interrupted", "节点调用或测试进程已停止", record["id"])
        except NodeDecision as decision:
            NodeSession(self.store, record, self.providers.secrets()).human_question(
                decision.request
            )
            self.store.patch(
                record["id"],
                {
                    "status": "needs_input",
                    "decision_request": decision.request,
                    "error": "",
                    "pending_tool_step": None,
                    "ended_at": now(),
                },
            )
            self.event(
                "node.needs_input",
                str(decision),
                record["id"],
                decision=decision.request,
            )
        except Exception as error:
            message = (
                str(error)
                if isinstance(error, DomainError)
                else "节点内部错误，请查看调用和执行记录"
            )
            status = (
                "needs_input"
                if isinstance(error, LoopBudgetExceeded)
                else "failed"
                if isinstance(error, NodeIncomplete)
                else "waiting_provider"
                if isinstance(error, ProviderFailure)
                else (
                    "needs_input"
                    if "需要用户确认" in message
                    else (
                        "budget_exhausted"
                        if "预算" in message
                        else (
                            "environment_required"
                            if any(
                                s in message for s in ("缺少", "隔离执行", "环境待配置")
                            )
                            else "failed"
                        )
                    )
                )
            )
            if isinstance(error, DomainError) and not isinstance(
                error, ProviderFailure
            ):
                session_id = self.store.get(record["id"])["data"].get("session_id")
                if session_id:
                    NodeSession(self.store, record, self.providers.secrets()).append(
                        "user",
                        "平台未接纳上次阶段交付，原结果已保留。请修正以下错误后再提交：\n"
                        + message,
                        kind="validation_error",
                    )
            self.store.patch(
                record["id"], {"status": status, "error": message, "ended_at": now()}
            )
            self.event(
                "node.needs_input" if status == "needs_input" else "node.failed",
                message,
                record["id"],
            )
        finally:
            if self.store.get(record["id"])["data"].get("coordination_decisions"):
                coordination.finish(self, record)
            self.stage_report(record)

    def stage_report(self, record):
        data = self.store.get(record["id"])["data"]
        lines = [
            f"# {data['definition']['title']} · 阶段报告",
            f"状态：{data['status']} · 轮次：{data['round']}",
            data.get("summary", data.get("error", "")),
        ]
        if data.get("resolved_dependencies"):
            lines += ["## 本次实际上游实例"] + [
                f"- {item['declared_stage_id']}：节点 {item['node_id']}（{item['stage_id']}，尝试 {item.get('attempt')}）"
                for item in data["resolved_dependencies"]
            ]
        lines += ["## 产物"]
        report_folder = (
            self.root
            / "artifacts"
            / record["id"]
            / f"attempt-{data.get('attempt',0)}"
            / "reports"
        )
        lines += [
            f"- [{Path(p).name}]({Path(os.path.relpath(root_for(self.project)/p,report_folder)).as_posix()})"
            for p in data.get("artifacts", [])
            if "/reports/" not in p
        ]
        lines += ["## 调用记录"] + [
            f"- 调用 ID：`{c}`（工作台可查看实际输入、可见输出和用量）"
            for c in data.get("calls", [])
        ]
        if checks := data.get("submission_checks"):
            lines += ["## 提交前自检"]
            for check in checks:
                # A blocked process never evaluated the source; the report must
                # name the environment instead of asserting a failed check.
                result = (
                    "通过" if check["passed"]
                    else "未能执行（环境）" if check.get("infrastructure_failure")
                    else "未通过"
                )
                detail = check.get("error") or check.get("log") or ""
                label = {"regression": "回归或构建", "syntax": "语法检查", "short": "短测"}[check["action"]]
                lines.append(f"- 尝试 {check['attempt']} · {label} · {result} {detail}")
        if data.get("required_unread"):
            lines += [
                "## 缺少的必要资料",
                *[f"- {item}" for item in data["required_unread"]],
            ]
        if decision := data.get("decision_request"):
            lines += ["## 待用户确认", decision["question"], decision["reason"]]
            lines += [f"- {option}" for option in decision["options"]]
        self.artifact(record, "reports/stage.md", "\n\n".join(lines))

    def require_settled_tools(self, record):
        unresolved = self.store.get(record["id"])["data"].get("interrupted_tool_step") or {}
        if unresolved.get("effects") or set(unresolved.get("operations", [])) & {
            "draft", "check", "web_search",
        }:
            raise DomainError(
                "需要用户确认：有副作用的工具结果仍未知，请核对日志后明确允许重试，不能直接交付",
                409,
            )

    def validate_stage_files(self, definition, value):
        if definition["kind"] == "artifact_review":
            if (value.get("files") != {} or value.get("delete_files")
                    or value.get("verdict") not in {"pass", "changes_requested"}
                    or not isinstance(value.get("issues", []), list)
                    or any(not isinstance(issue, dict) for issue in value.get("issues", []))):
                raise DomainError("产物审阅只读，只可提交 verdict、issues、summary 和空 files")
            return
        kind, files = definition["kind"], value["files"]
        if kind == "tests" and definition.get("test_correction_paths"):
            self.validate_draft_files(definition, files)
            return
        if kind == "implementation":
            if files:
                self.validate_implementation_files(definition, files)
        for path, content in files.items():
            if any(
                secret and secret in content
                for secret in self.providers.secrets()
            ):
                raise DomainError("模型输出包含实际凭证，已拒绝写入")
            if kind == "implementation":
                continue
            if kind == "tests":
                if not (
                    path.startswith(("tests/", "src/test/"))
                    or path in {"docs/test-plan.md", "docs/test-cases.md"}
                ):
                    raise DomainError("测试者只能写测试与测试文档")
                existing = safe_path(self.work, path)
                if (
                    existing.exists()
                    and path.startswith(("tests/", "src/test/"))
                    and existing.read_text(encoding="utf-8") != content
                ):
                    raise DomainError("禁止覆盖既有回归测试，请新增用例文件")
            elif not (path.startswith("docs/") or path.startswith("assets/")):
                raise DomainError("评审/文档角色只写文档和图形资源")
        concise_profile = self.project["data"].get("profile") in {"patch", "adaptive", "direct"}
        if (
            kind == "tests"
            and not concise_profile
            and not {"docs/test-plan.md", "docs/test-cases.md"} <= files.keys()
        ):
            raise DomainError("测试交付缺少计划或用例说明")
        if (
            kind not in {"implementation", "tests"}
            and not (concise_profile and kind == "review")
            and not any(
                p.startswith("docs/") and Path(p).suffix in {".md", ".html", ".txt"}
                for p in files
            )
        ):
            raise DomainError("阶段缺少可阅读的中间文档")
        if kind == "requirements" and (
            not isinstance(value.get("requirements"), list)
            or not value["requirements"]
        ):
            raise DomainError(
                "需求分析缺少编号、条目与验收标准的 requirements 清单"
            )
        if kind == "review" and value.get("verdict") not in {
            "pass",
            "changes_requested",
        }:
            raise DomainError("评审需要明确 verdict")

    def stage_deletions(self, definition, round_number, value):
        files, deletions = value.get("files"), value.get("delete_files", [])
        if not isinstance(deletions, list) or not all(
            isinstance(name, str) for name in deletions
        ):
            raise DomainError("delete_files 须为相对路径列表")
        summary_only = (
            files == {}
            and definition.get("kind") in {"review", "tests", "artifact_review"}
            and self.project["data"].get("profile") in {"patch", "adaptive", "direct"}
        )
        if not summary_only and (files != {} or not deletions):
            validate_files(files)
        if deletions and (
            round_number < 2 or definition.get("id") != f"fix_{round_number}"
        ):
            raise DomainError("只有平台安排的返工节点可以删除已授权成果文件")
        allowed = set(definition.get("removable_outputs", [])) & set(
            self.project["data"].get("delivery_outputs", [])
        )
        owned = definition.get("owned_files", [])
        if owned:
            allowed.intersection_update(owned)
        folded = {name.casefold() for name in files}
        if len(deletions) != len(set(deletions)) or any(
            name not in allowed
            or name.casefold() in folded
            or name.casefold().startswith(("tests/", "src/test/", "docs/"))
            for name in deletions
        ):
            raise DomainError("仅允许修复节点显式删除已授权的同名成果文件")
        return deletions

    async def plan_repair(self, record, prompt):
        for attempt in range(2):
            try:
                value = await self.model(record, BASE, prompt)
                if value.get("status") == "needs_input" and not (
                    set(value) - {"status", "decision_request", "reason", "required_unread"}
                ):
                    return value
                extra = set(value) - {
                    "action", "reason", "focus", "mode", "required_unread",
                }
                if extra or value.get("action") not in (
                    "repair_code", "review_candidate", "audit_tests", "needs_input",
                ):
                    raise ModelOutputError("返工规划须提交受支持的决策字段，不应提交源码")
                return value
            except ModelOutputError as error:
                if attempt:
                    raise ModelOutputError(
                        "返工规划连续两次未返回有效决策 JSON，原始输出和证据已保留"
                    ) from error
                notice = (
                    "上一答复未被平台接纳。只返回一个合法 JSON 对象，"
                    "例如 {\"action\":\"repair_code\",\"reason\":\"从日志可定位\","
                    "\"focus\":\"最小修复范围\",\"mode\":\"single\"}。"
                    "省略正文说明、文件和执行声明。"
                )
                self.event("output.retry", str(error), record["id"])
                if self.store.get(record["id"])["data"].get("session_id"):
                    NodeSession(self.store, record, self.providers.secrets()).append(
                        "user", notice, kind="validation_error"
                    )
                prompt += "\n" + notice

    def direct_repair_plan(self, round, candidate, reviews, test_result, log_path, log):
        if (
            not candidate
            or not reviews
            or not all(
                item["data"].get("verdict") == "pass"
                and item["data"].get("code_version") == candidate
                and not item["data"].get("required_unread")
                for item in reviews
            )
            or not test_result
            or test_result.get("passed") is not False
            or test_result.get("exit_codes") != [1]
            or not test_result.get("total")
            or test_result.get("integrity_changes")
            or not log_path
        ):
            return None
        failures = sorted(set(re.findall(
            r"^(?:(?:ModuleNotFound|Import|Name|Attribute|Type|Indentation|Syntax)Error): .{1,500}$",
            log, flags=re.MULTILINE,
        )))
        if not failures:
            return None
        signature = digest(json.dumps(failures, ensure_ascii=False))
        if any(
            item["data"]["round"] < round
            and (item["data"].get("decision") or {}).get("failure_signature") == signature
            for item in self.records()
        ):
            return None
        return {
            "action": "repair_code",
            "mode": "single",
            "strategy": "direct_regression_repair",
            "reason": "同一冻结候选已通过评审，回归日志有明确的导入或运行异常，直接交给实现节点定位并局部修复。",
            "test_log": log_path,
            "failure_signature": signature,
        }

    async def repair(self):
        if git_objects.manifest(self.work):
            # Archived run workspaces are virtual snapshots. Restore the writable
            # checkout before any repair draft or seal can observe its old index.
            materialize_workspace(self.work)
        data = self.data()
        graph = data["graph"]
        adaptive = self.project["data"]["profile"] == "adaptive"
        loop = graph.get("feedback_loop") or {}
        upstream_repair = data.get('upstream_repair') or {}
        upstream_repair_round = upstream_repair.get('round')
        delivery_repair_round = data.get("repair_delivery_until_round") or upstream_repair_round
        max_rounds = data["budget"]["max_rounds"]
        if adaptive:
            max_rounds = min(max_rounds, max(loop.get("max_rounds", 1), delivery_repair_round or 1))
        if delivery_repair_round:
            max_rounds = min(max_rounds, delivery_repair_round)
        reviews = [
            r
            for r in self.records()
            if r["data"]["round"] == 1
            and r["data"]["definition"]["kind"] == "review"
            and not r["data"].get("member_of")
        ]
        tests = [
            r
            for r in self.records()
            if r["data"]["round"] == 1 and r["data"]["definition"]["kind"] == "tests"
        ]
        for round in range(1, max_rounds + 1):
            if (upstream_repair_round and data.get('sealed_round', 1) < round
                    < upstream_repair_round):
                # A new audit supersedes an unfinished older repair plan.
                continue
            if round > 1:
                if round == data.get("sealed_round", 1) + 1:
                    verified = next(
                        (
                            r
                            for r in reversed(self.records())
                            if r["data"]["stage_id"].startswith("verification_")
                            and r["data"].get("code_version")
                            == data.get("candidate_version")
                            and r["data"].get("test_result")
                        ),
                        None,
                    )
                    if verified:
                        # Keep the configured test node definition for future repair rounds.
                        tests = [*tests, verified]
                evidence = json.dumps(
                    {
                        "reviews": [feedback.stage_reference(r) for r in reviews],
                        "tests": [feedback.stage_reference(r) for r in tests],
                        "issues": issue_ledger.summary(self.store, self.id, self.data().get("candidate_version")),
                        "delivery_check": feedback.delivery_reference(self.data().get("delivery_check")),
                    },
                    ensure_ascii=False,
                )
                observed = run_evidence(self.project, self.store.get(self.id), tests)
                test_log = observed["test_log"]
                delivery_check = self.data().get("delivery_check") or {}
                if adaptive and loop and not data.get("repair_delivery_until_round") and not (
                    any(
                        r["data"]["definition"].get("feedback_source", r["data"]["stage_id"]) in loop["sources"]
                        and r["data"].get("verdict") != "pass"
                        for r in reviews
                    )
                    or any(
                        r["data"]["definition"].get("feedback_source", r["data"]["stage_id"]) in loop["sources"]
                        and not (r["data"].get("test_result") or {}).get("passed")
                        for r in tests
                    )
                    or delivery_check.get("passed") is False
                ):
                    self.update(
                        status="needs_input",
                        message=(
                            "未通过项不在已确认的自动返工范围内，请核对验收证据"
                            + (
                                "；其中测试进程未能执行（环境），源码未被评估"
                                if any(
                                    (r["data"].get("test_result") or {}).get("infrastructure_failure")
                                    for r in tests
                                )
                                else ""
                            )
                        ),
                    )
                    return
                regression_log = ""
                if observed["supplemental_checks"]:
                    evidence += "\n同一冻结候选的独立补测记录：\n" + json.dumps(
                        observed["supplemental_checks"], ensure_ascii=False
                    )
                can_review_candidate = bool(
                    reviews
                    and observed["tests"]
                    and observed["tests"].get("passed")
                    and delivery_check.get("passed", True)
                )
                for label, path in (
                    ("真实测试日志", test_log),
                    (
                        "交付实跑日志",
                        (
                            None
                            if data.get("experiment_jobs")
                            else delivery_check.get("log")
                        ),
                    ),
                ):
                    if not path:
                        continue
                    try:
                        excerpt = safe_path(root_for(self.project), path).read_text(
                            encoding="utf-8", errors="replace"
                        )
                        if len(excerpt) > 3000:
                            excerpt = (
                                excerpt[:700] + "\n[中间日志省略]\n" + excerpt[-2300:]
                            )
                        excerpt = redact(excerpt, self.providers.secrets())
                        if label == "真实测试日志":
                            regression_log = excerpt
                        evidence += f"\n{label}摘要（完整日志见 evidence:{path}）：\n" + feedback.failure_excerpt(excerpt)
                    except OSError:
                        pass
                definition = planning_node(round)
                plan_node = self.ensure_node(definition, round)
                plan = plan_node["data"]
                input_revision = data.get("input_revision", 0)
                clarified = (
                    plan.get("decision", {}).get("action") == "needs_input"
                    and plan.get("decision_input_revision", 0) != input_revision
                )
                if plan["status"] != "completed" or clarified:
                    self.store.patch(
                        plan_node["id"],
                        {
                            "status": "running",
                            "started_at": now(),
                            "ended_at": None,
                            "attempt": plan.get("attempt", 0) + 1,
                        },
                    )
                    self.event("node.started", definition["title"], plan_node["id"])
                    guidance = data.get("instruction")
                    prompt = overall_plan(self.project["data"], data, definition, round) + "\n根据真实证据决定 action=repair_code|audit_tests|needs_input，reason，focus，mode=single|challenge。测试与原要求疑似冲突时选 audit_tests，由独立只读分支核查，不默认改实现迎合断言。尚未解决的需求/契约歧义必须 needs_input，禁止修改验收标准。\n"
                    if can_review_candidate:
                        prompt += "当前冻结候选已有通过的测试。如果新增证据足以复审，且没有需要先改代码的缺陷，选择 action=review_candidate。在原候选上复审和沿用同版通过的测试。用户已经明确允许暂缓的独立范围按约定记录。\n"
                    if delivery_check.get("candidate_conflicts"):
                        prompt += "若冲突仅来自候选副本中的同名成果，选择 repair_code，修复节点可显式删除这些结果文件并重新验收。\n"
                    if guidance:
                        prompt += "\n用户追加的说明：\n" + guidance + "\n"
                    if self.project["data"].get("delivery_entry"):
                        prompt += "\n已确认的交付配置（核对精确路径和列规则）：\n" + json.dumps({
                            "entry": self.project["data"]["delivery_entry"],
                            "outputs": self.project["data"].get("delivery_outputs", []),
                            "execution": config_for(self.project["data"]).model_dump(mode="json"),
                        }, ensure_ascii=False) + "\n"
                    decision = None
                    if round == upstream_repair_round:
                        decision = {
                            'action': 'repair_code', 'mode': 'single',
                            'reason': '独立核查确认上游成果有误：' + str(upstream_repair.get('reason', ''))[:1600],
                            'focus': ('澄清记录 ' + str(upstream_repair.get('report_id', ''))
                                      + '；独立核查 ' + str(upstream_repair.get('audit_node_id', ''))
                                      + '；可复核反例：' + str(upstream_repair.get('counterexample', ''))[:1600]
                                      + '。修复当前候选，保留原要求及全部受保护测试。'),
                        }
                    if (not decision and round == delivery_repair_round
                            and data.get("repair_delivery_confirmed_scope")):
                        decision = {
                            "action": "repair_code", "reason": "已确认按追加指令修复本次交付缺陷",
                            "focus": guidance, "mode": "single",
                        }
                    if (
                        not decision and not clarified
                        and not plan.get("decision")
                        and not plan.get("interrupted_tool_step")
                        and not plan.get("pending_tool_step")
                        and not delivery_check
                        and round == data.get("sealed_round", 1) + 1
                    ):
                        decision = self.direct_repair_plan(
                            round, data.get("candidate_version"), reviews,
                            observed["tests"], test_log, regression_log,
                        )
                    try:
                        if decision:
                            self.event(
                                "repair.routed_directly", decision["reason"], plan_node["id"],
                                test_log=test_log,
                            )
                        else:
                            if plan.get("decision"):
                                NodeSession(self.store, self.store.get(plan_node["id"]), self.providers.secrets()).append(
                                    "user", prompt,
                                    kind="replan_instruction",
                                    key=f"replan-instruction:{input_revision}",
                                )
                            decision = await self.guarded(
                                plan_node,
                                asyncio.wait_for(
                                    self.plan_repair(plan_node, prompt + evidence),
                                    timeout=300,
                                ),
                            )
                    except asyncio.CancelledError:
                        self.store.patch(
                            plan_node["id"],
                            {"status": "interrupted", "ended_at": now()},
                        )
                        raise
                    except Exception as error:
                        if isinstance(error, asyncio.TimeoutError):
                            error = ProviderFailure(
                                "返工规划已达到 5 分钟时限，可切换模型后恢复；已完成产物和日志保留。"
                            )
                        self.store.patch(
                            plan_node["id"],
                            {
                                "status": "waiting_provider" if isinstance(error, ProviderFailure) else "failed",
                                "error": str(error),
                                "ended_at": now(),
                            },
                        )
                        raise error
                    self.store.patch(
                        plan_node["id"],
                        {
                            "status": "completed",
                            "summary": decision.get("reason", ""),
                            "decision": decision,
                            "decision_input_revision": input_revision,
                            "error": "",
                            "ended_at": now(),
                        },
                    )
                    self.artifact(
                        plan_node,
                        "docs/repair-plan.md",
                        "# 修复规划\n\n```json\n"
                        + json.dumps(decision, ensure_ascii=False, indent=2)
                        + "\n```",
                    )
                    self.stage_report(plan_node)
                    self.event(
                        "node.completed", decision.get("reason", ""), plan_node["id"]
                    )
                else:
                    decision = plan_node["data"]["decision"]
                if decision.get('action') == 'audit_tests':
                    from .test_conflicts import diagnose
                    decision = await diagnose(self, plan_node, decision)
                action = decision.get("action")
                if action == "correct_tests":
                    policy = (self.data().get("project_snapshot") or self.project["data"]).get(
                        "auto_correct_added_tests"
                    ) is True
                    if not decision.get("audit_authorized") or not policy:
                        action = "needs_input"
                        decision = {**decision, "reason": "自动纠正未获本运行策略与独立核查共同授权，测试未修改。"}
                    else:
                        self.update(status="needs_input", message="独立核查确认仅本轮新增测试存在错误，正在按项目策略纠正并重跑完整测试")
                        from .catalog import test_correction_targets
                        targets = test_correction_targets(
                            self.project, self.store.get(self.id), self.records()
                        )
                        requested = decision.get("test_paths")
                        if (not isinstance(requested, list) or not requested
                                or not set(requested) <= set(targets)):
                            self.update(status="needs_input", message="独立核查目标与当前新增测试来源不一致，未自动修改；请检查证据")
                        else:
                            await self.correct_tests({
                                "id": uid(), "paths": sorted(set(requested)),
                                "instruction": decision.get("instruction", ""),
                                "candidate_version": self.data().get("candidate_version"),
                                "require_independent_review": True,
                            })
                        return
                review_only = action == "review_candidate" and can_review_candidate
                if action != "repair_code" and not review_only:
                    self.update(
                        status="needs_input",
                        message=decision.get("reason", "需要用户确认需求或设计"),
                    )
                    return
                original_impl = next(
                    (
                        r
                        for r in self.records()
                        if r["data"]["definition"]["kind"] == "implementation"
                        and (not adaptive or not loop or r["data"]["stage_id"] == loop.get("target"))
                        and not r["data"].get("member_of")
                    ),
                    None,
                )
                if adaptive and not original_impl:
                    self.update(status="needs_input", message="当前拓扑没有可修复执行入口的节点，请由领航提出调整并确认")
                    return
                fix_evidence = (
                    "当前冻结候选 " + str(self.data().get("candidate_version"))
                    + "。领航定位：" + str(decision.get("reason", ""))[:1800]
                    + "\n本轮修复范围：" + str(decision.get("focus", ""))[:1800]
                    + "\n原始评审和实跑日志按证据引用读取。"
                    + "\n未决项见 evidence:issues；旧候选的问题须在当前原文复核。"
                )
                previous_fixes = [
                    r for r in self.records()
                    if r["data"].get("stage_id", "").startswith("fix_")
                    and (r["data"].get("round") or 0) < round
                    and not r["data"].get("member_of")
                ]
                previous_fix = max(
                    previous_fixes, key=lambda r: r["data"].get("round", 0), default=None
                )
                if previous_fix:
                    previous = previous_fix["data"]
                    fix_evidence += (
                        "\n上轮修复交接（历史记录，并非当前文件或验收结论）："
                        + json.dumps({
                            "node_id": previous_fix["id"],
                            "round": previous.get("round"),
                            "status": previous.get("status"),
                            "candidate_version": previous.get("code_version"),
                            "summary": str(previous.get("summary") or "")[:600],
                            "artifacts": (previous.get("artifacts") or [])[-6:],
                        }, ensure_ascii=False)
                        + "。以本轮冻结候选为准，旧草稿和历史工具请求不可重放。"
                    )
                observed_tests = observed["tests"] or {}
                if observed_tests.get("infrastructure_failure"):
                    fix_evidence += (
                        "\n本轮测试进程未能执行（环境），源码未被评估；"
                        "不要据此修改源码或测试。"
                    )
                elif regression_log and not observed_tests.get("passed"):
                    fix_evidence += "\n当前失败的回归摘要：\n" + feedback.failure_excerpt(regression_log)
                    if test_log:
                        fix_evidence += "\n完整日志：evidence:" + test_log
                if delivery_check and not delivery_check.get("passed"):
                    checked_version = delivery_check.get("code_version")
                    current_version = self.data().get("candidate_version")
                    label = (
                        "当前候选交付阻断" if checked_version and checked_version == current_version
                        else "历史候选交付失败，仅供参考，当前候选尚未由该记录验证"
                        if checked_version and current_version
                        else "候选归属未知的历史交付记录，仅供参考"
                    )
                    fix_evidence += "\n" + label + "：" + json.dumps(feedback.delivery_reference(delivery_check), ensure_ascii=False)
                if guidance := data.get("instruction"):
                    fix_evidence += "\n用户本次追加指令：\n" + guidance
                expansion = engineering_round(
                    round, original=original_impl, reviews=reviews, tests=tests, decision=decision,
                    complexity=graph.get("complexity"), delivery_check=delivery_check,
                    fix_evidence=fix_evidence, review_only=review_only, review_evidence=evidence,
                )
                fix = expansion["fix"]
                if not review_only:
                    f = self.ensure_node(fix, round)
                    if f["data"]["status"] == "pending" and f["data"]["definition"].get("fresh_rework_context"):
                        self.store.patch(f["id"], {"definition": {**f["data"]["definition"], "fix_evidence": fix_evidence}})
                        f = self.store.get(f["id"])
                    if not await self.repair_stage(f):
                        return
                    if self.data().get("sealed_round", 1) < round:
                        self.seal(f"repair_{round}")
                        self.update(sealed_round=round)
                updated = []
                for d in expansion["reviews"]:
                    item = self.ensure_node(d, round)
                    if not await self.repair_stage(item):
                        return
                    updated.append(self.store.get(item["id"]))
                reviews = updated
                if review_only:
                    self.update(round=round)
                    if (
                        (not delivery_repair_round or round >= delivery_repair_round)
                        and reviews
                        and tests
                        and all(
                            r["data"].get("verdict") == "pass"
                            and r["data"].get("code_version")
                            == self.data()["candidate_version"]
                            for r in reviews
                        )
                        and tests[-1]["data"].get("test_result", {}).get("passed")
                        and tests[-1]["data"].get("code_version")
                        == self.data()["candidate_version"]
                    ):
                        if await self.deliver() or self.delivery_waiting_for_input():
                            return
                    continue
                if d := expansion["retest"]:
                    t = self.ensure_node(d, round)
                    if not await self.repair_stage(t, retest=True):
                        return
                    tests = [self.store.get(t["id"])]
                self.update(round=round)
            if (
                (not delivery_repair_round or round >= delivery_repair_round)
                and (adaptive or (reviews and tests))
                and all(
                    r["data"].get("verdict") == "pass"
                    and r["data"].get("code_version")
                    == self.data()["candidate_version"]
                    for r in reviews
                )
                and (not tests or (
                    tests[-1]["data"].get("test_result", {}).get("passed")
                    and tests[-1]["data"].get("code_version") == self.data()["candidate_version"]
                ))
            ):
                if adaptive:
                    self.update(adaptive_accepted_candidate=self.data()["candidate_version"])
                if await self.deliver() or self.delivery_waiting_for_input():
                    return
        self.update(
            status="limit_reached",
            message="达到自动开发轮次上限；未通过的验收证据已保留",
        )

    def delivery_waiting_for_input(self):
        data = self.data()
        result = data.get("delivery_check") or {}
        return data["status"] == "delivery_pending" or bool(result.get("workspace_conflicts") or result.get("blocking"))

    async def correct_tests(self, request):
        data = self.data()
        version = request["candidate_version"]
        frozen = Path(data["candidate_snapshot"])
        self.confirm_frozen_candidate()

        def products(root):
            return {
                path: digest(file_bytes(root, path))
                for path in file_entries(root)
                if not path.startswith(("tests/", "src/test/"))
            }
        if (
            version != data.get("candidate_version")
            or products(self.work) != products(frozen)
        ):
            self.update(test_correction=None)
            raise DomainError("运行工作区与获准纠正的冻结候选不一致")
        baseline = Path(data["source_baseline_snapshot"])
        original_tests = self.suite_manifest(baseline)
        current_tests = self.suite_manifest(self.work)
        if any(
            current_tests.get(path) != original_hash
            for path, original_hash in original_tests.items()
        ) or any(
            path in original_tests or path not in current_tests
            for path in request["paths"]
        ):
            self.update(test_correction=None)
            raise DomainError("测试纠正目标已经变化，原回归继续受保护")
        definition = {
            "id": "test_correction_" + request["id"],
            "kind": "tests",
            "title": "纠正新增测试并复验",
            "role": "依据冻结的公共接口纠正测试调用，完整保留原测试和断言",
            "agent_id": "tester",
            "mode": "single",
            "depends_on": [],
            "test_correction_paths": request["paths"],
            "test_correction_instruction": request["instruction"],
        }
        record = self.ensure_node(definition, data.get("round", 1))
        self.update(status="running", message="测试节点正在纠正新增用例")
        if not await self.repair_stage(record):
            return
        result = self.store.get(record["id"])["data"].get("test_result") or {}
        if not result.get("passed"):
            self.update(
                test_correction=None,
                status="failed",
                message=(
                    "纠正后的回归未能执行（环境），源码未被评估；请检查执行环境后重试"
                    if result.get("infrastructure_failure")
                    else "纠正后的完整回归未通过，请检查测试节点日志"
                ),
            )
            return
        from .corrected_test_review import accepted, review
        suite_hash = digest(json.dumps(self.suite_manifest(self.work), sort_keys=True))
        if (self.store.get(record["id"])["data"].get("tests_hash") != suite_hash
                or self.data().get("candidate_version") != version):
            self.update(
                test_correction=None,
                status="needs_input",
                message="回归后测试或候选版本已变化，不能沿用刚才的通过记录",
            )
            return
        self.update(status="running", message="纠正后完整回归通过，正在独立复审原需求")
        if not await review(self, request, request["paths"]):
            self.update(
                test_correction=None,
                status="needs_input",
                message="纠正后独立复审未通过，请查看具体反例并修复；不得沿用旧评审交付",
            )
            return
        if not accepted(self):
            self.update(test_correction=None, status="needs_input",
                        message="纠正后复审证据已失效，不能继续交付")
            return
        reviews = current_reviews(self.records(), version)
        expected = sum(node["kind"] == "review" for node in data["graph"]["nodes"])
        if expected and len(reviews) >= expected and all(
            review["verdict"] == "pass" for review in reviews
        ):
            if await self.deliver() or self.delivery_waiting_for_input():
                self.update(test_correction=None)
                return
            if self.data().get("status") != "running":
                return
        self.update(
            test_correction=None,
            status="needs_input",
            message="纠正后的完整回归已通过，请确认同一候选的评审或交付实跑",
        )

    async def verify_candidate(self):
        data = self.data()
        definition = {
            "id": "verification_" + uid(),
            "kind": "tests",
            "title": "冻结候选复验",
            "role": "使用本地配置的验收入口执行原测试",
            "agent_id": "tester",
            "mode": "single",
            "depends_on": [],
        }
        record = self.new_node(definition, data.get("round", 1))
        self.update(status="running", message="正在复验冻结候选")
        try:
            await self.guarded(record, self.stage(record, retest=True))
            node = self.store.get(record["id"])["data"]
            test = node.get("test_result")
            if (
                self.data().get("cancel_requested")
                or node.get("status") == "interrupted"
            ):
                self.update(
                    status="interrupted", message="冻结候选复验已中断，可重新复验"
                )
            elif test:
                self.update(
                    status="needs_input",
                    message=(
                        "冻结候选原样测试通过，仍需结合评审决定后续修复或交付。"
                        if test["passed"]
                        else "冻结候选复验未能执行（环境）：源码未被评估，请检查执行环境后重试。"
                        if test.get("infrastructure_failure")
                        else "冻结候选原样测试未通过，请在运行诊断查看真实错误。"
                    ),
                )
            else:
                self.update(
                    status="needs_input",
                    message=node.get("error") or "冻结候选复验未完成",
                )
        finally:
            self.update(verification_pending=False)

    def ensure_node(self, definition, round):
        return self.latest().get(definition["id"]) or self.new_node(definition, round)

    async def guarded(self, record, operation):
        task = asyncio.create_task(operation)
        try:
            while not task.done():
                if self.data().get("cancel_requested") or self.store.get(record["id"])[
                    "data"
                ].get("interrupt_requested"):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise asyncio.CancelledError
                await asyncio.sleep(0.2)
            return await task
        except BaseException:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise

    async def repair_stage(self, record, retest=False):
        if record["data"]["status"] == "completed":
            return True
        while self.data().get("pause_requested"):
            if self.data().get("cancel_requested"):
                raise asyncio.CancelledError
            self.update(status="paused", message="返工阶段边界已暂停")
            await asyncio.sleep(0.3)
        self.update(status="running")
        await self.guarded(record, self.stage(record, retest))
        current = self.store.get(record["id"])["data"]
        if current["status"] != "completed":
            self.update(
                status=current["status"],
                message=current.get("error")
                or (
                    "有节点在等待你的答复，可在运行中处理。"
                    if current["status"] == "needs_input"
                    else "返工未完成"
                ),
            )
            return False
        return True

    def confirm_frozen_candidate(self):
        data = self.data()
        recorded = data.get("candidate_bytes_hash")
        if recorded:
            frozen = Path(data["candidate_snapshot"])
            if not frozen.is_dir() or workspace_hash(frozen, verify=True) != recorded:
                raise DomainError("冻结候选文件已变化，无法交付")

    def active_upstream_errors(self):
        from .clarifications import unresolved_upstream_errors
        from .upstream_error_audit import scope_hash
        reports = unresolved_upstream_errors(self.store, self.id)
        decisions = self.data().get('upstream_audits') or {}
        current = []
        for report in reports:
            decision = decisions.get(report['id']) or {}
            if (decision.get('classification') == 'no_error'
                    and decision.get('scope') == scope_hash(self, report)
                    and decision.get('audit_node_id')):
                audit = self.store.get(decision['audit_node_id'], 'node')
                if (audit['parent_id'] == self.id and audit['data'].get('status') == 'completed'
                        and audit['data'].get('audited_scope') == decision['scope']):
                    continue
            current.append(report)
        return current

    async def resolve_upstream_errors(self):
        from .clarifications import validate_pending
        from .upstream_error_audit import diagnose, scope_hash
        for report in self.active_upstream_errors():
            result = await diagnose(self, report)
            if result is None:
                continue
            answer, audit = result
            current_report = validate_pending(self.store, report['id'])
            scope = scope_hash(self, current_report)
            if (current_report['data']['status'] != 'answered'
                    or scope != audit['data'].get('audited_scope')):
                self.update(status='needs_input', message='上游核查完成后依据又发生变化，请按当前版本重新核查')
                return True
            decisions = self.data().get('upstream_audits') or {}
            self.update(upstream_audits={**decisions, report['id']: {
                'classification': answer['classification'], 'scope': scope,
                'audit_node_id': audit['id'],
            }})
            self.event('run.upstream_error_audited', answer['reason'], audit['id'],
                       clarification_id=report['id'], classification=answer['classification'])
            if answer['classification'] == 'no_error':
                continue
            if answer['classification'] == 'uncertain':
                self.update(status='needs_input', message=(
                    '上游报告尚不能独立判定，原候选未放行。澄清记录：' + report['id']
                    + '；核查记录：' + audit['id'] + '；缺少证据：' + answer['counterexample'][:1200]))
                return True
            data = self.data()
            used_rounds = [r['data'].get('round', 1) for r in self.records()
                           if r['data'].get('stage_id', '').startswith(('replan_', 'fix_'))]
            round = max([data.get('sealed_round') or data.get('round', 1),
                         *used_rounds]) + 1
            if round > data['budget']['max_rounds']:
                self.update(status='limit_reached', message=(
                    '独立核查确认上游错误，但自动返工轮次已用尽。澄清记录：' + report['id']))
                return True
            self.update(upstream_repair={
                'round': round, 'report_id': report['id'], 'audit_node_id': audit['id'],
                'reason': answer['reason'], 'counterexample': answer['counterexample'],
                'scope': scope, 'candidate_version': data.get('candidate_version'),
                'input_revision': data.get('input_revision', 0),
            }, status='running', message='独立核查确认错误，进入有界返工与重验')
            await self.repair()
            return True
        return False

    def upstream_error_blocked(self):
        reports = self.active_upstream_errors()
        if not reports:
            return False
        report = reports[0]
        self.update(
            status="needs_input",
            message=("上游澄清报告了可能的错误，尚需独立核实并重验；不能直接交付。"
                     "澄清记录：" + report["id"]),
        )
        return True

    async def deliver(self):
        from .corrected_test_review import accepted
        if self.upstream_error_blocked():
            return False
        if not accepted(self):
            self.update(status="needs_input", message="测试纠正后缺少对应当前候选和测试集的独立复审，不能交付")
            return False
        if problem := artifact_reviews.acceptance_problem(self):
            self.update(status="needs_input", message=problem)
            return False
        self.confirm_frozen_candidate()
        data = self.data()
        project = self.project["data"]
        if requirements.required(project):
            problem = requirements.acceptance_problem(
                project, self.records(), file_entries(Path(data["candidate_snapshot"])), data.get("candidate_bytes_hash")
            )
            if problem:
                self.update(status="needs_input", message=problem)
                return False
        if not data.get("delivery_supplement") and (
            data.get("development_only") or delivery_gap(self.project["data"])
        ):
            self.update(
                status="delivery_pending",
                message=("已完成拓扑内的验收，等待确认交付实跑"
                         if self.project["data"]["profile"] == "adaptive"
                         else "代码评审和测试已通过，等待确认交付实跑"),
            )
            self.event("run.delivery_pending", "冻结候选已通过代码验收，实跑成果待生成")
            return False
        root = root_for(self.project)
        if (
            (data.get("delivery_supplement") or data.get('upstream_repair'))
            and not data.get("delivery_reuse_published")
            and (baseline := self.project["data"].get("workspace_hash"))
            and workspace_hash(root / "workspace", verify=True) != baseline
        ):
            self.update(
                status="delivery_pending",
                message="项目工作区已变动。请先保留改动并恢复运行启动时的工作区，再交付冻结候选。",
            )
            return False
        if not await delivery.verify(self):
            return False
        if spec := data["graph"].get("word_report"):
            word_reports.publish(self, spec)
        self.confirm_frozen_candidate()
        data = self.data()
        version = data["candidate_version"]
        if data.get("delivery_reuse_published"):
            self.update(
                status="passed",
                upstream_repair=None,
                message="冻结候选的必交成果实跑通过并已归档",
                finished_at=now(),
            )
            self.event(
                "run.delivery_completed", "补跑成果已归档到原运行", version=version
            )
            coordination.close_stale(self)
            return True
        frozen = Path(data["candidate_snapshot"])
        snapshot_id = "run-" + self.id
        dest = root / "versions" / snapshot_id
        dest.parent.mkdir(exist_ok=True)
        with safe_temporary(prefix=".publish-", directory=dest.parent) as temporary:
            staged = temporary / "snapshot"
            self.copy_candidate_suite(frozen, staged)
            snapshot_hash = workspace_hash(staged)
            if dest.exists() and workspace_hash(dest, verify=True) != snapshot_hash:
                snapshot_id += "-" + snapshot_hash[:16]
                dest = root / "versions" / snapshot_id
            if not dest.exists():
                snapshot(staged, dest, self.object_store())
            elif workspace_hash(dest, verify=True) != snapshot_hash:
                raise DomainError("同名交付快照已存在且内容不同，无法覆盖")
        commit_oid = None
        if not any(v['data'].get('delivery_snapshot_id') == snapshot_id
                   for v in self.store.iter_all("version", parent_id=self.id)):
            parent_commit = self.store.get(self.project["id"])["data"].get("git_head")
            try:
                commit_oid = git_objects.commit(
                    self.object_store(),
                    dest,
                    f"交付版本 {version}（运行 {self.id}）",
                    parent=parent_commit,
                    ref=f"refs/heads/versions/{snapshot_id}",
                )
            except (DomainError, OSError) as error:
                commit_oid = None
                self.event(
                    "git.commit_failed",
                    f"交付版本未写入 Git 提交历史：{error}",
                )
            self.store.create(
                "version",
                {
                    "hash": version,
                    "delivery_snapshot_id": snapshot_id,
                    "delivery_snapshot_sha256": snapshot_hash,
                    **({"git_commit": commit_oid} if commit_oid else {}),
                    **({"word_output": data["delivery_check"]["outputs"][0]} if data.get("delivery_check", {}).get("review_version") else {}),
                    "path": str(dest),
                    "run_id": self.id,
                    "changes": diff_files(root / "workspace", dest),
                },
                project_id=self.project["id"],
                parent_id=self.id,
            )
        # Only a passing candidate becomes the editable project baseline.
        root.joinpath("workspace").mkdir(exist_ok=True)
        materialize_workspace(root / "workspace", dest)
        self.store.patch(
            self.project["id"],
            {
                "current_version": version,
                "current_delivery_id": snapshot_id,
                "status": "ready",
                "dirty": False,
                "workspace_hash": workspace_hash(root / "workspace"),
                **({"git_head": commit_oid} if commit_oid else {}),
            },
        )
        self.update(
            status="passed",
            upstream_repair=None,
            delivery_snapshot_id=snapshot_id,
            delivery_snapshot_sha256=snapshot_hash,
            message=("已通过确认拓扑中的验收并交付"
                     if self.project["data"]["profile"] == "adaptive"
                     else "当前候选版本通过全部评审和真实测试"),
            finished_at=now(),
        )
        self.event("run.passed", "新版本已交付，旧版本与验收记录保留", version=version)
        try:
            if archive_workspace(self.work, dest, self.object_store()):
                self.event(
                    "workspace.archived", "已释放重复的运行文件，历史内容仍可查看"
                )
        except (OSError, DomainError) as error:
            self.event("workspace.archive_skipped", str(error))
        coordination.close_stale(self)
        return True

    def report(self):
        data = self.data()
        records = self.records()
        evidence = run_evidence(self.project, self.store.get(self.id), records)
        status = {
            "passed": "验收通过，已交付",
            "delivery_pending": "代码已验收，实跑成果待交付",
            "needs_input": "待补充说明，尚未交付",
            "limit_reached": "达到修复轮次上限，尚未交付",
            "waiting_provider": "等待模型服务，尚未交付",
            "budget_exhausted": "预算已达上限，尚未交付",
            "cancelled": "已取消，尚未交付",
            "interrupted": "已中断，尚未交付",
            "failed": "执行失败，尚未交付",
            "environment_required": "环境待配置，尚未交付",
        }.get(data["status"], data["status"])
        if data.get("candidate_version"):
            delivery.write_overview(self, data, evidence, status)
            evidence["delivery_overview"] = f"runs/{self.id}/delivery.md"
        lines = [
            "# MAS Studio · 运行交付报告",
            f"**{status}**",
            data.get("message", ""),
            "## 成果与操作",
        ]
        experts = [n for n in records if n["data"].get("delegated_by")]
        completed = [n for n in experts if n["data"].get("status") == "completed"
                     and n["data"].get("summary") and n["data"].get("delegation_fingerprint")]
        lines.append(f"本次运行实际委派 {len(experts)} 个专家节点，成功返回 {len(completed)} 个。"
                     "此处统计平台记录，文档中的流程示意图不计入。")
        for expert in experts:
            d = expert["data"]
            lines.append(f"- 主节点 {d['delegated_by']} → 专家 {expert['id']}（{d.get('status')}）")
        for n in records:
            if n["data"].get("stage_id") == "chief":
                for check in n["data"].get("submission_checks", []):
                    if check.get("action") == "regression":
                        verdict = "通过" if check.get("passed") else "未通过"
                        lines.append(f"- 主节点提交回归{verdict}，日志 {check.get('log') or '未生成'}")
        tests = evidence["tests"]
        if tests:
            if tests["passed"]:
                lines.append("测试验收通过。")
            elif tests.get("infrastructure_failure"):
                lines.append("测试验收未能执行（环境）：测试进程未评估源码；请检查执行环境后重试。")
            else:
                lines.append(f"测试验收未通过。退出码为 {tests.get('exit_codes', [])}。")
            if tests.get("integrity_changes"):
                lines.append(
                    "验收期间发生变化的文件：" + "、".join(tests["integrity_changes"])
                )
        if evidence["review"] == "changes_requested":
            lines.append("代码评审要求修改。")
        if check := data.get("delivery_check"):
            if check.get("review_version"):
                lines.append("## 最终 Word 交付")
                lines.append("独立审阅版本 `" + check["review_version"] + "`")
            else:
                lines.append("## 交付入口实跑")
                lines.append(
                    f"入口 `{check['entry']}` · {'通过' if check['passed'] else '未通过'} · 退出码 `{check.get('exit_codes', [])}`"
                )
            if check.get("error"):
                lines.append(check["error"])
            if check.get("workspace_ref"):
                lines.append("本次持久执行目录（含原始实验记录）：`" + check["workspace_ref"] + "`")
            for path in check.get("missing", []):
                lines.append(f"- 缺少有效产物 `{path}`")
            for item in [
                *check["outputs"],
                *(
                    [
                        {
                            "path": (
                                "运行原始日志（已截断）"
                                if check.get("log_truncated")
                                else "运行原始日志"
                            ),
                            "artifact": check["log"],
                        }
                    ]
                    if check.get("log")
                    else []
                ),
            ]:
                link = Path(
                    os.path.relpath(
                        root_for(self.project) / item["artifact"], self.root
                    )
                ).as_posix()
                lines.append(f"- [{item['path']}]({link})")
        elif data["status"] == "delivery_pending":
            lines.append("请在运行记录中确认冻结候选的实跑入口和必交产物。")
        elif not self.project["data"].get("delivery_entry"):
            lines.append(
                "此运行按确认拓扑验收。需要实跑并生成数据的项目可以配置交付入口和必交产物。"
            )
        if data["status"] == "needs_input":
            lines.append(
                "在运行记录中选择「补充说明并继续」，填写待确认事项，平台会根据新说明重新判断修复范围。"
            )
        for label, path in (
            ("项目交付总览（代码、运行方法与成果）", evidence["delivery_overview"]),
            ("阶段汇总与产物说明", evidence["summary"]),
            (
                "项目使用说明" if data["status"] == "passed" else "候选使用说明",
                evidence["usage"],
            ),
            ("真实测试日志", evidence["test_log"]),
            *(
                (item.get("title", "补测证据"), item["path"])
                for item in evidence["supplemental_checks"]
            ),
            *((item["title"], item["path"]) for item in evidence["review_reports"]),
        ):
            if path:
                relative = Path(
                    os.path.relpath(root_for(self.project) / path, self.root)
                ).as_posix()
                lines.append(f"- [{label}]({relative})")
        if evidence["diagnostic"]:
            lines.extend(f"- `{line}`" for line in evidence["diagnostic"])
        lines += [
            "## 执行信息",
            f"任务：{self.project['data']['task']}",
            f"确认拓扑：`{data.get('graph_signature','')}`",
            f"候选代码：`{data.get('candidate_version','尚未生成')}`",
            f"执行模式：`{data.get('execution_mode')}`",
            "## 阶段索引",
        ]
        for r in records:
            d = r["data"]
            if d.get("member_of"):
                continue
            report = next(
                (
                    p
                    for p in reversed(d.get("artifacts", []))
                    if p.endswith("reports/stage.md")
                ),
                None,
            )
            title = (
                "["
                + d["definition"]["title"]
                + "]("
                + Path(
                    os.path.relpath(root_for(self.project) / report, self.root)
                ).as_posix()
                + ")"
                if report
                else d["definition"]["title"]
            )
            lines.append(
                f"- {title} · r{d['round']} · {d['status']} · {d.get('summary',d.get('error',''))}"
            )
        lines += ["## 实际测试"]
        for r in records:
            if r["data"].get("test_result"):
                lines.append(
                    "### "
                    + r["data"]["definition"]["title"]
                    + " · r"
                    + str(r["data"]["round"])
                )
                lines.append(
                    "```json\n"
                    + json.dumps(r["data"]["test_result"], ensure_ascii=False, indent=2)
                    + "\n```"
                )
        lines += [
            "## 需求追踪",
            "以下为模型提取的需求条目，不能用整体测试通过替代逐条覆盖确认。",
        ]
        for req in data.get("requirements", []):
            if isinstance(req, dict):
                lines.append(
                    f"- {req.get('id','')} · {req.get('text','')} · 验收：{req.get('acceptance','')} · 来源：{req.get('source','用户需求')}"
                )
        calls = self.store.list("call", parent_id=self.id, limit=500)
        lines += [
            "## 用量与限制",
            f"记录 {len(calls)} 次模型请求；未知/中断用量按保守预留计入预算，不虚构价格或余额。",
            "模型生成的测试建议补充团队独立验收。可信本地执行不是沙箱；环境缺失、未决需求和非通过状态须人工处理。",
        ]
        path = self.root / "report.md"
        path.write_bytes("\n\n".join(lines).encode("utf-8"))
        self.update(report=path.relative_to(root_for(self.project)).as_posix())
        write_report_index(self.store, self.project)
        self.event("report.updated", "报告已更新，包含阶段、版本与测试证据")
