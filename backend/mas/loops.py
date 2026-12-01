"""Validated loop declarations and budget scopes; no execution side effects."""

import re
import hashlib
import json

from .config import DomainError


class LoopBudgetExceeded(DomainError):
    pass


def instance_id(loop, stage, round_number):
    if round_number == 1:
        return stage
    identity = hashlib.sha256(json.dumps([loop['id'], stage], ensure_ascii=False).encode('utf-8')).hexdigest()[:12]
    return f'{stage[:20]}_l{identity}_r{round_number}'


def declared(graph):
    result = list(graph.get('loops') or [])
    if old := graph.get('feedback_loop'):
        result.append({'id': 'legacy_feedback', 'driver': old['target'], 'reviewers': old.get('sources', []),
                       'max_rounds': old.get('max_rounds', 3), 'max_tokens': old.get('max_tokens'), 'legacy': True})
    return result


def validate_loops(graph, profile, nodes):
    values = graph.get('loops', [])
    if not isinstance(values, list) or len(values) > 8 or (values and profile != 'adaptive'):
        raise DomainError('通用 loops 仅用于 adaptive，最多 8 个互不重叠循环')
    ids, members = set(), set()
    for loop in values:
        if not isinstance(loop, dict) or set(loop) - {
            'id', 'driver', 'reviewers', 'max_rounds', 'max_tokens', 'exit_condition', 'carry', 'on_nonconvergence',
        }:
            raise DomainError('循环包含未知字段或不是对象')
        name, driver, reviewers = loop.get('id'), loop.get('driver'), loop.get('reviewers')
        if (not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,31}', name)
                or name in ids or name == 'legacy_feedback'):
            raise DomainError('循环 id 不合法、重复或使用保留标识')
        if (not isinstance(driver, str) or driver not in nodes or nodes[driver]['kind'] not in {'document', 'report'}
                or not isinstance(reviewers, list) or not reviewers
                or any(not isinstance(item, str) or item not in nodes or nodes[item]['kind'] != 'artifact_review' for item in reviewers)
                or len(set(reviewers)) != len(reviewers) or driver in reviewers):
            raise DomainError('循环须包含一个文档/报告生产者及不同的产物审阅者')
        if any(set(nodes[item].get('review_of', [])) != {driver} for item in reviewers):
            raise DomainError('循环审阅者的 review_of 须只指向本循环生产者')
        if members.intersection([driver, *reviewers]):
            raise DomainError('通用循环成员不得重叠')
        if type(loop.get('max_rounds')) is not int or not 1 <= loop['max_rounds'] <= 20:
            raise DomainError('循环 max_rounds 须为 1–20，包含初轮')
        if loop.get('exit_condition', 'all_reviewers_pass') != 'all_reviewers_pass' or loop.get('on_nonconvergence', 'needs_input') != 'needs_input':
            raise DomainError('当前通用循环只支持全部审阅通过退出、未收敛时 needs_input')
        carry = loop.get('carry', ['issues', 'decisions'])
        if not isinstance(carry, list) or any(not isinstance(item, str) or item not in {'issues', 'decisions'} for item in carry):
            raise DomainError('循环 carry 仅支持 issues 与 decisions')
        ids.add(name)
        members.update([driver, *reviewers])
    generated = set()
    for loop in values:
        for number in range(2, loop['max_rounds'] + 1):
            for stage in [loop['driver'], *loop['reviewers']]:
                key = instance_id(loop, stage, number)
                if key in nodes or key in generated:
                    raise DomainError('循环运行实例标识冲突，请调整节点或循环 id')
                generated.add(key)
    for loop in declared(graph):
        cap = loop.get('max_tokens')
        if cap is not None and (type(cap) is not int or not 1 <= cap <= 50_000_000):
            raise DomainError('循环 max_tokens 须为 1–50000000；未设置则沿用运行总预算')


def scope(graph, node):
    definition = node.get('definition', {})
    logical = definition.get('logical_stage_id') or definition.get('feedback_source') or node.get('stage_id')
    return next((loop for loop in declared(graph) if logical in [loop['driver'], *loop['reviewers']]
                 or (loop.get('legacy') and definition.get('kind') == 'report'
                     and re.fullmatch(r'replan_\d+', logical or '') and node.get('round', 1) > 1)), None)
