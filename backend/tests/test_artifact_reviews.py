import asyncio
import json
from pathlib import Path

import pytest

from mas import artifact_reviews, issue_ledger
from mas.config import DomainError
from mas.engine import Runner
from mas.graph import validate
from mas.resume import instruction_for_node, resume_run
from mas.store import Store
from test_core import build_runner


def graph():
    return {'complexity': 'simple', 'rationale': '报告与事实校核', 'uses_database': False,
            'engineering_standards': '以原始资料为准', 'nodes': [
                {'id': 'draft', 'kind': 'document', 'title': '报告', 'role': '写报告', 'agent_id': 'author', 'depends_on': [], 'mode': 'single'},
                {'id': 'verify', 'kind': 'artifact_review', 'title': '事实校核', 'role': '校核报告', 'agent_id': 'auditor',
                 'review_of': ['draft'], 'depends_on': ['draft'], 'mode': 'single'},
            ]}


@pytest.mark.parametrize('verdict,read,mutate,expected', [
    ('pass', True, False, 'passed'), ('changes_requested', True, False, 'needs_input'),
    ('pass', False, False, 'failed'), ('pass', True, True, 'failed'),
])
def test_real_retrieval_binds_read_only_verdict_to_actual_document(tmp_path, monkeypatch, verdict, read, mutate, expected):
    store = Store(tmp_path / 'db.sqlite3')
    runner = build_runner(store, tmp_path, Runner, profile='adaptive')
    runner.update(graph=graph())
    runner.providers.save('fixture', {'base_url': 'https://example.com', 'protocol': 'responses', 'model': 'fixture', 'api_key': 'fixture'})
    calls = []

    async def generate(*args, **kwargs):
        state = store.get(args[6])['data']
        if state['definition']['kind'] == 'document':
            value = {'files': {'docs/report.md': '# 结论\n2 + 3 = 5，依据已给定。'}, 'summary': '报告已保存'}
        elif read and not state.get('context_documents'):
            paths = [file['path'] for target in state['artifact_targets']['targets'] for file in target['files']]
            value = {'read': [{'ref': 'artifact:' + path} for path in paths]}
        else:
            if mutate:
                target = state['artifact_targets']['targets'][0]['files'][0]['path']
                (Path(runner.project['data']['root']) / target).write_text('changed externally', encoding='utf-8')
            value = {'files': {}, 'summary': '核对结果', 'verdict': verdict,
                     'issues': [] if verdict == 'pass' else [{'id': 'citation', 'severity': 'high', 'description': '引用依据不足', 'file': 'docs/report.md'}]}
        calls.append(value)
        return {'text': json.dumps(value, ensure_ascii=False), 'call_id': 'fixture-' + str(len(calls))}

    monkeypatch.setattr(runner.providers, 'generate', generate)
    asyncio.run(runner.run_job())
    assert runner.data()['status'] == expected, runner.data().get('message')
    review = runner.latest()['verify']
    if expected == 'passed':
        assert review['data']['artifact_version']
        assert 'code_version' not in review['data']
        assert not artifact_reviews.acceptance_problem(runner)
        producer = runner.latest()['draft']
        first_path = producer['data']['produced_artifacts'][0]
        asyncio.run(runner.stage(producer))
        assert runner.latest()['draft']['data']['attempt'] == 2
        assert (Path(runner.project['data']['root']) / first_path).is_file()
        assert '版本已变化' in artifact_reviews.acceptance_problem(runner)
        assert not asyncio.run(runner.deliver())
        assert runner.data()['status'] == 'needs_input'
    elif verdict == 'changes_requested':
        [issue] = issue_ledger.entries(store, runner.id, runner.data()['candidate_version'])
        assert issue['version_type'] == 'artifact' and issue['status'] == 'open'
        producer = runner.latest()['draft']
        instruction = '按引用回读原文'
        store.finish(runner.id, runner.owner)
        resumed = resume_run(
            store, store.get(runner.id), {}, instruction, [],
            retry_artifact_review=review['id'],
        )
        assert resumed['data']['status'] == 'queued'
        assert store.get(producer['id']) == producer
        pending = store.get(review['id'])
        assert pending['data']['status'] == 'pending'
        assert pending['data']['verdict'] == 'changes_requested'
        assert instruction_for_node(resumed['data'], pending) == instruction
    else:
        assert 'verdict' not in review['data']
        assert not store.list('version', parent_id=runner.id)


@pytest.mark.parametrize('bad', ['self_review', 'not_upstream', 'not_document', 'missing_dependencies'])
def test_invalid_artifact_review_contract_is_rejected(bad):
    value = graph()
    producer, review = value['nodes']
    if bad == 'self_review': review['agent_id'] = producer['agent_id']
    elif bad == 'not_upstream': review['depends_on'] = []
    elif bad == 'not_document': producer['kind'] = 'implementation'
    else: review['depends_on'] = None
    with pytest.raises(DomainError): validate(value, 'adaptive')


def test_artifact_review_cannot_publish_files_or_modify_tests(tmp_path):
    runner = build_runner(Store(tmp_path / 'db.sqlite3'), tmp_path, profile='adaptive')
    definition = graph()['nodes'][1]
    for path in ('docs/change.md', 'tests/test_changed.py', 'source.py'):
        with pytest.raises(DomainError):
            runner.validate_stage_files(definition, {'verdict': 'pass', 'files': {path: 'forbidden'}})
    with pytest.raises(DomainError):
        runner.validate_stage_files(definition, {'verdict': 'pass', 'files': {}, 'delete_files': ['report.md']})
