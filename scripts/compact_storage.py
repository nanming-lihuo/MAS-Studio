"""Freeze materialized snapshot copies into Git objects (preview by default).

Legacy deliveries and finished run workspaces can still exist as full file
copies. This maintenance tool converts them into content-addressed virtual
snapshots in the project's `.mas-git-objects` repository, keeping every byte
readable while releasing the duplicate folders. Nothing is deleted before the
post-swap hash check, and only folders inside a project root are touched.

Usage:
    python scripts/compact_storage.py            # preview only
    python scripts/compact_storage.py --apply    # freeze and release copies
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from mas.config import DATA, DomainError  # noqa: E402
from mas.files import root_for, virtualize_workspace  # noqa: E402
from mas.git_objects import OBJECT_STORE, initialize, manifest  # noqa: E402
from mas.store import Store  # noqa: E402

ACTIVE = {"queued", "running", "paused"}


def folder_bytes(folder):
    return sum(
        path.stat().st_size for path in Path(folder).rglob("*") if path.is_file()
    )


def is_virtual(folder):
    try:
        return manifest(folder) is not None
    except DomainError:
        return None  # corrupt marker: leave the folder untouched


def candidates(store):
    for project in store.iter_all("project"):
        if project["data"].get("deleted"):
            continue
        root = root_for(project)
        if not root.is_dir():
            continue
        repository = root / OBJECT_STORE
        runs = {
            run["id"]: run["data"].get("status")
            for run in store.iter_all("run", project_id=project["id"])
        }
        if any(status in ACTIVE for status in runs.values()):
            print(f"[skip] {project['id']} 有活动运行，整族跳过")
            continue
        folders = []
        for folder in sorted(root.glob("versions/*")):
            if folder.is_dir() and is_virtual(folder) is False:
                folders.append((folder, "交付快照"))
        for folder in sorted(root.glob("runs/*/workspace")):
            if (
                folder.is_dir()
                and is_virtual(folder) is False
                and runs.get(folder.parent.name) not in ACTIVE
            ):
                folders.append((folder, f"运行 {folder.parent.name} 工作区"))
        if folders:
            yield repository, folders


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="执行封存（默认仅预览）")
    arguments = parser.parse_args()

    store = Store(DATA / "studio.sqlite3")
    potential = freed = frozen = 0
    try:
        for repository, folders in candidates(store):
            initialize(repository)
            for folder, label in folders:
                size = folder_bytes(folder)
                if size == 0:
                    continue
                potential += size
                if not arguments.apply:
                    print(f"[preview] {label} {folder} 可释放 {size:,} 字节")
                    continue
                try:
                    if virtualize_workspace(folder, repository):
                        freed += size
                        frozen += 1
                        print(f"[frozen] {label} {folder} 已释放 {size:,} 字节")
                    else:
                        print(f"[skip] {folder} 已是虚拟快照")
                except (DomainError, OSError) as error:
                    print(f"[keep] {folder}：{error}")
    finally:
        store.close()
    if arguments.apply:
        print(f"已封存 {frozen} 个目录，释放 {freed:,} 字节")
    else:
        print(f"合计可释放约 {potential:,} 字节（加 --apply 执行）")


if __name__ == "__main__":
    main()
