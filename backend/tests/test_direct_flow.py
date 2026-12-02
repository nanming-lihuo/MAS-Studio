"""Synthetic model replies, real subprocesses and frozen-candidate delivery."""

import asyncio
from pathlib import Path

import pytest

from mas.graph import template, validate
from mas.store import Store
from test_core import FixtureRunner, build_runner


ENTRY = '''import csv, sys
from pathlib import Path
from service import add
assert add(2, 3) == 5
if '--short' not in sys.argv:
    Path('results').mkdir(exist_ok=True)
    with Path('results/values.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['a','b','sum'])
        writer.writerow([2,3,add(2,3)])
    Path('summary_report.md').write_text('2 + 3 = ' + str(add(2,3)), encoding='utf-8')
'''


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'direct.sqlite3')


@pytest.mark.parametrize('review_passes', [True, False])
def test_direct_flow_delivers_only_after_same_candidate_review_and_real_tests(store, tmp_path, review_passes):
    class DirectRunner(FixtureRunner):
        async def model(self, record, system, prompt):
            value = await super().model(record, system, prompt)
            kind = record['data']['definition']['kind']
            if kind == 'implementation':
                value['files']['run.py'] = ENTRY
            elif kind == 'review':
                value.update(files={}, verdict='pass' if review_passes else 'changes_requested')
            elif kind == 'tests':
                value['files'] = {path: text for path, text in value['files'].items() if path.startswith('tests/')}
            return value

    runner = build_runner(store, tmp_path, DirectRunner, profile='direct')
    runner.project['data'].update(
        delivery_entry='run.py',
        delivery_outputs=['results/values.csv', 'summary_report.md'],
        execution_config={'short_args': ['--short'], 'output_checks': {'results/values.csv': {
            'min_rows': 1, 'columns': ['a','b','sum'], 'finite': ['a','b','sum'],
        }}},
    )
    runner.update(project_snapshot=runner.project['data'], budget={**runner.data()['budget'], 'max_rounds': 1})
    asyncio.run(runner.run_job())
    data = runner.data()
    if not review_passes:
        assert data['status'] == 'limit_reached'
        assert not data.get('delivery_check', {}).get('passed')
        assert not (Path(runner.project['data']['root']) / 'workspace/results/values.csv').exists()
        return
    assert data['status'] == 'passed', data.get('message')
    assert data['delivery_check']['passed']
    assert data['delivery_check']['code_version'] == data['candidate_version']
    root = Path(runner.project['data']['root'])
    outputs = {item['path']: root / item['artifact'] for item in data['delivery_check']['outputs']}
    assert '2,3,5' in outputs['results/values.csv'].read_text()
    assert outputs['summary_report.md'].read_text() == '2 + 3 = 5'
    for node in runner.records():
        state = node['data']
        if state['definition']['kind'] in {'review', 'tests'}:
            assert state['code_version'] == data['candidate_version']
    assert not (runner.work / 'docs/test-plan.md').exists()
    assert not (runner.work / 'docs/test-cases.md').exists()


def test_direct_template_is_three_honest_stages_and_old_graphs_remain_readable():
    graph = template('direct')
    assert [node['kind'] for node in validate(graph, 'direct')] == ['implementation', 'review', 'tests']
    assert all('全量' not in node['title'] for node in graph['nodes'])
    legacy = {**graph, 'nodes': [node for node in graph['nodes'] if node['kind'] != 'review']}
    legacy['feedback_loop'] = {**graph['feedback_loop'], 'sources': ['tests']}
    assert len(validate(legacy, 'direct')) == 2
