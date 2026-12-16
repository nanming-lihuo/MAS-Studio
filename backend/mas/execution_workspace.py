"""Retain explicitly requested experiment evidence across process completion."""

from contextlib import contextmanager
from pathlib import Path

from .files import safe_temporary
from .store import uid


@contextmanager
def execution_workspace(run_root, preserve=False):
    if preserve:
        root = Path(run_root) / "execution-workspaces" / uid()
        root.mkdir(parents=True, exist_ok=False)
        yield root
    else:
        with safe_temporary(prefix=".delivery-", directory=run_root) as temporary:
            yield temporary
