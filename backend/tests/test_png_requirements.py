from mas.run_config import delivery_gap, delivery_complete
import pytest


@pytest.mark.parametrize('task', ['实际绘制 PNG 收敛图。', '生成PNG收敛图', '不要SVG，生成PNG图', 'Export a PNG plot.'])
def test_explicit_png_cannot_be_replaced_by_svg(task):
    project = {'task': task, 'delivery_entry': 'run.py',
               'delivery_outputs': ['results/chart.svg']}
    assert 'PNG' in delivery_gap(project)
    project['delivery_outputs'].append('results/chart.png')
    assert delivery_gap(project) == ''


def test_png_discussion_negation_and_code_only_are_not_formal_requirements():
    base = {'delivery_entry': 'run.py', 'delivery_outputs': ['results/data.csv']}
    assert delivery_gap({**base, 'task': '解释 PNG 和 SVG 的区别。'}) == ''
    assert delivery_gap({**base, 'task': '不要生成 PNG，交付 CSV。'}) == ''
    assert delivery_gap({**base, 'task': '生成 PNG 图。', 'delivery_mode': 'code'}) == ''


def test_passed_run_does_not_hide_missing_required_png_configuration():
    project = {'task': '生成PNG收敛图', 'delivery_entry': 'run.py',
               'delivery_outputs': ['results/chart.svg']}
    run = {'status': 'passed', 'candidate_version': 'candidate',
           'delivery_check': {'passed': True, 'code_version': 'candidate'}}
    assert not delivery_complete(run, project)
    project['delivery_outputs'].append('results/chart.png')
    assert delivery_complete(run, project)
