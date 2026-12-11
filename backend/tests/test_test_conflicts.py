import asyncio
import json

import pytest

from mas.config import DomainError
from mas.files import write_batch
from mas.store import Store
from mas.test_conflicts import diagnose, validate_diagnosis
from mas.catalog import test_correction_targets as correction_targets
from mas.corrected_test_review import (accepted as correction_review_accepted,
                                       pending_legacy_correction, validate as validate_correction_review)
from mas.security import digest
from test_core import build_runner, FixtureRunner


def diagnosis(kind='implementation_error'):
    return {'classification': kind, 'reason': '原要求明确约束参数', 'counterexample': '固定参数与实现不符',
            'test_paths': ['tests/new.py'],
            'source_refs': ['evidence:original-task', 'evidence:test-sources', 'file:tests/new.py', 'candidate-file:service.py']}


@pytest.mark.parametrize('kind', ['implementation_error', 'added_test_error', 'both_error', 'uncertain'])
def test_valid_classification_requires_actual_sources(kind):
    value = diagnosis(kind)
    origins = {'items': [{'path': 'tests/new.py', 'origin': 'added_after_baseline'}]}
    assert validate_diagnosis(value, origins, set(value['source_refs']), {'candidate-file:service.py'}) == value
    with pytest.raises(DomainError):
        validate_diagnosis(value, origins, set())
    if kind in {'implementation_error', 'both_error'}:
        with pytest.raises(DomainError, match='实现正文'):
            validate_diagnosis(value, origins, set(value['source_refs']))


def test_baseline_cannot_be_relabelled_as_new_and_source_code_is_not_accepted():
    origins = {'items': [{'path': 'tests/new.py', 'origin': 'protected_baseline'}]}
    value = diagnosis('added_test_error')
    with pytest.raises(DomainError, match='基线来源'):
        validate_diagnosis(value, origins, set(value['source_refs']))
    value['classification'] = 'protected_test_error'
    assert validate_diagnosis(value, origins, set(value['source_refs'])) == value
    value['files'] = {'tests/new.py': 'assert True'}
    with pytest.raises(DomainError):
        validate_diagnosis(value, origins, set(value['source_refs']))


def test_environment_blocked_tests_do_not_offer_test_correction(tmp_path):
    store = Store(tmp_path / 'blocked.sqlite3')
    runner = build_runner(store, tmp_path)
    runner.update(status='failed', candidate_version='frozen',
                  source_baseline_snapshot=str(tmp_path / 'baseline'))
    store.create('node', {'code_version': 'frozen',
                          'test_result': {'passed': False, 'infrastructure_failure': True}},
                 project_id=runner.project['id'], parent_id=runner.id)
    assert correction_targets(runner.project, store.get(runner.id), runner.records()) == []


@pytest.mark.parametrize('kind,action', [('implementation_error', 'repair_code'), ('added_test_error', 'needs_input')])
def test_independent_readonly_audit_routes_without_writing_tests(tmp_path, monkeypatch, kind, action):
    store = Store(tmp_path / 'audit.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    write_batch(runner.work, {'service.py': 'VALUE = 1\n', 'tests/new.py': 'assert 1 == 1\n'})
    runner.update(candidate_version='frozen', source_baseline_snapshot=str(baseline))
    planner = runner.ensure_node({'id': 'replan_2', 'kind': 'report'}, 2)
    original = (runner.work / 'tests/new.py').read_bytes()
    calls = []
    async def model(node, system, prompt):
        calls.append(node['id'])
        value = diagnosis(kind)
        store.patch(node['id'], {'context_documents': [{'ref': ref, 'characters': 10, 'candidate_version': 'frozen'} for ref in value['source_refs']]})
        return value
    monkeypatch.setattr(runner, 'model', model)
    first = asyncio.run(diagnose(runner, planner, {'reason': '可能是测试问题'}))
    second = asyncio.run(diagnose(runner, planner, {'reason': '同一假设'}))
    assert first == second and first['action'] == action
    assert len(calls) == 1
    assert (runner.work / 'tests/new.py').read_bytes() == original
    write_batch(runner.work, {'tests/new.py': 'assert 2 == 2\n'})
    asyncio.run(diagnose(runner, planner, {'reason': '字节已变化'}))
    assert len(calls) == 2


def test_run_job_continues_from_independent_audit_to_real_repair_and_regression(tmp_path):
    class ConflictRunner(FixtureRunner):
        def operator(self, stage):
            return '+' if stage.startswith('fix_') else '-'

        async def model(self, record, system, prompt):
            stage = record['data']['stage_id']
            if stage.startswith('replan_'):
                return {'action': 'audit_tests', 'reason': '先区分实现与断言问题'}
            if stage.startswith('test_audit_'):
                refs = ['evidence:original-task', 'evidence:test-sources', 'file:tests/test_service.py', 'candidate-file:service.py']
                self.store.patch(record['id'], {'context_documents': [{'ref': ref, 'characters': 20, 'candidate_version': self.data()['candidate_version']} for ref in refs]})
                return {'classification': 'implementation_error', 'reason': '加法要求与减法实现冲突',
                        'counterexample': 'add(2,3) 返回 -1，而原任务要求 5',
                        'test_paths': ['tests/test_service.py'], 'source_refs': refs}
            return await super().model(record, system, prompt)

    store = Store(tmp_path / 'run-audit.sqlite3')
    runner = build_runner(store, tmp_path, ConflictRunner)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == 'passed'
    planner = runner.latest()['replan_2']['data']
    assert planner['decision']['action'] == 'audit_tests'
    audit = store.get(planner['test_conflict_audit'])['data']
    assert audit['status'] == 'completed'
    assert audit['diagnosis']['classification'] == 'implementation_error'
    assert runner.latest()['fix_2']['data']['status'] == 'completed'


def test_enabled_policy_corrects_only_independently_audited_added_test_and_retests(tmp_path):
    class AutoCorrectRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            stage = record['data']['stage_id']
            if stage.startswith('replan_'):
                return {'action': 'audit_tests', 'reason': '核对新增测试是否符合原需求'}
            if stage.startswith('test_audit_'):
                refs = ['evidence:original-task', 'evidence:test-sources', 'file:tests/test_service.py']
                self.store.patch(record['id'], {'context_documents': [
                    {'ref': ref, 'characters': 20} for ref in refs
                ]})
                return {
                    'classification': 'added_test_error', 'reason': '2+3 等于 5，测试期望写成 6',
                    'counterexample': '实际 add(2,3)=5，但该新增测试断言为 6',
                    'test_paths': ['tests/test_service.py'], 'source_refs': refs,
                }
            if stage.startswith('test_correction_'):
                if stage.startswith('test_correction_review_'):
                    refs = ['evidence:original-task', 'evidence:test-sources',
                            'file:tests/test_service.py', 'candidate-file:service.py']
                    self.store.patch(record['id'], {'context_documents': [
                        {'ref': ref, 'characters': 20,
                         'candidate_version': self.data()['candidate_version']}
                        for ref in refs
                    ]})
                    return {'verdict': 'pass', 'reason': '2+3=5 与原需求和实现一致',
                            'counterexample': 'add(2,3)=5，原断言 6 已纠正',
                            'source_refs': refs}
                return {'files': {'tests/test_service.py': (
                    'import unittest\nfrom service import add\n'
                    'class TestAdd(unittest.TestCase):\n'
                    ' def test_sum(self): self.assertEqual(add(2,3),5)\n'
                )}, 'summary': 'corrected the added assertion'}
            if record['data']['definition']['kind'] == 'tests' and not stage.startswith('test_correction_'):
                return {
                    'files': {'tests/test_service.py': (
                        'import unittest\nfrom service import add\n'
                        'class TestAdd(unittest.TestCase):\n'
                        ' def test_sum(self): self.assertEqual(add(2,3),6)\n'
                    ), 'docs/test-plan.md': '# Plan\nCheck addition',
                        'docs/test-cases.md': '# Cases\n2+3=6'},
                    'summary': 'added an incorrect expected value',
                }
            return await super().model(record, system, prompt)

    store = Store(tmp_path / 'auto-correct.sqlite3')
    runner = build_runner(store, tmp_path, AutoCorrectRunner)
    project_data = {**runner.project['data'], 'auto_correct_added_tests': True}
    store.patch(runner.project['id'], project_data)
    runner.project = store.get(runner.project['id'], 'project')
    runner.update(project_snapshot=project_data)
    asyncio.run(runner.run_job())

    corrections = [item for item in runner.records()
                   if item['data'].get('stage_id', '').startswith('test_correction_')
                   and not item['data'].get('stage_id', '').startswith('test_correction_review_')]
    assert corrections, [(item['data'].get('stage_id'), item['data'].get('status'), item['data'].get('error'))
                         for item in runner.records()]
    assert corrections[-1]['data'].get('test_result'), (corrections[-1]['data'].get('status'), corrections[-1]['data'].get('error'), runner.data().get('status'), runner.data().get('message'))
    assert corrections[-1]['data']['test_result']['passed']
    assert corrections[-1]['data']['test_result']['total'] == 1
    assert corrections[-1]['data']['definition']['test_correction_paths'] == ['tests/test_service.py']
    assert runner.data()['status'] == 'passed', runner.data().get('message')
    review = next(item['data'] for item in runner.records()
                  if item['data']['stage_id'].startswith('test_correction_review_'))
    assert review['verdict'] == 'pass'
    assert correction_review_accepted(runner)
    marker = runner.data()['corrected_test_review']
    runner.update(corrected_test_review={**marker, 'scope': 'stale-suite-fingerprint'})
    assert not correction_review_accepted(runner)
    assert asyncio.run(runner.deliver()) is False
    assert runner.data()['status'] == 'needs_input'


def test_correction_review_rejects_unread_tests_and_stale_scope(tmp_path):
    refs = {'evidence:original-task', 'evidence:test-sources',
            'file:tests/new.py', 'candidate-file:service.py'}
    value = {'verdict': 'pass', 'reason': 'checked', 'counterexample': '2+3=5',
             'source_refs': sorted(refs)}
    assert validate_correction_review(value, refs, ['tests/new.py'], {'service.py'},
                                      require_runtime=False) == value
    with pytest.raises(DomainError, match='实际读取'):
        validate_correction_review(value, refs - {'file:tests/new.py'}, ['tests/new.py'],
                                   {'service.py'}, require_runtime=False)
    with pytest.raises(DomainError, match='实际读取'):
        validate_correction_review(value, refs, ['tests/new.py'], {'service.py'},
                                   require_runtime=True)


def test_pre_upgrade_corrected_tests_cannot_reuse_old_review(tmp_path):
    store = Store(tmp_path / 'legacy-correction.sqlite3')
    runner = build_runner(store, tmp_path)
    write_batch(runner.work, {'service.py': 'def add(a,b): return a+b\n',
                              'tests/new.py': 'assert True\n'})
    runner.update(candidate_version='frozen')
    node = runner.ensure_node({
        'id': 'test_correction_legacy', 'kind': 'tests',
        'test_correction_paths': ['tests/new.py'], 'depends_on': [],
    }, 1)
    suite_hash = digest(json.dumps(runner.suite_manifest(runner.work), sort_keys=True))
    store.patch(node['id'], {'status': 'completed', 'code_version': 'frozen',
                             'tests_hash': suite_hash, 'test_result': {'passed': True}})
    assert pending_legacy_correction(runner)['id'] == node['id']
    assert not correction_review_accepted(runner)
    runner.update(delivery_snapshot_id='already-published',
                  delivery_check={'passed': True, 'code_version': 'frozen'})
    assert pending_legacy_correction(runner) is None
    assert correction_review_accepted(runner)


@pytest.mark.parametrize('candidate_version,source_ref', [
    ('old-candidate', 'candidate-file:service.py'),
    ('frozen', 'source-file:service.py'),
    ('frozen', 'candidate-file:missing.py'),
])
def test_diagnose_rejects_old_baseline_or_nonexistent_implementation_reads(tmp_path, monkeypatch, candidate_version, source_ref):
    store = Store(tmp_path / 'stale-read.sqlite3')
    runner = build_runner(store, tmp_path)
    write_batch(runner.work, {'service.py': 'VALUE = 1\n', 'tests/new.py': 'assert True\n'})
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    runner.update(candidate_version='frozen', source_baseline_snapshot=str(baseline))
    planner = runner.ensure_node({'id': 'replan_2', 'kind': 'report'}, 2)
    async def model(node, system, prompt):
        value = diagnosis()
        value['source_refs'][-1] = source_ref
        store.patch(node['id'], {'context_documents': [
            {'ref': ref, 'characters': 20, 'candidate_version': candidate_version} for ref in value['source_refs']
        ]})
        return value
    monkeypatch.setattr(runner, 'model', model)
    with pytest.raises(DomainError, match='实现正文'):
        asyncio.run(diagnose(runner, planner, {}))


def test_needs_input_exposes_only_fresh_audited_new_tests_without_requiring_red_tests(tmp_path, monkeypatch):
    store = Store(tmp_path / 'entry.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline, candidate = tmp_path / 'baseline', tmp_path / 'candidate'
    write_batch(baseline, {'tests/old.py': 'assert True\n'})
    files = {'service.py': 'VALUE = 1\n', 'tests/old.py': 'assert True\n',
             'tests/new.py': 'assert True\n', 'tests/other.py': 'assert True\n'}
    write_batch(candidate, files)
    write_batch(runner.work, files)
    runner.update(candidate_version='frozen', candidate_snapshot=str(candidate), source_baseline_snapshot=str(baseline))
    tester = runner.ensure_node({'id': 'new-tests', 'kind': 'tests', 'depends_on': []}, 1)
    store.patch(tester['id'], {'code_version': 'frozen', 'test_result': {'passed': True}, 'file_changes': [
        {'path': 'tests/new.py', 'status': 'added'}, {'path': 'tests/other.py', 'status': 'added'},
        {'path': 'tests/old.py', 'status': 'added'},  # incorrect provenance must not override the baseline
    ]})
    another = runner.ensure_node({'id': 'another-tests', 'kind': 'tests', 'depends_on': []}, 1)
    store.patch(another['id'], {'file_changes': [{'path': 'tests/new.py', 'status': 'added'}]})
    planner = runner.ensure_node({'id': 'replan_2', 'kind': 'report'}, 2)
    async def model(node, system, prompt):
        value = diagnosis('added_test_error')
        store.patch(node['id'], {'context_documents': [{'ref': ref, 'characters': 20} for ref in value['source_refs']]})
        return value
    monkeypatch.setattr(runner, 'model', model)
    result = asyncio.run(diagnose(runner, planner, {}))
    assert result['action'] == 'needs_input'
    runner.update(status='needs_input')
    def targets():
        return correction_targets(runner.project, store.get(runner.id), runner.records())
    assert targets() == ['tests/new.py']
    assert correction_targets(runner.project, store.get(runner.id), list(reversed(runner.records()))) == ['tests/new.py']
    runner.update(input_revision=1)
    assert targets() == []
    runner.update(input_revision=0)
    assert targets() == ['tests/new.py']
    write_batch(runner.work, {'tests/new.py': 'assert 2 == 2\n'})
    assert targets() == []


def test_needs_input_without_independent_diagnosis_does_not_open_test_edit_scope(tmp_path):
    store = Store(tmp_path / 'no-proof.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    write_batch(runner.work, {'tests/new.py': 'assert True\n'})
    runner.update(status='needs_input', candidate_version='frozen', source_baseline_snapshot=str(baseline))
    tester = runner.ensure_node({'id': 'new-tests', 'kind': 'tests', 'depends_on': []}, 1)
    store.patch(tester['id'], {'code_version': 'frozen', 'test_result': {'passed': False},
                               'file_changes': [{'path': 'tests/new.py', 'status': 'added'}]})
    assert correction_targets(runner.project, store.get(runner.id), runner.records()) == []


@pytest.mark.parametrize('supplement', [
    {'instruction': '使用刚补充的原公式，不沿用旧分析'},
    {'confirmed_decisions': [{'answer': '学习率固定为 0.1，不得因测试修改'}]},
])
@pytest.mark.parametrize('runtime', ['missing', 'cited_only', 'read'])
def test_latest_user_requirements_must_be_read_and_cited(tmp_path, monkeypatch, supplement, runtime):
    store = Store(tmp_path / 'latest.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    write_batch(runner.work, {'service.py': 'VALUE = 1\n', 'tests/new.py': 'assert True\n'})
    runner.update(candidate_version='frozen', source_baseline_snapshot=str(baseline), **supplement)
    planner = runner.ensure_node({'id': 'replan_2', 'kind': 'report'}, 2)

    async def model(node, system, prompt):
        value = diagnosis('added_test_error')
        reads = list(value['source_refs'])
        if runtime != 'missing':
            value['source_refs'].append('evidence:runtime')
        if runtime == 'read':
            reads.append('evidence:runtime')
        store.patch(node['id'], {'context_documents': [{'ref': ref, 'characters': 20} for ref in reads]})
        return value

    monkeypatch.setattr(runner, 'model', model)
    if runtime == 'read':
        assert asyncio.run(diagnose(runner, planner, {}))['action'] == 'needs_input'
    else:
        with pytest.raises(DomainError, match='最新用户要求'):
            asyncio.run(diagnose(runner, planner, {}))


def test_changed_instruction_invalidates_cached_diagnosis_without_revision_change(tmp_path, monkeypatch):
    store = Store(tmp_path / 'instruction.sqlite3')
    runner = build_runner(store, tmp_path)
    baseline = tmp_path / 'baseline'
    baseline.mkdir()
    write_batch(runner.work, {'tests/new.py': 'assert True\n'})
    runner.update(candidate_version='frozen', source_baseline_snapshot=str(baseline), instruction='原追加指令')
    planner = runner.ensure_node({'id': 'replan_2', 'kind': 'report'}, 2)
    calls = []

    async def model(node, system, prompt):
        calls.append(node['id'])
        value = diagnosis('added_test_error')
        value['source_refs'].append('evidence:runtime')
        store.patch(node['id'], {'context_documents': [{'ref': ref, 'characters': 20} for ref in value['source_refs']]})
        return value

    monkeypatch.setattr(runner, 'model', model)
    asyncio.run(diagnose(runner, planner, {}))
    asyncio.run(diagnose(runner, planner, {}))
    assert len(calls) == 1
    runner.update(instruction='更新后的追加指令')
    asyncio.run(diagnose(runner, planner, {}))
    assert len(calls) == 2 and calls[0] != calls[1]
