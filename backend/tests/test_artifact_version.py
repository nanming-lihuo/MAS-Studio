import pytest

from mas.artifact_version import artifact_version
from mas.config import DomainError


def test_artifact_version_binds_content_and_producer_attempt(tmp_path):
    path = "runs/run1/artifacts/node1/attempt-1/docs/report.md"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_text("first", encoding="utf-8")
    first = artifact_version(tmp_path, "run1", "node1", 1, path)
    target.write_text("other", encoding="utf-8")
    second = artifact_version(tmp_path, "run1", "node1", 1, path)
    assert first["version"] != second["version"]
    assert first["sha256"] != second["sha256"]
    with pytest.raises(DomainError):
        artifact_version(tmp_path, "run1", "node2", 1, path)
    with pytest.raises(DomainError):
        artifact_version(tmp_path, "run1", "node1", 2, path)
    with pytest.raises(DomainError):
        artifact_version(tmp_path, "run1", "node1", 1, "runs/run1/artifacts/node1/attempt-1/../secret")


def test_artifact_version_rejects_symlink(tmp_path):
    folder = tmp_path / "runs/run1/artifacts/node1/attempt-1/docs"
    folder.mkdir(parents=True)
    original = folder / "original.md"
    original.write_text("evidence", encoding="utf-8")
    link = folder / "link.md"
    try:
        link.symlink_to(original)
    except OSError:
        pytest.skip("Symbolic links are unavailable")
    with pytest.raises(DomainError):
        artifact_version(tmp_path, "run1", "node1", 1, "runs/run1/artifacts/node1/attempt-1/docs/link.md")
