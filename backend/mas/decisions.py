"""Persist human decisions and resume their waiting nodes in one transaction."""

import json

from . import attachments, workspaces
from .config import DomainError
from .store import now
from .node_session import append_message


def answer(store, run_id, replies):
    if not isinstance(replies, dict) or not replies or len(replies) > 32:
        raise DomainError("请至少回答一个待确认问题")
    normalized = {}
    for key, value in replies.items():
        if isinstance(value, str):
            value = {"answer": value}
        if not isinstance(value, dict) or not isinstance(value.get("answer", ""), str):
            raise DomainError("答复格式无效")
        text = value.get("answer", "").strip()
        ids = value.get("attachment_ids", [])
        if (
            not isinstance(ids, list)
            or len(ids) > 6
            or any(not isinstance(id, str) for id in ids)
        ):
            raise DomainError("每条答复最多 6 份有效附件")
        if len(text) > 10000 or (not text and not ids):
            raise DomainError("请填写不超过 10000 字符的答复或添加附件")
        normalized[key] = (text, list(dict.fromkeys(ids)))
    with store.connect(transaction=True) as db:
        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)
        ).fetchone()
        if row is None:
            raise DomainError("运行记录不存在", 404)
        run = store.decode(row)
        data = run["data"]
        confirmed = data.setdefault("confirmed_decisions", [])
        previous = {
            item["id"]: (item["answer"], item.get("attachment_ids", []))
            for item in confirmed
            if "id" in item
        }
        if all(previous.get(key) == value for key, value in normalized.items()):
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
        for key, value in normalized.items():
            if previous.get(key) == value:
                continue
            if key not in pending:
                raise DomainError("问题已答复、已失效或不属于当前运行，请刷新", 409)
            node = pending[key]
            request = node["data"]["decision_request"]
            permission = request.get("permission")
            text, ids = value
            if permission and (text not in request["options"] or ids):
                raise DomainError("权限请求需要明确选择允许或拒绝")
            if ids:
                scope = workspaces.family(store, run["project_id"])["id"]
                attachments.resolve(store, ids, scope)
            receipt = {
                "id": key,
                "node_id": node["id"],
                "attempt": node["data"].get("attempt"),
                "question": request["question"],
                "answer": text,
                "sources": request.get("sources", []),
                **({"attachment_ids": ids} if ids else {}),
                **({"permission": permission} if permission else {}),
                **(
                    {"session_id": request["session_id"]}
                    if request.get("session_id")
                    else {}
                ),
            }
            confirmed.append(receipt)
            related = db.execute(
                "SELECT id,data FROM objects WHERE kind='node_session' AND parent_id=?",
                (run_id,),
            ).fetchall()
            for saved in related:
                session_data = json.loads(saved["data"])
                identity = session_data["identity"]
                member = permission.get("member") if permission else None
                target_session = request.get("session_id")
                if (
                    identity[1] == node["id"]
                    and (not member or identity[2] == member)
                    and (not target_session or saved["id"] == target_session)
                ):
                    append_message(
                        db,
                        saved["id"],
                        run_id,
                        node["id"],
                        "user",
                        "用户对节点问题的答复：\n"
                        + json.dumps(receipt, ensure_ascii=False),
                        key="decision:" + key,
                        kind="human_reply",
                        decision_id=key,
                        attachment_ids=ids,
                    )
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
