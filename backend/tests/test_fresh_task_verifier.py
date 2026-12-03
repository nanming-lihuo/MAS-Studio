import csv
import hashlib
import importlib.util
import io
from pathlib import Path

import pytest


def _module():
    path = Path(__file__).resolve().parents[2] / 'scripts/fresh_task_acceptance.py'
    spec = importlib.util.spec_from_file_location('fresh_task_acceptance', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _client(*, wrong_value=False, wrong_hash=False):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=['step', 'x', 'objective'])
    writer.writeheader()
    for step in range(21):
        writer.writerow({'step': step, 'x': 3 if wrong_value else 2 * .8 ** step,
                         'objective': 4 * .64 ** step})
    payloads = {
        'results/trace.csv': stream.getvalue().encode(),
        'results/convergence.svg': b'<svg xmlns="http://www.w3.org/2000/svg"><polyline points="0,0 1,1"/></svg>',
        'results/report.md': b'Actual results',
    }
    outputs = [{'path': name, 'artifact': name,
                'sha256': 'invalid' if wrong_hash else hashlib.sha256(content).hexdigest()}
               for name, content in payloads.items()]
    detail = {'run': {'data': {'status': 'passed', 'delivery_check': {'passed': True, 'outputs': outputs}}}}

    class Response:
        def __init__(self, content=b'', data=None):
            self.content = content
            self.data = data

        def raise_for_status(self):
            return self

        def json(self):
            return self.data if self.data is not None else detail

    class Client:
        def get(self, url, params=None):
            if url.endswith('/calls'):
                return Response(data=[{'id': 'planning', 'parent_id': 'project', 'data': {
                    'model': 'fixture', 'status': 'completed', 'usage_known': True,
                    'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120},
                }}])
            return Response(payloads[params['path']]) if params else Response()

    return Client()


def test_fresh_verifier_checks_formula_and_archived_bytes(tmp_path, monkeypatch):
    module = _module()
    monkeypatch.setattr(module, 'STATE', tmp_path / 'state.json')
    module.verify(_client(), {'run_id': 'run', 'project_id': 'project'})
    assert (tmp_path / 'state-verification.json').exists()
    import json
    receipt = json.loads((tmp_path / 'state-verification.json').read_text())
    assert receipt['outside_run_calls'][0]['id'] == 'planning'


@pytest.mark.parametrize('case', ['wrong_value', 'wrong_hash'])
def test_fresh_verifier_rejects_invalid_results_even_when_platform_says_passed(tmp_path, monkeypatch, case):
    module = _module()
    monkeypatch.setattr(module, 'STATE', tmp_path / 'state.json')
    with pytest.raises(AssertionError):
        module.verify(_client(**{case: True}), {'run_id': 'run', 'project_id': 'project'})
    assert not (tmp_path / 'state-verification.json').exists()


def test_failed_refinement_cannot_start_stale_plan():
    module = _module()
    with pytest.raises(RuntimeError, match='最近一次规划未完成'):
        module.start(None, {'project_id': 'project', 'phase': 'planning_failed',
                            'check': {'valid': True}, 'graph': {}})
