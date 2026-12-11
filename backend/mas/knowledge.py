"""Project-scoped, manually supplied knowledge candidates; never an execution input."""

import json
import os
import stat
from pathlib import Path

from . import pagination
from .config import DomainError
from .files import extract_document
from .pdf_pages import IMAGE_DOCUMENT_EXTS
from .security import digest
from .store import now, uid

MAX_TEXT = 2000
MAX_QUERY = 100
MAX_TERMS = 5
MAX_RESULTS = 50
SCAN_LIMIT = 1000
MAX_SOURCE_BYTES = 10_000_000
MAX_SOURCE_CHECKS = 100
OBSERVATION_SCAN_LIMIT = 200

# These are stored states, not assessments of the underlying work.
_OBSERVED_STATES = frozenset({
    'queued', 'pending', 'running', 'paused', 'interrupted', 'failed',
    'waiting_provider', 'needs_input', 'limit_reached', 'cancelled',
    'completed', 'passed', 'delivery_pending',
})


def _source_digest(project_data, data):
    """Validate stored text and, when present, the bounded project input file."""
    name, text, stored_hash = data.get('name'), data.get('text'), data.get('hash')
    if not isinstance(name, str) or not isinstance(text, str) or not isinstance(stored_hash, str):
        raise ValueError('invalid source metadata')
    path_value = data.get('source_path')
    if path_value is None:
        if digest(text) != stored_hash:
            raise ValueError('text hash mismatch')
        return None
    if not isinstance(path_value, str) or not path_value:
        raise ValueError('invalid source path')
    root = Path(project_data['root']).absolute()
    inputs = root / 'inputs'
    path = Path(path_value)
    if not path.is_absolute() or not path.is_relative_to(inputs) or '..' in path.parts:
        raise ValueError('source outside project inputs')
    # Refuse symlinks and Windows junctions throughout the path, including root.
    for part in (path, *path.parents):
        attrs = part.lstat()
        if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
            raise ValueError('linked source')
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_SOURCE_BYTES:
        raise ValueError('invalid source size or type')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('source changed while opening')
        content = source.read(MAX_SOURCE_BYTES + 1)
    if len(content) > MAX_SOURCE_BYTES:
        raise ValueError('source too large')
    file_hash = digest(content)
    extracted = extract_document(name, content)
    if extracted != text:
        raise ValueError('extracted text mismatch')
    if (file_hash if Path(name).suffix.lower() in IMAGE_DOCUMENT_EXTS else digest(text)) != stored_hash:
        raise ValueError('source hash mismatch')
    return file_hash


def _verified_source(project_data, source_data, expected_hash):
    try:
        return _source_digest(project_data, source_data) == expected_hash
    except Exception:
        # Corrupt/missing inputs must fail closed, without disclosing filesystem paths.
        return False

# A document revision is a new object. A later document of the same name in the
# same project supersedes it even though the older object remains in storage.
_VALID_SOURCE = """
    s.id IS NOT NULL
    AND s.version = json_extract(k.data, '$.source.object_version')
    AND json_extract(s.data, '$.name') = json_extract(k.data, '$.source.name')
    AND json_extract(s.data, '$.hash') = json_extract(k.data, '$.source.hash')
    AND json_extract(s.data, '$.revision') = json_extract(k.data, '$.source.revision')
    AND NOT EXISTS (
        SELECT 1 FROM objects newer
        WHERE newer.kind='document' AND newer.project_id=k.project_id
          AND json_extract(newer.data, '$.name')=json_extract(k.data, '$.source.name')
          AND newer.rowid > s.rowid
    )
"""
_JOIN = """ LEFT JOIN objects s ON s.id=json_extract(k.data, '$.source.document_id')
    AND s.kind='document' AND s.project_id=k.project_id
    JOIN objects p ON p.id=k.project_id AND p.kind='project' """


def _record(store, row):
    record = store.decode(row)
    source = record['data']['source']
    record['source_valid'] = bool(row['source_valid']) and _verified_source(
        json.loads(row['project_data']), json.loads(row['source_data']), source.get('file_hash'))
    record['text_length'] = len(record['data'].get('text', ''))
    return record


def create(store, project_id, document_id, text):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise DomainError(f'知识文本须为 1–{MAX_TEXT} 个字符')
    with store.connect(transaction=True) as db:
        source = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='document' AND project_id=?",
            (document_id, project_id),
        ).fetchone()
        if not source:
            raise DomainError('资料不存在', 404)
        data = json.loads(source['data'])
        if (not isinstance(data.get('name'), str) or not data['name']
                or not isinstance(data.get('hash'), str) or not data['hash']
                or type(data.get('revision')) is not int or data['revision'] < 1):
            raise DomainError('资料缺少可追溯版本信息', 409)
        try:
            project_row = db.execute("SELECT data FROM objects WHERE id=? AND kind='project'", (project_id,)).fetchone()
            file_hash = _source_digest(json.loads(project_row['data']), data)
        except Exception:
            raise DomainError('资料内容或原文件无法安全验证', 409) from None
        newer = db.execute(
            "SELECT 1 FROM objects WHERE kind='document' AND project_id=? "
            "AND json_extract(data,'$.name')=? AND rowid > "
            "(SELECT rowid FROM objects WHERE id=?) LIMIT 1",
            (project_id, data['name'], document_id),
        ).fetchone()
        if newer:
            raise DomainError('资料已有新版本，请选择最新版本', 409)
        id, at = uid(), now()
        payload = {'text': text.strip(), 'status': 'candidate', 'verification': 'unverified',
                   'source': {'document_id': source['id'], 'name': data['name'],
                              'hash': data['hash'], 'revision': data['revision'],
                              'object_version': source['version'], 'file_hash': file_hash}}
        db.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)',
                   (id, 'knowledge', project_id, document_id, 1, at, at,
                    json.dumps(payload, ensure_ascii=False)))
    return get(store, project_id, id)


def get(store, project_id, knowledge_id):
    with store.connect() as db:
        row = db.execute(
            'SELECT k.*, s.data AS source_data, p.data AS project_data, (' + _VALID_SOURCE + ') AS source_valid FROM objects k' + _JOIN +
            " WHERE k.kind='knowledge' AND k.project_id=? AND k.id=?",
            (project_id, knowledge_id),
        ).fetchone()
    if not row:
        raise DomainError('知识记录不存在', 404)
    return _record(store, row)


def withdraw(store, project_id, knowledge_id):
    with store.connect(transaction=True) as db:
        row = db.execute("SELECT * FROM objects WHERE kind='knowledge' AND project_id=? AND id=?",
                         (project_id, knowledge_id)).fetchone()
        if not row:
            raise DomainError('知识记录不存在', 404)
        data = json.loads(row['data'])
        if data['status'] != 'withdrawn':
            data['status'] = 'withdrawn'
            data['withdrawn_at'] = now()
            db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?',
                       (json.dumps(data, ensure_ascii=False), data['withdrawn_at'], knowledge_id))
    return get(store, project_id, knowledge_id)


def history(store, project_id, limit, cursor=None):
    max_limit = min(MAX_RESULTS, MAX_SOURCE_CHECKS)
    if type(limit) is not int or not 1 <= limit <= max_limit:
        raise DomainError(f'返回数量须为 1–{max_limit}')
    scope = ['knowledge_history', project_id, None]
    boundary = pagination.decode(cursor, scope)
    sql = ('SELECT k.*, s.data AS source_data, p.data AS project_data, (' + _VALID_SOURCE +
           ') AS source_valid FROM objects k' + _JOIN +
           " WHERE k.kind='knowledge' AND k.project_id=?")
    args = [project_id]
    if boundary:
        sql += ' AND (k.created_at,k.id)<(?,?)'
        args.extend(boundary)
    sql += ' ORDER BY k.created_at DESC,k.id DESC LIMIT ?'
    args.append(MAX_SOURCE_CHECKS + 1)
    with store.connect() as db:
        rows = db.execute(sql, args).fetchall()
    page = rows[:limit]
    more = len(rows) > limit
    return {'items': [_record(store, row) for row in page], 'count': len(page),
            'limit': limit, 'has_more': more,
            'next_cursor': pagination.encode(scope, page[-1]) if more else None,
            'source_check_limit': MAX_SOURCE_CHECKS,
            'source_checks_truncated': len(rows) > MAX_SOURCE_CHECKS}


def _observation(row):
    try:
        data = json.loads(row['data'])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    status = data.get('status')
    status = status if isinstance(status, str) and status in _OBSERVED_STATES else None
    evidence_key = 'test_result' if row['kind'] == 'node' else 'delivery_check'
    evidence = data.get(evidence_key)
    if not isinstance(evidence, dict) or type(evidence.get('passed')) is not bool:
        evidence = None
    if status is None and evidence is None:
        return None

    def version(value):
        return value if type(value) is int and value > 0 else None

    def code_version(value):
        return value if isinstance(value, str) and 0 < len(value) <= 256 and value.strip() else None

    attempt = data.get('attempt') if row['kind'] == 'node' else None
    if type(attempt) is not int or attempt < 0:
        attempt = None
    result_attempt = data.get('test_result_attempt') if row['kind'] == 'node' and evidence is not None else None
    if type(result_attempt) is not int or result_attempt < 0:
        result_attempt = None
    item = {
        'kind': row['kind'], 'status': status, 'verification': 'unverified',
        'run_id': row['id'] if row['kind'] == 'run' else row['parent_id'],
        'node_id': row['id'] if row['kind'] == 'node' else None,
        'run_version': version(row['version'] if row['kind'] == 'run' else row['run_version']),
        'node_version': version(row['version']) if row['kind'] == 'node' else None,
        'attempt': attempt, 'test_result_attempt': result_attempt,
        'created_at': row['created_at'], 'updated_at': row['updated_at'],
        'test_result': None, 'delivery_check': None,
    }
    if evidence is not None:
        candidate_version = code_version(data.get('code_version') if row['kind'] == 'node'
                                         else evidence.get('code_version'))
        item[evidence_key] = {'passed': evidence['passed'], 'code_version': candidate_version,
                              'version_available': candidate_version is not None}
        # An execution that never started proves nothing about the code, so the
        # observation text must name the environment instead of calling it a
        # failure. Only node results carry the marker: a delivery check keeps
        # the gate-refusal wording even when its process was blocked.
        if row['kind'] == 'node' and evidence.get('infrastructure_failure') is True:
            item[evidence_key]['infrastructure_failure'] = True
    return item


def observations(store, project_id, limit, cursor=None):
    """Read a bounded page of current, project-scoped run/node observations.

    The cursor advances over scanned objects, including malformed/non-observable
    ones. It is not a snapshot; concurrent updates can change later pages.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise DomainError(f'返回数量须为 1–{MAX_RESULTS}')
    scope = ['knowledge_observations', project_id, None]
    boundary = pagination.decode(cursor, scope)
    # Each indexed kind/project query reads at most scan_limit+1 candidates;
    # merge the two bounded lists, rather than sorting an entire project's history.
    sql = ("SELECT o.*, r.version AS run_version FROM objects o "
           "LEFT JOIN objects r ON o.kind='node' AND r.id=o.parent_id "
           "AND r.kind='run' AND r.project_id=o.project_id "
           "WHERE o.project_id=? AND o.kind=?")
    boundary_sql = ' AND (o.created_at,o.id)<(?,?)' if boundary else ''
    sql += boundary_sql + ' ORDER BY o.created_at DESC,o.id DESC LIMIT ?'
    with store.connect() as db:
        rows = []
        for kind in ('run', 'node'):
            args = [project_id, kind, *(boundary or ()), OBSERVATION_SCAN_LIMIT + 1]
            rows.extend(db.execute(sql, args).fetchall())
    rows.sort(key=lambda row: (row['created_at'], row['id']), reverse=True)
    rows = rows[:OBSERVATION_SCAN_LIMIT + 1]
    items = []
    consumed = 0
    for row in rows[:OBSERVATION_SCAN_LIMIT]:
        consumed += 1
        # An orphan or cross-project node must never leak through the join.
        if row['kind'] == 'node' and row['run_version'] is None:
            continue
        item = _observation(row)
        if item is not None:
            items.append(item)
            if len(items) == limit:
                break
    more = len(rows) > consumed
    return {'items': items, 'count': len(items), 'limit': limit,
            'has_more': more,
            'next_cursor': pagination.encode(scope, rows[consumed - 1]) if more and consumed else None,
            'scan_limit': OBSERVATION_SCAN_LIMIT, 'scanned': consumed,
            'scan_truncated': consumed == OBSERVATION_SCAN_LIMIT and more}


def _observation_source(db, project_id, run_id, node_id):
    run = db.execute("SELECT * FROM objects WHERE id=? AND kind='run' AND project_id=?",
                     (run_id, project_id)).fetchone()
    if not run:
        return None
    if node_id is None:
        # _observation expects the joined run_version column for nodes only.
        return _observation(run)
    node = db.execute(
        "SELECT n.*, r.version AS run_version FROM objects n JOIN objects r "
        "ON r.id=n.parent_id AND r.kind='run' AND r.project_id=n.project_id "
        "WHERE n.id=? AND n.kind='node' AND n.project_id=? AND n.parent_id=?",
        (node_id, project_id, run_id),
    ).fetchone()
    return _observation(node) if node else None


def _observation_candidate(db, store, row):
    record = store.decode(row)
    source = record['data']['source']
    current = _observation_source(db, row['project_id'], source['run_id'], source['node_id'])
    record['source_valid'] = bool(current and current['run_version'] == source['run_version']
                                  and current['node_version'] == source['node_version'])
    return record


def _observation_sources_match(saved, current):
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    # Only legacy snapshots may omit an explicitly unknown result attempt.
    if 'test_result_attempt' not in saved and current.get('test_result_attempt', object()) is None:
        saved = {**saved, 'test_result_attempt': None}
    return saved == current


def save_observation(store, project_id, run_id, node_id, run_version, node_version, text):
    if (not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT
            or type(run_version) is not int or run_version < 1
            or (node_id is None and node_version is not None)
            or (node_id is not None and (type(node_version) is not int or node_version < 1))):
        raise DomainError('观察来源版本或知识文本无效')
    identity = json.dumps([project_id, run_id, node_id, run_version, node_version],
                          ensure_ascii=False, separators=(',', ':'))
    candidate_id = 'obs_' + digest(identity)
    with store.connect(transaction=True) as db:
        source = _observation_source(db, project_id, run_id, node_id)
        if not source or source['run_version'] != run_version or source['node_version'] != node_version:
            raise DomainError('观察来源不存在或已变化，请刷新', 409)
        existing = db.execute("SELECT * FROM objects WHERE id=?", (candidate_id,)).fetchone()
        if existing:
            data = json.loads(existing['data'])
            if (existing['kind'] != 'observation_knowledge' or existing['project_id'] != project_id
                    or not _observation_sources_match(data['source'], source)
                    or data['revisions'][0]['text'] != text.strip()):
                raise DomainError('此观察已保存为不同候选', 409)
            return _observation_candidate(db, store, existing)
        at = now()
        data = {'status': 'candidate', 'verification': 'unverified', 'source': source,
                'revisions': [{'version': 1, 'text': text.strip(), 'at': at, 'action': 'save'}]}
        db.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?)',
                   (candidate_id, 'observation_knowledge', project_id, project_id, 1, at, at,
                    json.dumps(data, ensure_ascii=False)))
        row = db.execute('SELECT * FROM objects WHERE id=?', (candidate_id,)).fetchone()
        return _observation_candidate(db, store, row)


def observation_candidates(store, project_id, limit, cursor=None, query=None):
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise DomainError(f'返回数量须为 1–{MAX_RESULTS}')
    if query is not None:
        if cursor:
            raise DomainError('搜索不能使用历史游标', 409)
        if not isinstance(query, str) or len(query) > MAX_QUERY:
            raise DomainError(f'关键词总长度不能超过 {MAX_QUERY}')
        terms = [term.casefold() for term in query.split()]
        if not terms or len(terms) > MAX_TERMS:
            raise DomainError(f'请输入 1–{MAX_TERMS} 个关键词')
        with store.connect() as db:
            rows = db.execute(
                "SELECT * FROM objects WHERE kind='observation_knowledge' AND project_id=? "
                "ORDER BY created_at DESC,id DESC LIMIT ?", (project_id, SCAN_LIMIT + 1)
            ).fetchall()
            candidates = []
            for row in rows[:SCAN_LIMIT]:
                data = json.loads(row['data'])
                revisions = data.get('revisions')
                if not isinstance(revisions, list) or not revisions:
                    continue
                text = revisions[-1].get('text') if isinstance(revisions[-1], dict) else None
                if data.get('status') == 'candidate' and isinstance(text, str) and all(
                    term in text.casefold() for term in terms
                ):
                    candidates.append(row)
            items = []
            for row in candidates[:MAX_SOURCE_CHECKS]:
                item = _observation_candidate(db, store, row)
                if item['source_valid']:
                    items.append(item)
                    if len(items) == limit:
                        break
        return {'items': items, 'count': len(items), 'limit': limit,
                'has_more': False, 'next_cursor': None,
                'scan_limit': SCAN_LIMIT, 'scan_truncated': len(rows) > SCAN_LIMIT,
                'source_check_limit': MAX_SOURCE_CHECKS,
                'source_checks_truncated': len(candidates) > MAX_SOURCE_CHECKS}
    scope = ['observation_knowledge', project_id, None]
    boundary = pagination.decode(cursor, scope)
    sql = "SELECT * FROM objects WHERE kind='observation_knowledge' AND project_id=?"
    args = [project_id]
    if boundary:
        sql += ' AND (created_at,id)<(?,?)'
        args.extend(boundary)
    sql += ' ORDER BY created_at DESC,id DESC LIMIT ?'
    args.append(limit + 1)
    with store.connect() as db:
        rows = db.execute(sql, args).fetchall()
        page = rows[:limit]
        items = [_observation_candidate(db, store, row) for row in page]
    more = len(rows) > limit
    return {'items': items, 'count': len(items), 'limit': limit, 'has_more': more,
            'next_cursor': pagination.encode(scope, page[-1]) if more else None}


def observation_candidate(store, project_id, candidate_id):
    with store.connect() as db:
        row = db.execute("SELECT * FROM objects WHERE id=? AND kind='observation_knowledge' AND project_id=?",
                         (candidate_id, project_id)).fetchone()
        if not row:
            raise DomainError('观察候选不存在', 404)
        return _observation_candidate(db, store, row)


def change_observation_candidate(store, project_id, candidate_id, expected_version, text=None, withdraw=False):
    if type(expected_version) is not int or expected_version < 1:
        raise DomainError('候选版本无效')
    if not withdraw and (not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT):
        raise DomainError(f'知识文本须为 1–{MAX_TEXT} 个字符')
    with store.connect(transaction=True) as db:
        row = db.execute("SELECT * FROM objects WHERE id=? AND kind='observation_knowledge' AND project_id=?",
                         (candidate_id, project_id)).fetchone()
        if not row:
            raise DomainError('观察候选不存在', 404)
        if row['version'] != expected_version:
            raise DomainError('候选已更新，请刷新', 409)
        data = json.loads(row['data'])
        if data['status'] == 'withdrawn':
            raise DomainError('候选已撤回', 409)
        at = now()
        if withdraw:
            data['status'] = 'withdrawn'
        data['revisions'].append({'version': expected_version + 1,
                                  'text': data['revisions'][-1]['text'] if withdraw else text.strip(),
                                  'at': at, 'action': 'withdraw' if withdraw else 'correct'})
        changed = db.execute("UPDATE objects SET data=?,version=version+1,updated_at=? "
                             "WHERE id=? AND kind='observation_knowledge' AND project_id=? AND version=?",
                             (json.dumps(data, ensure_ascii=False), at, candidate_id, project_id, expected_version))
        if changed.rowcount != 1:
            raise DomainError('候选已更新，请刷新', 409)
        return _observation_candidate(db, store, db.execute('SELECT * FROM objects WHERE id=?', (candidate_id,)).fetchone())


def _audit_fingerprint(row):
    # Include the entire persisted object, not just a caller-controlled version.
    return digest(json.dumps([row[key] for key in ('id', 'kind', 'project_id', 'parent_id',
                                                   'version', 'created_at', 'updated_at', 'data')],
                             ensure_ascii=False, separators=(',', ':')))


def _audit_inputs(db, project_id, candidate_id, evidence_id):
    candidate = db.execute("SELECT * FROM objects WHERE id=? AND kind='observation_knowledge' AND project_id=?",
                           (candidate_id, project_id)).fetchone()
    evidence = db.execute("SELECT * FROM objects WHERE id=? AND kind='document' AND project_id=?",
                          (evidence_id, project_id)).fetchone()
    if not candidate or not evidence:
        return None
    try:
        data, doc = json.loads(candidate['data']), json.loads(evidence['data'])
        source = data['source']
        identity = json.dumps([project_id, source['run_id'], source['node_id'],
                               source['run_version'], source['node_version']],
                              ensure_ascii=False, separators=(',', ':'))
        if candidate['id'] != 'obs_' + digest(identity):
            return None
        run = db.execute("SELECT * FROM objects WHERE id=? AND kind='run' AND project_id=?",
                         (source['run_id'], project_id)).fetchone()
        node = None
        if source['node_id'] is not None:
            node = db.execute("SELECT * FROM objects WHERE id=? AND kind='node' AND project_id=? AND parent_id=?",
                              (source['node_id'], project_id, source['run_id'])).fetchone()
        current = _observation_source(db, project_id, source['run_id'], source['node_id'])
        revisions = data['revisions']
        if (data['status'] != 'candidate' or not isinstance(revisions, list) or not revisions
                or not isinstance(revisions[-1], dict) or not isinstance(revisions[-1].get('text'), str)
                or revisions[-1].get('version') != candidate['version']
                or not run or (source['node_id'] is not None and not node)
                or not _observation_sources_match(source, current) or doc.get('source_path') is not None
                or not isinstance(doc.get('name'), str) or not doc['name']
                or not isinstance(doc.get('text'), str) or not isinstance(doc.get('hash'), str)
                or digest(doc['text']) != doc['hash'] or type(doc.get('revision')) is not int
                or doc['revision'] < 1):
            return None
        newer = db.execute(
            "SELECT 1 FROM objects WHERE kind='document' AND project_id=? AND json_extract(data,'$.name')=? "
            "AND rowid>(SELECT rowid FROM objects WHERE id=?) LIMIT 1",
            (project_id, doc['name'], evidence_id)).fetchone()
        if newer:
            return None
        return candidate, evidence, run, node
    except (KeyError, TypeError, ValueError):
        return None


def _audit_state(db, project_id, data):
    project = db.execute("SELECT data FROM objects WHERE id=? AND kind='project'", (project_id,)).fetchone()
    try:
        if not project or json.loads(project['data']).get('deleted'):
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    rows = _audit_inputs(db, project_id, data['candidate_id'], data['evidence']['id'])
    if not rows:
        return False
    return [_audit_fingerprint(row) if row else None for row in rows] == data['fingerprints']


def record_observation_review(store, project_id, candidate_id, candidate_version, evidence_id,
                              evidence_version, scope, note):
    if (type(candidate_version) is not int or candidate_version < 1
            or type(evidence_version) is not int or evidence_version < 1
            or not isinstance(scope, str) or not scope.strip() or len(scope) > MAX_TEXT
            or not isinstance(note, str) or not note.strip() or len(note) > MAX_TEXT):
        raise DomainError('版本、适用范围或说明无效')
    with store.connect(transaction=True) as db:
        project = db.execute("SELECT data FROM objects WHERE id=? AND kind='project'", (project_id,)).fetchone()
        if not project or json.loads(project['data']).get('deleted'):
            raise DomainError('项目不存在或已删除', 404)
        rows = _audit_inputs(db, project_id, candidate_id, evidence_id)
        if not rows or rows[0]['version'] != candidate_version or rows[1]['version'] != evidence_version:
            raise DomainError('候选、来源或依据不存在、已变化或不符合要求', 409)
        doc = json.loads(rows[1]['data'])
        at, record_id = now(), uid()
        data = {'candidate_id': candidate_id, 'candidate_version': candidate_version,
                'candidate_text': json.loads(rows[0]['data'])['revisions'][-1]['text'],
                'source': json.loads(rows[0]['data'])['source'],
                'evidence': {'kind': 'document', 'id': evidence_id, 'version': evidence_version,
                             'name': doc['name'], 'revision': doc['revision'], 'hash': doc['hash']},
                'scope': scope.strip(), 'note': note.strip(),
                'fingerprints': [_audit_fingerprint(row) if row else None for row in rows]}
        # Run purge preserves audit history; project purge removes it with the project.
        db.execute('CREATE TABLE IF NOT EXISTS observation_review_audit '
                   '(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, candidate_id TEXT NOT NULL, '
                   'created_at TEXT NOT NULL, data TEXT NOT NULL)')
        db.execute('INSERT INTO observation_review_audit VALUES(?,?,?,?,?)',
                   (record_id, project_id, candidate_id, at, json.dumps(data, ensure_ascii=False)))
        return {'id': record_id, 'project_id': project_id, 'created_at': at, 'data': data,
                'bindings_current': True, 'reuse_eligible': False}


def observation_reviews(store, project_id, candidate_id, limit, cursor=None):
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise DomainError(f'返回数量须为 1–{MAX_RESULTS}')
    scope = ['observation_review_audit', project_id, candidate_id]
    boundary = pagination.decode(cursor, scope)
    with store.connect() as db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_review_audit'").fetchone():
            rows = []
        else:
            sql = 'SELECT * FROM observation_review_audit WHERE project_id=? AND candidate_id=?'
            args = [project_id, candidate_id]
            if boundary:
                sql += ' AND (created_at,id)<(?,?)'
                args.extend(boundary)
            rows = db.execute(sql + ' ORDER BY created_at DESC,id DESC LIMIT ?', [*args, limit + 1]).fetchall()
        page = rows[:limit]
        items = []
        for row in page:
            data = json.loads(row['data'])
            items.append({'id': row['id'], 'project_id': project_id, 'created_at': row['created_at'],
                          'data': data, 'bindings_current': _audit_state(db, project_id, data),
                          'reuse_eligible': False})
    more = len(rows) > limit
    return {'items': items, 'count': len(items), 'limit': limit, 'has_more': more,
            'next_cursor': pagination.encode(scope, page[-1]) if more else None}


def search(store, project_id, query, limit):
    if not isinstance(query, str) or len(query) > MAX_QUERY:
        raise DomainError(f'关键词总长度不能超过 {MAX_QUERY}')
    terms = query.split()
    if not terms or len(terms) > MAX_TERMS:
        raise DomainError(f'请输入 1–{MAX_TERMS} 个关键词')
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise DomainError(f'返回数量须为 1–{MAX_RESULTS}')
    # Only the newest SCAN_LIMIT records are searched, before keyword filtering.
    # instr treats %, _, quotes and SQL syntax as literal text.
    matches = ''.join(" AND instr(lower(json_extract(k.data,'$.text')), lower(?)) > 0" for _ in terms)
    sql = ("WITH recent AS (SELECT * FROM objects WHERE kind='knowledge' AND project_id=? "
           "ORDER BY created_at DESC,id DESC LIMIT ?) "
           'SELECT k.*, s.data AS source_data, p.data AS project_data, (' + _VALID_SOURCE + ') AS source_valid FROM recent k' + _JOIN +
           " WHERE json_extract(k.data,'$.status')='candidate' AND (" + _VALID_SOURCE + ')' +
           matches + ' ORDER BY k.created_at DESC,k.id DESC LIMIT ?')
    with store.connect() as db:
        rows = db.execute(sql, [project_id, SCAN_LIMIT, *terms, MAX_SOURCE_CHECKS + 1]).fetchall()
        count = db.execute("SELECT COUNT(*) FROM (SELECT 1 FROM objects WHERE kind='knowledge' "
                           "AND project_id=? LIMIT ?)", (project_id, SCAN_LIMIT + 1)).fetchone()[0]
    valid = []
    for row in rows[:MAX_SOURCE_CHECKS]:
        item = _record(store, row)
        if item['source_valid']:
            valid.append(item)
            if len(valid) == limit:
                break
    return {'items': valid, 'count': len(valid), 'limit': limit,
            'scan_limit': SCAN_LIMIT, 'scan_truncated': count > SCAN_LIMIT,
            'source_check_limit': MAX_SOURCE_CHECKS, 'source_checks_truncated': len(rows) > MAX_SOURCE_CHECKS}
