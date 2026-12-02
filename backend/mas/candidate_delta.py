"""Content identities for a bounded handoff between frozen candidates."""

from pathlib import Path
import difflib

from . import git_objects
from .files import file_bytes, file_entries
from .security import digest


def identities(folder):
    root = Path(folder)
    if frozen := git_objects.manifest(root):
        return {name: entry['sha256'] for name, entry in frozen[1].items()}
    return {name: digest(file_bytes(root, name)) for name in file_entries(root)}


def describe(before, after, before_version, after_version):
    previous, current = identities(before), identities(after)
    changes = []
    for name in sorted(previous.keys() | current.keys()):
        old, new = previous.get(name), current.get(name)
        if old != new:
            changes.append({
                'path': name,
                'status': 'added' if old is None else 'removed' if new is None else 'modified',
                'before_sha256': old,
                'after_sha256': new,
                'current_ref': 'candidate-file:' + name if new else None,
                'diff_ref': 'candidate-diff:' + name,
            })
    return {
        'before_version': before_version,
        'after_version': after_version,
        'unchanged_files': sum(previous.get(name) == checksum for name, checksum in current.items()),
        'changes': changes,
        'scope': '内容哈希差异，不是验收结论。旧阅读记录仅证明曾读取，不能替代当前内容核对；新会话仍可按引用读取原文。',
    }


def diff(before, after, name):
    def text(folder):
        return file_bytes(folder, name).decode('utf-8', errors='replace') if name in file_entries(folder) else ''
    content = ''.join(difflib.unified_diff(text(before).splitlines(True), text(after).splitlines(True),
                                         fromfile='previous/' + name, tofile='candidate/' + name))
    return content if len(content) <= 80000 else content[:80000] + '\n[差异超过 80000 字符，其余省略；请按 candidate-file 原文范围核对]\n'
