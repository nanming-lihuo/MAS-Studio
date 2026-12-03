"""Measure saved historical tool bodies without requests, writes, or printing content."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from mas.node_session import project_evidence_body
from mas import compaction


def audit(database, run_id):
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    stats = {"calls": 0, "historical_messages": 0, "changed_messages": 0,
             "result_characters_before": 0, "result_characters_after": 0,
             "tool_messages": 0, "field_characters": {}, "role_characters": {},
             "rolling_candidate_calls": 0, "rolling_candidate_old_characters": 0}
    try:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM objects WHERE id=? AND kind='run'", (run_id,)).fetchone():
            raise ValueError("运行不存在")
        for raw, in db.execute(
            "SELECT json_extract(data,'$.messages') FROM objects WHERE kind='call' AND parent_id=?",
            (run_id,),
        ):
            stats["calls"] += 1
            messages = json.loads(raw or '[]')
            history = [message for message in messages if message.get('role') != 'system']
            first = history[0].get('content', '') if history else ''
            if isinstance(first, str) and not first.startswith('压缩下列历史资料'):
                tail = history[1:]
                if len(tail) >= 24 and sum(compaction.message_tokens(item) for item in tail[:-6]) >= 8000:
                    stats['rolling_candidate_calls'] += 1
                    stats['rolling_candidate_old_characters'] += sum(
                        len(item.get('content', '')) for item in tail[:-6]
                        if isinstance(item.get('content'), str)
                    )
            for message in messages:
                text = message.get('content', '')
                role = message.get('role', 'unknown')
                size = len(text) if isinstance(text, str) else len(json.dumps(text, ensure_ascii=False))
                if role == 'user':
                    role = 'user_tool' if isinstance(text, str) and text.startswith(('历史工具结果', '平台工具结果')) else 'user_other'
                roles = stats['role_characters']
                roles[role] = roles.get(role, 0) + size
                if not isinstance(text, str) or not text.startswith(('历史工具结果', '平台工具结果')):
                    continue
                try:
                    payload = json.loads(text.split('\n', 1)[1])
                except (ValueError, IndexError):
                    continue
                if not isinstance(payload, dict) or not isinstance(payload.get('result'), list):
                    continue
                stats['tool_messages'] += 1
                for result in payload['result']:
                    if isinstance(result, dict):
                        for key, value in result.items():
                            fields = stats['field_characters']
                            fields[key] = fields.get(key, 0) + len(json.dumps(value, ensure_ascii=False))
                if not text.startswith('历史工具结果'):
                    continue
                before = json.dumps(payload['result'], ensure_ascii=False)
                after = json.dumps(project_evidence_body(payload['result']), ensure_ascii=False)
                stats['historical_messages'] += 1
                stats['changed_messages'] += before != after
                stats['result_characters_before'] += len(before)
                stats['result_characters_after'] += len(after)
        return {"mode": "saved_history_projection_replay", "run_id": run_id, **stats,
                "note": "按已保存请求重复计数；滚动压缩候选按去除系统与首条任务后的消息近似重建，不模拟摘要或任务成功率。字符差不是供应商Token或实际费用。"}
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--run', required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.database, args.run), ensure_ascii=False, indent=2))
