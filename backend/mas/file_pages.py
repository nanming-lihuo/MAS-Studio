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
    workspace_total = sum(item.get("path", "").startswith("workspace/") for item in items)
    if total <= PAGE_SIZE:
        return items, total, None, workspace_total
    token = secrets.token_urlsafe(18)
    with _lock:
        _evict_expired()
        _snapshots[token] = (
            project_id, tuple(items), workspace_total, time.monotonic() + IDLE_SECONDS
        )
        while len(_snapshots) > MAX_SNAPSHOTS:
            _snapshots.popitem(last=False)
    return items[:PAGE_SIZE], total, f"{token}.{PAGE_SIZE}", workspace_total


def next_page(project_id, cursor):
    token, offset = _parse_cursor(cursor)
    with _lock:
        items = _get_snapshot(project_id, token)
        if offset < PAGE_SIZE or offset >= len(items) or offset % PAGE_SIZE:
            raise DomainError('文件列表游标无效，请刷新目录', 409)
        end = min(offset + PAGE_SIZE, len(items))
        workspace_total = _snapshots[token][2]
        return (list(items[offset:end]), len(items),
                f"{token}.{end}" if end < len(items) else None, workspace_total)


def search(project_id, cursor, query, category=""):
    """Search the full retained listing, including pages the browser has not loaded."""
    token, offset = _parse_cursor(cursor)
    needle = query.casefold()
    with _lock:
        items = _get_snapshot(project_id, token)
        if offset < PAGE_SIZE or offset >= len(items) or offset % PAGE_SIZE:
            raise DomainError('文件列表游标无效，请刷新目录', 409)
        matches = [item for item in items
                   if (not category or category == 'workspace' and item['path'].startswith('workspace/')
                       or item.get('category') == category)
                   and needle in (item['path'] + ' ' + (item.get('display_path') or '')).casefold()]
        return {'items': matches[:200], 'total': len(matches), 'truncated': len(matches) > 200}


def _parse_cursor(cursor):
    if not isinstance(cursor, str) or len(cursor) > 128 or '.' not in cursor:
        raise DomainError('文件列表游标无效，请刷新目录', 409)
    token, offset_text = cursor.rsplit('.', 1)
    if not token or not offset_text.isdecimal():
        raise DomainError('文件列表游标无效，请刷新目录', 409)
    return token, int(offset_text)


def _get_snapshot(project_id, token):
    _evict_expired()
    saved = _snapshots.get(token)
    if not saved or saved[0] != project_id:
        raise DomainError('文件列表快照已过期，请刷新目录', 409)
    _snapshots.move_to_end(token)
    _snapshots[token] = (project_id, saved[1], saved[2], time.monotonic() + IDLE_SECONDS)
    return saved[1]


def _evict_expired():
    now = time.monotonic()
    for token, (_, _, _, deadline) in list(_snapshots.items()):
        if deadline <= now:
            _snapshots.pop(token, None)
