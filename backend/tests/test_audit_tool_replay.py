import importlib.util
import json
from pathlib import Path
import sqlite3


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'audit_tool_replay.py'
spec = importlib.util.spec_from_file_location('audit_tool_replay', SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_replay_counts_duplicates_and_preserves_recent_results(tmp_path):
    database = tmp_path / 'audit.sqlite3'
    text = 'private-source-' + 'x' * 5000
    payload = {'ref': 'runs/run1/artifacts/node/log.txt', 'result': [{'text': text}]}
    content = '平台工具结果：\n' + json.dumps(payload, ensure_ascii=False)
    messages = [{'role': 'user', 'content': content} for _ in range(4)]
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE objects (id TEXT, kind TEXT, parent_id TEXT, data TEXT)')
        db.execute('INSERT INTO objects VALUES (?, ?, ?, ?)', ('run1', 'run', None, '{}'))
        db.execute('INSERT INTO objects VALUES (?, ?, ?, ?)',
                   ('call1', 'call', 'run1', json.dumps({'messages': messages})))
    result = audit.audit(database, 'run1')
    assert result['long_tool_instances'] == 4
    assert result['long_tool_distinct'] == 1
    assert result['long_tool_repeat_characters'] == 3 * len(content)
    assert result['older_reference_candidates'] == 2
    assert result['older_candidate_characters_after'] < result['older_candidate_characters_before']
    assert text not in json.dumps(result, ensure_ascii=False)


def test_replay_rejects_unrelated_or_traversal_references(tmp_path):
    database = tmp_path / 'audit.sqlite3'
    refs = ['runs/other/artifacts/a', 'runs/run1/artifacts/../secret', 'none', 'none']
    messages = [{'role': 'user', 'content': '平台工具结果：\n' + json.dumps(
        {'ref': ref, 'result': [{'text': 'x' * 5000}]}, ensure_ascii=False)} for ref in refs]
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE objects (id TEXT, kind TEXT, parent_id TEXT, data TEXT)')
        db.execute('INSERT INTO objects VALUES (?, ?, ?, ?)', ('run1', 'run', None, '{}'))
        db.execute('INSERT INTO objects VALUES (?, ?, ?, ?)',
                   ('call1', 'call', 'run1', json.dumps({'messages': messages})))
    assert audit.audit(database, 'run1')['older_reference_candidates'] == 0
