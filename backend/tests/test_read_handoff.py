from mas.read_handoff import index
from mas.resources import Resources
from mas.security import digest


def record(text, *, version='v1', ref='candidate-file:code.py', offset=0, count=None):
    fragment = text[offset:offset+count] if count is not None else text[offset:]
    return {'id': 'previous', 'data': {'context_documents': [{
        'ref': ref, 'offset': offset, 'characters': len(fragment), 'sha256': digest(fragment), 'candidate_version': version,
    }]}}


def test_cross_candidate_range_hashes_dont_copy_or_suppress_source_body():
    resources = Resources()
    resources.add('candidate-file:code.py', 'code.py', lambda: 'same\nnew')
    resources.add('candidate-diff:code.py', 'diff', lambda: '-old\n+new')
    previous = record('same\nold', count=5)
    [unchanged] = index(resources, [previous], 'current', 'v2')
    assert unchanged['state'] == 'unchanged'
    assert unchanged['read_candidate_version'] == 'v1' and unchanged['current_candidate_version'] == 'v2'
    assert 'text' not in unchanged and 'same' not in str(unchanged)
    [changed] = index(resources, [record('same\nold')], 'current', 'v2')
    assert changed['state'] == 'changed' and changed['diff_ref'] == 'candidate-diff:code.py'
    assert resources.items[changed['ref']][1]() == 'same\nnew'


def test_mutable_workspace_reads_are_revalidated_against_frozen_content():
    resources = Resources()
    resources.add('candidate-file:code.py', 'code.py', lambda: 'frozen')
    resources.add('file:code.py', 'code.py', lambda: 'working draft')
    [result] = index(resources, [record('working draft', ref='file:code.py')], 'current', 'v2')
    assert result['state'] == 'changed' and result['ref'] == 'candidate-file:code.py'


def test_old_read_records_are_positions_without_fabricated_hashes():
    resources = Resources()
    resources.add('candidate-file:code.py', 'code.py', lambda: 'same')
    previous = record('same')
    del previous['data']['context_documents'][0]['sha256']
    assert index(resources, [previous], 'current', 'v2') == []
    [result] = index(resources, [previous], 'current', 'v1')
    assert result['state'] == 'legacy_location_only' and 'sha256' not in result


def test_index_retains_twelve_distinct_recent_ranges():
    resources = Resources()
    resources.add('candidate-file:code.py', 'code.py', lambda: 'a'*30)
    previous = record('a'*30)
    item = previous['data']['context_documents'][0]
    previous['data']['context_documents'] = [{**item, 'offset': i, 'characters': 1, 'sha256': digest('a')} for i in range(20)]
    result = index(resources, [previous], 'current', 'v2')
    assert len(result) == 12 and result[0]['offset'] == 19 and result[-1]['offset'] == 8


def test_removed_file_is_not_misreported_as_unchanged():
    resources = Resources()
    resources.add('candidate-diff:code.py', 'deleted diff', lambda: '-old')
    [result] = index(resources, [record('old')], 'current', 'v2')
    assert result['state'] == 'removed' and result['ref'] is None
    assert result['diff_ref'] == 'candidate-diff:code.py'
