"""Bounded, consistent pages of a project's file listing."""

from collections import OrderedDict
import secrets
import threading
import time

from .config import DomainError

PAGE_SIZE = 1000
MAX_SNAPSHOTS = 4
IDLE_SECONDS = 15 * 60

_snapshots = OrderedDict()
_lock = threading.Lock()


def first(project_id, items):
    """Retain one sorted scan so later pages do not repeat directory walks."""
    total = len(items)
    if total <= PAGE_SIZE:
        return items, total, None
    token = secrets.token_urlsafe(18)
    with _lock:
        _evict_expired()
        _snapshots[token] = (project_id, tuple(items), time.monotonic() + IDLE_SECONDS)
        while len(_snapshots) > MAX_SNAPSHOTS:
            _snapshots.popitem(last=False)
    return items[:PAGE_SIZE], total, f"{token}.{PAGE_SIZE}"


def next_page(project_id, cursor):
    if not isinstance(cursor, str) or len(cursor) > 128 or '.' not in cursor:
        raise DomainError('文件列表游标无效，请刷新目录', 409)
    token, offset_text = cursor.rsplit('.', 1)
    if not token or not offset_text.isdecimal():
        raise DomainError('文件列表游标无效，请刷新目录', 409)
    offset = int(offset_text)
    with _lock:
        _evict_expired()
        saved = _snapshots.get(token)
        if not saved or saved[0] != project_id:
            raise DomainError('文件列表快照已过期，请刷新目录', 409)
        items = saved[1]
        if offset < PAGE_SIZE or offset >= len(items) or offset % PAGE_SIZE:
            raise DomainError('文件列表游标无效，请刷新目录', 409)
        _snapshots.move_to_end(token)
        _snapshots[token] = (project_id, items, time.monotonic() + IDLE_SECONDS)
        end = min(offset + PAGE_SIZE, len(items))
        return list(items[offset:end]), len(items), f"{token}.{end}" if end < len(items) else None


def _evict_expired():
    now = time.monotonic()
    for token, (_, _, deadline) in list(_snapshots.items()):
        if deadline <= now:
            _snapshots.pop(token, None)
