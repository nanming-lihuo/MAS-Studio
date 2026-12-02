import asyncio

import pytest

from mas.config import DomainError
from mas.resources import Resources


def resources():
    value = Resources()
    value.add('evidence:runtime', 'runtime', lambda: 'existing task budget')
    value.add('file:objectives.py', 'wrapper', lambda: 'wrong wrapper')
    source = ''.join(f'LINE {index}\n' for index in range(1, 350))
    value.add('file:package/objectives.py', 'working', lambda: 'working copy')
    value.add('candidate-file:package/objectives.py', 'current frozen source', lambda: source)
    return value


def test_known_small_current_source_range_is_actually_read_once_after_read_window_ends():
    value = resources()
    replies = iter([{'required_unread': ['package/objectives.py 第 161–177 行尚未读取']},
                    {'verdict': 'pass', 'required_unread': []}])
    reads, observations = [], []

    async def call(prompt): return next(replies)

    result = asyncio.run(value.complete(call, 'review', lambda info, offset, count, truncated: reads.append(info),
                                       rounds=0, read_rounds=0, on_unread=lambda missing: None,
                                       on_tool_result=lambda rows: observations.extend(rows)))
    assert result['verdict'] == 'pass'
    assert len(reads) == 1 and reads[0]['ref'] == 'candidate-file:package/objectives.py'
    assert reads[0]['lines'] == [161, 177] and reads[0]['sha256']
    body = next(row['text'] for row in observations if row.get('ref') == reads[0]['ref'])
    assert 'LINE 161\n' in body and 'LINE 177\n' in body and 'LINE 178\n' not in body


@pytest.mark.parametrize('text', ['package/objectives.py 第 1–349 行未读',
    'other/package/objectives.py 第 161–177 行未读',
    'source-file:package/objectives.py 第 161–177 行未读',
    'missing.py 第 161–177 行未读'])
def test_unknown_wrong_scope_or_broad_range_is_not_automatically_substituted(text):
    assert resources().local_source_ranges([text]) == []


def test_explicit_working_file_does_not_get_replaced_by_the_frozen_source():
    assert resources().local_source_ranges(['file:package/objectives.py 第 1–2 行未读']) == [
        {'ref': 'file:package/objectives.py', 'start_line': 1, 'end_line': 2}]


def test_explicit_working_and_candidate_claims_keep_separate_versions():
    result = resources().local_source_ranges(['candidate-file:package/objectives.py 第 161–177 行未读',
        'file:package/objectives.py 第 1–2 行未读'])
    assert {row['ref'] for row in result} == {'candidate-file:package/objectives.py', 'file:package/objectives.py'}


def test_permission_question_is_not_executed_as_a_local_read():
    value = resources()
    response = {'status': 'needs_input', 'decision_request': {'permission': True, 'question': 'allow external access?'},
                'required_unread': ['package/objectives.py 第 161–177 行未读']}

    async def call(prompt): return response

    result = asyncio.run(value.complete(call, 'review', lambda *args: pytest.fail('permission was bypassed'), rounds=0))
    assert result == response


def test_read_recovery_is_bounded_and_cannot_turn_another_missing_claim_into_acceptance():
    value = resources()

    async def call(prompt): return {'required_unread': ['package/objectives.py 第 161–177 行未读']}

    reads = []
    with pytest.raises(DomainError, match='必要资料尚未读取'):
        asyncio.run(value.complete(call, 'review', lambda *args: reads.append(1), rounds=0, read_rounds=0,
                                   on_unread=lambda missing: None))
    assert len(reads) == 1


def test_local_recovery_cannot_reset_an_exhausted_cumulative_node_budget():
    value = resources()

    async def call(prompt): return {'required_unread': ['package/objectives.py 第 161–177 行未读']}

    with pytest.raises(DomainError, match='必要资料尚未读取'):
        asyncio.run(value.complete(call, 'review', lambda *args: pytest.fail('node budget was bypassed'),
                                   rounds=0, read_rounds=0, can_recover_local=lambda: False,
                                   on_unread=lambda missing: None))
