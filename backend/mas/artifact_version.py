"""Identify a saved document artifact by its producer and exact content."""

import hashlib
import json
from pathlib import Path, PurePosixPath

from .config import DomainError
from .security import safe_path


def artifact_version(root, run_id, producer_id, attempt, path):
    """Return an immutable identity for an artifact inside the producer's attempt."""
    if type(attempt) is not int or attempt < 1:
        raise DomainError("产物版本需要有效的执行尝试")
    relative = PurePosixPath(path)
    prefix = ("runs", run_id, "artifacts", producer_id, f"attempt-{attempt}")
    if relative.is_absolute() or relative.parts[:5] != prefix or ".." in relative.parts:
        raise DomainError("审阅产物不属于指定节点的执行尝试")
    target = safe_path(root, path)
    if target != Path(root).resolve() / path or not target.is_file():
        raise DomainError("审阅产物不存在或不是普通文件")
    content = target.read_bytes()
    content_hash = hashlib.sha256(content).hexdigest()
    identity = [run_id, producer_id, attempt, relative.as_posix(), content_hash]
    version = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    file = {"version": version, "sha256": content_hash, "path": relative.as_posix(), "attempt": attempt, "producer_id": producer_id}
    if target.suffix.lower() == ".docx":
        from .files import extract_document
        text = extract_document(target.name, content)
        file["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return file
