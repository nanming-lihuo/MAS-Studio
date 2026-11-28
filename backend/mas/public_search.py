"""Bounded public reference lookup through a fixed service endpoint."""

import asyncio
import json
import os
import re
from urllib.parse import urlsplit

import aiohttp

from .security import digest, redact

ALLOW_ONCE = "仅允许本次检索"
DENY_ONCE = "拒绝本次检索"


def query_error(query, secrets):
    key = os.environ.get("MAS_TAVILY_API_KEY", "").strip()
    if not key:
        return "本机未配置公开搜索凭据，请向用户请求来源。"
    if (
        not isinstance(query, str)
        or not 1 <= len(query.strip()) <= 160
        or not re.fullmatch(r"[\w .,'’()\-]+", query.strip())
        or redact(query, [*secrets, key]) != query
    ):
        return "查询只能包含简短的公开术语，不能包含路径、链接、凭据或私密材料。"


async def search(query, secrets):
    if error := query_error(query, secrets):
        return {"error": error}
    key = os.environ.get("MAS_TAVILY_API_KEY", "").strip()
    query = query.strip()
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20)
        ) as session:
            async with session.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "query": query,
                    "search_depth": "basic",
                    "max_results": 4,
                    "include_answer": False,
                },
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    return {
                        "error": f"公开搜索服务未返回结果（HTTP {response.status}）"
                    }
                raw = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    raw.extend(chunk)
                    if len(raw) > 256_000:
                        return {"error": "公开搜索结果超出接收上限"}
                results = json.loads(raw).get("results", [])
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError):
        return {"error": "公开搜索暂不可用，请向用户请求来源。"}
    sources = []
    for item in results[:4] if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if (
            not isinstance(url, str)
            or len(url) > 2000
            or redact(url, [*secrets, key]) != url
        ):
            continue
        try:
            parts = urlsplit(url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username
                or parts.password
            ):
                continue
        except ValueError:
            continue
        sources.append(
            {
                "id": "source:" + digest(url)[:16],
                "url": url,
                "title": redact(
                    str(item.get("title") or parts.hostname), [*secrets, key]
                )[:180],
                "excerpt": redact(str(item.get("content") or ""), [*secrets, key])[
                    :1400
                ],
            }
        )
    return {
        "query": query,
        "sources": sources,
        "trust": "外部资料，仅供核实。采用影响验收的来源需由用户确认。",
    }
