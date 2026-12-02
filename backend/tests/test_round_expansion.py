import copy

import pytest

from mas.round_expansion import engineering_round


def node(stage, kind, **extra):
    return {'id': 'record-' + stage, 'data': {
        'stage_id': stage, 'definition': {'id': stage, 'kind': kind, 'agent_id': kind, 'provider_id': 'configured'},
        **extra,
    }}


@pytest.mark.parametrize('review_only', [True, False])
def test_saved_round_identities_feedback_sources_and_test_selection_remain_stable(review_only):
    original = node('implementation', 'implementation', owned_files=['src/'])
    review = node('review_r2', 'review', issues=[{'file': 'src/a.py'}, {'file': 'src/a.py'}])
    review['data']['definition']['feedback_source'] = 'review'
    tests = node('retest_2', 'tests')
    tests['data']['definition']['feedback_source'] = 'tests'
    verification = node('verification_1234', 'tests')
    before = copy.deepcopy([original, review, tests, verification])
    result = engineering_round(3, original=original, reviews=[review], tests=[tests, verification],
                               decision={'mode': 'single'}, complexity='simple', delivery_check={},
                               fix_evidence='actual failure', review_only=review_only, review_evidence='same-candidate evidence')
    assert [original, review, tests, verification] == before
    assert result['plan']['id'] == 'replan_3' and result['fix']['id'] == 'fix_3'
    assert result['fix']['depends_on'] == ['review_r2', 'retest_2', 'verification_1234']
    assert result['fix']['rework_of'] == 'record-implementation'
    assert result['fix']['owned_files'] == ['src/']
    [next_review] = result['reviews']
    assert next_review['id'] == 'review_r3' and next_review['feedback_source'] == 'review'
    assert next_review['provider_id'] == 'configured'
    if review_only:
        assert next_review['depends_on'] == ['replan_3']
        assert next_review['review_sources'] == ['src/a.py']
        assert result['retest'] is None
    else:
        assert next_review['depends_on'] == ['fix_3']
        assert next_review['fix_evidence'] == ''
        assert result['retest']['id'] == 'retest_3'
        assert result['retest']['feedback_source'] == 'tests'
        assert result['retest']['depends_on'] == ['fix_3']


@pytest.mark.parametrize('conflict,expected', [(False, 'challenge'), (True, 'single')])
def test_conflicting_delivery_outputs_cannot_gain_challenge_mode(conflict, expected):
    result = engineering_round(2, original=None, reviews=[], tests=[], decision={'mode': 'challenge'},
                               complexity='complex', delivery_check={'candidate_conflicts': ['result.csv'] if conflict else []},
                               fix_evidence='actual failure')
    assert result['fix']['mode'] == expected
    assert result['fix']['fresh_rework_context'] and result['fix']['draft_from_frozen_candidate']
    assert result['fix']['agent_id'] == 'fixer' and result['retest'] is None
