from mas.feedback import delivery_reference, failure_excerpt, stage_reference


def test_repair_feedback_has_real_error_and_readable_full_evidence_ref():
    text = 'unrelated log\n'*5000 + "TypeError: unsupported operand type(s) for +: 'int' and 'NoneType'\nFAILED (errors=1)\n"
    short = failure_excerpt(text)
    assert len(short) <= 800 and 'TypeError:' in short and 'FAILED' in short
    check = delivery_reference({'code_version': 'v2', 'passed': False, 'error': 'missing artifacts',
                                'missing': ['file'+str(i) for i in range(1000)], 'log': 'run/actual.log'})
    assert check['missing_count'] == 1000 and check['full_ref'] == 'evidence:runtime'
    assert 'missing' not in check and check['log'] == 'run/actual.log'
    reference = stage_reference({'id': 'review-id', 'data': {'verdict': 'changes_requested', 'issues': ['huge']*1000, 'code_version': 'v2'}})
    assert 'issues' not in reference and reference['evidence_ref'] == 'issue-source:review-id'
    blocked = stage_reference({'id': 'test-id', 'data': {
        'test_result': {'passed': False, 'infrastructure_failure': True}}})
    assert blocked['tests_passed'] is False and blocked['tests_blocked'] is True
