"""Read-only test provenance; never grants permission to amend tests."""

from pathlib import Path

from .files import file_bytes, file_entries
from .security import digest


def test_sources(runner):
    return test_sources_for(runner.data(), runner.work, runner.records())


def test_sources_for(state, work, records):

    def inventory(path):
        if not path or not Path(path).is_dir():
            return None
        root = Path(path)
        return {name: digest(file_bytes(root, name)) for name in file_entries(root)
                if name.startswith(('tests/', 'src/test/'))}

    baseline = inventory(state.get('source_baseline_snapshot'))
    candidate = inventory(state.get('candidate_snapshot'))
    workspace = inventory(work)
    origins = {}
    for record in records:
        if record['data'].get('definition', {}).get('kind') == 'tests':
            for change in record['data'].get('file_changes', []):
                if change.get('status') == 'added':
                    origins.setdefault(change.get('path'), []).append(record['id'])
    names = sorted(set(baseline or {}) | set(candidate or {}) | set(workspace or {}))
    items = []
    for name in names:
        before = (baseline or {}).get(name)
        current = (workspace or {}).get(name)
        items.append({
            'path': name,
            'origin': ('unknown' if baseline is None else
                       'protected_baseline' if before is not None else
                       'added_after_baseline'),
            'baseline_sha256': before,
            'candidate_sha256': (candidate or {}).get(name),
            'workspace_sha256': current,
            'workspace_matches_baseline': current == before if before is not None else None,
            'recorded_added_by': sorted(set(origins.get(name, []))),
        })
    return {
        'candidate_version': state.get('candidate_version'),
        'baseline_available': baseline is not None,
        'candidate_available': candidate is not None,
        'workspace_available': workspace is not None,
        'items': items,
        'scope': '只读路径与字节哈希证据，不证明断言正确，也不授予修改权限。'
                 'protected_baseline 继续受冻结基线规则保护；新增路径不等于可以削弱测试。'
                 'recorded_added_by 仅说明记录中的新增路径，不保证当前字节未被后来修改。'
                 '冲突先核对 evidence:original-task、evidence:runtime 与测试正文，保留强度并重新验证。',
    }
