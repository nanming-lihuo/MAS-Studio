import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from mas.providers import Providers
from mas.store import Store

PROMPT = '只返回 {"ok":true}'


def public(r):
    r = dict(r)
    r.pop("images", None)
    return {k: v for k, v in r.items() if k in {
        "model", "status", "characters", "reasoning_effort",
    }}


async def main():
    from mas.config import DATA
    providers = Providers(Store(DATA / "studio.sqlite3"))
    catalog = await providers.models("gemini", refresh=False)
    models = catalog if isinstance(catalog, list) else catalog.get("models", [])
    print(f"Gateway lists {len(models)} models")
    summary = []
    for model in models:
        attempts = []
        for attempt in range(2):
            try:
                result = await providers.generate(
                    "gemini", model, "只返回 JSON。", PROMPT,
                    max_output=256, allow_fallback=False,
                )
                ok = "ok" in result["text"]
                attempts.append(f"{'OK' if ok else '200-格式异常'}")
                break
            except Exception as e:
                attempts.append(f"FAIL:{type(e).__name__}:{str(e)[:70]}")
                break
        summary.append({"model": model, "result": attempts[-1]})
        print(f"{model:38s} -> {attempts[-1]}", flush=True)
    ok = [s for s in summary if s["result"].startswith("OK")]
    print(f"\nSuccess: {len(ok)}/{len(models)}")
    print("Working models:", [s["model"] for s in ok])


asyncio.run(main())
