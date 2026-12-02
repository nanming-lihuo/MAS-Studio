"""Independently verify this coursework's raw records, statistics and SVG curves.

Uses only the standard library; never imports the generated experiment modules.
This verifies recorded provenance and numerical consistency, not a cryptographic
proof that an adversarial program executed every claimed objective call.
"""

import argparse
from array import array
import csv
import hashlib
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

ALGORITHMS = ('random_search', 'simulated_annealing', 'genetic_algorithm')
NAMES = dict(zip(
    ('sum_squares', 'rosenbrock', 'dixon_price', 'ackley', 'rastrigin', 'griewank', 'levy', 'michalewicz', 'schwefel', 'styblinski_tang'),
    ('SumSquares', 'Rosenbrock', 'DixonPrice', 'Ackley', 'Rastrigin', 'Griewank', 'Levy', 'Michalewicz', 'Schwefel', 'StyblinskiTang')))
CORE = ('algorithms.py', 'evaluation.py', 'experiment.py', 'objectives.py', 'summarize.py')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def sha(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Not a regular evidence file: {path}')
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            value.update(block)
    return value.hexdigest()


def load(path):
    sha(path)
    return json.loads(path.read_text(encoding='utf-8'))


def close(actual, expected, label):
    if not math.isfinite(actual) or not math.isclose(actual, expected, rel_tol=5e-12, abs_tol=2e-9):
        raise ValueError(f'{label}: {actual!r} != {expected!r}')


def objective(problem, x):
    d = len(x)
    if problem == 'sum_squares':
        return math.fsum((i+1)*v*v for i, v in enumerate(x))
    if problem == 'rosenbrock':
        return math.fsum(100*(b-a*a)**2+(a-1)**2 for a, b in zip(x, x[1:]))
    if problem == 'dixon_price':
        return (x[0]-1)**2 + math.fsum((i+2)*(2*b*b-a)**2 for i, (a, b) in enumerate(zip(x, x[1:])))
    if problem == 'ackley':
        return -20*math.exp(-.2*math.sqrt(math.fsum(v*v for v in x)/d))-math.exp(math.fsum(math.cos(2*math.pi*v) for v in x)/d)+20+math.e
    if problem == 'rastrigin':
        return 10*d + math.fsum(v*v-10*math.cos(2*math.pi*v) for v in x)
    if problem == 'griewank':
        return math.fsum(v*v for v in x)/4000-math.prod(math.cos(v/math.sqrt(i+1)) for i, v in enumerate(x))+1
    if problem == 'levy':
        w = [1+(v-1)/4 for v in x]
        return math.sin(math.pi*w[0])**2+math.fsum((v-1)**2*(1+10*math.sin(math.pi*v+1)**2) for v in w[:-1])+(w[-1]-1)**2*(1+math.sin(2*math.pi*w[-1])**2)
    if problem == 'michalewicz':
        return -math.fsum(math.sin(v)*math.sin((i+1)*v*v/math.pi)**20 for i, v in enumerate(x))
    if problem == 'schwefel':
        return 418.9829*d-math.fsum(v*math.sin(math.sqrt(abs(v))) for v in x)
    if problem == 'styblinski_tang':
        return .5*math.fsum(v**4-16*v*v+5*v for v in x)
    raise ValueError('Unknown objective')


def read_history(path, budget):
    values = array('d')
    with path.open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ['evaluation_index', 'best_value']:
            raise ValueError('Unexpected history columns')
        previous = math.inf
        for index, row in enumerate(reader, 1):
            if None in row or index > budget or int(row['evaluation_index']) != index:
                raise ValueError('History evaluation index is not contiguous')
            value = float(row['best_value'])
            if not math.isfinite(value) or value > previous:
                raise ValueError('History is nonfinite or not monotone')
            values.append(value)
            previous = value
    if len(values) != budget:
        raise ValueError('History does not consume the exact budget')
    return values


def verify_attempt(path, cfg):
    running, result, commit = (load(path / name) for name in ('running.json', 'result.json', 'commit.json'))
    key = tuple(running['run_key'])
    if len(key) != 4 or key[3] != cfg['config_version'] or running['source_hash'] != cfg['source_hash']:
        raise ValueError('Record belongs to a different configuration or source')
    if commit['status'] != 'valid_completed' or result['status'] != 'candidate_valid':
        raise ValueError('Incomplete terminal record')
    if result['run_key'] != list(key) or commit['run_key'] != list(key):
        raise ValueError('Terminal run key mismatch')
    if any(value['attempt_id'] != path.name for value in (running, result, commit)):
        raise ValueError('Attempt identity mismatch')
    if set(commit['sha256']) != {'running.json', 'result.json', 'history.csv'}:
        raise ValueError('Missing commit hashes')
    for name, expected in commit['sha256'].items():
        if sha(path / name) != expected:
            raise ValueError('Committed evidence was changed: ' + name)
    seed = int.from_bytes(hashlib.sha256(canonical(['seed-v1', cfg['master_seed'], *key])).digest()[:16], 'big')
    if running['single_run_seed'] != str(seed) or str(running['master_seed']) != str(cfg['master_seed']):
        raise ValueError('Seed derivation mismatch')
    for name in ('stage', 'dimension', 'evaluation_budget', 'config_version'):
        if running[name] != cfg[name]:
            raise ValueError('Frozen metadata mismatch: ' + name)
    if running['parameters'] != cfg['algorithms'][key[0]]:
        raise ValueError('Frozen algorithm parameters mismatch')
    values = read_history(path / 'history.csv', cfg['evaluation_budget'])
    if result['evaluation_count'] != len(values) or result['history_length'] != len(values):
        raise ValueError('Evaluation count mismatch')
    if result['history_sha256'] != sha(path / 'history.csv') or result['final_best_value'] != values[-1]:
        raise ValueError('Endpoint does not match history')
    vector = result['best_vector']
    bounds = cfg['problems'][key[1]]
    if (len(vector) != cfg['dimension'] or len(bounds['lower_bounds']) != len(vector)
            or len(bounds['upper_bounds']) != len(vector)
            or any(not math.isfinite(v) or not lo <= v <= hi for v, lo, hi in zip(vector, bounds['lower_bounds'], bounds['upper_bounds']))):
        raise ValueError('Invalid final vector')
    close(float(result['final_best_value']), objective(key[1], vector), 'Independent objective recalculation')
    return key, values, running, commit


def table(path, key_columns, value_columns):
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            key = tuple(row[name] for name in key_columns)
            if key in result or None in row:
                raise ValueError('Duplicate or malformed output row')
            result[key] = tuple(float(row[name]) for name in value_columns)
    return result


def verify_svg(path, means, expected_title=None):
    root = ET.fromstring(path.read_bytes())
    lines = [node for node in root.iter() if node.tag.split('}')[-1] == 'polyline']
    labels = [node.text for node in root.iter() if node.tag.split('}')[-1] == 'text' and node.text in means]
    if len(lines) != 3 or set(labels) != set(means) or len(labels) != 3:
        raise ValueError('SVG does not contain the three algorithm series')
    if expected_title and not any(expected_title in (node.text or '') for node in root.iter() if node.tag.split('}')[-1] == 'title'):
        raise ValueError('SVG title belongs to another problem')
    paired = []
    for line, label in zip(lines, labels):
        points = [tuple(map(float, pair.split(','))) for pair in line.attrib['points'].split()]
        expected = means[label]
        if len(points) != len(expected):
            raise ValueError('SVG trajectory length mismatch')
        if len(points) > 1 and points[-1][0] <= points[0][0]:
            raise ValueError('SVG evaluation axis has no extent')
        for index, ((x, y), value) in enumerate(zip(points, expected)):
            if not math.isfinite(x+y) or abs(x-(points[0][0]+(points[-1][0]-points[0][0])*index/max(1,len(points)-1))) > .002:
                raise ValueError('SVG evaluation axis is inconsistent')
            paired.append((value, y))
    low, high = min(paired), max(paired)
    ticks = [float(node.text) for node in root.iter()
             if node.tag.split('}')[-1] == 'text' and float(node.attrib.get('x',100)) < 40]
    if len(ticks) != 2 or not all(math.isclose(actual, value, rel_tol=1e-5, abs_tol=1e-9)
                                for actual, value in zip(sorted(ticks), (low[0], high[0]))):
        raise ValueError('SVG objective tick labels disagree with raw records')
    if high[0] != low[0]:
        slope = (high[1]-low[1])/(high[0]-low[0])
        if slope >= 0 and high[0]-low[0] > 1e-12:
            raise ValueError('SVG objective axis is invalid')
        for value, y in paired:
            if abs(y-(low[1]+slope*(value-low[0]))) > .003:
                raise ValueError('SVG curve disagrees with independently recomputed means')


def verify(records, outputs, source, pdf):
    candidates = [path for path in records.glob('configs/*/config.json') if load(path).get('stage') == 'formal']
    if len(candidates) != 1:
        raise ValueError('Exactly one formal configuration with raw evidence is required')
    cfg = load(candidates[0])
    if cfg['dimension'] != 100 or cfg['evaluation_budget'] != 10000 or cfg['repeat_indices'] != list(range(1,101)) or cfg['variance_ddof'] != 0:
        raise ValueError('Not the required full formal experiment')
    if set(cfg['algorithms']) != set(ALGORITHMS) or {p for p,v in cfg['problems'].items() if v['selected']} != set(NAMES):
        raise ValueError('Missing algorithm/problem groups')
    if hashlib.sha256(canonical({k:v for k,v in cfg.items() if k != 'config_version'})).hexdigest() != cfg['config_version']:
        raise ValueError('Configuration hash mismatch')
    source_digest = hashlib.sha256()
    for name in sorted(CORE):
        for raw in (name.encode(), (source/name).read_bytes()):
            source_digest.update(len(raw).to_bytes(8,'big'));source_digest.update(raw)
    if source_digest.hexdigest() != cfg['source_hash']:
        raise ValueError('Actual experiment source differs from the recorded source')
    proofs = load(source/'formula_evidence.json')
    pdf_hash = sha(pdf)
    for page, problem in enumerate(NAMES, 11):
        proof = cfg['problems'][problem]['formula_evidence']
        if proof != proofs[problem] or proof['pdf_sha256'] != pdf_hash or proof['page'] != page:
            raise ValueError('Formula source binding mismatch')
    base = candidates[0].parent
    grouped = {(a,p): {} for a in ALGORITHMS for p in NAMES}
    paths = list((base/'runs').glob('*/*/commit.json'))
    if len(paths) != 3000:
        raise ValueError('Expected 3000 committed attempts')
    for path in paths:
        key = load(path.parent/'running.json')['run_key']
        group = grouped[(key[0],key[1])]
        if key[2] in group:
            raise ValueError('Duplicate independent repeat')
        group[key[2]] = path.parent
    guard = load(records/'budget-guard.json')
    all_entries = [(attempt, auth, entry) for auth, body in guard['authorizations'].items() for attempt, entry in body['entries'].items()]
    entries = {attempt: (auth,entry) for attempt,auth,entry in all_entries}
    if len(entries) != len(all_entries):
        raise ValueError('Duplicate ledger attempts across authorizations')
    if len(entries) != 3000:
        raise ValueError('Budget ledger does not match complete attempts')
    means, statistics = {}, {}
    for group, repeats in grouped.items():
        if set(repeats) != set(range(1,101)):
            raise ValueError('Repeat coverage is not 1..100')
        histories = []
        for path in repeats.values():
            key, history, running, commit = verify_attempt(path,cfg)
            auth, entry = entries[path.name]
            if (auth != running['authorization_id'] or entry['run_key'] != list(key)
                    or entry['base'] != base.relative_to(records).as_posix()
                    or entry['reserved'] != 10000 or entry['settled'] != 10000
                    or entry['running_sha256'] != sha(path/'running.json')
                    or entry['terminal_sha256'] != hashlib.sha256(canonical(commit)).hexdigest()):
                raise ValueError('Budget settlement or evidence digest mismatch')
            histories.append(history)
        means[group] = array('d', (math.fsum(row)/100 for row in zip(*histories)))
        finals = [history[-1] for history in histories]
        mean = math.fsum(finals)/100
        statistics[group] = (mean, math.fsum((v-mean)**2 for v in finals)/100)
    endpoints = table(outputs/'results/endpoints.csv', ('algorithm_id','problem_id'), ('mean_at_10000','population_variance_at_10000'))
    final_stats = table(outputs/'results/final_stats.csv', ('algorithm','problem'), ('mean','var'))
    for data in (endpoints, final_stats):
        if set(data) != set(statistics):
            raise ValueError('Published CSV group coverage mismatch')
        for group, expected in statistics.items():
            for actual, value in zip(data[group], expected):
                close(actual,value,'Independent endpoint statistics')
    for problem, name in NAMES.items():
        verify_svg(outputs/'results'/f'{name}.svg', {a:means[a,problem] for a in ALGORITHMS}, name)
    report = (outputs/'summary_report.md').read_text(encoding='utf-8')
    if cfg['config_version'] not in report or cfg['source_hash'] not in report:
        raise ValueError('Report is not bound to the verified experiment')
    report_rows = {}
    for line in report.splitlines():
        cells = [cell.strip() for cell in line.split('|')]
        if len(cells) >= 5 and cells[1] in NAMES.values():
            report_rows[cells[1]] = cells[2:4]
    for problem,name in NAMES.items():
        minimum = min(endpoints[a,problem][0] for a in ALGORITHMS)
        winners = {a for a in ALGORITHMS if endpoints[a,problem][0] == minimum}
        row = report_rows[name]
        if {value.strip() for value in row[0].split(',')} != winners or not math.isclose(float(row[1]),minimum,rel_tol=1e-8,abs_tol=1e-9):
            raise ValueError('Report ranking does not follow verified endpoint statistics')
    return {'verified':True,'run_keys':3000,'evaluations':30000000,'csv_groups':30,'svg_figures':10,
            'config_version':cfg['config_version'],'source_hash':cfg['source_hash'],
            'scope':'all histories, commit hashes, seeds, bounds, independent final objectives, population statistics and SVG trajectories'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('records','outputs','source','pdf'):
        parser.add_argument('--'+name,type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.records,args.outputs,args.source,args.pdf),ensure_ascii=False,indent=2))
