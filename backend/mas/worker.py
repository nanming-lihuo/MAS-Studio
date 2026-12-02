"""Independent durable-queue worker with a lease heartbeat and bounded project concurrency."""

import asyncio
import os
import time
import json
from .config import DATA
from .store import Store, uid
from .engine import Runner
from .assistant import Assistant


def poll_active_tasks(store, active, owner):
    states = store.poll_active(active, owner)
    for id, task in list(active.items()):
        state = states.get(id)
        if (not state or not state['lease_owned']
                or state['kind'] == 'assistant_job' and state['cancel_requested']):
            if not task.done():
                task.cancel()
        if task.done():
            try:
                task.result()
            except (Exception, asyncio.CancelledError):
                pass
            store.finish(id, owner)
            active.pop(id)
    return states


async def main():
    store = Store(pool_size=2)
    owner = uid()
    active = {}
    try:
        while not (DATA / "worker.stop").exists():
            (DATA / "worker-heartbeat.json").write_text(
                json.dumps({"pid": os.getpid(), "time": time.time()}), encoding="utf-8"
            )
            store.recover()
            states = poll_active_tasks(store, active, owner)
            # Reserve control-plane slots so users can consult the assistant during long development runs.
            for kind, limit in [("assistant_job", 2), ("run", 2)]:
                count = sum(states.get(id, {}).get('kind') == kind for id in active)
                if count < limit:
                    id = store.claim(owner, kind=kind)
                    if id:
                        active[id] = asyncio.create_task(
                            Assistant(store, id).run()
                            if kind == "assistant_job"
                            else Runner(store, id, owner).run_job()
                        )
            await asyncio.sleep(0.5)
    finally:
        try:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
            for id in active:
                store.finish(id, owner)
        finally:
            store.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
