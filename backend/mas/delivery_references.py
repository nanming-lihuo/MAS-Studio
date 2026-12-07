"""Read-only, versioned references to an earlier delivery in the same project family."""

import json
from pathlib import Path

from . import attachments, execution_inputs, pdf_pages, workspaces
from .config import DomainError
from .files import TEXT_EXTS, extract_document, file_bytes, file_entries, root_for
from .security import digest, safe_path
from .store import now


def earlier_delivery(store, target, source_id):
    source = store.get(source_id, "run")
    if source["id"] == target["id"] or not source["project_id"] or not target["project_id"]:
        raise DomainError("引用须来自同一项目族的其他正式运行", 409)
    family = workspaces.family(store, target["project_id"])["id"]
    if workspaces.family(store, source["project_id"])["id"] != family:
        raise DomainError("交付不属于当前项目族", 403)
    state = source["data"]
    check = state.get("delivery_check") or {}
    version = state.get("candidate_version")
    if (state["status"] != "passed" or not version or not check.get("passed")
            or check.get("code_version") != version or not check.get("outputs")):
        raise DomainError("来源运行尚无可引用的正式交付", 409)
    project = store.get(source["project_id"], "project")
    root = root_for(project)
    frozen = Path(state["candidate_snapshot"]).resolve()
    if frozen.parent != (root / "runs" / source_id / "snapshots").resolve() or not frozen.is_dir():
        raise DomainError("无法验证来源候选的冻结目录", 409)
    return source, check, family, root, frozen


def verified_output(root, source_id, item):
    relative = item.get("artifact") or ""
    if not relative.startswith(f"runs/{source_id}/artifacts/"):
        raise DomainError("历史产物路径未绑定到来源运行", 409)
    path = safe_path(root, relative)
    try:
        with path.open("rb") as stream:
            blob = stream.read(10_000_001)
    except OSError as exc:
        raise DomainError("历史交付原件不可读", 409) from exc
    if len(blob) > 10_000_000 or len(blob) != item.get("bytes") or digest(blob) != item.get("sha256"):
        raise DomainError("历史交付原件与归档哈希不一致", 409)
    return path, blob


def register(store, target, source_id, reuse_csv):
    source, check, family, root, _ = earlier_delivery(store, target, source_id)
    for item in check["outputs"]:
        verified_output(root, source_id, item)
    reference = {"run_id": source_id, "candidate_version": source["data"]["candidate_version"]}
    binding = None
    if reuse_csv:
        binding = check.get("execution_input")
        if not binding or binding != source["data"].get("execution_input"):
            raise DomainError("来源交付没有经过核验的 CSV 执行输入", 409)
        [attachment] = attachments.resolve(store, [binding["attachment_id"]], family)
        execution_inputs.input_bytes(attachment["data"], binding)
    with store.connect(transaction=True) as db:
        row = db.execute("SELECT data,version FROM objects WHERE id=?", (target["id"],)).fetchone()
        if not row or row["version"] != target["version"]:
            raise DomainError("运行已变化，请刷新后注册", 409)
        state = json.loads(row["data"])
        if (state["status"] not in {"failed", "needs_input", "waiting_provider", "interrupted", "budget_exhausted"}
                or state.get("archived_at")
                or db.execute("SELECT 1 FROM jobs WHERE run_id=? AND state IN ('queued','running')",
                              (target["id"],)).fetchone()):
            raise DomainError("仅可给已停止的运行登记历史交付", 409)
        if state.get("delivery_reference") not in (None, reference):
            raise DomainError("当前运行已登记不同历史交付", 409)
        if binding and (state.get("execution_mode") != "trusted_local" or state.get("execution_input") not in (None, binding)):
            raise DomainError("当前运行无法绑定该 CSV 原件", 409)
        if state.get("delivery_reference") == reference and (not binding or binding == state.get("execution_input")):
            return target
        state["delivery_reference"] = reference
        if binding and not state.get("execution_input"):
            state.update(execution_input=binding, baseline_checked=False)
        at = now()
        db.execute("UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
                   (json.dumps(state, ensure_ascii=False), at, target["id"]))
        db.execute("INSERT INTO events(run_id,type,at,data) VALUES(?,?,?,?)",
                   (target["id"], "run.delivery_reference_registered", at,
                    json.dumps({**reference, "message": "已登记可回查的历史交付与源码",
                                "execution_input": binding}, ensure_ascii=False)))
    return store.get(target["id"])


def add_to_resources(store, target, resources):
    if not (reference := target["data"].get("delivery_reference")):
        return
    id = reference["run_id"]
    source, check, _, root, frozen = earlier_delivery(store, target, id)
    if source["data"]["candidate_version"] != reference["candidate_version"]:
        raise DomainError("来源交付版本已变化", 409)
    resources.add("evidence:historical-delivery", "历史交付清单与冻结版本",
                  lambda: json.dumps({**reference, "outputs": [{k: i[k] for k in ("path", "sha256")}
                                                               for i in check["outputs"]],
                                     "note": "仅作历史参考，不能充当当前运行的实验输出。"}, ensure_ascii=False))
    for name in file_entries(frozen):
        resources.file("historical-source:" + name, frozen, name)
    for item in check["outputs"]:
        name = item["path"]
        ref = "historical-output:" + name
        path, content = verified_output(root, id, item)
        suffix = path.suffix.lower()
        if suffix in pdf_pages.SUPPORTED:
            resources.visual_sources[ref] = path
        if suffix in TEXT_EXTS:
            resources.add(ref, name, lambda content=content: content.decode("utf-8", errors="replace"))
        elif suffix in pdf_pages.IMAGE_DOCUMENT_EXTS or suffix == ".docx":
            resources.add(ref, name, lambda name=name, content=content: extract_document(name, content))
