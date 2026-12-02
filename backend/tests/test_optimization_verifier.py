import importlib.util
import math
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[2] / 'scripts/verify_optimization_run.py'
spec = importlib.util.spec_from_file_location('optimization_verifier',path)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def test_scalar_reference_uses_pdf_levy_phase_and_weighted_sum_squares():
    assert math.isclose(verifier.objective('levy',[3,1]),1.25+2.5*math.cos(1)**2,abs_tol=1e-12)
    assert verifier.objective('sum_squares',[1,2]) == 9
    assert math.isclose(verifier.objective('rosenbrock',[1,1]),0,abs_tol=1e-12)


@pytest.mark.parametrize('body',[
    'evaluation_index,best_value\n1,3\n2,4\n',
    'evaluation_index,best_value\n1,3\n3,2\n',
    'evaluation_index,best_value\n1,nan\n2,2\n',
    'evaluation_index,best_value\n1,3\n',
])
def test_invalid_or_incomplete_history_is_rejected(tmp_path,body):
    path = tmp_path/'history.csv'
    path.write_text(body)
    with pytest.raises(ValueError):
        verifier.read_history(path,2)


def test_monotone_history_can_be_read_without_experiment_imports(tmp_path):
    path = tmp_path/'history.csv'
    path.write_text('evaluation_index,best_value\n1,3\n2,2\n')
    assert list(verifier.read_history(path,2)) == [3,2]


def test_demo_curves_without_raw_formal_records_never_pass(tmp_path):
    (tmp_path/'results').mkdir()
    (tmp_path/'results/endpoints.csv').write_text('algorithm_id,problem_id,mean\nrandom_search,levy,0\n')
    (tmp_path/'results/Levy.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    with pytest.raises(ValueError,match='raw evidence'):
        verifier.verify(tmp_path,tmp_path,tmp_path,tmp_path/'source.pdf')


def test_svg_checks_curve_data_and_not_only_xml_syntax(tmp_path):
    means = {'a':[3,2,1],'b':[2,1.5,1],'c':[1.5,1.2,1]}
    path = tmp_path/'curve.svg'
    def draw(corrupt=False):
        curves = []
        for label,values in means.items():
            points = ' '.join(f'{i},{100-10*v+(5 if corrupt and label=="a" and i==1 else 0)}' for i,v in enumerate(values))
            curves.append(f'<polyline points="{points}"/><text x="50">{label}</text>')
        path.write_text('<svg><title>Levy</title><text x="8">3</text><text x="8">1</text>'+''.join(curves)+'</svg>')
    draw()
    verifier.verify_svg(path,means,'Levy')
    draw(True)
    with pytest.raises(ValueError,match='curve disagrees'):
        verifier.verify_svg(path,means,'Levy')
