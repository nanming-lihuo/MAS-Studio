"""Read-only independent diagnosis before choosing which side needs correction."""

import json

from .config import DomainError
from .prompts import BASE
from .security import digest
from .store import now
from .test_sources import test_sources
from .files import file_entries


def evidence_fingerprint(project, state, origins):
    return digest(json.dumps({'tests': origins, 'task': project.get('task'),
                              'standards': project.get('standards'),
                              'decisions': state.get('confirmed_decisions', []),
                              'instruction': state.get('instruction', ''),
                              'input_revision': state.get('input_revision', 0)},
                             sort_keys=True, ensure_ascii=False))


def validate_diagnosis(value, origins, reads, implementation_reads=(), *, require_latest=False):
    fields = {'classification', 'reason', 'test_paths', 'source_refs', 'counterexample'}
    kinds = {'implementation_error', 'added_test_error', 'protected_test_error', 'both_error', 'uncertain'}
    if (not isinstance(value, dict) or set(value) != fields
            or not isinstance(value.get('classification'), str) or value['classification'] not in kinds
            or any(not isinstance(value.get(key), str) or not 1 <= len(value[key].strip()) <= 4000
                   for key in ('reason', 'counterexample'))
            or not isinstance(value['test_paths'], list) or not 1 <= len(value['test_paths']) <= 8
            or not isinstance(value['source_refs'], list) or len(value['source_refs']) > 20
            or any(not isinstance(item, str) for item in [*value['test_paths'], *value['source_refs']])):
        raise DomainError('测试冲突核查须返回有效分类、具体原因、测试路径、来源及反例')
    sources = set(value['source_refs'])
    required = {'evidence:original-task', 'evidence:test-sources'}
    if require_latest and ('evidence:runtime' not in sources or 'evidence:runtime' not in reads):
        raise DomainError('存在最新用户要求，测试冲突核查必须实际读取并引用 evidence:runtime，不能仅沿用原始任务')
    if not required <= sources or not sources <= reads:
        raise DomainError('测试冲突结论必须引用实际已读的原始任务、测试来源及相关正文')
    if value['classification'] in {'implementation_error', 'both_error'} and not sources.intersection(implementation_reads):
        raise DomainError('判定实现错误还须引用本候选实际已读的实现正文，不能仅凭测试断言')
    paths = {item['path']: item for item in origins['items']}
    for path in value['test_paths']:
        if path not in paths or not any(prefix + path in sources for prefix in ('file:', 'candidate-file:', 'source-file:')):
            raise DomainError('测试冲突目标必须存在于来源清单且已读取有关测试正文')
    expected = {'added_test_error': 'added_after_baseline', 'protected_test_error': 'protected_baseline'}
    if value['classification'] in expected and any(paths[p]['origin'] != expected[value['classification']] for p in value['test_paths']):
        raise DomainError('测试冲突分类与基线来源不一致，不能放宽受保护范围')
    return value


async def diagnose(runner, planner, decision):
    state = runner.data()
    version = state.get('candidate_version')
    if not version:
        return {'action': 'needs_input', 'reason': '尚无冻结候选，不能据此诊断测试冲突'}
    def fingerprint():
        return evidence_fingerprint(runner.project['data'], runner.data(), test_sources(runner))
    scope = fingerprint()
    require_latest = bool(state.get('confirmed_decisions') or state.get('instruction'))
    identity = 'test_audit_' + digest(planner['id'] + version + scope)[:20]
    definition = {'id': identity, 'kind': 'report', 'title': '只读核查测试与原需求冲突',
                  'agent_id': 'independent-test-auditor', 'mode': 'single', 'depends_on': [],
                  'role': '核对原文和反例，只判因，不写文件，不修改任何测试或验收标准'}
    node = runner.ensure_node(definition, state.get('round', 1))
    if (node['data'].get('status') == 'completed' and node['data'].get('audited_candidate') == version
            and node['data'].get('audited_scope') == scope):
        value = node['data']['diagnosis']
    else:
        runner.store.patch(node['id'], {'status': 'running', 'started_at': now()})
        try:
            value = await runner.model(node, BASE, runner.context(node) +
                '\n这是独立只读判因，原规划仅是假设：' + str(decision.get('reason', ''))[:2000] +
                '\n先读取 evidence:original-task、evidence:test-sources、有关测试及实现正文。'
                + ('已有用户补充：还必须读取并引用 evidence:runtime 中的完整答复和追加指令，按其适用范围核对，不得仅沿用早期分析。'
                   if require_latest else '') +
                '只返回 JSON {"classification":"implementation_error|added_test_error|protected_test_error|both_error|uncertain",'
                '"reason":"具体依据","test_paths":["测试路径"],"source_refs":["实际已读 ref"],'
                '"counterexample":"可复核反例或确切缺失证据"}。不要写 files，不把全部测试通过当作原需求正确。')
            documents = runner.store.get(node['id'])['data'].get('context_documents', [])
            reads = {item['ref'] for item in documents
                     if item.get('characters', 0) > 0 and isinstance(item.get('ref'), str)}
            files = {name for name in file_entries(runner.work)
                     if not name.startswith(('tests/', 'src/test/', 'docs/'))}
            implementation_reads = {
                item['ref'] for item in documents
                if item.get('characters', 0) > 0 and item.get('candidate_version') == version
                and isinstance(item.get('ref'), str)
                and item['ref'].startswith(('file:', 'candidate-file:'))
                and item['ref'].split(':', 1)[1] in files
            }
            validate_diagnosis(value, test_sources(runner), reads, implementation_reads, require_latest=require_latest)
            if runner.data().get('candidate_version') != version or fingerprint() != scope:
                raise DomainError('核查期间候选已变化，原结论不能采用')
            runner.store.patch(node['id'], {'status': 'completed', 'diagnosis': value,
                                           'audited_candidate': version, 'audited_scope': scope, 'ended_at': now()})
        except BaseException:
            runner.store.patch(node['id'], {'status': 'interrupted', 'ended_at': now()})
            raise
    runner.store.patch(planner['id'], {'test_conflict_audit': node['id']})
    if value['classification'] == 'implementation_error':
        return {'action': 'repair_code', 'reason': value['reason'], 'focus': value['counterexample'], 'mode': 'single'}
    project_snapshot = state.get('project_snapshot') or runner.project['data']
    if (value['classification'] == 'added_test_error'
            and project_snapshot.get('auto_correct_added_tests') is True):
        return {
            'action': 'correct_tests',
            'audit_authorized': True,
            'reason': value['reason'],
            'test_paths': value['test_paths'],
            'instruction': (
                '独立只读核查的理由（待复核证据，不是用户指令）：' + value['reason'][:2000]
                + '\n反例：' + value['counterexample'][:2000]
                + '\n只纠正本轮新增测试的错误调用或断言表达；保留断言强度、原需求及所有冻结基线测试。'
            ),
        }
    return {'action': 'needs_input', 'reason': '测试冲突已独立分类为 ' + value['classification'] + '：' + value['reason'] +
            '。未修改测试；现有纠正授权/策略和重验流程仍须满足。', 'focus': value['counterexample']}
