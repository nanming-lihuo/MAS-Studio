"""Run a fixed retrieval replay, or inspect saved usage without provider requests."""

import argparse
import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from mas.compaction import estimate
from mas.node_session import NodeSession
from mas.resources import Resources
from mas.store import Store
from mas.telemetry import usage


async def replay():
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="mas-replay-") as directory:
        store = Store(Path(directory) / "replay.sqlite3")
        run = store.create("run", {})
        node = store.create("node", {}, parent_id=run["id"])
        session = NodeSession(store, node)
        source = "def calculate(value):\n    return value + 1\n" * 80
        resources = Resources()
        resources.add("file:calculation.py", "calculation.py", lambda: source)
        reads, calls, observations = [], [], []
        responses = iter([
            {"read": [{"ref": "file:calculation.py", "start_line": 1, "end_line": 40}]},
            {"read": [{"ref": "file:calculation.py", "start_line": 1, "end_line": 40}]},
            {"summary": "Same source verified", "files": {}},
        ])

        async def call(prompt):
            result = next(responses)
            projected = await session.project(input_limit=128000)
            incoming = estimate(json.dumps(projected, ensure_ascii=False))
            outgoing = estimate(json.dumps(result, ensure_ascii=False))
            calls.append({"data": {"usage_known": True, "usage": {
                "input_tokens": incoming, "output_tokens": outgoing,
                "total_tokens": incoming + outgoing,
            }}})
            return result

        def tool_result(value):
            observations.extend(value)
            return None

        await resources.complete(call, "Inspect the same source twice, then report.",
                                 lambda *args: reads.append(args), rounds=3,
                                 on_tool_result=tool_result, session=session)
        return {
            "mode": "fixed_fixture_no_provider_requests",
            "token_source": "local_estimate_not_supplier_billing",
            "stats": {**usage(calls), "tool_steps": 2, "read_requests": 2,
                      "body_reads": len(reads), "returned_source_characters": sum(item[2] for item in reads),
                      "cache_hits": sum(bool(item.get("already_read")) for item in observations)},
            "wall_seconds": round(time.perf_counter() - started, 6),
        }


def saved_run(database, run_id):
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('BEGIN')  # One read snapshot; never migrate or amend a saved run.
        row = db.execute("SELECT id,json_extract(data,'$.tokens_charged'),json_extract(data,'$.calls_reserved') "
                         "FROM objects WHERE id=? AND kind='run'", (run_id,)).fetchone()
        if row is None:
            raise ValueError("运行不存在")
        nodes = [(row[0], json.loads(row[1])) for row in db.execute(
            "SELECT id,json_object('stage_id',json_extract(data,'$.stage_id'),'round',json_extract(data,'$.round'),"
            "'status',json_extract(data,'$.status'),'member_of',json_extract(data,'$.member_of'),"
            "'tool_steps',COALESCE(json_array_length(data,'$.tool_steps'),0)) "
            "FROM objects WHERE kind='node' AND parent_id=?", (run_id,))]
        calls = []
        for raw, reservation_type in db.execute(
            "SELECT json_object('node_id',json_extract(data,'$.node_id'),'usage',json_extract(data,'$.usage'),"
            "'usage_known',json_extract(data,'$.usage_known'),'reservation_tokens',json_extract(data,'$.reservation_tokens'),"
            "'seconds',json_extract(data,'$.seconds')),json_type(data,'$.reservation_tokens') "
            "FROM objects WHERE kind='call' AND parent_id=? ORDER BY created_at,id", (run_id,)
        ):
            data = json.loads(raw)
            data['usage'] = data.get('usage') or {}
            if reservation_type is None:
                data.pop('reservation_tokens')
            else:
                data['reservation_tokens'] = data['reservation_tokens'] or 0
            calls.append({'data': data})
        reads = list(db.execute("SELECT node_id,data FROM events WHERE run_id=? AND type='node.resource_read' ORDER BY seq", (run_id,)))
        reports = []
        for node_id, data in nodes:
            own = [call for call in calls if call["data"].get("node_id") == node_id]
            positions = []
            for owner, event_raw in reads:
                if owner == node_id:
                    event = json.loads(event_raw)
                    positions.append((event.get('ref', ''), event.get("offset"), event.get("characters")))
            reports.append({"node_id": node_id, "stage": data.get("stage_id"), "status": data.get("status"),
                            'round': data.get('round') if type(data.get('round')) is int and data['round'] > 0 else None,
                            'member_of': data.get('member_of'), **usage(own), "tool_steps": data['tool_steps'],
                            "read_events": len(positions), "repeated_position_events": len(positions) - len(set(positions)),
                            "model_seconds": round(sum(call["data"].get("seconds", 0) or 0 for call in own), 2)})
        rounds = round_metrics(reports, calls, reads)
        totals = usage(calls)
        accounting = {'stored_budget_tokens': row[1], 'stored_calls_reserved': row[2],
                      'call_tokens_match': row[1] == totals['budget_tokens'] if row[1] is not None else None,
                      'call_count_match': row[2] == totals['calls'] if row[2] is not None else None}
        return {"mode": "saved_run_read_only", "run_id": run_id, "totals": totals, "nodes": reports,
                'accounting': accounting,
                'rounds': rounds, 'body_read_events': len(reads),
                "note": "重复位置不等于重复内容或缓存命中；按节点保存的 round 归组，缺失归未知轮次，未映射调用和读取仍计入。节点状态为当前保存状态，不是历史每次尝试的验收结论；不推断节省比例。"}
    finally:
        db.close()


def round_metrics(nodes, calls, reads):
    by_id = {node['node_id']: node for node in nodes}
    buckets = {}

    def bucket(round_number):
        return buckets.setdefault(round_number, {'round': round_number, 'nodes': 0, 'completed_nodes': 0,
            'tool_steps': 0, 'read_events': 0, 'read_characters': 0, 'repeated_position_events': 0,
            'cross_round_position_events': 0, 'calls': [], 'positions': set()})

    for node in nodes:
        row = bucket(node['round'])
        row['nodes'] += int(not node['member_of'])
        row['completed_nodes'] += int(not node['member_of'] and node['status'] == 'completed')
        row['tool_steps'] += node['tool_steps']
    for call in calls:
        node = by_id.get(call['data'].get('node_id'))
        bucket(node['round'] if node else None)['calls'].append(call)
    seen = {}
    for owner, raw in reads:
        node = by_id.get(owner)
        number = node['round'] if node else None
        row, event = bucket(number), json.loads(raw)
        row['read_events'] += 1
        characters = event.get('characters')
        row['read_characters'] += characters if type(characters) is int and characters > 0 else 0
        key = (event.get('ref'), event.get('offset'), characters)
        if not isinstance(key[0], str) or type(key[1]) is not int or type(characters) is not int:
            continue
        row['repeated_position_events'] += int(key in row['positions'])
        row['positions'].add(key)
        previous = seen.setdefault(key, set())
        row['cross_round_position_events'] += int(number is not None and any(value is not None and value < number for value in previous))
        previous.add(number)
    result = []
    for number in sorted(buckets, key=lambda value: (value is None, value or 0)):
        row = buckets[number]
        own = row.pop('calls')
        row.pop('positions')
        row.update(usage(own), model_seconds=round(sum(call['data'].get('seconds', 0) or 0 for call in own), 2))
        result.append(row)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database")
    parser.add_argument("--run")
    args = parser.parse_args()
    if bool(args.run) != bool(args.database):
        parser.error("--run 与 --database 必须同时提供")
    result = saved_run(args.database, args.run) if args.run else asyncio.run(replay())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
