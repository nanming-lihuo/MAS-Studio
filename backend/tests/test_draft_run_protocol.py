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
