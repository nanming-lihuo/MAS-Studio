"""Bounded document/review rounds, expanded as durable acyclic instances."""

import json

from . import artifact_reviews
from .config import DomainError
from .security import digest
from .loops import instance_id


def loop_state(runner, loop, **updates):
    states = runner.data().get('loop_states', {})
    value = {**states.get(loop['id'], {}), 'driver': loop['driver'], 'reviewers': loop['reviewers'], **updates}
    runner.update(loop_states={**states, loop['id']: value})
    return value


def unready_dependencies(graph, states, current=None):
    blocked = set()
    for loop in graph.get('loops', []):
        if current not in [loop['driver'], *loop['reviewers']] and states.get(loop['id'], {}).get('status') != 'passed':
            blocked.update([loop['driver'], *loop['reviewers']])
    return blocked


def round_definitions(runner, loop, number):
    definitions = {node['id']: node for node in runner.data()['graph']['nodes']}
    raw = {record['data']['stage_id']: record for record in runner.records()}
    original = raw[loop['driver']]
    previous = raw[instance_id(loop, loop['driver'], number-1)]
    reviewers = [raw[instance_id(loop, role, number-1)] for role in loop['reviewers']]
    context = {
        'loop': loop['id'], 'round': number, 'previous_producer': previous['id'],
        'previous_artifacts': previous['data'].get('produced_artifacts', []),
        'reviews': [{'node_id': record['id'], 'verdict': record['data'].get('verdict'),
                     'evidence_ref': 'issue-source:' + record['id']} for record in reviewers],
        'scope': '在上一版真实产物基础上修改，保留已确认要求；按引用读取原文与问题证据，不把历史记录当成用户新授权。',
    }
    base = definitions[loop['driver']]
    driver = {**base, 'id': instance_id(loop, loop['driver'], number),
              'depends_on': list(dict.fromkeys([*base['depends_on'], *(item['data']['stage_id'] for item in reviewers)])),
              'logical_stage_id': loop['driver'], 'loop_id': loop['id'], 'rework_of': original['id'],
              'fresh_rework_context': True, 'fix_evidence': json.dumps(context, ensure_ascii=False)}
    result = [driver]
    for role in loop['reviewers']:
        base = definitions[role]
        result.append({**base, 'id': instance_id(loop, role, number),
                       'depends_on': [driver['id'], *(dep for dep in base['depends_on'] if dep != loop['driver'])],
                       'logical_stage_id': role, 'loop_id': loop['id'], 'feedback_source': role,
                       'fresh_rework_context': True})
    return result


def observation(runner, loop, records):
    reviews = records[1:]
    targets = [artifact_reviews.verify_current(runner, record) for record in reviews]
    contents = sorted({(target['stage_id'], file['path'].split(f"/attempt-{file['attempt']}/", 1)[-1], file['sha256'])
                       for snapshot in targets for target in snapshot['targets'] for file in target['files']})
    verdicts = [{'role': record['data']['definition'].get('logical_stage_id', record['data']['stage_id']),
                 'verdict': record['data'].get('verdict'),
                 'issues': sorted(str(issue.get('id') or issue.get('description') or issue.get('requirement') or '')
                                  for issue in record['data'].get('issues', []) if isinstance(issue, dict))}
                for record in reviews]
    return {'fingerprint': digest(json.dumps([contents, verdicts], sort_keys=True, ensure_ascii=False)),
            'open_issues': sum(max(1, len(record['data'].get('issues') or [])) for record in reviews if record['data'].get('verdict') != 'pass'),
            'passed': all(record['data'].get('verdict') == 'pass' for record in reviews),
            'target_versions': {record['id']: record['data'].get('artifact_version') for record in reviews}}


def stop(runner, loop, number, reason, *, kind='integrity', **details):
    loop_state(runner, loop, status='needs_input', round=number, reason=reason, hard_stop=True,
               stop_kind=kind, stopped_input_revision=runner.data().get('input_revision', 0), **details)
    runner.update(status='needs_input', message=reason)
    runner.event('loop.stopped', reason, loop_id=loop['id'], round=number)
    return False


async def advance(runner):
    for loop in runner.data()['graph'].get('loops', []):
        state = runner.data().get('loop_states', {}).get(loop['id'], {})
        maximum = min(loop['max_rounds'], runner.data()['budget']['max_rounds'])
        number = state.get('round', 1)
        if state.get('hard_stop'):
            clarified = runner.data().get('input_revision', 0) != state.get('stopped_input_revision', 0)
            extended = maximum > state.get('max_rounds', maximum)
            if state.get('stop_kind') != 'integrity' and number < maximum and (clarified or extended):
                number += 1
                loop_state(runner, loop, hard_stop=False, status='running', round=number,
                           max_rounds=maximum, progress_epoch=number, reason='依据追加说明或已增加的运行轮次预算继续')
            else:
                runner.update(status='needs_input', message=state.get('reason', '循环需要调整后继续'))
                return False
        while True:
            raw = {record['data']['stage_id']: record for record in runner.records()}
            keys = [instance_id(loop, role, number) for role in [loop['driver'], *loop['reviewers']]]
            records = [raw.get(key) for key in keys]
            if number == 1 and not all(record and record['data']['status'] == 'completed' for record in records):
                break
            if number > 1:
                for definition in round_definitions(runner, loop, number):
                    record = runner.ensure_node(definition, number)
                    if not await runner.repair_stage(record):
                        loop_state(runner, loop, status=runner.data()['status'], round=number,
                                   reason=runner.data().get('message', '本轮未完成'), max_rounds=maximum)
                        return False
                raw = {record['data']['stage_id']: record for record in runner.records()}
                records = [raw[key] for key in keys]
            try:
                checked = observation(runner, loop, records)
            except DomainError as error:
                return stop(runner, loop, number, str(error), max_rounds=maximum)
            state = runner.data().get('loop_states', {}).get(loop['id'], {})
            history = state.get('history', [])
            if not history or history[-1]['round'] != number:
                history = [*history, {'round': number, **checked}]
            loop_state(runner, loop, round=number, max_rounds=maximum, history=history,
                       open_issues=checked['open_issues'], target_versions=checked['target_versions'],
                       status='passed' if checked['passed'] else 'running', reason='全部审阅通过' if checked['passed'] else '据证修订中')
            if checked['passed']:
                break
            if number >= maximum:
                return stop(runner, loop, number, f"循环 {loop['id']} 达到 {maximum} 轮上限，未通过项及各版产物已保留", kind='round_limit')
            recent = [item for item in history if item['round'] >= state.get('progress_epoch', 1)]
            if len(recent) >= 3 and len({item['fingerprint'] for item in recent[-3:]}) == 1:
                return stop(runner, loop, number, f"循环 {loop['id']} 连续两轮没有内容或问题签名变化，已停止重复请求", kind='no_progress')
            number += 1
            loop_state(runner, loop, status='running', round=number, max_rounds=maximum, reason='开始下一轮修订')
    return True
