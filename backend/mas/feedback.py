"""Keep repair instructions short while retaining references to full evidence."""

import re


def stage_reference(record):
    state = record['data']
    tests = state.get('test_result') or {}
    reference = {
        'stage_id': state.get('stage_id'), 'code_version': state.get('code_version'),
        'verdict': state.get('verdict'), 'tests_passed': tests.get('passed'),
        'evidence_ref': 'issue-source:' + record['id'],
    }
    if tests.get('infrastructure_failure'):
        reference['tests_blocked'] = True
    return reference


def failure_excerpt(text):
    lines = [line for line in text.splitlines() if re.search(r'(?:Error|Exception|FAILED|FAIL:|ERROR:)', line)]
    return '\n'.join(lines[-3:])[-800:] if lines else text[-800:]


def delivery_reference(check):
    if not check:
        return None
    return {
        'code_version': check.get('code_version'), 'passed': check.get('passed'),
        'error': str(check.get('error') or '')[:800], 'log': check.get('log'),
        'missing_count': len(check.get('missing') or []),
        'unexpected_count': len(check.get('unexpected_outputs') or []),
        'full_ref': 'evidence:runtime',
    }
