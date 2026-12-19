import io
import random
import shutil
import subprocess
import zipfile

import pytest

from mas.config import DomainError
from mas.files import (
    archive_workspace,
    copy_text,
    export_project,
    file_bytes,
    materialize_workspace,
    snapshot,
    virtualize_workspace,
    workspace_hash,
)
from mas.git_objects import MARKER, OBJECT_STORE, manifest


def test_snapshots_share_files_and_checkout_is_independent(tmp_path):
    repo = tmp_path / OBJECT_STORE
    source = tmp_path / "workspace"
    source.mkdir()
    random_source = random.Random(90210)
    for index in range(16):
        (source / f"file{index}.txt").write_bytes(
            random_source.randbytes(128_000).hex().encode()
        )
    before = tmp_path / "history" / "before"
    after = tmp_path / "history" / "after"
    old_hash, _ = snapshot(source, before, repo)
    (source / "file0.txt").write_text("changed", encoding="utf-8")
    new_hash, _ = snapshot(source, after, repo)
    _, first = manifest(before)
    _, second = manifest(after)
    assert old_hash != new_hash
    assert len({row["oid"] for row in [*first.values(), *second.values()]}) == 17
    assert list(before.iterdir()) == [before / MARKER]
    if git := shutil.which("git"):
        result = subprocess.check_output(
            [
                git,
                "--git-dir",
                str(repo),
                "cat-file",
                "blob",
                second["file0.txt"]["oid"],
            ]
        )
        assert result == b"changed"
    assert workspace_hash(before, verify=True) == old_hash
    branch = tmp_path / "iterations" / "next" / "workspace"
    snapshot(after, branch, repo)
    assert not (branch / "file0.txt").exists()
    with zipfile.ZipFile(io.BytesIO(export_project(branch))) as archive:
        assert archive.read("file0.txt") == b"changed"
    materialize_workspace(branch)
    (branch / "file0.txt").write_text("edited", encoding="utf-8")
    assert file_bytes(after, "file0.txt") == b"changed"
    assert file_bytes(branch, "file0.txt") == b"edited"
    size_before = sum(size["size"] for size in first.values())
    size_after = sum(size["size"] for size in second.values())
    used = sum(
        path.stat().st_size for path in (repo / "objects").rglob("*") if path.is_file()
    )
    assert used < (size_before + size_after) / 2


def test_snapshot_object_corruption_prevents_checkout(tmp_path):
    repo = tmp_path / OBJECT_STORE
    source = tmp_path / "source"
    source.mkdir()
    (source / "product.py").write_text("value = 1\n")
    frozen = tmp_path / "snapshot"
    snapshot(source, frozen, repo)
    oid = manifest(frozen)[1]["product.py"]["oid"]
    (repo / "objects" / oid[:2] / oid[2:]).write_bytes(b"bad object")
    with pytest.raises(DomainError, match="损坏或缺失"):
        copy_text(frozen, tmp_path / "scratch")
    assert not (tmp_path / "scratch" / "product.py").exists()


def test_virtual_workspace_overlay_cannot_be_sealed_as_old_snapshot(tmp_path):
    repo = tmp_path / OBJECT_STORE
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'product.py').write_text('value = 1\n')
    frozen = tmp_path / 'frozen'
    snapshot(source, frozen, repo)
    (frozen / 'product.py').write_text('value = 2\n')
    assert not archive_workspace(frozen, frozen, repo)
    with pytest.raises(DomainError, match='未合并的本地文件'):
        file_bytes(frozen, 'product.py')
    with pytest.raises(DomainError, match='未合并的本地文件'):
        workspace_hash(frozen, verify=True)
    with pytest.raises(DomainError, match='未合并的本地文件'):
        snapshot(frozen, tmp_path / 'wrong', repo)
    assert not (tmp_path / 'wrong').exists()


def test_archive_only_releases_exact_delivery_checkout(tmp_path):
    repository = tmp_path / OBJECT_STORE
    checkout = tmp_path / "run" / "workspace"
    checkout.mkdir(parents=True)
    product = checkout / "product.py"
    product.write_bytes(b"value = 1\r\n")
    frozen = tmp_path / "versions" / "delivery"
    snapshot(checkout, frozen, repository)
    extra = checkout / "results.bin"
    extra.write_bytes(b"\xff")
    assert not archive_workspace(checkout, frozen, repository)
    assert extra.read_bytes() == b"\xff"
    extra.unlink()
    product.write_bytes(b"value = 2\r\n")
    assert not archive_workspace(checkout, frozen, repository)
    product.write_bytes(b"value = 1\r\n")
    assert archive_workspace(checkout, frozen, repository)
    assert list(checkout.iterdir()) == [checkout / MARKER]
    assert file_bytes(checkout, "product.py") == b"value = 1\r\n"
    with zipfile.ZipFile(io.BytesIO(export_project(tmp_path))) as archive:
        assert archive.read("versions/delivery/product.py") == b"value = 1\r\n"


def test_cleanup_guard_failure_does_not_abort_workspace_freeze(tmp_path, monkeypatch):
    repository = tmp_path / OBJECT_STORE
    checkout = tmp_path / "run" / "workspace"
    checkout.mkdir(parents=True)
    (checkout / "product.py").write_text("value = 1\n", encoding="utf-8")

    def refuse(path, *args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr("mas.files.shutil.rmtree", refuse)
    assert virtualize_workspace(checkout, repository)
    assert (checkout / MARKER).is_file()
    assert not (checkout / "product.py").exists()
    assert file_bytes(checkout, "product.py").replace(b"\r\n", b"\n") == b"value = 1\n"


def test_safe_temporary_cleanup_tolerates_delete_guard(tmp_path, monkeypatch):
    from mas.files import safe_temporary

    def refuse(path, *args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr("mas.files.shutil.rmtree", refuse)
    with safe_temporary(prefix=".delivery-", directory=tmp_path) as folder:
        (folder / "output.txt").write_text("kept", encoding="utf-8")
        created = folder
    # Cleanup is best-effort: a guard may leave the folder behind, but it must
    # never escape as SystemExit and terminate the worker process.
    assert created.exists() and (created / "output.txt").read_text(encoding="utf-8") == "kept"
