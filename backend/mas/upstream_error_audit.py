"""Independent, read-only assessment of an upstream clarification error report."""

import json

from .config import DomainError
from .prompts import BASE
from .security import digest, redact
from .store import now


def report_evidence(runner, report):
    data = report['data']
    refs = (data.get('answer') or {}).get('source_refs') or []
    messages = []
    with runner.store.connect() as db:
        for ref in refs[:20]:
            parts = ref.split(':')
            if len(parts) != 3 or parts[0] != 'session' or not parts[2].isdigit():
                continue
            row = db.execute(
                "SELECT data FROM events WHERE run_id=? AND seq=? AND type='node.session_message' "
                "AND json_extract(data,'$.session_id')=?",
                (runner.id, int(parts[2]), parts[1]),
            ).fetchone()
            if row:
                messages.append({'ref': ref, 'excerpt': redact(
                    str(json.loads(row['data']).get('content', ''))[:1500], runner.providers.secrets())})
    return json.dumps({
        'id': report['id'], 'question': redact(str(data.get('question') or ''), runner.providers.secrets()),
        'report': redact(str((data.get('answer') or {}).get('answer') or ''), runner.providers.secrets()),
        'source_refs': refs, 'source_messages': messages,
        'source_node': data.get('target_id'),
        'source_attempt': data.get('source_attempt'),
        'candidate_version': data.get('candidate_version'),
        'scope': '上游作者的报告与原会话片段，仅供独立核查；不是已证实缺陷或授权。',
    }, ensure_ascii=False)


def scope_hash(runner, report):
    return scope_hash_state(runner.data(), runner.project['data'], report)


def scope_hash_state(state, project_data, report):
    project = state.get('project_snapshot') or project_data
    return digest(json.dumps({
        'report_id': report['id'], 'report_version': report['version'],
        'candidate_version': state.get('candidate_version'),
        'source_evidence_hash': report['data'].get('source_evidence_hash'),
        'input_revision': state.get('input_revision', 0),
        'task': project.get('task'),
        'standards': project.get('standards'),
    }, sort_keys=True, ensure_ascii=False))


def validate_result(value, reads, current_body_reads=()):
    if (not isinstance(value, dict)
            or set(value) != {'classification', 'reason', 'source_refs', 'counterexample'}
            or value.get('classification') not in {'confirmed_error', 'no_error', 'uncertain'}
            or not isinstance(value.get('reason'), str)
            or not 1 <= len(value['reason'].strip()) <= 4000
            or not isinstance(value.get('counterexample'), str)
            or not 1 <= len(value['counterexample'].strip()) <= 4000
            or not isinstance(value.get('source_refs'), list)
            or len(value['source_refs']) > 20
            or any(not isinstance(ref, str) for ref in value['source_refs'])):
        raise DomainError('上游错误独立核查须返回有效分类、理由、证据来源和反例')
    cited = set(value['source_refs'])
    required = {'evidence:clarification-report', 'evidence:original-task', 'evidence:runtime'}
    if not required <= cited or not cited <= reads:
        raise DomainError('上游错误核查必须实际读取并引用原报告、原任务及当前运行证据')
    if value['classification'] != 'uncertain' and not cited.intersection(current_body_reads):
        raise DomainError('判定原成果对错还须读取并引用相关原件或当前候选正文')
    return value


async def diagnose(runner, report):
    from .clarifications import validate_pending

    report = validate_pending(runner.store, report['id'])
    if report['data']['status'] != 'answered':
        return None
    version = runner.data().get('candidate_version')
    if not version:
        raise DomainError('尚无冻结候选，不能据上游报告判定交付')
    scope = scope_hash(runner, report)
    identity = 'upstream_audit_' + digest(report['id'] + scope)[:20]
    definition = {
        'id': identity, 'kind': 'report', 'title': '独立核查上游错误报告',
        'agent_id': 'independent-upstream-auditor', 'mode': 'single',
        'depends_on': [], 'clarification_report_id': report['id'],
        'role': '只读核对原报告、原任务和当前候选，不写文件、不修改验收标准',
    }
    node = runner.ensure_node(definition, runner.data().get('round', 1))
    if (node['data'].get('status') == 'completed'
            and node['data'].get('audited_candidate') == version
            and node['data'].get('audited_scope') == scope):
        return node['data']['diagnosis'], node
    runner.store.patch(node['id'], {'status': 'running', 'started_at': now()})
    try:
        value = await runner.model(node, BASE, runner.context(node) +
            '\n独立只读核查上游错误报告。先读取 evidence:clarification-report、evidence:original-task、'
            'evidence:runtime，再读取相关原件或当前候选正文。作者回答仅是线索；不得直接当作事实或授权。'
            '只返回 JSON {"classification":"confirmed_error|no_error|uncertain",'
            '"reason":"具体依据","source_refs":["实际已读 ref"],'
            '"counterexample":"可复核反例或确切缺失证据"}。')
        documents = runner.store.get(node['id'])['data'].get('context_documents', [])
        reads = {entry['ref'] for entry in documents
                 if entry.get('characters', 0) > 0 and isinstance(entry.get('ref'), str)}
        current_body_reads = {
            entry['ref'] for entry in documents
            if entry.get('characters', 0) > 0 and entry.get('candidate_version') == version
            and isinstance(entry.get('ref'), str)
            and entry['ref'].startswith(('candidate-file:', 'file:', 'doc:', 'evidence:'))
            and entry['ref'] not in {'evidence:clarification-report', 'evidence:original-task',
                                     'evidence:runtime'}
        }
        validate_result(value, reads, current_body_reads)
        value = {**value,
                 'reason': redact(value['reason'], runner.providers.secrets()),
                 'counterexample': redact(value['counterexample'], runner.providers.secrets())}
        current = validate_pending(runner.store, report['id'])
        if (current['data']['status'] != 'answered'
                or runner.data().get('candidate_version') != version
                or scope_hash(runner, current) != scope):
            raise DomainError('核查期间原报告、候选或用户要求已变化，原结论不能采用')
        node = runner.store.patch(node['id'], {
            'status': 'completed', 'diagnosis': value,
            'audited_candidate': version, 'audited_scope': scope, 'ended_at': now(),
        })
        return value, node
    except BaseException:
        runner.store.patch(node['id'], {'status': 'interrupted', 'ended_at': now()})
        raise
