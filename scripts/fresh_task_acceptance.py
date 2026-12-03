"""Run a bounded fresh task through the public API; never patch generated code."""

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import httpx

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'data/fresh-gradient-acceptance.json'
TASK = (
    '实现并实际运行纯 Python 标准库梯度下降小实验。目标 f(x)=x*x，初值 x0=2，'
    '学习率0.1，梯度2*x，每步 x_next=x-0.1*(2*x)。正式执行20步。'
    '入口 run.py，无参数时正式运行；--smoke 仅执行3步用于自检。'
    '生成 results/trace.csv，列 step,x,objective，含初始行与每次更新后行，正式共21行。'
    'CSV数值至少12位有效数字，所有值有限。生成 results/convergence.svg，'
    '用代码绘制CSV的objective随step变化曲线，包含坐标标签与标题。'
    '生成 results/report.md，说明公式、参数、实际步数与最终目标值。'
    '实现与测试分离，提供独立回归，验证初值、单步、正式步数和目标下降。'
    'README中文说明使用方式。不使用网络、数据库、第三方依赖或交互输入。'
    '这是小型实验，按任务需要规划简洁协作，不生成整套软件生命周期文档。'
    '成果须由入口运行后生成，不把预先编写的CSV或图表作为源码提交。'
)


def save(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')


def prepare(client, model=None, provider_id='sensenova'):
    if STATE.exists():
        raise RuntimeError('验收记录已存在，请先用 status 检查，避免重复创建或模型调用')
    project = client.post('/projects', json={
        'name': '全新端到端验收 · 梯度下降', 'task': TASK,
        'standards': '按真实运行证据完成，独立评审和回归；文件修改使用增量补丁。',
        'profile': 'direct', 'executor': 'python', 'provider_id': provider_id,
        'reasoning_effort': 'low',
        **({'model': model} if model else {}),
        'context_input_tokens': 64000, 'execution_mode': 'trusted_local',
        'delivery_mode': 'required', 'delivery_entry': 'run.py',
        'delivery_outputs': ['results/trace.csv', 'results/convergence.svg', 'results/report.md'],
        'execution_config': {
            'short_args': ['--smoke'], 'batch_timeout': 30,
            'output_checks': {'results/trace.csv': {
                'columns': ['step', 'x', 'objective'], 'min_rows': 21,
                'finite': ['step', 'x', 'objective'],
            }},
        },
        'budget': {'max_calls': 24, 'max_tokens': 180000, 'max_rounds': 2,
                   'max_node_steps': 12, 'max_node_checks': 4, 'concurrency': 2,
                   'output_tokens': 8192, 'test_timeout': 30},
    }).raise_for_status().json()
    state = {'project_id': project['id'], 'phase': 'planning', 'provider_id': provider_id,
             'model': model or 'provider_default'}
    save(state)
    print('PROJECT', project['id'], flush=True)
    plan(client, state)


def plan(client, state, model=None, question=None):
    project_id = state['project_id']
    if state.get('run_id'):
        raise RuntimeError('已有运行，不重新规划本次验收')
    if model:
        project = client.get('/projects/' + project_id).raise_for_status().json()['project']
        client.put('/projects/' + project_id, json={
            **project['data'], 'model': model, 'version': project['version'],
        }).raise_for_status()
        state['model'] = model
    state['phase'] = 'planning'
    save(state)
    response = client.post('/projects/' + project_id + '/plan', json={
        'action': 'design', **({'graph': state['graph']} if state.get('graph') else {}),
        **({'question': question} if question else {}),
    })
    if not response.is_success:
        state.update(phase='planning_failed', last_http_status=response.status_code)
        save(state)
        response.raise_for_status()
    proposal = response.json()
    state.update(proposal_id=proposal['id'], phase='planned', graph=proposal['data']['value'].get('graph'),
                 check=proposal['data'].get('check'))
    save(state)
    print(json.dumps({'check': state['check'], 'graph': state['graph']}, ensure_ascii=False), flush=True)


def start(client, state):
    if state.get('run_id'):
        raise RuntimeError('运行已创建，请用 status 检查')
    if state.get('phase') != 'planned':
        raise RuntimeError('最近一次规划未完成，不允许启动旧方案')
    if not (state.get('check') or {}).get('valid'):
        raise RuntimeError('模型规划尚未通过图校验')
    project_id = state['project_id']
    detail = client.get('/projects/' + project_id).raise_for_status().json()
    graph = client.put('/projects/' + project_id + '/graph', json={
        'graph': state['graph'], 'version': detail['graph']['version'],
    }).raise_for_status().json()
    client.post('/projects/' + project_id + '/graph/approve', json={'version': graph['version']}).raise_for_status()
    run = client.post('/projects/' + project_id + '/runs', json={
        'request_id': 'fresh-gradient-' + project_id,
    }).raise_for_status().json()
    state.update(run_id=run['id'], phase='started')
    save(state)
    print('RUN', run['id'], flush=True)


def status(client, state):
    if not state.get('run_id'):
        print(json.dumps(state, ensure_ascii=False))
        return
    detail = client.get('/runs/' + state['run_id']).raise_for_status().json()
    print(json.dumps({
        'project_id': state['project_id'], 'run_id': state['run_id'],
        'status': detail['run']['data']['status'], 'message': detail['run']['data'].get('message'),
        'telemetry': detail.get('telemetry'),
        'nodes': [{'stage': node['data'].get('stage_id'), 'status': node['data'].get('status'),
                   'error': node['data'].get('error')} for node in detail['nodes']],
    }, ensure_ascii=False, indent=2))


def verify(client, state):
    detail = client.get('/runs/' + state['run_id']).raise_for_status().json()
    data = detail['run']['data']
    if data['status'] != 'passed' or not data.get('delivery_check', {}).get('passed'):
        raise RuntimeError('平台尚未完成真实交付，不能声明验收通过')
    outputs = data['delivery_check']['outputs']
    content, hashes = {}, {}
    for item in outputs:
        payload = client.get('/projects/' + state['project_id'] + '/delivery-file',
                             params={'path': item['artifact']}).raise_for_status().content
        fingerprint = hashlib.sha256(payload).hexdigest()
        if fingerprint != item['sha256']:
            raise AssertionError('归档字节与交付哈希不符')
        content[item['path']] = payload
        hashes[item['path']] = fingerprint
    rows = list(csv.DictReader(io.StringIO(content['results/trace.csv'].decode('utf-8-sig'))))
    assert len(rows) == 21
    for index, row in enumerate(rows):
        assert int(row['step']) == index
        x, objective = float(row['x']), float(row['objective'])
        assert math.isfinite(x) and math.isfinite(objective)
        assert math.isclose(x, 2 * 0.8 ** index, rel_tol=1e-10, abs_tol=1e-12), (
            f'step={index}: x={x}, expected={2 * 0.8 ** index}'
        )
        assert math.isclose(objective, 4 * 0.64 ** index, rel_tol=1e-10, abs_tol=1e-12), (
            f'step={index}: objective={objective}, expected={4 * 0.64 ** index}'
        )
        if index:
            assert objective < float(rows[index - 1]['objective'])
    svg = ET.fromstring(content['results/convergence.svg'])
    assert svg.tag.rsplit('}', 1)[-1] == 'svg'
    assert any(element.tag.rsplit('}', 1)[-1] in {'path', 'polyline'} for element in svg.iter())
    assert content['results/report.md'].decode('utf-8').strip()
    receipt = {'project_id': state['project_id'], 'run_id': state['run_id'], 'rows': len(rows),
               'formula_verified': True, 'archive_hashes': hashes,
               'svg_check': 'XML and curve element; visual accuracy requires separate inspection',
               'telemetry': detail.get('telemetry')}
    calls = client.get('/projects/' + state['project_id'] + '/calls').raise_for_status().json()
    receipt['outside_run_calls'] = [{
        'id': call['id'], 'model': call['data'].get('model'),
        'status': call['data'].get('status'), 'usage_known': call['data'].get('usage_known', False),
        'usage': call['data'].get('usage', {}),
    } for call in calls if call.get('parent_id') != state['run_id']]
    target = STATE.with_name(STATE.stem + '-verification.json')
    target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'plan', 'start', 'status', 'verify'])
    parser.add_argument('--model', help='Override only this acceptance project model for planning')
    parser.add_argument('--provider', default='sensenova', help='Provider for a new acceptance project')
    parser.add_argument('--question', help='Normal planning refinement; does not patch generated code')
    parser.add_argument('--state-name', help='Use a separate JSON record under this installation data directory')
    args = parser.parse_args()
    if args.state_name:
        if Path(args.state_name).name != args.state_name or not args.state_name.endswith('.json'):
            parser.error('--state-name must be a JSON filename without directories')
        STATE = ROOT / 'data' / args.state_name
    with httpx.Client(base_url='http://127.0.0.1:8877/api', timeout=180) as client:
        bootstrap = client.get('/bootstrap').raise_for_status().json()
        client.headers['X-CSRF-Token'] = bootstrap['csrf']
        if args.action == 'prepare':
            prepare(client, args.model, args.provider)
        else:
            state = json.loads(STATE.read_text(encoding='utf-8'))
            if args.action == 'plan':
                plan(client, state, args.model, args.question)
            else:
                try:
                    {'start': start, 'status': status, 'verify': verify}[args.action](client, state)
                except (AssertionError, RuntimeError, httpx.HTTPStatusError) as error:
                    if args.action == 'verify':
                        target = STATE.with_name(STATE.stem + '-verification-failed.json')
                        target.write_text(json.dumps({
                            'project_id': state['project_id'], 'run_id': state.get('run_id'),
                            'independent_verification_passed': False,
                            'error_type': type(error).__name__, 'error': str(error),
                        }, ensure_ascii=False, indent=2), encoding='utf-8')
                    raise
