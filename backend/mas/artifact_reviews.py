"""Read-only review contracts bound to actual saved document artifacts."""

import json

from .artifact_version import artifact_version
from .config import DomainError
from .files import root_for
from .security import digest


def capture(runner, definition):
    targets = []
    latest = runner.latest()
    for logical_id in definition.get('review_of', []):
        producer = latest.get(logical_id)
        if not producer or producer['data'].get('status') != 'completed':
            raise DomainError('产物审阅的上游节点尚未完成：' + logical_id)
        state = producer['data']
        attempt = state.get('attempt', 0)
        paths = state.get('produced_artifacts')
        if paths is None:
            prefix = f"runs/{runner.id}/artifacts/{producer['id']}/attempt-{attempt}/"
            paths = [path for path in state.get('artifacts', [])
                     if path.startswith((prefix+'docs/', prefix+'assets/'))]
        if not paths:
            raise DomainError('上游没有可核对的文档产物：' + logical_id)
        files = [artifact_version(root_for(runner.project), runner.id, producer['id'], attempt, path)
                 for path in sorted(set(paths))]
        targets.append({'stage_id': logical_id, 'producer_id': producer['id'], 'attempt': attempt,
                        'version': digest(json.dumps(files, sort_keys=True, ensure_ascii=False)), 'files': files})
    if not targets:
        raise DomainError('产物审阅须声明 review_of 上游节点')
    return {'version': digest(json.dumps(targets, sort_keys=True, ensure_ascii=False)), 'targets': targets}


def unread_targets(state, captured):
    reads = {(item.get('ref'), item.get('content_sha256'), item.get('source_sha256'))
             for item in state.get('context_documents', []) if item.get('characters', 0) > 0}
    return [file for target in captured['targets'] for file in target['files']
            if ('artifact:' + file['path'], file.get('text_sha256', file['sha256']),
                file['sha256'] if 'text_sha256' in file else None) not in reads]


def verify_current(runner, record, *, require_reads=True):
    state = runner.store.get(record['id'])['data']
    captured = state.get('artifact_targets')
    if not captured or capture(runner, state['definition']) != captured:
        raise DomainError('审阅产物版本已变化，旧结论不能用于当前产物')
    if require_reads:
        missing = [file['path'] for file in unread_targets(state, captured)]
        if missing:
            raise DomainError('产物审阅须先读取本版目标正文：' + '、'.join(missing[:3]))
    return captured


def acceptance_problem(runner):
    for definition in runner.data()['graph']['nodes']:
        if definition['kind'] != 'artifact_review':
            continue
        record = runner.latest().get(definition['id'])
        if not record or record['data'].get('status') != 'completed' or record['data'].get('verdict') != 'pass':
            return '产物审阅尚未通过：' + definition['title']
        try:
            verify_current(runner, record)
        except DomainError as error:
            return str(error)
    return ''
