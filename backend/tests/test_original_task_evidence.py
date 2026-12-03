import json

from mas.engine import Runner
from mas.execution_plan import overall_plan
from mas.store import Store
from test_core import build_runner


def test_direct_task_original_evidence_preserves_long_constraints_and_run_snapshot(tmp_path):
    store = Store(tmp_path / 'original.sqlite3')
    first = build_runner(store, tmp_path)
    task = '任务背景。' * 100 + '学习率必须为 0.1，迭代 20 步，不得改变这两个参数。'
    snapshot = {**first.project['data'], 'task': task, 'standards': '遵循原公式'}
    first.update(project_snapshot=snapshot, requirements=[])
    store.patch(first.project['id'], {'task': '后来编辑的新项目文本，不应替换旧运行要求'})
    runner = Runner(store, first.id, 'test-worker')
    definition = runner.data()['graph']['nodes'][0]
    node = runner.ensure_node(definition, 1)
    resources = runner.resources(node, runner.data())
    original = json.loads(resources.items['evidence:original-task'][1]())
    assert original['task'] == task
    assert original['standards'] == '遵循原公式'
    assert json.loads(resources.items['evidence:requirements'][1]()) == []
    assert 'evidence:original-task' in runner.context(node)
    preview = overall_plan(runner.project['data'], runner.data(), definition)
    assert 'evidence:original-task' in preview
    assert '学习率必须' not in preview  # bounded preview is explicitly labelled, full evidence remains accessible


def test_runtime_evidence_preserves_latest_instruction_and_full_user_answer(tmp_path):
    runner = build_runner(Store(tmp_path / 'runtime.sqlite3'), tmp_path)
    answer = '补充依据。' * 300 + '最终学习率必须为 0.1'
    runner.update(instruction='不得改用自适应步长', input_revision=3,
                  confirmed_decisions=[{'answer': answer}])
    node = runner.ensure_node(runner.data()['graph']['nodes'][0], 1)
    resources = runner.resources(node, runner.data())
    runtime = json.loads(resources.items['evidence:runtime'][1]())
    assert runtime['instruction'] == '不得改用自适应步长'
    assert runtime['input_revision'] == 3
    assert runtime['confirmed_decisions'][0]['answer'] == answer
