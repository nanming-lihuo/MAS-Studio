"""Immutable Git blob objects and version manifests for local snapshots."""

import hashlib
import json
import os
import re
import subprocess
import time
import uuid
import zlib
from pathlib import Path

from .config import DomainError
from .security import digest, safe_path

MARKER = ".mas-snapshot.json"
OBJECT_STORE = ".mas-git-objects"
COMMIT_IDENTITY = "MAS Studio <studio@mas.local>"
OID_PATTERN = r"[0-9a-f]{40}"


def _write_atomic(path, content):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _object_path(repository, oid):
    if not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}", oid):
        raise DomainError("Git 快照中的对象标识无效", 409)
    return repository / "objects" / oid[:2] / oid[2:]


def _write_object(repository, kind, content):
    framed = f"{kind} {len(content)}\0".encode("ascii") + content
    oid = hashlib.sha1(framed).hexdigest()
    path = _object_path(repository, oid)
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(path, zlib.compress(framed))
    return oid


def write_blob(repository, content):
    return {
        "oid": _write_object(repository, "blob", content),
        "size": len(content),
        "sha256": digest(content),
    }


def _tree(repository, nodes):
    content = bytearray()
    for name in sorted(
        nodes,
        key=lambda name: (name + ("/" if isinstance(nodes[name], dict) else "")).encode(
            "utf-8"
        ),
    ):
        value = nodes[name]
        if isinstance(value, dict):
            mode, oid = "40000", _tree(repository, value)
        else:
            mode, oid = "100644", value
        content.extend(f"{mode} {name}\0".encode("utf-8") + bytes.fromhex(oid))
    return _write_object(repository, "tree", bytes(content))


def initialize(repository):
    """Use the Git loose-object format without invoking project hooks or filters."""
    (repository / "objects").mkdir(parents=True, exist_ok=True)
    (repository / "refs").mkdir(exist_ok=True)
    if not (repository / "HEAD").is_file():
        _write_atomic(repository / "HEAD", b"ref: refs/heads/mas-snapshots\n")
    if not (repository / "config").is_file():
        _write_atomic(
            repository / "config",
            b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n",
        )


def save_manifest(folder, repository, entries):
    folder = Path(folder).resolve()
    repository = Path(repository).resolve()
    if not folder.is_relative_to(repository.parent) or repository.name != OBJECT_STORE:
        raise DomainError("快照对象库须属于当前项目", 409)
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise DomainError("快照目录已存在且有文件，无法覆盖", 409)
    files = {}
    for name, entry in entries.items():
        safe_path(folder, name)
        *parents, leaf = name.split("/")
        tree = files
        for part in parents:
            tree = tree.setdefault(part, {})
        tree[leaf] = entry["oid"]
    tree_oid = _tree(repository, files)
    ref = repository / "refs" / "mas-snapshots" / tree_oid
    ref.parent.mkdir(parents=True, exist_ok=True)
    if not ref.is_file():
        _write_atomic(ref, (tree_oid + "\n").encode("ascii"))
    relative = os.path.relpath(repository, folder)
    payload = {
        "version": 1,
        "repository": relative,
        "tree": tree_oid,
        "entries": entries,
    }
    _write_atomic(
        folder / MARKER,
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"),
    )


def manifest(folder):
    folder = Path(folder).resolve()
    marker = folder / MARKER
    if not marker.is_file():
        return None
    try:
        raw = json.loads(marker.read_bytes())
        repository = (folder / raw["repository"]).resolve()
        entries = raw["entries"]
        if (
            raw["version"] != 1
            or not isinstance(entries, dict)
            or not folder.is_relative_to(repository.parent)
            or repository.name != OBJECT_STORE
            or not (repository / "objects").is_dir()
        ):
            raise ValueError
        return repository, entries
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DomainError("项目快照的 Git 对象清单无效或缺失", 409) from error


def _ref_path(repository, ref):
    if not isinstance(ref, str):
        raise DomainError("Git 引用名称无效", 409)
    parts = ref.split("/")
    if (
        len(parts) < 3
        or parts[0] != "refs"
        or parts[1] not in {"heads", "tags"}
        or any(part in {"", ".", ".."} for part in parts)
        or not all(re.fullmatch(r"[A-Za-z0-9._+-]+", part) for part in parts[2:])
    ):
        raise DomainError("Git 引用名称无效", 409)
    return repository.joinpath(*parts)


def _commit_payload(tree, parent, message, timestamp):
    author = f"{COMMIT_IDENTITY} {timestamp} +0000"
    lines = [f"tree {tree}"]
    if parent:
        lines.append(f"parent {parent}")
    lines.append(f"author {author}")
    lines.append(f"committer {author}")
    lines.append("")
    lines.append(message)
    return ("\n".join(lines) + "\n").encode("utf-8")


def commit(repository, folder, message, *, parent=None, ref=None, timestamp=None):
    """Record a virtual snapshot manifest as a Git commit, optionally on a branch.

    The commit chain turns immutable snapshots into real version history that
    `git log` can read, without copying any file content again.
    """
    folder = Path(folder).resolve()
    marker = folder / MARKER
    if not marker.is_file():
        raise DomainError("目录不是虚拟快照，无法提交", 409)
    try:
        raw = json.loads(marker.read_bytes())
        tree = raw["tree"]
        stored = (folder / raw["repository"]).resolve()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DomainError("快照清单无效，无法提交", 409) from error
    repository = Path(repository).resolve()
    if stored != repository or not re.fullmatch(OID_PATTERN, str(tree)):
        raise DomainError("快照不属于该对象库，无法提交", 409)
    if parent is not None and not re.fullmatch(OID_PATTERN, str(parent)):
        raise DomainError("父提交标识无效", 409)
    message = str(message).strip() or "MAS Studio snapshot"
    if len(message) > 500:
        raise DomainError("提交说明过长", 409)
    timestamp = int(timestamp if timestamp is not None else time.time())
    oid = _write_object(
        repository, "commit", _commit_payload(tree, parent, message, timestamp)
    )
    if ref:
        path = _ref_path(repository, ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(path, (oid + "\n").encode("ascii"))
    return oid


def read_ref(repository, ref):
    path = _ref_path(Path(repository), ref)
    if not path.is_file():
        return None
    value = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(OID_PATTERN, value):
        raise DomainError("Git 引用内容无效", 409)
    return value


def _read_commit(repository, oid):
    path = _object_path(repository, oid)
    if not path.is_file():
        return None
    framed = zlib.decompress(path.read_bytes())
    header, _, content = framed.partition(b"\0")
    expected = f"commit {len(content)}".encode("ascii")
    if header != expected:
        return None
    text = content.decode("utf-8", errors="strict")
    meta, _, message = text.partition("\n\n")
    tree = re.search(rf"^tree ({OID_PATTERN})$", meta, re.MULTILINE)
    parent = re.search(rf"^parent ({OID_PATTERN})$", meta, re.MULTILINE)
    if not tree:
        return None
    return {
        "oid": oid,
        "tree": tree.group(1),
        "parent": parent.group(1) if parent else None,
        "message": message.strip(),
    }


def history(repository, ref, limit=100):
    """Walk the commit chain behind a branch ref, newest first."""
    repository = Path(repository)
    oid = read_ref(repository, ref)
    commits, seen = [], set()
    while oid and oid not in seen and len(commits) < limit:
        seen.add(oid)
        info = _read_commit(repository, oid)
        if info is None:
            raise DomainError("Git 提交对象缺失或损坏", 409)
        commits.append(info)
        oid = info["parent"]
    return commits


def read_blob(repository, entry):
    try:
        path = _object_path(repository, entry["oid"])
        size = entry["size"]
        if type(size) is not int or not 0 <= size <= 500_000:
            raise ValueError
        header = f"blob {size}\0".encode("ascii")
        if path.is_file():
            uncompressed = zlib.decompressobj()
            with path.open("rb") as stream:
                compressed = stream.read(600_001)
            framed = uncompressed.decompress(compressed, len(header) + size + 1)
            if not uncompressed.eof or uncompressed.unused_data:
                raise ValueError
        else:
            # The objects may have been compacted into a standard Git pack.
            packed = subprocess.run(
                ["git", "--git-dir", str(repository), "cat-file", "blob", entry["oid"]],
                capture_output=True,
                check=True,
                timeout=10,
            )
            framed = header + packed.stdout
        content = framed[len(header) :]
        if (
            not framed.startswith(header)
            or len(content) != size
            or hashlib.sha1(framed).hexdigest() != entry["oid"]
            or digest(content) != entry["sha256"]
        ):
            raise ValueError
        return content
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        zlib.error,
        subprocess.SubprocessError,
    ) as error:
        raise DomainError("冻结快照的文件对象已损坏或缺失", 409) from error


def read_path(folder, relative, snapshot):
    safe_path(folder, relative)
    repository, entries = snapshot
    if relative not in entries:
        raise DomainError("冻结快照中没有该文件", 404)
    return read_blob(repository, entries[relative])
