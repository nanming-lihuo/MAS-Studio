import hashlib
import importlib.util
import json
from pathlib import Path

from mas.store import Store


def test_replay_audit_is_read_only_and_does_not_print_tool_content(tmp_path):
    script = Path(__file__).resolve().parents[2] / 'scripts/audit_tool_replay.py'
    spec = importlib.util.spec_from_file_location('tool_replay_audit', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    store = Store(tmp_path / 'audit.sqlite3')
    run = store.create('run', {})
    private_log = 'PRIVATE_TEST_CONTENT ' * 200
    text = '历史工具结果（原文可用 read 回读）：\n' + json.dumps({
        'ref': 'artifact:private.json',
        'result': [{'draft': {'revision': 2, 'last_check': {'passed': False, 'excerpt': private_log}}}],
    })
    store.create('call', {'messages': [{'role': 'user', 'content': text}]}, parent_id=run['id'])
    store.close()
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    report = module.audit(store.path, run['id'])
    assert report['changed_messages'] == 1
    assert report['result_characters_after'] < report['result_characters_before']
    assert 'PRIVATE_TEST_CONTENT' not in json.dumps(report)
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before
