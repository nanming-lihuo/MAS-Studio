"""Locally configured Python acceptance entry points bound to run snapshots."""

import hashlib
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import DATA, DomainError
from .files import candidate_version, copy_text, text_files
from .security import digest, safe_path
from .executors import execute
from .git_objects import manifest


def profile(run):
    """Profiles are installed locally. Model output and browser input cannot set them."""
    data = run["data"]
    if (
        data.get("execution_mode") != "trusted_local"
        or data.get("project_snapshot", {}).get("executor") != "python"
        or not data.get("candidate_snapshot")
    ):
        return None
    path = DATA / "acceptance" / (run["id"] + ".json")
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(value["files"], list)
            or not all(isinstance(p, str) for p in value["files"])
            or value["entry"] not in value["files"]
            or not value["entry"].endswith(".py")
            or not re.fullmatch(r"[A-Za-z0-9_-]+", value["mount"])
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*_SHA256", value["digest_env"])
        ):
            raise ValueError
        return value
    except (KeyError, TypeError, ValueError) as err:
        raise DomainError("本地验收入口配置无效", 409) from err


async def verify(run_root, data, settings, **callbacks):
    snapshot = Path(data["candidate_snapshot"]).resolve()
    snapshots = (run_root / "snapshots").resolve()
    if snapshots != run_root.resolve() / "snapshots" or snapshot.parent != snapshots:
        raise DomainError("无法核验候选快照位置", 409)
    if manifest(snapshot):
        with TemporaryDirectory(
            prefix=".acceptance-source-", dir=run_root
        ) as directory:
            materialized = Path(directory)
            copy_text(snapshot, materialized)
            return await verify_materialized(
                run_root, data, settings, materialized, **callbacks
            )
    return await verify_materialized(run_root, data, settings, snapshot, **callbacks)


async def verify_materialized(run_root, data, settings, snapshot, **callbacks):
    source = safe_path(snapshot, settings["source"])
    tests = safe_path(snapshot, "tests")
    if not source.is_dir() or not tests.is_dir() or tests.is_relative_to(source):
        raise DomainError("候选快照缺少源码或原测试目录", 409)
    files = text_files(snapshot)
    candidate = candidate_version(
        {
            p.relative_to(snapshot).as_posix(): (
                digest(p.read_bytes())
                if data.get("snapshot_format") == "git-blobs"
                else digest(p.read_text(encoding="utf-8", errors="replace"))
            )
            for p in files
        }
    )
    if candidate != data["candidate_version"]:
        raise DomainError("快照源码与记录中的候选版本不符", 409)
    fingerprint_builder = hashlib.sha256()
    with TemporaryDirectory(prefix="acceptance-", dir=run_root) as folder:
        workspace = Path(folder).resolve()
        mounted = workspace / settings["mount"]
        copy_text(source, mounted)
        copy_text(tests, workspace / "tests")
        for name in sorted(set(settings["files"])):
            original = safe_path(source, name).read_bytes()
            if safe_path(mounted, name).read_bytes() != original:
                raise DomainError("验收工作副本与冻结候选不一致", 409)
            for part in (name.encode("utf-8"), original):
                fingerprint_builder.update(len(part).to_bytes(8, "big"))
                fingerprint_builder.update(part)
        entry = safe_path(mounted, settings["entry"])
        fingerprint = fingerprint_builder.hexdigest()
        result = await execute(
            "python",
            workspace,
            "trusted_local",
            data["budget"]["test_timeout"],
            protect_workspace=True,
            python_launch=(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    str(entry),
                    "test",
                    "--source-directory",
                    str(mounted),
                ],
                {settings["digest_env"]: fingerprint},
            ),
            **callbacks,
        )
        result["candidate_source_sha256"] = fingerprint
        return result
