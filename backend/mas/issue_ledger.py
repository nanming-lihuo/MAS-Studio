"""Evidence-backed issue history; the ledger never grants acceptance or permission."""

import json
import re

from .security import digest
from .store import now


def source_key(state):
    if state['definition']['kind'] == 'tests':
        return 'final-tests'
    return state['definition'].get('feedback_source') or re.sub(r'_r\d+$', '', state['stage_id'])


def sync(store, records):
    records = sorted(records, key=lambda record: record['data'].get('ended_at') or record['created_at'])
    with store.connect(transaction=True) as db:
        for record in records:
            state = record['data']
            if (state.get('status') != 'completed' or state.get('member_of')
                    or state.get('definition', {}).get('kind') not in {'review', 'tests', 'artifact_review'}
                    or not (state.get('code_version') or state.get('artifact_version'))):
                continue
            run_id, version = record['parent_id'], state.get('code_version') or state['artifact_version']
            kind = state['definition']['kind']
            test = state.get('test_result') or {}
            verdict = state.get('verdict') if kind in {'review', 'artifact_review'} else (
                None if test.get('infrastructure_failure') is True
                else 'pass' if test.get('passed') is True
                else 'changes_requested' if test.get('passed') is False
                else None
            )
            if verdict not in {'pass', 'changes_requested'}:
                continue
            fingerprint = digest(json.dumps([version, verdict, state.get('issues'), test], sort_keys=True))
            marker = 'issue-observation:' + record['id']
            previous = db.execute('SELECT value FROM meta WHERE key=?', (marker,)).fetchone()
            if previous and previous['value'] == fingerprint:
                continue
            db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)', (marker, fingerprint))
            source = source_key(state)
            existing = {}
            for row in db.execute("SELECT id,data FROM objects WHERE kind='issue_ledger' AND parent_id=?", (run_id,)):
                data = json.loads(row['data'])
                if data['source'] == source:
                    existing[row['id']] = data
            incoming = []
            if verdict == 'changes_requested':
                if kind == 'tests':
                    incoming = [{'id': 'regression', 'severity': 'high', 'description': '冻结候选的实际回归执行未通过', 'file': ''}]
                else:
                    incoming = [issue for issue in state.get('issues', []) if isinstance(issue, dict)]
                    if not incoming:
                        incoming = [{'id': 'review-verdict', 'severity': 'high', 'description': state.get('summary') or '评审要求修改，详见原始记录'}]
            changes = {}
            if verdict == 'pass':
                for key, issue in existing.items():
                    if issue['status'] == 'open':
                        changes[key] = {**issue, 'status': 'fixed', 'fixed_in_round': state.get('round', 1),
                                        'fixed_version': version, 'resolution_node': record['id']}
            for issue in incoming:
                identity = issue.get('id') or [issue.get('requirement'), issue.get('file'), issue.get('description')]
                key = 'issue-' + digest(json.dumps([run_id, source, identity], sort_keys=True))[:24]
                old = existing.get(key, {})
                changes[key] = {
                    **old, 'source': source, 'source_node': record['id'], 'round_opened': old.get('round_opened', state.get('round', 1)),
                    'round_observed': state.get('round', 1), 'candidate_version': version,
                    'version_type': 'artifact' if kind == 'artifact_review' else 'code',
                    'severity': str(issue.get('severity') or 'unknown')[:30], 'file': str(issue.get('file') or '')[:500],
                    'summary': str(issue.get('description') or issue.get('requirement') or '详见原始评审')[:1600],
                    'requirement': str(issue.get('requirement') or '')[:600], 'status': 'open',
                    'evidence_ref': 'issue-source:' + record['id'],
                    'reopened_count': old.get('reopened_count', 0) + int(old.get('status') == 'fixed'),
                    'fixed_in_round': None, 'fixed_version': None, 'resolution_node': None,
                }
            at = now()
            for key, data in changes.items():
                encoded = json.dumps(data, ensure_ascii=False)
                if key in existing:
                    db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?', (encoded, at, key))
                else:
                    db.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)',
                               (key, 'issue_ledger', record.get('project_id'), run_id, 1, at, at, encoded))
                db.execute('INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)',
                           (run_id, record['id'], 'issue.updated', at, json.dumps({'issue_id': key, **data}, ensure_ascii=False)))


def entries(store, run_id, candidate_version):
    with store.connect() as db:
        rows = db.execute("SELECT id,data FROM objects WHERE kind='issue_ledger' AND parent_id=? ORDER BY created_at,id", (run_id,)).fetchall()
    result = []
    for row in rows:
        item = json.loads(row['data'])
        observed_version = item.get('fixed_version') if item['status'] == 'fixed' else item.get('candidate_version')
        state = ('artifact_binding_requires_check' if item.get('version_type') == 'artifact'
                 else 'current' if observed_version == candidate_version else 'needs_recheck')
        result.append({**item, 'id': row['id'], 'validation_state': state})
    return result


def summary(store, run_id, candidate_version, limit=12):
    issues = entries(store, run_id, candidate_version)
    pending = [item for item in issues if item['status'] == 'open']
    priority = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
    pending.sort(key=lambda item: (
        item['validation_state'] != 'current', priority.get(item['severity'], 4),
        -item.get('round_observed', 1), item['id'],
    ))
    return {
        'candidate_version': candidate_version, 'open_count': len(pending), 'fixed_count': len(issues)-len(pending),
        'items': [{key: item[key] for key in ('id', 'severity', 'file', 'status', 'validation_state', 'evidence_ref', 'candidate_version')}
                  | {'summary': item['summary'][:240]} for item in pending[:limit]],
        'omitted': max(0, len(pending)-limit), 'full_ref': 'evidence:issues',
        'scope': '历史评审/执行事实的索引，不是用户授权；旧候选的问题须在当前候选复核。产物版本与代码版本分离，artifact_binding_requires_check 须核对目标版本。只有原审阅角色明确通过或真实回归通过才记录 fixed；未重复提及不表示已解决。',
    }
