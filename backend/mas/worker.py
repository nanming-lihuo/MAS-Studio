"""Independent durable-queue worker with a lease heartbeat and bounded project concurrency."""

import asyncio
import signal
import os
import time
import json
from .config import DATA
from .store import Store, uid
from .engine import Runner
from .assistant import Assistant


async def main():
    store = Store()
    owner = uid()
    active = {}
    try:
        while not (DATA / "worker.stop").exists():
            (DATA / "worker-heartbeat.json").write_text(
                json.dumps({"pid": os.getpid(), "time": time.time()}), encoding="utf-8"
            )
            store.recover()
            for id, task in list(active.items()):
                record = store.get(id)
                if (
                    record["kind"] == "assistant_job"
                    and record["data"].get("cancel_requested")
                    and not task.done()
                ):
                    task.cancel()
                if not store.heartbeat(id, owner) and not task.done():
                    task.cancel()
                if task.done():
                    try:
                        task.result()
                    except (Exception, asyncio.CancelledError):
                        pass
                    store.finish(id, owner)
                    active.pop(id)
            # Reserve control-plane slots so users can consult the assistant during long development runs.
            for kind, limit in [("assistant_job", 2), ("run", 2)]:
                count = sum(store.get(id)["kind"] == kind for id in active)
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
        for task in active.values():
            task.cancel()
        await asyncio.gather(*active.values(), return_exceptions=True)
        for id in active:
            store.finish(id, owner)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
