"""Durable, bounded upstream questions and read-only answers; no user authorization."""

import json
from . import prompt_examples as examples
import unicodedata

from .config import DomainError
from .dependency_records import DependencyIndex
from .security import digest, redact
from .store import now, uid


def unresolved_upstream_errors(store, run_id):
    """Only current, still-bound upstream reports can block delivery."""
    with store.connect() as db:
        rows = db.execute(
            "SELECT * FROM objects WHERE kind='clarification' AND parent_id=? "
            "AND json_extract(data,'$.status')='answered' "
            "AND json_extract(data,'$.answer.status')='upstream_error' "
            "ORDER BY created_at,id",
            (run_id,),
        ).fetchall()
    return [checked for row in rows
            if (checked := validate_pending(store, row['id']))['data']['status'] == 'answered']


def source_evidence_hash(db, target):
    """Fingerprint evidence identity without injecting its bodies into prompts."""
    state = target['data']
    session_id = state.get('session_id')
    session = db.execute("SELECT data FROM objects WHERE id=? AND kind='node_session'",
                         (session_id or '',)).fetchone()
    through = db.execute(
        "SELECT MAX(seq) FROM events WHERE run_id=? AND type='node.session_message' "
        "AND json_extract(data,'$.session_id')=?", (target['parent_id'], session_id or ''),
    ).fetchone()[0]
    return digest(json.dumps({
        'session_id': session_id, 'through': through,
        'context_sha256': json.loads(session[0]).get('context_sha256') if session else None,
        'summary': state.get('summary'), 'context_documents': state.get('context_documents', []),
    }, ensure_ascii=False, sort_keys=True))


def request(store, run_id, node_id, target_id, question, evidence, *, secrets=()):
    """Resolve and freeze a direct predecessor inside one serialized transaction.

    The dispatcher uses the normal run budget and verifies this saved binding
    before adopting an answer. This transaction itself never calls a model.
    """
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000:
        raise DomainError('澄清问题须为 1–2000 字符')
    if (not isinstance(evidence, list) or not 1 <= len(evidence) <= 8
            or any(not isinstance(ref, str) or not 1 <= len(ref) <= 300 for ref in evidence)):
        raise DomainError('请提供 1–8 项已查证据引用')
    question = redact(question.strip(), secrets)
    evidence = [redact(ref, secrets) for ref in evidence]
    normalized = ' '.join(unicodedata.normalize('NFKC', question).split()).casefold()
    with store.connect(transaction=True) as db:
        def get(object_id, kind):
            row = db.execute('SELECT * FROM objects WHERE id=? AND kind=?', (object_id, kind)).fetchone()
            if not row:
                raise DomainError('澄清关联记录不存在', 404)
            return store.decode(row)

        run = get(run_id, 'run')
        node, target = get(node_id, 'node'), get(target_id, 'node')
        if any(item['parent_id'] != run_id or item['project_id'] != run['project_id'] for item in (node, target)):
            raise DomainError('澄清不能跨运行或跨项目', 409)
        if run['data'].get('status') not in {'running', 'queued'}:
            raise DomainError('当前运行状态不允许新增澄清', 409)
        if node['data'].get('status') != 'running':
            raise DomainError('仅执行中的下游节点可发起澄清', 409)
        records = [store.decode(row) for row in db.execute(
            "SELECT * FROM objects WHERE kind='node' AND parent_id=? ORDER BY created_at,id", (run_id,)
        )]
        index = DependencyIndex(records, run['data'].get('graph', {}))
        allowed = {
            predecessor['id']
            for stage in node['data'].get('definition', {}).get('depends_on', [])
            if (predecessor := index.predecessor(node, stage))
        }
        if target_id not in allowed or target_id == node_id:
            raise DomainError('只能向当前交接的直接上游实例澄清', 409)
        binding = {
            'node_id': node_id, 'target_id': target_id,
            'source_attempt': target['data'].get('attempt'),
            'source_round': target['data'].get('round'),
            'code_version': target['data'].get('code_version'),
            'artifact_version': target['data'].get('artifact_version'),
            'candidate_version': run['data'].get('candidate_version'),
            'source_baseline_hash': run['data'].get('source_baseline_hash'),
            'source_evidence_hash': source_evidence_hash(db, target),
        }
        key = digest(json.dumps([binding, normalized], sort_keys=True, ensure_ascii=False))
        rows = db.execute(
            "SELECT * FROM objects WHERE kind='clarification' AND parent_id=? "
            "AND json_extract(data,'$.node_id')=?", (run_id, node_id)
        ).fetchall()
        old_items = []
        for row in rows:
            old = store.decode(row)
            if (old['data'].get('target_id') == target_id
                    and old['data'].get('status') in {'queued', 'answering', 'answered'}
                    and any(old['data'].get(k) != v for k, v in binding.items())):
                old['data'] = {**old['data'], 'status': 'stale', 'invalid_reason': '上游证据或交接版本已变化'}
                db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?',
                           (json.dumps(old['data'], ensure_ascii=False), now(), old['id']))
            old_items.append(old)
            if old['data'].get('request_key') == key:
                return old
        if len(rows) >= 3:
            raise DomainError('该节点已达到三个澄清问题上限', 409)
        if any(old['data'].get('status') in {'queued', 'answering'} for old in old_items):
            raise DomainError('请先处理该节点已有的澄清请求', 409)
        identity, at = uid(), now()
        data = {
            **binding, 'question': question, 'evidence': evidence,
            'request_key': key, 'status': 'queued', 'answer_attempts': 0,
        }
        db.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)', (
            identity, 'clarification', run['project_id'], run_id, 1, at, at,
            json.dumps(data, ensure_ascii=False),
        ))
    return store.get(identity, 'clarification')


def validate_pending(store, question_id):
    """Invalidate obsolete questions before scheduling or consuming an answer.

    Returns the durable record. Pending requests and cached answers are checked;
    this operation neither calls a model nor changes a node's execution state.
    """
    with store.connect(transaction=True) as db:
        def get(identity, kind):
            row = db.execute('SELECT * FROM objects WHERE id=? AND kind=?', (identity, kind)).fetchone()
            if not row:
                raise DomainError('澄清关联记录不存在', 404)
            return store.decode(row)

        question = get(question_id, 'clarification')
        data = question['data']
        if data['status'] not in {'queued', 'answering', 'answered'}:
            return question
        run = get(question['parent_id'], 'run')
        target = get(data['target_id'], 'node')
        node = get(data['node_id'], 'node')
        status, reason = None, None
        if run['data'].get('status') in {'cancelled', 'stopped'}:
            status, reason = 'cancelled', '关联运行已停止'
        elif any(item['parent_id'] != run['id'] or item['project_id'] != run['project_id']
                 for item in (target, node)):
            status, reason = 'stale', '关联节点的运行或项目归属变化'
        elif any(data.get(saved) != target['data'].get(field) for saved, field in (
            ('source_attempt', 'attempt'), ('source_round', 'round'),
            ('code_version', 'code_version'), ('artifact_version', 'artifact_version'),
        )) or any(data.get(field) != run['data'].get(field) for field in (
            'candidate_version', 'source_baseline_hash',
        )):
            status, reason = 'stale', '候选、基线或上游执行版本已变化'
        elif data.get('source_evidence_hash') != source_evidence_hash(db, target):
            status, reason = 'stale', '上游会话、摘要或证据索引已变化'
        if status:
            data = {**data, 'status': status, 'invalid_reason': reason}
            db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?',
                       (json.dumps(data, ensure_ascii=False), now(), question_id))
    return store.get(question_id, 'clarification')


async def dispatch(runner, record, resources, arguments):
    """One read-only, budgeted answer; never rerun the upstream stage."""
    from .providers import json_output
    if (not isinstance(arguments, dict) or set(arguments) != {'target_id', 'question', 'evidence'}
            or not isinstance(arguments['target_id'], str) or not arguments['target_id'].strip()
            or not isinstance(arguments['evidence'], list)
            or any(not isinstance(ref, str) or ref not in resources.items for ref in arguments['evidence'])):
        return {'error': '澄清须提供 target_id、question 及已索引 evidence 引用'}
    try:
        item = request(runner.store, runner.id, record['id'], arguments['target_id'],
                       arguments['question'], arguments['evidence'], secrets=runner.providers.secrets())
    except DomainError as error:
        # Invalid question/target is a correctable tool input error, not a
        # provider failure. No model request has been sent at this point.
        return {'error': str(error)}
    item = validate_pending(runner.store, item['id'])
    data = item['data']
    if data['status'] == 'answered':
        return {'id': item['id'], **data['answer'], 'call_id': data['call_id']}
    if data['status'] == 'invalid_output':
        return {'id': item['id'], 'error': '这条上游答复已两次格式无效；请核对原资料或提出不同问题',
                'call_id': data.get('call_id')}
    if data['status'] != 'queued':
        return {'id': item['id'], 'error': '澄清不可重放：' + data['status']}
    calls_used = len(data.get('call_ids') or [])
    if calls_used >= 2:
        return {'id': item['id'], 'error': '这条澄清已达到两次调用上限，请核对原资料'}
    source = runner.store.get(data['target_id'], 'node')
    session_id = source['data'].get('session_id')
    with runner.store.connect() as db:
        rows = db.execute(
            "SELECT seq,data FROM events WHERE run_id=? AND type='node.session_message' "
            "AND json_extract(data,'$.session_id')=? ORDER BY seq DESC LIMIT 6",
            (runner.id, session_id or ''),
        ).fetchall()
    evidence = [{'ref': f"session:{session_id}:{row['seq']}",
                 'excerpt': json.loads(row['data']).get('content', '')[:1500]} for row in reversed(rows)]
    refs = {entry['ref'] for entry in evidence}
    current = runner.data()
    binding = current.get('runtime_model_override') or source['data'].get('definition', {})
    runner.store.update(item['id'], {**data, 'status': 'answering', 'answer_attempts': calls_used}, item['version'])
    payload = {'question': data['question'], 'upstream_summary': source['data'].get('summary', '')[:2000],
               'evidence': evidence}
    correction = (
        '\n上一答复已完整返回，但未通过结构或来源检查：'
        + str(data.get('invalid_reason') or '格式无效')
        + '。请重新依据同一批片段返回完整 JSON；不要编造来源。'
        if calls_used else ''
    )
    reserved_before = None
    try:
        for attempt in range(calls_used, 2):
            if attempt:
                checked = validate_pending(runner.store, item['id'])
                if checked['data']['status'] != 'answering':
                    return {'id': item['id'], 'error': '修正前依据已失效，不得继续调用模型'}
            async with runner.model_slots:
                reserved_before = runner.data().get('calls_reserved', 0)
                response = await runner.providers.generate(
                    binding.get('provider_id') or current['provider_id'],
                    binding.get('model') or current.get('model'),
                    '你是原上游的只读澄清分支。依据提供的原会话片段答复，不调用工具、不改文件、不授予权限。'
                    '片段不完整时承认未知，不把推断当事实。只返回 JSON '
                    '{"status":"answered|unknown|upstream_error","answer":"具体答复",'
                    '"source_refs":["实际提供的片段引用"]}。发现原成果错误用 upstream_error，不能口头覆盖原验收。'
                    + examples.example("clarification without enough source evidence", examples.CLARIFICATION)
                    + correction,
                    json.dumps(payload, ensure_ascii=False),
                    runner.project['id'], runner.id, record['id'],
                    max_output=min(binding.get('output_tokens') or 2048, 2048),
                    reasoning_effort=binding.get('reasoning_effort'), allow_fallback=False,
                )
            checked = validate_pending(runner.store, item['id'])
            if checked['data']['status'] != 'answering':
                return {'id': item['id'], 'error': '答复返回时依据已失效，不得采用'}
            try:
                answer = json_output(response['text'])
                if (set(answer) != {'status', 'answer', 'source_refs'}
                        or answer['status'] not in {'answered', 'unknown', 'upstream_error'}
                        or not isinstance(answer['answer'], str) or not 1 <= len(answer['answer']) <= 4000
                        or not isinstance(answer['source_refs'], list)
                        or any(not isinstance(ref, str) or ref not in refs for ref in answer['source_refs'])
                        or (answer['status'] in {'answered', 'upstream_error'} and not answer['source_refs'])):
                    raise DomainError('上游答复缺少有效依据或结构不符')
            except DomainError as error:
                failure = str(error)
                calls = [*checked['data'].get('call_ids', []), response['call_id']]
                state = {**checked['data'], 'call_id': response['call_id'], 'call_ids': calls,
                         'invalid_reason': failure, 'answer_attempts': attempt + 1}
                if attempt:
                    runner.store.update(item['id'], {**state, 'status': 'invalid_output'}, checked['version'])
                    return {'id': item['id'], 'error': '上游答复两次格式无效；请核对原资料或提出不同问题',
                            'call_id': response['call_id']}
                runner.store.update(item['id'], state, checked['version'])
                correction = ('\n上一答复已完整返回，但未通过结构或来源检查：' + failure
                              + '。请重新依据同一批片段返回完整 JSON；不要编造来源。')
                continue
            runner.store.update(item['id'], {**checked['data'], 'status': 'answered',
                               'answer': answer, 'call_id': response['call_id'],
                               'call_ids': [*checked['data'].get('call_ids', []), response['call_id']],
                               'answer_attempts': attempt + 1,
                               'invalid_reason': None}, checked['version'])
            return {'id': item['id'], **answer, 'call_id': response['call_id']}
    except BaseException as error:
        checked = runner.store.get(item['id'])
        if checked['data']['status'] == 'answering':
            failed_call = getattr(error, 'call_id', None)
            calls = checked['data'].get('call_ids', [])
            if (not failed_call and reserved_before is not None
                    and runner.data().get('calls_reserved', 0) == reserved_before
                    and isinstance(error, DomainError)):
                runner.store.update(item['id'], {**checked['data'], 'status': 'queued',
                                   'answer_attempts': len(calls), 'preflight_error': str(error)},
                                   checked['version'])
                return {'id': item['id'], 'error': '澄清模型请求尚未发出：' + str(error)}
            runner.store.update(item['id'], {**checked['data'], 'status': 'unknown',
                               'call_id': failed_call or checked['data'].get('call_id'),
                               'call_ids': [*calls, failed_call] if failed_call and failed_call not in calls else calls,
                               'answer_attempts': max(len(calls) + bool(failed_call and failed_call not in calls),
                                                      checked['data'].get('answer_attempts', 0))},
                               checked['version'])
        raise
