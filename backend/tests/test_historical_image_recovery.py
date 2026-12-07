"""Cross-worker replay of authorised historical PNG evidence.

The real v2 weather report run stopped with "会话图像证据已缺失，无法沿用" because
the session stored `historical-output:results/...png:page:1` while the recovery
branch only rebuilt `doc:` / `reply:` PDF pages. These cases cover the real
scenario: read the authorised PNG, lose the process image cache, rebuild the
Runner, and continue the same node session.
"""

import asyncio
import base64
import json

import pytest
from PIL import Image

from mas import delivery_references, pdf_pages
from mas.config import DomainError
from mas.engine import Runner
from mas.node_session import NodeSession
from mas.providers import Providers, image_context
from mas.resources import VISUAL_SKILL_REF
from mas.security import digest
from mas.store import Store
from test_core import build_runner

REF = "historical-output:results/radar_comparison.png"
PAGE_REF = REF + ":page:1"


def _register(monkeypatch, path, authorized):
    """Register the historical PNG the way delivery_references.add_to_resources does."""

    def add_to_resources(store, target, resources):
        if not authorized["value"]:
            return
        resources.visual_sources[REF] = path
        resources.add(REF, "radar_comparison.png", lambda: "radar chart", visual_pages=True)
        resources.add(VISUAL_SKILL_REF, "文档原页核查", lambda: "核对原页图表")

    monkeypatch.setattr(delivery_references, "add_to_resources", add_to_resources)


def _prepare(tmp_path, monkeypatch):
    path = tmp_path / "radar_comparison.png"
    Image.new("RGB", (48, 32), "blue").save(path)
    original = path.read_bytes()
    authorized = {"value": True}
    _register(monkeypatch, path, authorized)

    store = Store(tmp_path / "db.sqlite3")
    runner = build_runner(store, tmp_path, Runner)
    record = runner.new_node(runner.data()["graph"]["nodes"][0])
    captured = []
    calls = []

    async def generate(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return {
                "text": json.dumps(
                    {"view_document": {"ref": REF, "page": 1, "purpose": "verify"}}
                ),
                "call_id": "first",
            }
        if len(calls) == 2:
            captured.extend(image_context.get())
            raise asyncio.CancelledError  # lose the in-process page image cache
        assert image_context.get()[0]["data"] == captured[0]["data"]
        return {"text": '{"summary":"Image restored"}', "call_id": f"resumed-{len(calls)}"}

    monkeypatch.setattr(
        Providers, "generate", lambda self, *args, **kwargs: generate(*args, **kwargs)
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runner.model(record, "fixture", "Read image"))
    assert captured, "first worker never received the rendered historical PNG"
    resumed = Runner(Store(store.path), runner.id, "new-worker")
    return store, resumed, record, path, original, authorized, captured


def test_historical_output_png_replays_in_new_worker(tmp_path, monkeypatch):
    store, resumed, record, path, _, _, captured = _prepare(tmp_path, monkeypatch)

    result = asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))

    assert result["summary"] == "Image restored"
    assert captured[0]["id"] == PAGE_REF
    assert captured[0]["mime"] == "image/png"
    assert digest(base64.b64decode(captured[0]["data"])) == digest(
        pdf_pages.open_page(path, 1)
    )
    # The session keeps only a versioned reference, never the image bytes.
    session = NodeSession(store, store.get(record["id"]))
    assert captured[0]["data"][:80] not in json.dumps(session.messages())


def test_historical_output_png_rejects_changed_source(tmp_path, monkeypatch):
    store, resumed, record, path, original, _, _ = _prepare(tmp_path, monkeypatch)
    path.write_bytes(original + b"\n% source revision changed")

    with pytest.raises(DomainError, match="原件版本已变化"):
        asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))


def test_historical_output_png_rejects_unauthorized_reference(tmp_path, monkeypatch):
    store, resumed, record, _, _, authorized, _ = _prepare(tmp_path, monkeypatch)
    authorized["value"] = False

    with pytest.raises(DomainError, match="引用未授权"):
        asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))


def test_historical_output_png_rejects_changed_render(tmp_path, monkeypatch):
    store, resumed, record, _, _, _, _ = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(
        pdf_pages, "open_page", lambda path, number=None: b"different render"
    )

    with pytest.raises(DomainError, match="会话原页证据已变化"):
        asyncio.run(resumed.model(store.get(record["id"]), "fixture", "Read image"))
