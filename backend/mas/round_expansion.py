"""Pure definitions for the existing engineering repair loop.

Keep persisted stage identities and dependencies stable during extraction.
Execution, candidate sealing and acceptance remain owned by Runner.
"""


def planning_node(round_number):
    return {
        'id': f'replan_{round_number}', 'kind': 'report', 'title': '领航 · 据证重规划',
        'role': '分析真实失败与修复范围', 'agent_id': 'A', 'depends_on': [], 'mode': 'single',
    }


def engineering_round(round_number, *, original, reviews, tests, decision, complexity,
                      delivery_check, fix_evidence, review_only=False, review_evidence=''):
    fix = {
        'id': f'fix_{round_number}', 'kind': 'implementation', 'title': '缺陷修复',
        'role': '只修复产品代码，保留全部测试和公共接口',
        'agent_id': original['data']['definition'].get('agent_id') if original else 'fixer',
        'depends_on': [record['data']['stage_id'] for record in reviews + tests],
        'mode': 'challenge' if decision.get('mode') == 'challenge' and complexity == 'complex'
                and not delivery_check.get('candidate_conflicts') else 'single',
        'fix_evidence': fix_evidence, 'rework_of': original['id'] if original else None,
        'fresh_rework_context': True, 'draft_from_frozen_candidate': True,
        'owned_files': original['data'].get('owned_files', []) if original else [],
        'removable_outputs': delivery_check.get('candidate_conflicts', []),
    }
    updated = []
    for record in reviews:
        state = record['data']
        review_sources = list(dict.fromkeys(
            issue['file'] for issue in (state.get('issues') or [])
            if isinstance(issue, dict) and isinstance(issue.get('file'), str)
        ))[:6]
        updated.append({
            **state['definition'],
            # Preserve this historical naming rule; do not rename saved nodes.
            'id': state['stage_id'].split('_r')[0] + f'_r{round_number}',
            'depends_on': [planning_node(round_number)['id']] if review_only else [fix['id']],
            'fix_evidence': review_evidence if review_only else '',
            'feedback_source': state['definition'].get('feedback_source', state['stage_id']),
            'review_sources': review_sources if review_only else [],
        })
    test = next((record for record in reversed(tests)
                 if not record['data']['stage_id'].startswith('verification_')), None)
    retest = None
    if test and not review_only:
        state = test['data']
        retest = {
            **state['definition'], 'id': f'retest_{round_number}', 'depends_on': [fix['id']],
            'feedback_source': state['definition'].get('feedback_source', state['stage_id']),
        }
    return {'plan': planning_node(round_number), 'fix': fix, 'reviews': updated, 'retest': retest}
