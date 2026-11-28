"""Durable tool execution records and shared scheduling for a run."""

import asyncio
import json
from contextlib import asynccontextmanager

from .security import digest, redact
from .store import now, uid


def effects(arguments):
    actions = set(arguments) & {"check", "web_search"}
    draft = arguments.get("draft")
    if isinstance(draft, dict) and draft.get("action") in {"edit", "run"}:
        actions.add("draft:" + draft["action"])
    return sorted(actions)


def record_step(store, record, step, event, message, *, final=False, **details):
    with store.connect(transaction=True) as db:
        row = db.execute(
            "SELECT data FROM objects WHERE id=?", (record["id"],)
        ).fetchone()
        data = json.loads(row[0])
        data["pending_tool_step"] = None if final else step
        if final:
            data.setdefault("tool_steps", []).append(step)
        if step["status"] == "unknown":
            data["interrupted_tool_step"] = step
        at = now()
        db.execute(
            "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), at, record["id"]),
        )
        db.execute(
            "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)",
            (
                record["parent_id"],
                record["id"],
                event,
                at,
                json.dumps({"message": message, **step, **details}, ensure_ascii=False),
            ),
        )


def recover(store, record):
    pending = record["data"].get("pending_tool_step")
    if not pending:
        return
    terminal = {
        **pending,
        "status": "unknown" if pending.get("status") != "prepared" else "cancelled",
        "ended_at": now(),
    }
    record_step(
        store, record, terminal, "node.tool_interrupted", "工具未提交结果", final=True
    )


class ToolRuntime:
    def __init__(self, runner, record, resources, authorize=None):
        self.runner = runner
        self.record = record
        self.resources = resources
        self.authorize = authorize

    @asynccontextmanager
    async def execute(self, arguments, observations):
        runner, record = self.runner, self.record
        operations = list(arguments)
        write_operations = effects(arguments)
        secrets = runner.providers.secrets()
        encoded = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        step = {
            "id": uid(),
            "operations": operations,
            "effects": write_operations,
            "input_sha256": digest(encoded),
            "status": "prepared",
        }
        parameters = redact(encoded, secrets)
        record_step(
            runner.store,
            record,
            step,
            "node.tool_prepared",
            "工具参数已记录",
            parameters=parameters[:12000],
        )
        status = "cancelled"
        artifact = None
        try:
            async with runner.tool_lock:
                interrupted = (
                    runner.store.get(record["id"])["data"].get("interrupted_tool_step")
                    or {}
                )
                blocked = set(
                    interrupted.get("effects", interrupted.get("operations", []))
                ) & set(write_operations)
                if (
                    "draft" in interrupted.get("operations", [])
                    and "effects" not in interrupted
                ):
                    blocked.update(
                        action
                        for action in write_operations
                        if action.startswith("draft:")
                    )
                denial = (
                    (
                        "先核查结果未知的工具操作，平台已阻止重放："
                        + "、".join(sorted(blocked))
                    )
                    if blocked
                    else self.authorize(arguments) if self.authorize else None
                )
                if denial:
                    observations.append(
                        {key: {"error": denial} for key in operations}
                        if operations == ["web_search"]
                        else {"error": denial}
                    )
                    status = "denied"
                    yield False
                else:
                    step = {**step, "status": "started", "started_at": now()}
                    record_step(
                        runner.store,
                        record,
                        step,
                        "node.tool_started",
                        "、".join(operations),
                    )
                    yield True
                    status = (
                        "failed"
                        if any(self.failed(item) for item in observations)
                        else "succeeded"
                    )
                content = redact(
                    json.dumps(observations, ensure_ascii=False, indent=2), secrets
                )
                artifact = runner.artifact(record, f"tools/{step['id']}.json", content)
                self.resources.file(
                    "tool:" + step["id"], runner.project["data"]["root"], artifact
                )
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except BaseException as error:
            status = (
                "approval_required"
                if (getattr(error, "request", None) or {}).get("permission")
                else "failed"
            )
            raise
        finally:
            terminal = {
                **step,
                "status": status,
                "ended_at": now(),
                **({"artifact": artifact} if artifact else {}),
            }
            record_step(
                runner.store,
                record,
                terminal,
                "node.tool_result",
                "工具已结算",
                final=True,
            )
            self.ref = "tool:" + step["id"] if artifact else None

    @staticmethod
    def failed(value):
        if not isinstance(value, dict):
            return False
        return (
            "error" in value
            or value.get("passed") is False
            or any(ToolRuntime.failed(item) for item in value.values())
        )
