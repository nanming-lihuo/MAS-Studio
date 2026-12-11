from io import BytesIO
from pathlib import Path

from mas import api
from mas.security import digest
from test_api import client


def project(client, name):
    from mas.store import uid
    return client.post('/api/projects', json={'name': name, 'task': 'report',
                                              'output_directory': str(api.store.path.parent / uid()),
                                              'provider_id': 'fixture'}).raise_for_status().json()['id']


def document(client, pid, text='original'):
    return client.post(f'/api/projects/{pid}/documents/text',
                       json={'name': 'source.md', 'text': text}).raise_for_status().json()


def create(client, pid, doc, text='alpha beta'):
    return client.post(f'/api/projects/{pid}/knowledge',
                       json={'document_id': doc['id'], 'text': text})


def test_lifecycle_revisions_and_project_isolation(client):
    first, second = project(client, 'first'), project(client, 'second')
    doc = document(client, first)
    route = f'/api/projects/{first}/knowledge'
    item = create(client, first, doc).raise_for_status().json()
    kid = item['id']
    assert item['source_valid'] is True
    assert item['text_length'] == len('alpha beta')
    assert item['data']['status'] == 'candidate'
    assert item['data']['verification'] == 'unverified'
    assert item['data']['source'] == {'document_id': doc['id'], 'name': doc['data']['name'],
                                      'hash': doc['data']['hash'], 'revision': 1,
                                      'object_version': doc['version'], 'file_hash': None}
    assert create(client, second, doc).status_code == 404
    assert client.get(f'/api/projects/{second}/knowledge/{kid}').status_code == 404
    assert client.post(f'/api/projects/{second}/knowledge/{kid}/withdraw').status_code == 404
    assert client.get(f'/api/projects/{second}/knowledge/search', params={'q': 'alpha'}).json()['items'] == []
    assert len(client.get(route + '/search', params={'q': 'alpha beta'}).json()['items']) == 1
    updated = document(client, first, 'new revision')
    assert client.get(f'{route}/{kid}').json()['source_valid'] is False
    assert client.get(route + '/search', params={'q': 'alpha'}).json()['items'] == []
    assert create(client, first, doc).status_code == 409
    fresh = create(client, first, updated).json()
    withdrawn = client.post(f"{route}/{fresh['id']}/withdraw").json()
    assert withdrawn['data']['status'] == 'withdrawn'
    assert client.post(f"{route}/{fresh['id']}/withdraw").json()['version'] == withdrawn['version']
    assert client.get(route + '/search', params={'q': 'alpha'}).json()['items'] == []
    assert client.get(f"{route}/{fresh['id']}").json()['data']['withdrawn_at']


def test_missing_or_modified_source_invalidates(client):
    pid = project(client, 'validity')
    doc = document(client, pid)
    item = create(client, pid, doc).json()
    route = f'/api/projects/{pid}/knowledge'
    api.store.patch(doc['id'], {'hash': 'changed'})
    assert not client.get(f"{route}/{item['id']}").json()['source_valid']
    assert not client.get(route + '/search', params={'q': 'alpha'}).json()['items']
    doc2 = document(client, pid, 'replacement')
    item2 = create(client, pid, doc2).json()
    with api.store.connect() as db:
        db.execute('DELETE FROM objects WHERE id=?', (doc2['id'],))
    assert not client.get(f"{route}/{item2['id']}").json()['source_valid']
    assert not client.get(route + '/search', params={'q': 'alpha'}).json()['items']


def test_validation_literal_search_and_session_csrf(client):
    pid = project(client, 'validation')
    doc = document(client, pid)
    route = f'/api/projects/{pid}/knowledge'
    assert client.post(route, json={'document_id': doc['id'], 'text': 'x', 'path': '/tmp/x'}).status_code == 422
    assert create(client, pid, doc, 'x' * 2001).status_code == 422
    assert create(client, pid, doc, '   ').status_code == 422
    create(client, pid, doc, "literal %_ ' OR 1=1 --")
    assert len(client.get(route + '/search', params={'q': '%_'}).json()['items']) == 1
    assert client.get(route + '/search', params={'q': '%'}).json()['items']
    assert not client.get(route + '/search', params={'q': 'not_present'}).json()['items']
    for params in ({'q': ''}, {'q': 'x' * 101}, {'q': 'a b c d e f'}, {'q': 'x', 'limit': 51}):
        assert client.get(route + '/search', params=params).status_code == 422
    csrf = client.headers.pop('X-CSRF-Token')
    assert create(client, pid, doc).status_code == 403
    client.headers['X-CSRF-Token'] = csrf
    session = client.cookies.get('mas_session')
    client.cookies.clear()
    assert client.get(route + '/search', params={'q': 'literal'}).status_code == 401
    client.cookies.set('mas_session', session)


def test_search_scan_and_result_bounds(client, monkeypatch):
    from mas import knowledge
    monkeypatch.setattr(knowledge, 'SCAN_LIMIT', 2)
    pid = project(client, 'bounds')
    doc = document(client, pid)
    create(client, pid, doc, 'needle oldest').raise_for_status()
    create(client, pid, doc, 'needle middle').raise_for_status()
    create(client, pid, doc, 'needle latest').raise_for_status()
    response = client.get(f'/api/projects/{pid}/knowledge/search', params={'q': 'needle', 'limit': 1}).json()
    assert len(response['items']) == 1
    assert response['items'][0]['data']['text'] == 'needle latest'
    assert response['scan_limit'] == 2 and response['scan_truncated'] is True


def test_source_file_changes_deletion_and_outside_path(client, tmp_path):
    pid = project(client, 'files')
    route = f'/api/projects/{pid}/knowledge'
    doc = client.post(f'/api/projects/{pid}/documents', files={'file': ('notes.txt', b'original')}).json()
    item = create(client, pid, doc).raise_for_status().json()
    path = Path(doc['data']['source_path'])
    assert item['data']['source']['file_hash'] == digest(b'original')
    path.write_bytes(b'changed')
    assert not client.get(f"{route}/{item['id']}").json()['source_valid']
    assert not client.get(route + '/search', params={'q': 'alpha'}).json()['items']
    assert create(client, pid, doc).status_code == 409
    path.unlink()
    assert not client.get(f"{route}/{item['id']}").json()['source_valid']
    history = client.get(route).raise_for_status().json()
    assert history['items'][0]['id'] == item['id'] and history['items'][0]['source_valid'] is False
    outside = tmp_path / 'outside.txt'
    outside.write_bytes(b'original')
    api.store.patch(doc['id'], {'source_path': str(outside)})
    assert create(client, pid, doc).status_code == 409


def test_text_hash_and_file_extraction_mismatch(client):
    pid = project(client, 'text hash')
    doc = document(client, pid)
    api.store.patch(doc['id'], {'text': 'tampered'})
    assert create(client, pid, doc).status_code == 409
    uploaded = client.post(f'/api/projects/{pid}/documents', files={'file': ('upload.txt', b'actual')}).json()
    api.store.patch(uploaded['id'], {'text': 'forged', 'hash': digest('forged')})
    assert create(client, pid, uploaded).status_code == 409


def test_image_byte_hash_semantics(client):
    from PIL import Image
    pid = project(client, 'image')
    stream = BytesIO()
    Image.new('RGB', (3, 3), 'red').save(stream, format='PNG')
    data = stream.getvalue()
    doc = client.post(f'/api/projects/{pid}/documents', files={'file': ('image.png', data)}).json()
    assert doc['data']['hash'] == digest(data) != digest(doc['data']['text'])
    item = create(client, pid, doc).raise_for_status().json()
    assert item['source_valid'] and item['data']['source']['file_hash'] == digest(data)
    Path(doc['data']['source_path']).write_bytes(data + b'changed')
    assert not client.get(f"/api/projects/{pid}/knowledge/{item['id']}").json()['source_valid']


def test_history_retains_withdrawn_and_invalid_records_but_is_scoped(client):
    first, second = project(client, 'history-a'), project(client, 'history-b')
    doc = document(client, first)
    item = create(client, first, doc).raise_for_status().json()
    withdrawn = client.post(f"/api/projects/{first}/knowledge/{item['id']}/withdraw").json()
    assert withdrawn['data']['status'] == 'withdrawn'
    other_doc = document(client, second)
    other = create(client, second, other_doc).raise_for_status().json()
    history = client.get(f'/api/projects/{first}/knowledge').raise_for_status().json()
    assert history['count'] == 1 and history['items'][0]['data']['status'] == 'withdrawn'
    assert history['items'][0]['source_valid'] is True
    api.store.patch(doc['id'], {'hash': 'changed'})
    history = client.get(f'/api/projects/{first}/knowledge', params={'limit': 1}).json()
    assert history['items'][0]['id'] == item['id'] and history['items'][0]['source_valid'] is False
    assert client.get(f'/api/projects/{second}/knowledge').json()['items'][0]['id'] == other['id']


def test_history_is_bounded_and_cursor_paginates(client, monkeypatch):
    from mas import knowledge
    monkeypatch.setattr(knowledge, 'MAX_SOURCE_CHECKS', 2)
    pid = project(client, 'history-bound')
    doc = document(client, pid)
    for index in range(4):
        create(client, pid, doc, f'item {index}').raise_for_status()
    first = client.get(f'/api/projects/{pid}/knowledge', params={'limit': 1}).json()
    assert first['has_more'] and first['next_cursor']
    assert first['source_check_limit'] == 2 and first['source_checks_truncated'] is True
    second = client.get(f'/api/projects/{pid}/knowledge', params={'limit': 1, 'cursor': first['next_cursor']}).json()
    assert second['items'][0]['id'] != first['items'][0]['id']
    other_pid = project(client, 'history-other')
    assert client.get(f'/api/projects/{other_pid}/knowledge', params={'cursor': first['next_cursor']}).status_code == 422


def test_observations_scoped_and_conservative(client):
    first, second = project(client, 'observations-a'), project(client, 'observations-b')
    route = f'/api/projects/{first}/knowledge/observations'
    assert client.get(route).raise_for_status().json()['items'] == []
    run = api.store.create('run', {'status': 'needs_input', 'delivery_check': {
        'passed': False, 'code_version': 'candidate-a', 'error': 'private detail'}}, project_id=first)
    node = api.store.create('node', {'status': 'interrupted', 'attempt': 2,
        'code_version': 'candidate-a', 'test_result': {'passed': False, 'log': 'private log'}},
        project_id=first, parent_id=run['id'])
    other = api.store.create('run', {'status': 'passed'}, project_id=second)
    api.store.create('node', {'status': 'failed'}, project_id=first, parent_id=other['id'])
    items = client.get(route).raise_for_status().json()['items']
    assert len(items) == 2
    by_kind = {item['kind']: item for item in items}
    assert by_kind['run']['delivery_check'] == {'passed': False, 'code_version': 'candidate-a', 'version_available': True}
    assert by_kind['node']['test_result'] == {'passed': False, 'code_version': 'candidate-a', 'version_available': True}
    assert by_kind['node']['run_id'] == run['id'] and by_kind['node']['node_id'] == node['id']
    assert by_kind['node']['attempt'] == 2 and by_kind['node']['node_version'] == node['version']
    assert by_kind['node']['test_result_attempt'] is None
    api.store.patch(node['id'], {'test_result_attempt': 1})
    observed = next(item for item in client.get(route).json()['items'] if item['kind'] == 'node')
    assert observed['attempt'] == 2 and observed['test_result_attempt'] == 1
    for invalid_attempt in (True, -1, '1'):
        api.store.patch(node['id'], {'test_result_attempt': invalid_attempt})
        observed = next(item for item in client.get(route).json()['items'] if item['kind'] == 'node')
        assert observed['test_result_attempt'] is None
    assert all(item['run_version'] == run['version'] and item['verification'] == 'unverified' for item in items)
    assert 'private' not in str(items)
    assert {item['run_id'] for item in client.get(f'/api/projects/{second}/knowledge/observations').json()['items']} == {other['id']}
    assert client.get('/api/projects/missing/knowledge/observations').status_code == 404


def test_observations_keep_environment_blocked_marker_on_node_tests(client):
    pid = project(client, 'observations-blocked')
    run = api.store.create('run', {'status': 'failed', 'delivery_check': {
        'passed': False, 'code_version': 'candidate-a', 'infrastructure_failure': True}},
        project_id=pid)
    node = api.store.create('node', {'status': 'completed', 'code_version': 'candidate-a',
        'test_result': {'passed': False, 'infrastructure_failure': True}},
        project_id=pid, parent_id=run['id'])
    loose = api.store.create('node', {'status': 'failed', 'test_result': {
        'passed': False, 'infrastructure_failure': 'true'}},
        project_id=pid, parent_id=run['id'])
    items = client.get(f'/api/projects/{pid}/knowledge/observations').raise_for_status().json()['items']
    run_item = next(item for item in items if item['kind'] == 'run')
    blocked = next(item for item in items if item['node_id'] == node['id'])
    assert blocked['test_result']['passed'] is False
    assert blocked['test_result']['infrastructure_failure'] is True
    # Delivery checks keep the gate-refusal wording even when the process was blocked.
    assert 'infrastructure_failure' not in run_item['delivery_check']
    # Only the exact boolean marker travels; a truthy string must not.
    unmarked = next(item for item in items if item['node_id'] == loose['id'])
    assert 'infrastructure_failure' not in unmarked['test_result']


def test_observations_success_and_invalid_versions(client):
    pid = project(client, 'observations-versions')
    run = api.store.create('run', {'status': 'passed', 'delivery_check': {'passed': True}}, project_id=pid)
    api.store.create('node', {'status': 'completed', 'attempt': 'bad', 'code_version': 12,
        'test_result': {'passed': True}}, project_id=pid, parent_id=run['id'])
    broken = api.store.create('node', {'status': 'failed', 'test_result_attempt': 3,
                                       'test_result': {'passed': 'true'}},
                     project_id=pid, parent_id=run['id'])
    with api.store.connect() as db:
        db.execute('UPDATE objects SET version=0 WHERE id=?', (broken['id'],))
    items = client.get(f'/api/projects/{pid}/knowledge/observations').raise_for_status().json()['items']
    run_item = next(item for item in items if item['kind'] == 'run')
    test_item = next(item for item in items if item['test_result'])
    assert run_item['delivery_check'] == {'passed': True, 'code_version': None, 'version_available': False}
    assert test_item['test_result'] == {'passed': True, 'code_version': None, 'version_available': False}
    assert test_item['attempt'] is None
    invalid = next(item for item in items if item['status'] == 'failed')
    assert invalid['test_result'] is None and invalid['node_version'] is None
    assert invalid['test_result_attempt'] is None
    assert all(item['verification'] == 'unverified' for item in items)


def test_observations_bounds_cursor_and_no_side_effects(client, monkeypatch):
    from mas import knowledge
    monkeypatch.setattr(knowledge, 'OBSERVATION_SCAN_LIMIT', 2)
    pid, other = project(client, 'observations-pages'), project(client, 'observations-other')
    for _ in range(4):
        api.store.create('run', {'status': 'failed'}, project_id=pid)
    # A non-observable object still counts toward the scan and cursor.
    api.store.create('run', {'status': 'unrecognized'}, project_id=pid)
    with api.store.connect() as db:
        before = [tuple(row) for row in db.execute('SELECT * FROM objects ORDER BY id')]
        events_before = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    def forbidden(*args, **kwargs):
        raise AssertionError('observations must not write or invoke a model')
    for name in ('create', 'patch', 'update', 'event'):
        monkeypatch.setattr(api.store, name, forbidden)
    monkeypatch.setattr(api.providers, 'generate', forbidden)
    monkeypatch.setattr(api.providers, '_call', forbidden)
    route = f'/api/projects/{pid}/knowledge/observations'
    first = client.get(route, params={'limit': 2}).raise_for_status().json()
    assert first['scanned'] == 2 and first['scan_truncated'] and len(first['items']) == 1
    seen = [item['run_id'] for item in first['items']]
    cursor = first['next_cursor']
    assert client.get(f'/api/projects/{other}/knowledge/observations', params={'cursor': cursor}).status_code == 422
    while cursor:
        page = client.get(route, params={'limit': 2, 'cursor': cursor}).raise_for_status().json()
        seen.extend(item['run_id'] for item in page['items'])
        cursor = page['next_cursor']
    assert len(seen) == len(set(seen)) == 4
    for limit in (0, 51, -1):
        assert client.get(route, params={'limit': limit}).status_code == 422
    with api.store.connect() as db:
        assert [tuple(row) for row in db.execute('SELECT * FROM objects ORDER BY id')] == before
        assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == events_before


def test_observation_candidate_lifecycle_and_source_binding(client, monkeypatch):
    pid, other = project(client, 'candidate-a'), project(client, 'candidate-b')
    run = api.store.create('run', {'status': 'running'}, project_id=pid)
    node = api.store.create('node', {'status': 'failed'}, project_id=pid, parent_id=run['id'])
    route = f'/api/projects/{pid}/knowledge/observation-candidates'
    body = {'run_id': run['id'], 'node_id': node['id'], 'run_version': run['version'],
            'node_version': node['version'], 'text': '观察候选'}
    monkeypatch.setattr(api.providers, 'generate', lambda *a, **k: (_ for _ in ()).throw(AssertionError('model called')))
    saved = client.post(route, json=body).raise_for_status().json()
    assert saved['data']['verification'] == 'unverified' and saved['source_valid']
    assert client.post(route, json=body).json()['id'] == saved['id']
    legacy_source = dict(saved['data']['source'])
    legacy_source.pop('test_result_attempt')
    import json
    legacy_data = dict(saved['data'])
    legacy_data['source'] = legacy_source
    with api.store.connect() as db:
        db.execute('UPDATE objects SET data=? WHERE id=?', (json.dumps(legacy_data), saved['id']))
    legacy = client.post(route, json=body).raise_for_status().json()
    assert legacy['id'] == saved['id'] and 'test_result_attempt' not in legacy['data']['source']
    assert client.post(route, json={**body, 'text': '不同'}).status_code == 409
    assert client.post(f'/api/projects/{other}/knowledge/observation-candidates', json=body).status_code == 409
    unrelated = api.store.create('run', {'status': 'running'}, project_id=pid)
    assert client.post(route, json={**body, 'run_id': unrelated['id']}).status_code == 409
    path = f"{route}/{saved['id']}"
    corrected = client.post(path + '/correct', json={'version': 1, 'text': '纠正'}).raise_for_status().json()
    assert corrected['version'] == 2 and [x['text'] for x in corrected['data']['revisions']] == ['观察候选', '纠正']
    assert client.post(path + '/withdraw', json={'version': 1}).status_code == 409
    withdrawn = client.post(path + '/withdraw', json={'version': 2}).raise_for_status().json()
    assert withdrawn['version'] == 3 and withdrawn['data']['status'] == 'withdrawn'
    assert [x['action'] for x in withdrawn['data']['revisions']] == ['save', 'correct', 'withdraw']
    assert client.post(path + '/correct', json={'version': 3, 'text': 'no'}).status_code == 409
    assert client.get(f'/api/projects/{other}/knowledge/observation-candidates/{saved["id"]}').status_code == 404
    assert len(client.get(route).json()['items']) == 1
    assert client.get(f'/api/projects/{pid}/knowledge').json()['count'] == 0
    api.store.patch(run['id'], {'status': 'completed'})
    assert not client.get(path).json()['source_valid']
    assert client.post(route, json=body).status_code == 409


def test_observation_candidate_node_invalidation_and_validation(client):
    pid = project(client, 'candidate-node-version')
    run = api.store.create('run', {'status': 'running'}, project_id=pid)
    node = api.store.create('node', {'status': 'failed'}, project_id=pid, parent_id=run['id'])
    route = f'/api/projects/{pid}/knowledge/observation-candidates'
    body = {'run_id': run['id'], 'node_id': node['id'], 'run_version': 1, 'node_version': 1, 'text': 'x'}
    assert client.post(route, json={**body, 'run_version': True}).status_code == 422
    assert client.post(route, json={**body, 'node_version': None}).status_code == 422
    saved = client.post(route, json=body).raise_for_status().json()
    api.store.patch(node['id'], {'status': 'completed'})
    assert not client.get(f"{route}/{saved['id']}").json()['source_valid']
    assert client.post(route, json=body).status_code == 409
    fresh = client.post(route, json={**body, 'node_version': 2}).raise_for_status().json()
    assert fresh['id'] != saved['id'] and fresh['source_valid']


def test_observation_candidate_search_excludes_withdrawn_and_stale_sources(client):
    pid, other = project(client, 'candidate-search'), project(client, 'candidate-search-other')
    route = f'/api/projects/{pid}/knowledge/observation-candidates'
    run1 = api.store.create('run', {'status': 'failed'}, project_id=pid)
    run2 = api.store.create('run', {'status': 'failed'}, project_id=pid)
    run3 = api.store.create('run', {'status': 'failed'}, project_id=pid)
    first = client.post(route, json={'run_id': run1['id'], 'run_version': 1,
                                     'text': 'Levy formula corrected'}).raise_for_status().json()
    client.post(route, json={'run_id': run2['id'], 'run_version': 1,
                             'text': 'Levy stale source'}).raise_for_status()
    withdrawn = client.post(route, json={'run_id': run3['id'], 'run_version': 1,
                                         'text': 'Levy withdrawn'}).raise_for_status().json()
    api.store.patch(run2['id'], {'status': 'completed'})
    client.post(f"{route}/{withdrawn['id']}/withdraw", json={'version': 1}).raise_for_status()
    found = client.get(route, params={'q': 'levy corrected'}).raise_for_status().json()
    assert [item['id'] for item in found['items']] == [first['id']]
    assert found['has_more'] is False and found['next_cursor'] is None
    assert [item['id'] for item in client.get(route, params={'q': 'Levy'}).json()['items']] == [first['id']]
    assert client.get(f'/api/projects/{other}/knowledge/observation-candidates',
                      params={'q': 'Levy'}).json()['items'] == []
    assert client.get(route, params={'q': 'Levy', 'cursor': 'invalid'}).status_code == 409
    assert client.get(route, params={'q': ' '}).status_code == 422
    assert len(client.get(route).json()['items']) == 3


def test_observation_candidate_survives_run_purge(client):
    pid = project(client, 'candidate-purge')
    run = api.store.create('run', {'status': 'cancelled'}, project_id=pid)
    route = f'/api/projects/{pid}/knowledge/observation-candidates'
    saved = client.post(route, json={'run_id': run['id'], 'run_version': 1, 'text': '观察'}).raise_for_status().json()
    path = f"{route}/{saved['id']}"
    client.post(path + '/correct', json={'version': 1, 'text': '纠正'}).raise_for_status()
    api.store.archive_run(run['id'], True)
    purge = f"/api/runs/{run['id']}/purge"
    preview = client.get(purge + '-preview').raise_for_status().json()
    client.post(purge, json={'confirm': True, 'path': preview['path']}).raise_for_status()
    retained = client.get(path).raise_for_status().json()
    assert not retained['source_valid']
    assert [revision['text'] for revision in retained['data']['revisions']] == ['观察', '纠正']


def test_observation_candidate_concurrent_compare_and_swap(client):
    from concurrent.futures import ThreadPoolExecutor
    from mas import knowledge
    from mas.config import DomainError
    pid = project(client, 'candidate-concurrency')
    run = api.store.create('run', {'status': 'failed'}, project_id=pid)
    def save(_):
        return knowledge.save_observation(api.store, pid, run['id'], None, 1, None, 'same')
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(save, range(2)))
    assert saved[0]['id'] == saved[1]['id']
    def correct(text):
        try:
            return knowledge.change_observation_candidate(api.store, pid, saved[0]['id'], 1, text=text)['version']
        except DomainError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(correct, ['first', 'second']))
    assert sorted(outcomes) == [2, 409]


def test_observation_review_contract_and_invalidation(client, monkeypatch):
    pid, other = project(client, 'review'), project(client, 'review-other')
    run = api.store.create('run', {'status': 'failed'}, project_id=pid)
    route = f'/api/projects/{pid}/knowledge/observation-candidates'
    candidate = client.post(route, json={'run_id': run['id'], 'run_version': 1, 'text': 'claim'}).raise_for_status().json()
    doc = document(client, pid, 'evidence')
    foreign = document(client, other, 'foreign')
    path = f"{route}/{candidate['id']}/reviews"
    body = {'candidate_version': 1, 'evidence_id': doc['id'], 'evidence_version': 1,
            'scope': 'specific situation', 'note': 'user reports support'}
    monkeypatch.setattr(api.providers, 'generate', lambda *a, **k: (_ for _ in ()).throw(AssertionError('model')))
    assert client.post(path, json={**body, 'candidate_version': 2}).status_code == 409
    assert client.post(path, json={**body, 'evidence_version': 2}).status_code == 409
    assert client.post(path, json={**body, 'evidence_id': foreign['id']}).status_code == 409
    assert client.post(path, json={**body, 'evidence_id': run['id']}).status_code == 409
    assert client.post(path, json={**body, 'evidence_id': candidate['id']}).status_code == 409
    assert client.post(path, json={**body, 'scope': ' '}).status_code == 422
    result = client.post(path, json=body).raise_for_status().json()
    assert result['bindings_current'] and not result['reuse_eligible']
    assert result['data']['candidate_text'] == 'claim'
    assert client.get(path).json()['items'][0]['bindings_current']
    # Even an out-of-band mutation without a version bump invalidates the binding.
    with api.store.connect(transaction=True) as db:
        db.execute("UPDATE objects SET data=json_set(data,'$.text','tampered') WHERE id=?", (doc['id'],))
    assert not client.get(path).json()['items'][0]['bindings_current']
    assert client.post(path, json=body).status_code == 409


def test_legacy_observation_review_requires_matching_source(client):
    import json

    pid = project(client, 'legacy-review')
    doc = document(client, pid, 'legacy-evidence')
    run = api.store.create('run', {'status': 'running'}, project_id=pid)
    node = api.store.create('node', {'status': 'failed', 'attempt': 2,
                            'test_result': {'passed': False}}, project_id=pid, parent_id=run['id'])
    base = f'/api/projects/{pid}/knowledge/observation-candidates'
    candidate_body = {'run_id': run['id'], 'node_id': node['id'], 'run_version': 1,
                      'node_version': 1, 'text': 'claim'}
    candidate = client.post(base, json=candidate_body).raise_for_status().json()
    data = candidate['data']
    data['source'].pop('test_result_attempt')
    with api.store.connect(transaction=True) as db:
        db.execute('UPDATE objects SET data=? WHERE id=?', (json.dumps(data), candidate['id']))
    path = f"{base}/{candidate['id']}/reviews"
    body = {'candidate_version': 1, 'evidence_id': doc['id'], 'evidence_version': 1, 'scope': 's', 'note': 'n'}
    assert client.post(base, json=candidate_body).status_code == 200
    review = client.post(path, json=body).raise_for_status().json()
    assert review['bindings_current']

    # An out-of-band source change must not be hidden by legacy compatibility.
    with api.store.connect(transaction=True) as db:
        db.execute("UPDATE objects SET data=json_set(data,'$.status','completed') WHERE id=?", (node['id'],))
    assert not client.get(path).json()['items'][0]['bindings_current']
    assert client.post(path, json=body).status_code == 409
    assert client.post(base, json=candidate_body).status_code == 409

    # A real result-attempt binding cannot match an absent legacy field.
    with api.store.connect(transaction=True) as db:
        db.execute("UPDATE objects SET data=json_set(data,'$.status','failed','$.test_result_attempt',2) WHERE id=?",
                   (node['id'],))
    assert not client.get(path).json()['items'][0]['bindings_current']
    assert client.post(path, json=body).status_code == 409
    assert client.post(base, json=candidate_body).status_code == 409


def test_observation_review_source_revision_and_deletion(client):
    pid = project(client, 'review-lifecycle')
    run = api.store.create('run', {'status': 'failed'}, project_id=pid)
    base = f'/api/projects/{pid}/knowledge/observation-candidates'
    candidate = client.post(base, json={'run_id': run['id'], 'run_version': 1, 'text': 'x'}).json()
    doc = document(client, pid)
    path = f"{base}/{candidate['id']}/reviews"
    body = {'candidate_version': 1, 'evidence_id': doc['id'], 'evidence_version': 1, 'scope': 's', 'note': 'n'}
    client.post(path, json=body).raise_for_status()
    client.post(f"{base}/{candidate['id']}/correct", json={'version': 1, 'text': 'new'}).raise_for_status()
    assert not client.get(path).json()['items'][0]['bindings_current']
    client.post(path, json={**body, 'candidate_version': 2}).raise_for_status()
    api.store.patch(run['id'], {'status': 'completed'})
    assert all(not item['bindings_current'] for item in client.get(path).json()['items'])
    with api.store.connect(transaction=True) as db:
        db.execute('DELETE FROM objects WHERE id=?', (candidate['id'],))
        db.execute('DELETE FROM objects WHERE id=?', (doc['id'],))
    assert len(client.get(path).json()['items']) == 2


def test_observation_review_concurrent_correction_and_no_side_effects(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from mas import knowledge
    from mas.config import DomainError
    pid = project(client, 'review-race')
    run = api.store.create('run', {'status': 'failed'}, project_id=pid)
    candidate = knowledge.save_observation(api.store, pid, run['id'], None, 1, None, 'x')
    doc = document(client, pid)
    with api.store.connect() as db:
        before = [tuple(row) for row in db.execute('SELECT * FROM objects ORDER BY id')]
        events = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    def review():
        try:
            return knowledge.record_observation_review(api.store, pid, candidate['id'], 1, doc['id'], 1, 's', 'n')
        except DomainError as exc:
            return exc.code
    def correct():
        return knowledge.change_observation_candidate(api.store, pid, candidate['id'], 1, text='updated')
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(review), pool.submit(correct)
        result = a.result(); b.result()
    history = knowledge.observation_reviews(api.store, pid, candidate['id'], 10)
    assert result == 409 or (len(history['items']) == 1 and not history['items'][0]['bindings_current'])
    with api.store.connect() as db:
        after = [tuple(row) for row in db.execute('SELECT * FROM objects ORDER BY id')]
        assert db.execute('SELECT COUNT(*) FROM events').fetchone()[0] == events
    assert len(before) == len(after)
    assert sum(a != b for a, b in zip(before, after)) == 1


def test_observation_review_run_and_project_purge(client):
    from mas import knowledge, purge
    from mas.config import DomainError
    import sqlite3
    import pytest

    pid, other = project(client, 'review-purge'), project(client, 'review-keep')
    def reviewed(project_id, text):
        run = api.store.create('run', {'status': 'cancelled'}, project_id=project_id)
        base = f'/api/projects/{project_id}/knowledge/observation-candidates'
        candidate = client.post(base, json={'run_id': run['id'], 'run_version': 1, 'text': text}).raise_for_status().json()
        doc = document(client, project_id)
        path = f"{base}/{candidate['id']}/reviews"
        review = client.post(path, json={'candidate_version': 1, 'evidence_id': doc['id'], 'evidence_version': 1,
                                        'scope': 'private scope', 'note': 'private note'}).raise_for_status().json()
        return run, candidate, path, review

    run, candidate, path, review = reviewed(pid, 'private candidate')
    _, _, other_path, other_review = reviewed(other, 'other candidate')
    assert client.get(path).json()['items'][0]['bindings_current']
    client.request('DELETE', f'/api/projects/{pid}', json={'confirm': True}).raise_for_status()
    assert not knowledge.observation_reviews(api.store, pid, candidate['id'], 10)['items'][0]['bindings_current']
    client.post(f'/api/projects/{pid}/restore').raise_for_status()
    assert client.get(path).json()['items'][0]['bindings_current']
    api.store.archive_run(run['id'], True)
    run_path = f"/api/runs/{run['id']}/purge"
    preview = client.get(run_path + '-preview').raise_for_status().json()
    client.post(run_path, json={'confirm': True, 'path': preview['path']}).raise_for_status()
    item = client.get(path).raise_for_status().json()['items'][0]
    assert item['id'] == review['id'] and not item['bindings_current'] and not item['reuse_eligible']
    assert item['data']['candidate_text'] == 'private candidate'
    client.request('DELETE', f'/api/projects/{pid}', json={'confirm': True}).raise_for_status()
    assert not client.get(path).json()['items'][0]['bindings_current']
    client.post(f'/api/projects/{pid}/restore').raise_for_status()
    assert not client.get(path).json()['items'][0]['bindings_current']
    client.request('DELETE', f'/api/projects/{pid}', json={'confirm': True}).raise_for_status()
    preview = client.get(f'/api/projects/{pid}/purge-preview').raise_for_status().json()
    body = {'mode': 'records', 'confirm': True, 'confirm_name': preview['name']}
    # A failure after deleting audit rows must roll back both audit and objects.
    with api.store.connect(transaction=True) as db:
        db.execute("CREATE TRIGGER fail_project_purge BEFORE DELETE ON objects "
                   "BEGIN SELECT RAISE(ABORT, 'test rollback'); END")
    with pytest.raises(sqlite3.IntegrityError):
        purge.execute(api.store, pid, body)
    with api.store.connect(transaction=True) as db:
        assert db.execute('SELECT 1 FROM observation_review_audit WHERE id=?', (review['id'],)).fetchone()
        assert db.execute('SELECT 1 FROM objects WHERE id=?', (pid,)).fetchone()
        db.execute('DROP TRIGGER fail_project_purge')
    client.post(f'/api/projects/{pid}/purge', json=body).raise_for_status()
    assert knowledge.observation_reviews(api.store, pid, candidate['id'], 10)['items'] == []
    assert client.get(path).raise_for_status().json()['items'] == []
    with api.store.connect() as db:
        assert not db.execute('SELECT 1 FROM observation_review_audit WHERE project_id=?', (pid,)).fetchone()
    assert client.get(other_path).json()['items'][0]['id'] == other_review['id']
    assert client.get(other_path).json()['items'][0]['bindings_current']
    with pytest.raises(DomainError):
        api.store.get(pid, 'project')


def test_project_purge_without_review_table(client):
    pid = project(client, 'review-table-absent')
    with api.store.connect() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_review_audit'").fetchone()
    client.request('DELETE', f'/api/projects/{pid}', json={'confirm': True}).raise_for_status()
    preview = client.get(f'/api/projects/{pid}/purge-preview').raise_for_status().json()
    client.post(f'/api/projects/{pid}/purge', json={'mode': 'records', 'confirm': True,
                'confirm_name': preview['name']}).raise_for_status()
    with api.store.connect() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_review_audit'").fetchone()
        assert not db.execute('SELECT 1 FROM objects WHERE id=?', (pid,)).fetchone()


def test_observation_review_rejects_uploaded_evidence(client):
    pid = project(client, 'review-upload')
    run = api.store.create('run', {'status': 'failed'}, project_id=pid)
    base = f'/api/projects/{pid}/knowledge/observation-candidates'
    candidate = client.post(base, json={'run_id': run['id'], 'run_version': 1, 'text': 'claim'}).raise_for_status().json()
    uploaded = client.post(f'/api/projects/{pid}/documents', files={'file': ('upload.txt', b'evidence')}).raise_for_status().json()
    path = f"{base}/{candidate['id']}/reviews"
    assert client.post(path, json={'candidate_version': 1, 'evidence_id': uploaded['id'], 'evidence_version': 1,
                                   'scope': 's', 'note': 'n'}).status_code == 409
    assert client.get(path).raise_for_status().json()['items'] == []


def test_linked_input_rejected(client, tmp_path):
    import os
    import pytest
    pid = project(client, 'links')
    doc = client.post(f'/api/projects/{pid}/documents', files={'file': ('notes.txt', b'original')}).json()
    path = Path(doc['data']['source_path'])
    target = tmp_path / 'target.txt'
    target.write_bytes(b'original')
    path.unlink()
    try:
        os.symlink(target, path)
    except OSError:
        pytest.skip('symlink creation unavailable')
    assert create(client, pid, doc).status_code == 409
