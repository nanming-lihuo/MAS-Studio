import asyncio
import csv
import hashlib
from io import BytesIO
import json

import pytest
from aiohttp import web
from PIL import Image

from mas.config import DomainError
from mas.delivery import file_evidence
from mas.engine import Runner
from mas.resume import resume_run
from mas.store import Store
from test_core import FixtureRunner, build_runner


def test_png_delivery_requires_complete_decodable_image(tmp_path):
    target = tmp_path / 'chart.png'
    target.write_bytes(b'\x89PNG\r\n\x1a\n' + b'not an image')
    with pytest.raises(DomainError, match='完整解码'):
        file_evidence(tmp_path, 'chart.png')
    buffer = BytesIO()
    Image.new('RGB', (320, 200), 'blue').save(buffer, format='PNG')
    target.write_bytes(buffer.getvalue())
    info, content = file_evidence(tmp_path, 'chart.png')
    assert info['validation'] == {'format': 'PNG', 'width': 320, 'height': 200, 'decoded': True}
    assert info['download'] and content == buffer.getvalue()
    target.write_bytes(buffer.getvalue()[:-20])
    with pytest.raises(DomainError, match='完整解码'):
        file_evidence(tmp_path, 'chart.png')


def test_same_run_recovers_unknown_generation_and_archives_real_outputs(tmp_path):
    class DeliveryRunner(FixtureRunner):
        async def model(self, record, system, prompt, **options):
            if record["data"]["definition"]["kind"] == "implementation":
                return await Runner.model(self, record, system, prompt, **options)
            return await super().model(record, system, prompt)

    entry = """import csv
from pathlib import Path
from PIL import Image

output = Path('results')
output.mkdir(exist_ok=True)
table = output / 'trace.csv'
with table.open('w', newline='', encoding='utf-8') as stream:
    writer = csv.writer(stream)
    writer.writerow(['step', 'value'])
    for step in range(4):
        writer.writerow([step, step ** 2])
image = Image.new('RGB', (40, 20), 'white')
with table.open(encoding='utf-8') as stream:
    for row in csv.DictReader(stream):
        image.putpixel((5 + 10 * int(row['step']), 15 - int(row['value'])), (0, 0, 255))
image.save(output / 'chart.png')
(output / 'report.md').write_text('Four points for y = x^2, final value 9.\\n', encoding='utf-8')
"""
    paths = ["results/trace.csv", "results/chart.png", "results/report.md"]

    async def scenario():
        requests = 0

        async def generate(request):
            nonlocal requests
            await request.json()
            requests += 1
            if requests == 2:
                return web.Response(
                    text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
                    content_type="text/event-stream",
                )
            reply = (
                {"draft": {"action": "edit", "files": {
                    "service.py": "def add(a,b): return a+b\n", "run.py": entry,
                }}} if requests == 1 else
                {"use_checkpoint": True, "files": {}, "summary": "Saved experiment"}
            )
            return web.json_response({
                "choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 30},
            })

        app = web.Application()
        app.router.add_post("/{tail:.*}", generate)
        server = web.AppRunner(app)
        await server.setup()
        try:
            site = web.TCPSite(server, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            store = Store(tmp_path / "recover-delivery.sqlite3")
            runner = build_runner(store, tmp_path, DeliveryRunner)
            runner.providers.save("fixture", {
                "name": "fixture", "base_url": f"http://127.0.0.1:{port}",
                "protocol": "chat", "model": "fixture", "api_key": "fixture-secret",
                "enabled": True,
            })
            runner.project["data"].update(delivery_entry="run.py", delivery_mode="required",
                                          delivery_outputs=paths)
            runner.update(project_snapshot=runner.project["data"],
                          budget={**runner.data()["budget"], "max_calls": 3, "max_tokens": 300000})
            await runner.run_job()
            assert runner.data()["status"] == "waiting_provider", runner.data()
            assert requests == 2
            node = runner.latest()["implementation"]
            assert "run.py" in node["data"]["draft_checkpoint"]["paths"]
            calls = store.list("call", parent_id=runner.id)
            uncertain = next(call["data"] for call in calls if call["data"]["status"] == "failed")
            assert uncertain["error_category"] == "provider_outcome_unknown"
            assert uncertain["output"] == "partial"
            previous_tokens = runner.data()["tokens_charged"]

            store.finish(runner.id, "test-worker")
            reopened = Store(store.path)
            resume_run(reopened, reopened.get(runner.id), {}, "", [])
            assert reopened.claim("resumed-worker") == runner.id
            resumed = DeliveryRunner(reopened, runner.id, "resumed-worker")
            await resumed.run_job()
            result = resumed.data()
            assert result["status"] == "passed", result
            assert requests == result["calls_reserved"] == 3
            assert result["tokens_charged"] == previous_tokens + 30
            assert resumed.latest()["implementation"]["id"] == node["id"]
            assert resumed.latest()["implementation"]["data"]["session_id"] == node["data"]["session_id"]
            delivery = result["delivery_check"]
            assert delivery["passed"]
            artifacts = {}
            for output in delivery["outputs"]:
                content = (tmp_path / "project" / output["artifact"]).read_bytes()
                assert hashlib.sha256(content).hexdigest() == output["sha256"]
                artifacts[output["path"]] = content
            points = list(csv.DictReader(artifacts[paths[0]].decode().splitlines()))
            assert [(int(row["step"]), int(row["value"])) for row in points] == [(0, 0), (1, 1), (2, 4), (3, 9)]
            with Image.open(BytesIO(artifacts[paths[1]])) as chart:
                for row in points:
                    assert chart.getpixel((5 + 10 * int(row["step"]), 15 - int(row["value"]))) == (0, 0, 255)
            assert b"final value 9" in artifacts[paths[2]]
        finally:
            await server.cleanup()

    asyncio.run(scenario())
