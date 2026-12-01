import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from mas.config import DATA
from mas.providers import Providers
from mas.security import reveal
from mas.store import Store

providers = Providers(Store(DATA / "studio.sqlite3"))
raw = providers.store.get("gemini", "provider")["data"]
base = raw["base_url"].rstrip("/")
key = reveal(raw["secret"])
endpoint = base + "/responses"

candidates = [
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash",
    "gemini-3.8-flash-high",
    "gemini-3.8-flash-low",
    "gemini-3.8-flash-tiered",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-image",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-pro",
    "gemini-1.5-pro",
]


def probe(model):
    body = {
        "model": model,
        "instructions": "只返回 JSON。",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": '只返回 {"ok":true}'}
                                               ]}],
        "stream": False,
        "store": False,
        "max_output_tokens": 256,
    }
    request = urllib.request.Request(
        endpoint, data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8", errors="replace")
            return response.status, payload[:160]
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        return error.code, detail[:160]


for model in candidates:
    status, detail = probe(model)
    print(f"{model:32s} -> {status} {detail[:120]}", flush=True)
