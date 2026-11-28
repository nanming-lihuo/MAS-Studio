"""Persist human decisions and resume their waiting nodes in one transaction."""

import json

from .config import DomainError
from .store import now


def answer(store, run_id, replies):
    if not isinstance(replies, dict) or not replies or len(replies) > 32:
        raise DomainError("请至少回答一个待确认问题")
    if any(
        not isinstance(value, str) or not 0 < len(value.strip()) <= 10000
        for value in replies.values()
    ):
        raise DomainError("每条答复须为 1–10000 个字符")
    replies = {key: value.strip() for key, value in replies.items()}
    with store.connect(transaction=True) as db:
        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)
        ).fetchone()
        if row is None:
            raise DomainError("运行记录不存在", 404)
        run = store.decode(row)
        data = run["data"]
        confirmed = data.setdefault("confirmed_decisions", [])
        previous = {item["id"]: item["answer"] for item in confirmed if "id" in item}
        if all(previous.get(key) == value for key, value in replies.items()):
            return run
        if (
            data.get("archived_at")
            or data.get("cancel_requested")
            or data.get("status") not in {"running", "needs_input"}
        ):
            raise DomainError("当前运行没有可继续的待确认事项", 409)
        requeue = data["status"] == "needs_input"
        if db.execute(
            "SELECT 1 FROM objects WHERE kind='run' AND project_id=? AND id<>? "
            "AND json_extract(data,'$.status') IN ('queued','running','paused')",
            (run["project_id"], run_id),
        ).fetchone():
            raise DomainError("本项目已有其他活动运行", 409)
        nodes = [
            store.decode(row)
            for row in db.execute(
                "SELECT * FROM objects WHERE kind='node' AND parent_id=? AND json_extract(data,'$.status')='needs_input'",
                (run_id,),
            )
        ]
        pending = {
            node["data"]["decision_request"]["id"]: node
            for node in nodes
            if not node["data"].get("member_of")
            and (node["data"].get("decision_request") or {}).get("id")
        }
        for key, value in replies.items():
            if previous.get(key) == value:
                continue
            if key not in pending:
                raise DomainError("问题已答复、已失效或不属于当前运行，请刷新", 409)
            node = pending[key]
            request = node["data"]["decision_request"]
            permission = request.get("permission")
            if permission and value not in request["options"]:
                raise DomainError("权限请求需要明确选择允许或拒绝")
            receipt = {
                "id": key,
                "node_id": node["id"],
                "attempt": node["data"].get("attempt"),
                "question": request["question"],
                "answer": value,
                "sources": request.get("sources", []),
                **({"permission": permission} if permission else {}),
            }
            confirmed.append(receipt)
            node["data"].update(status="pending", error="", decision_request=None)
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(node["data"], ensure_ascii=False), now(), node["id"]),
            )
            db.execute(
                "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)",
                (
                    run_id,
                    node["id"],
                    "node.decision_answered",
                    now(),
                    json.dumps(receipt, ensure_ascii=False),
                ),
            )
        data["input_revision"] = data.get("input_revision", 0) + 1
        if requeue:
            data.update(status="queued", pause_requested=False, cancel_requested=False)
        db.execute(
            "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), now(), run_id),
        )
        if requeue:
            db.execute(
                "INSERT INTO jobs(run_id,state) VALUES(?,'queued') ON CONFLICT(run_id) "
                "DO UPDATE SET state='queued',owner=NULL,lease_until=0",
                (run_id,),
            )
    return store.get(run_id)
