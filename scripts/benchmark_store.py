"""Compare physical SQLite opens in an isolated fixed Worker polling replay."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from mas.store import Store


def replay(cycles, pool_size):
    with tempfile.TemporaryDirectory(prefix='mas-store-replay-') as directory:
        store = Store(Path(directory) / 'replay.sqlite3', pool_size=pool_size)
        try:
            ids = []
            for kind in ['assistant_job', 'assistant_job', 'run', 'run']:
                record = store.create(kind, {'status': 'running'})
                ids.append(record['id'])
                store.enqueue(record['id'])
                assert store.claim('fixture') == record['id']

            def tick():
                store.recover()
                states = store.poll_active(ids, 'fixture')
                assert len(states) == 4 and all(row['lease_owned'] for row in states.values())
                for kind in ['assistant_job', 'run']:
                    assert sum(row['kind'] == kind for row in states.values()) == 2
                    assert store.claim('fixture', kind=kind) is None

            tick()  # Measure the steady state, separately from setup and schema initialization.
            connect = sqlite3.connect
            opened = 0

            def tracked(*args, **kwargs):
                nonlocal opened
                opened += 1
                return connect(*args, **kwargs)

            started = time.perf_counter()
            with patch('sqlite3.connect', tracked):
                for _ in range(cycles):
                    tick()
            return {'pool_size': pool_size, 'cycles': cycles, 'physical_connections_opened': opened,
                    'elapsed_seconds': round(time.perf_counter() - started, 6)}
        finally:
            store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cycles', type=int, default=20)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.cycles <= 1000:
        parser.error('--cycles must be 1–1000')
    report = {'fixture': True, 'active_jobs': 4, 'provider_calls': 0,
              'scope': 'steady-state recovery, active polling and two empty queue claims; excludes setup and shutdown',
              'without_pool': replay(args.cycles, 0), 'with_pool': replay(args.cycles, 2)}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + '\n', encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
