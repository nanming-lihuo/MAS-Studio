from mas.issue_ledger import entries, summary, sync
from mas.store import Store


def observation(store, stage, version, *, verdict='changes_requested', round=1, issues=None, kind='review', result=None):
    return store.create('node', {
        'stage_id': stage, 'definition': {'kind': kind}, 'status': 'completed', 'round': round,
        'code_version': version, 'verdict': verdict, 'issues': issues or [], 'test_result': result,
    }, project_id='project', parent_id='run')


ISSUE = {'id': 'numeric-definition', 'severity': 'high', 'file': 'objective.py:10',
         'requirement': '正确公式', 'description': '公式括号错误，需按原件核对'}


def test_issue_is_not_fixed_by_omission_or_candidate_change_and_reopens_after_pass(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    first = observation(store, 'review', 'v1', issues=[ISSUE])
    sync(store, [first])
    original = entries(store, 'run', 'v1')[0]
    assert original['status'] == 'open' and original['validation_state'] == 'current'
    assert entries(store, 'run', 'v2')[0]['validation_state'] == 'needs_recheck'
    second = observation(store, 'review_r2', 'v2', round=2, issues=[{**ISSUE, 'id': 'another', 'description': '另一个问题'}])
    sync(store, [second])
    assert summary(store, 'run', 'v2')['open_count'] == 2
    passed = observation(store, 'review_r3', 'v3', verdict='pass', round=3)
    sync(store, [passed])
    assert summary(store, 'run', 'v3')['open_count'] == 0
    assert all(item['fixed_version'] == 'v3' and item['resolution_node'] == passed['id'] for item in entries(store, 'run', 'v3'))
    again = observation(store, 'review_r4', 'v4', round=4, issues=[ISSUE])
    sync(store, [again])
    reopened = next(item for item in entries(store, 'run', 'v4') if item['id'] == original['id'])
    assert reopened['reopened_count'] == 1 and reopened['round_opened'] == 1
    assert reopened['fixed_in_round'] is None
    sync(store, [first, second, passed, again])
    assert next(item for item in entries(store, 'run', 'v4') if item['id'] == original['id'])['status'] == 'open'


def test_real_test_result_closes_only_its_own_source_and_index_is_bounded(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    review = observation(store, 'review', 'v1', issues=[{**ISSUE, 'id': str(i)} for i in range(15)])
    failed = observation(store, 'tests', 'v1', kind='tests', result={'passed': False, 'log': 'actual.log'})
    sync(store, [review, failed])
    index = summary(store, 'run', 'v1')
    assert index['open_count'] == 16 and len(index['items']) == 12 and index['omitted'] == 4
    assert all(item['evidence_ref'].startswith('issue-source:') for item in index['items'])
    passed = observation(store, 'retest_2', 'v2', kind='tests', round=2, result={'passed': True})
    sync(store, [passed])
    assert summary(store, 'run', 'v2')['open_count'] == 15
    test_issue = next(item for item in entries(store, 'run', 'v2') if item['source'] == 'final-tests')
    assert test_issue['status'] == 'fixed' and test_issue['fixed_version'] == 'v2'


def test_environment_blocked_test_does_not_open_a_regression_issue(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    blocked = observation(store, 'tests', 'v1', kind='tests',
                          result={'passed': False, 'infrastructure_failure': True})
    sync(store, [blocked])
    assert entries(store, 'run', 'v1') == []


def test_incomplete_review_or_unknown_test_usage_does_not_grant_resolution(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    missing = observation(store, 'review', None, verdict='pass')
    test = observation(store, 'tests', 'v1', kind='tests', result={})
    sync(store, [missing, test])
    assert entries(store, 'run', 'v1') == []


def test_current_candidate_issue_is_not_hidden_by_old_history(tmp_path):
    store = Store(tmp_path / 'db.sqlite3')
    old = observation(store, 'review', 'v1', issues=[{**ISSUE, 'id': str(i)} for i in range(20)])
    current = observation(store, 'review_r2', 'v2', round=2, issues=[{**ISSUE, 'id': 'current', 'description': '当前问题'}])
    sync(store, [old, current])
    value = summary(store, 'run', 'v2')
    assert value['open_count'] == 21 and value['omitted'] == 9
    assert value['items'][0]['summary'] == '当前问题' and value['items'][0]['validation_state'] == 'current'
