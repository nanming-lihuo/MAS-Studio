import asyncio
from types import SimpleNamespace

from mas.node_draft import NodeDraft


def test_command_is_rejected_without_running_a_different_check():
    async def forbidden(*args, **kwargs):
        raise AssertionError('No check should run for unsupported parameters')

    draft = object.__new__(NodeDraft)
    draft.runner = SimpleNamespace(check_development_draft=forbidden)
    result = asyncio.run(draft.tool({'action': 'run', 'command': 'python run.py --smoke'}))
    assert '未执行检查' in result['error']
    assert '"check":"short"' in result['error']


def test_inline_files_matching_the_draft_run_against_the_saved_draft(tmp_path):
    calls = []

    async def check(record, request, **kwargs):
        calls.append(request)
        return {'passed': True, 'action': request['action']}

    draft = object.__new__(NodeDraft)
    draft.record = {'id': 'node-1'}
    draft.state = {'revision': 2, 'files': {'a.py': 'value = 1\n'}, 'last_check': None}
    draft.runner = SimpleNamespace(work=tmp_path, check_development_draft=check)
    result = asyncio.run(draft.tool({
        'action': 'run',
        'check': 'regression',
        'files': {'a.py': 'value = 1\r\n'},
    }))
    assert result == {'passed': True, 'action': 'regression'}
    assert calls == [{
        'action': 'regression',
        'target': None,
        'files': {'a.py': 'value = 1\n'},
    }]


def test_inline_files_that_differ_from_the_draft_are_not_applied(tmp_path):
    async def forbidden(*args, **kwargs):
        raise AssertionError('No check should run while inline files differ')

    draft = object.__new__(NodeDraft)
    draft.record = {'id': 'node-1'}
    draft.state = {'revision': 3, 'files': {'a.py': 'value = 1\n'}, 'last_check': None}
    draft.runner = SimpleNamespace(work=tmp_path, check_development_draft=forbidden)
    result = asyncio.run(draft.tool({
        'action': 'run',
        'check': 'regression',
        'files': {'a.py': 'value = 2\n', 'b.py': 'new = True\n'},
    }))
    assert '不会应用内联 files 修改' in result['error']
    assert 'a.py' in result['error']
    assert 'b.py' in result['error']
    assert '"action":"edit"' in result['error']
    assert draft.state['files'] == {'a.py': 'value = 1\n'}


def test_inline_files_equal_to_unchanged_workspace_files_are_tolerated(tmp_path):
    (tmp_path / 'base.py').write_text('base = 1\n', encoding='utf-8')
    calls = []

    async def check(record, request, **kwargs):
        calls.append(request)
        return {'passed': True}

    draft = object.__new__(NodeDraft)
    draft.record = {'id': 'node-1'}
    draft.state = {'revision': 1, 'files': {'a.py': 'value = 1\n'}, 'last_check': None}
    draft.runner = SimpleNamespace(work=tmp_path, check_development_draft=check)
    result = asyncio.run(draft.tool({
        'action': 'run',
        'check': 'regression',
        'files': {'a.py': 'value = 1\n', 'base.py': 'base = 1\n'},
    }))
    assert result == {'passed': True}
    assert calls == [{
        'action': 'regression',
        'target': None,
        'files': {'a.py': 'value = 1\n'},
    }]
