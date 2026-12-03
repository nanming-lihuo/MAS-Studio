"""Record temporary execution directories so future cleanup can prove ownership."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def tracked_temporary(store, run_id, project_id, run_root, prefix):
    record = None
    path = None
    try:
        with TemporaryDirectory(prefix=prefix, dir=run_root) as temporary:
            path = Path(temporary).resolve()
            record = store.create(
                "temporary_directory",
                {"path": str(path), "purpose": prefix, "status": "open", "run_id": run_id},
                project_id=project_id,
                parent_id=run_id,
            )
            yield path
    finally:
        if record and path and not path.exists():
            # A process crash leaves the open record and the directory for review.
            try:
                store.patch(record["id"], {"status": "closed"})
            except Exception:
                pass
