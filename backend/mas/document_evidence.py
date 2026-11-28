"""Queue local visual evidence without recording a fabricated user decision."""

import json
import re
import sqlite3

from .config import DomainError
from .security import digest
from .store import now


def pages(value):
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 20
        or any(type(page) is not int or not 1 <= page <= 300 for page in value)
    ):
        raise DomainError("请选择 1–20 个有效页码或幻灯片编号")
    return list(dict.fromkeys(value))


def source_hash(path):
    with path.open("rb") as stream:
        data = stream.read(10_000_001)
    if len(data) > 10_000_000:
        raise DomainError("文档原件超过 10 MB")
    return digest(data)


def shared_id(document_id, checksum, page):
    return digest(f"visual-page:v1:{document_id}:{checksum}:{page}")[:16]


def shared_pages(store, document_id):
    return store.list("document_page", parent_id=document_id, limit=300)


def shared_text(record, path):
    if source_hash(path) != record["data"]["source_sha256"]:
        raise DomainError("文档原件已变化，请重新读取原页", 409)
    return record["data"]["markdown"]


def publish(store, doc, checksum, page, markdown, skill_version, **provenance):
    id = shared_id(doc["id"], checksum, page)
    try:
        return store.create(
            "document_page",
            {
                "name": doc["data"]["name"],
                "page": page,
                "markdown": markdown,
                "source_sha256": checksum,
                "source_revision": doc["data"].get("revision", 1),
                "skill_version": skill_version,
                **provenance,
            },
            project_id=doc["project_id"],
            parent_id=doc["id"],
            id=id,
        )
    except sqlite3.IntegrityError:
        return store.get(id, "document_page")


LOCAL_PAGE_REQUEST = r"请(?:(?:平台|用户|你)[^。！？]{0,55})?(?:回传|提供|上传|补充)"


def from_question(question, resources):
    if not isinstance(question, str) or not re.search(
        r"原页|页图|原图|截图|转录|转写", question
    ):
        return None
    if not re.search(
        LOCAL_PAGE_REQUEST + r"|未读取|未取得|未完成|没有|缺少|尚未|无法.*核对",
        question,
    ):
        return None
    number = r"\d{1,3}"
    span = rf"{number}(?:\s*[-–—至到]\s*{number})?"
    matches = re.findall(
        rf"第\s*({span}(?:\s*[、，,]\s*{span})*)\s*(?:页|张)", question
    )
    requested = []
    for match in matches:
        for item in re.split(r"[、，,]", match):
            bounds = re.split(r"\s*[-–—至到]\s*", item.strip())
            first, last = int(bounds[0]), int(bounds[-1])
            if not 1 <= first <= last <= 300 or last - first >= 20:
                return None
            requested.extend(range(first, last + 1))
    requested = list(dict.fromkeys(requested))
    if not 1 <= len(requested) <= 20:
        return None
    mentions = [
        ref for ref, path in resources.visual_sources.items() if path.name in question
    ]
    candidates = mentions or list(resources.visual_sources)
    if len(candidates) != 1:
        return None
    return {"ref": candidates[0], "pages": requested}


def from_result(result, resources):
    decision = result.get("decision_request") or {}
    if not isinstance(decision, dict) or decision.get("permission"):
        return None
    question = decision.get("question", "")
    if question and (
        not isinstance(question, str) or not re.search(LOCAL_PAGE_REQUEST, question)
    ):
        return None
    texts = [question, result.get("error", "")]
    missing = result.get("required_unread", [])
    if isinstance(missing, list):
        texts.extend(item for item in missing if isinstance(item, str))
    return from_question(
        "；".join(text for text in texts if isinstance(text, str)), resources
    )


def queue(store, run_id, node_id, document_id, requested):
    requested = pages(requested)
    with store.connect(transaction=True) as db:
        run_row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)
        ).fetchone()
        node_row = db.execute(
            "SELECT * FROM objects WHERE id=? AND parent_id=? AND kind='node'",
            (node_id, run_id),
        ).fetchone()
        if not run_row or not node_row:
            raise DomainError("运行或节点不存在", 404)
        run, node = store.decode(run_row), store.decode(node_row)
        workflow, stage = run["data"], node["data"]
        if document_id not in workflow.get("document_ids", []):
            raise DomainError("资料不属于该运行的冻结输入", 403)
        if (
            workflow.get("archived_at")
            or workflow.get("cancel_requested")
            or workflow["status"] not in {"running", "needs_input"}
        ):
            raise DomainError("这次运行当前无法补取原页", 409)
        if (
            stage.get("status") != "needs_input"
            or stage.get("member_of")
            or (stage.get("decision_request") or {}).get("permission")
        ):
            raise DomainError("所选节点没有可处理的原页等待项", 409)
        if db.execute(
            "SELECT 1 FROM objects WHERE kind='run' AND project_id=? AND id<>? AND json_extract(data,'$.status') IN ('queued','running','paused')",
            (run["project_id"], run_id),
        ).fetchone():
            raise DomainError("本项目已有其他活动运行", 409)
        stage.update(
            status="pending",
            error="",
            document_evidence_request={"ref": "doc:" + document_id, "pages": requested},
            decision_request=None,
            required_unread=[],
        )
        workflow["input_revision"] = workflow.get("input_revision", 0) + 1
        requeue = workflow["status"] == "needs_input"
        if requeue:
            workflow.update(
                status="queued",
                pause_requested=False,
                cancel_requested=False,
                message="节点将读取已有资料的原页",
            )
            db.execute(
                "INSERT INTO jobs(run_id,state) VALUES(?,'queued') ON CONFLICT(run_id) DO UPDATE SET state='queued',owner=NULL,lease_until=0",
                (run_id,),
            )
        at = now()
        for id, data in ((run_id, workflow), (node_id, stage)):
            db.execute(
                "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                (json.dumps(data, ensure_ascii=False), at, id),
            )
        db.execute(
            "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)",
            (
                run_id,
                node_id,
                "node.document_evidence_queued",
                at,
                json.dumps(
                    {
                        "message": "从冻结资料中读取原页，无需用户重新上传",
                        "ref": "doc:" + document_id,
                        "pages": requested,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    return store.get(run_id)
