"""Server-side provider registry and protocol-correct visible streaming adapters."""

import asyncio
import html
import json
import math
import re
import time
from contextvars import ContextVar
from urllib.parse import urlparse

import aiohttp
from .config import CallTokenBudgetExceeded, DomainError
from .security import protect, reveal, redact
from .store import budget_loop, now
from .model_options import validate_effort, request_parameters
from .generation_guard import repeated_closing_tail

operation_context = ContextVar("mas_assistant_operation", default=None)
image_context = ContextVar("mas_assistant_images", default=None)


class ProviderFailure(DomainError):
    pass


class OutputLimitReached(ProviderFailure):
    """The provider explicitly reported reaching its output limit."""


class ProviderOutcomeUnknown(ProviderFailure):
    category = "provider_outcome_unknown"


# aiohttp 3.9–3.10 raise a bare asyncio.TimeoutError for the connect phase;
# 3.11+ raise ConnectionTimeoutError, a ServerTimeoutError subclass. Resolve it
# once so an older dependency still separates "never connected" from "read
# stalled mid-stream" (the latter may already be billed).
_CONNECT_TIMEOUT = getattr(aiohttp, "ConnectionTimeoutError", None)


class RepeatedOutput(ProviderFailure):
    category = "output_repetition"


def unsupported_reasoning_error(raw, protocol):
    """Recognize only an explicit rejection of the sent reasoning field."""
    try:
        value = json.loads(raw)
        detail = value.get("error", value) if isinstance(value, dict) else value
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("detail") or ""
        message = str(detail).casefold()
    except (ValueError, TypeError):
        message = raw.casefold()
    fields = {
        "chat": ("reasoning_effort",),
        "responses": ("reasoning.effort", "reasoning"),
        "gemini": ("thinkingconfig", "thinkinglevel", "thinkingbudget"),
        "anthropic": ("thinking", "budget_tokens"),
    }.get(protocol, ())
    rejection = ("unsupported", "not supported", "unknown", "unrecognized",
                 "unrecognised", "not allowed", "不支持", "未知参数", "不识别")
    return any(field in message for field in fields) and any(term in message for term in rejection)


def public(record):
    result = {**record, "data": dict(record["data"])}
    secret = result["data"].pop("secret", "")
    result["data"]["has_key"] = bool(secret)
    result["data"]["key_mask"] = "•••••••• 已保存" if secret else "未配置"
    return result


def supported_models_for_protocol(protocol, base_url, models):
    if protocol == "anthropic" and urlparse(base_url).hostname == "api-maas.teleai.com.cn":
        supported = ("Xing4.0-29B-A4B", "TeleChat3-438B-A24B", "Xing4.1-Preview")
        available = {name.casefold() for name in models}
        return [name for name in supported if name.casefold() in available]
    return models


def anthropic_auto_output(provider, window, estimated_input):
    """Messages requires a positive max_tokens even in automatic mode.

    TeleAI's recommended output allocations are model-specific, not hard limits:
    https://www.teleai.com.cn/doc/FD63Q0sSZRzcyCPAYA4Y/7CiYfvFWBGOlRC9M3eti
    For other gateways use the existing 32K automatic reservation policy.
    """
    target = 32768
    if urlparse(provider["base_url"]).hostname == "api-maas.teleai.com.cn":
        target = {
            "xing4.1-preview": 128000,
            "xing4.0-29b-a4b": 64000,
            "telechat3-438b-a24b": 64000,
        }.get(provider["model"].casefold(), target)
    available = window - estimated_input - 256
    if available < 512:
        raise DomainError("上下文不足以预留自动输出，未发送请求；请压缩输入或增大上下文窗口", 409)
    return min(target, available)


def native_response_format(contract, provider, endpoint):
    """Use native structured output only for a verified route and contract."""
    chat = (provider.get("protocol") == "chat"
            and provider.get("model") in {"Xing4.1-Preview", "TeleChat3-438B-A24B"}
            and endpoint == "https://api-maas.teleai.com.cn/v1/chat/completions")
    responses = (provider.get("protocol") == "responses"
                 and provider.get("model") == "gpt-6.2-sol"
                 and endpoint == "https://api.sharesai.xyz/v1/responses")
    if contract not in {"expert_summary", "node_json_object"} or not (chat or responses):
        return None
    if contract == "node_json_object":
        return {"type": "json_object"}
    schema = {
        "name": "expert_summary", "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "todos": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                            },
                        },
                        "required": ["content", "status"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["summary", "todos"],
            "additionalProperties": False,
        },
    }
    if responses:
        return {"type": "json_schema", **schema}
    return {"type": "json_schema", "json_schema": schema}


def check_native_response(contract, text):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate keys")
        return value
    def invalid_constant(_):
        raise ValueError("invalid JSON constant")

    try:
        value = json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (TypeError, ValueError, RecursionError) as error:
        raise ModelOutputError("Native schema response is not a JSON object") from error
    if not isinstance(value, dict):
        raise ModelOutputError("Native schema response is not a JSON object")
    if contract == "node_json_object":
        return
    summary = value.get("summary")
    todos = value.get("todos")
    if (not isinstance(value, dict) or set(value) - {"summary", "todos"}
            or not isinstance(summary, str) or not summary.strip() or len(summary) > 2000
            or (todos is not None and (
                not isinstance(todos, list) or len(todos) > 50
                or any(
                    not isinstance(item, dict)
                    or set(item) != {"content", "status"}
                    or not isinstance(item["content"], str)
                    or item["status"] not in {"pending", "in_progress", "completed"}
                    for item in todos
                )
            ))):
        raise ModelOutputError("Native schema response does not match expert_summary")


class Providers:
    def __init__(self, store):
        self.store = store

    def initialize(self):
        if self.store.list("provider"):
            return
        self.store.create(
            "provider",
            {
                "name": "Gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "protocol": "gemini",
                "model": "",
                "secret": "",
                "enabled": False,
                "stream": True,
            },
            id="gemini",
        )
        self.store.create("settings", {"default_provider": "gemini"}, id="settings")

    def save(self, id, data, version=None):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,40}", id):
            raise DomainError("供应商标识不合法")
        base_url = data.get("base_url", "")
        if not isinstance(base_url, str) or base_url.count("://") != 1:
            raise DomainError("请填写正确服务地址，不要重复 http:// 或 https://")
        parsed = urlparse(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
        ):
            raise DomainError("需要不含凭证和查询参数的 HTTP(S) 服务地址")
        if parsed.scheme == "http" and parsed.hostname not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise DomainError("远程 API 必须使用 HTTPS，本机网关可使用 HTTP")
        if data.get("protocol") not in {"chat", "responses", "gemini", "anthropic"}:
            raise DomainError("协议不受支持")
        old = None
        try:
            old = self.store.get(id, "provider")
        except DomainError:
            pass
        if old and old["data"].get("deleted"):
            raise DomainError("该供应商已删除，请新建其他配置标识", 409)
        allowed = {
            k: data[k]
            for k in (
                "name",
                "base_url",
                "protocol",
                "model",
                "fallback_id",
                "fallback_model",
                "enabled",
                "stream",
                "reasoning_effort",
                "context_input_tokens",
            )
            if k in data
        }
        context_limit = data.get("context_input_tokens")
        if context_limit not in (None, "") and (
            type(context_limit) is not int or not 4096 <= context_limit <= 2_000_000
        ):
            raise DomainError("上下文输入预算须为 4096–2000000 Token")
        allowed["context_input_tokens"] = context_limit or None
        allowed["base_url"] = allowed["base_url"].rstrip("/")
        allowed["reasoning_effort"] = validate_effort(
            data.get("reasoning_effort") or "auto"
        )
        if allowed.get("model"):
            request_parameters(
                allowed["protocol"], allowed["model"], allowed["reasoning_effort"]
            )
        if (
            old
            and old["data"].get("base_url") == allowed["base_url"]
            and old["data"].get("protocol") == allowed["protocol"]
            and not data.get("api_key")
        ):
            for field in ("model_catalog", "models_fetched_at"):
                if field in old["data"]:
                    allowed[field] = old["data"][field]
        key = data.get("api_key", "")
        allowed["secret"] = (
            protect(key) if key else (old["data"].get("secret", "") if old else "")
        )
        if data.get("clear_key"):
            allowed["secret"] = ""
        record = (
            self.store.update(
                id, allowed, version if version is not None else old["version"]
            )
            if old
            else self.store.create("provider", allowed, id=id)
        )
        return public(record)

    def default(self):
        return self.store.get("settings")["data"].get("default_provider", "")

    def secrets(self):
        result = []
        for r in self.store.list("provider"):
            try:
                result.append(reveal(r["data"].get("secret", "")))
            except Exception:
                pass
        try:
            result.append(
                reveal(self.store.get("database_settings")["data"].get("secret", ""))
            )
        except Exception:
            pass
        return result

    @staticmethod
    def endpoint(p, operation="generate"):
        base = p["base_url"].rstrip("/")
        if p["protocol"] == "gemini":
            return (
                base + "/models"
                if operation == "models"
                else base + "/models/" + p["model"] + ":streamGenerateContent?alt=sse"
            )
        base = re.sub(r"/(?:chat/completions|responses|messages)$", "", base)
        if not base.endswith("/v1"):
            base += "/v1"
        return base + (
            "/models"
            if operation == "models"
            else "/responses" if p["protocol"] == "responses"
            else "/messages" if p["protocol"] == "anthropic" else "/chat/completions"
        )

    async def models(self, id, refresh=True):
        p = self.store.get(id, "provider")["data"]
        if p.get("deleted"):
            raise DomainError("供应商已删除，请重新选择", 404)
        if not refresh and p.get("model_catalog"):
            return p["model_catalog"]
        key = reveal(p.get("secret", ""))
        if not key:
            raise DomainError("请先保存 API 密钥")
        headers = (
            {"x-goog-api-key": key}
            if p["protocol"] == "gemini"
            else {"x-api-key": key, "anthropic-version": "2023-06-01"}
            if p["protocol"] == "anthropic"
            else {"Authorization": "Bearer " + key}
        )
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30)
            ) as client:
                async with client.get(
                    self.endpoint(p, "models"), headers=headers
                ) as response:
                    if response.status != 200:
                        raise ProviderFailure(
                            f"模型列表请求返回 HTTP {response.status}", 502
                        )
                    payload = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise ProviderFailure("模型列表连接失败或超时", 502) from None
        items = payload.get("data", payload.get("models", []))
        models = sorted(
            set(
                i.get("id", i.get("name", "")).removeprefix("models/")
                for i in items
                if isinstance(i, dict)
                and isinstance(i.get("id", i.get("name")), str)
                and i.get("id", i.get("name"))
            )
        )
        models = supported_models_for_protocol(p["protocol"], p["base_url"], models)
        self.store.patch(id, {"model_catalog": models, "models_fetched_at": now()})
        return models

    async def generate(
        self,
        provider_id,
        model,
        system,
        prompt,
        project_id=None,
        run_id=None,
        node_id=None,
        max_output=8192,
        reasoning_effort=None,
        *,
        history=None,
        allow_fallback=True,
        structured_contract=None,
    ):
        """Generate with optional normalized turns preceding the current user prompt."""
        visited = set()
        last_error = None
        while provider_id and provider_id not in visited and len(visited) < 3:
            visited.add(provider_id)
            p = dict(self.store.get(provider_id, "provider")["data"])
            p["reasoning_effort"] = (
                reasoning_effort or p.get("reasoning_effort") or "auto"
            )
            if not p.get("enabled", True) or not p.get("secret"):
                last_error = ProviderFailure("供应商未启用或未配置密钥", 502)
            else:
                p["model"] = model or p.get("model", "")
                if not p["model"]:
                    raise ProviderFailure("请先选择模型", 422)
                endpoint = self.endpoint(p)
                teleai = (
                    p["model"] in {"Xing4.1-Preview", "TeleChat3-438B-A24B"}
                    and (p["protocol"], endpoint) in {
                        ("anthropic", "https://api-maas.teleai.com.cn/v1/messages"),
                        ("chat", "https://api-maas.teleai.com.cn/v1/chat/completions"),
                    }
                )
                contract = structured_contract
                if teleai and contract in {"expert_summary", "node_json_object"}:
                    pure_text = (
                        isinstance(system, str) and isinstance(prompt, str) and not image_context.get()
                        and all(isinstance(turn, dict) and isinstance(turn.get("content"), str)
                                and not turn.get("images") for turn in (history or []))
                    )
                    automatic = max_output is None or (
                        type(max_output) is int and max_output == 0
                    )
                    capped = type(max_output) is int and max_output > 0
                    if (pure_text and (capped or automatic)
                            and p["reasoning_effort"] in {"auto", "low", "medium", "high"}):
                        # Chat has no equivalent for explicit Anthropic effort budgets.
                        # Use provider default only on this text route, and preserve
                        # what was requested in the call audit. Automatic output keeps
                        # the native JSON contract by sizing a concrete cap in _call.
                        p["_requested_reasoning_effort"] = p["reasoning_effort"]
                        p["reasoning_effort"] = "auto"
                        p["protocol"] = "chat"
                        if automatic:
                            p["_automatic_output"] = True
                    else:
                        contract = None
                native_format = native_response_format(contract, p, self.endpoint(p))
                if native_format:
                    p["_native_response_format"] = native_format
                for attempt in range(2):
                    try:
                        response = await self._call(
                            provider_id,
                            p,
                            system,
                            prompt,
                            project_id,
                            run_id,
                            node_id,
                            max_output,
                            history=history,
                        )
                        if native_format and structured_contract == "expert_summary":
                            check_native_response(structured_contract, response.get("text"))
                        # Action replies use the existing parser and guard, including
                        # recording noncompliant replies before the bounded correction.
                        return response
                    except ProviderFailure as e:
                        if native_format:
                            raise
                        if isinstance(e, ProviderOutcomeUnknown):
                            raise
                        last_error = e
                        if getattr(e, "connect_timeout", False) and attempt == 0:
                            # No request body reached the supplier, so retrying
                            # cannot double-charge. Wait briefly and resend.
                            await asyncio.sleep(2)
                            continue
                        if (attempt == 0 and p.get("reasoning_effort") != "auto"
                                and getattr(e, "category", None) == "unsupported_reasoning"):
                            if run_id:
                                self.store.event(run_id, "provider.reasoning_downgraded", {
                                    "provider": provider_id, "model": p["model"],
                                    "from": p["reasoning_effort"], "to": "auto",
                                    "failed_call_id": getattr(e, "call_id", None),
                                }, node_id)
                            p["reasoning_effort"] = "auto"
                            continue
                        if (
                            allow_fallback
                            and "输出达到上限" in e.message
                            and p.get("fallback_model")
                            and p["model"] != p["fallback_model"]
                        ):
                            p["model"] = p["fallback_model"]
                            continue
                        if (
                            any(
                                c in e.message
                                for c in ("429", "502", "503", "504", "超时", "连接")
                            )
                            and attempt == 0
                        ):
                            await asyncio.sleep(2)
                            continue
                        break
            if run_id:
                self.store.event(
                    run_id,
                    "provider.error",
                    {"provider": provider_id, "message": str(last_error)},
                    node_id,
                )
            provider_id = p.get("fallback_id") if allow_fallback else None
            model = None
        raise last_error or ProviderFailure("没有可用的模型配置", 502)

    async def _call(
        self,
        id,
        p,
        system,
        prompt,
        project_id,
        run_id,
        node_id,
        max_output,
        *,
        history=None,
    ):
        run_id = run_id or operation_context.get()
        turns = [
            *(history or []),
            {"role": "user", "content": prompt, "images": image_context.get() or []},
        ]
        images = [image for turn in turns for image in turn.get("images", [])]
        node = self.store.get(node_id, "node")["data"] if node_id else {}
        node_attempt = node.get("attempt", 0) if node_id else None
        key = reveal(p["secret"])
        protocol = p["protocol"]
        stream = p.get("stream", True)
        parameters = request_parameters(
            protocol, p["model"], p.get("reasoning_effort", "auto")
        )
        # UTF-8 bytes bound ordinary byte-level tokenization more conservatively than chars/3,
        # especially for Chinese requirements. Actual supplier usage replaces the reservation.
        input_reservation = (
            len(system.encode("utf-8"))
            + sum(len(turn["content"].encode("utf-8")) for turn in turns)
            + 128
            + 16000 * len(images)
        )
        requested_output = max_output
        if not max_output and (protocol == "anthropic" or p.get("_automatic_output")):
            from .compaction import request_tokens

            run = self.store.get(run_id)["data"] if run_id else {}
            binding = run.get("runtime_model_override") or node.get("definition") or {}
            window = (binding.get("context_input_tokens") or run.get("context_input_tokens")
                      or p.get("context_input_tokens") or 16000)
            if binding.get("provider_id") not in (None, id) and p.get("context_input_tokens"):
                window = min(window, p["context_input_tokens"])
            max_output = anthropic_auto_output(
                p, window, request_tokens(system, history, prompt, turns[-1]["images"])
            )
            # Size the request first. reserve_call rechecks all limits atomically
            # if another node has reserved tokens in the meantime.
            remaining = run.get("budget", {}).get("max_tokens")
            if remaining is not None:
                max_output = min(max_output, remaining - run.get("tokens_charged", 0) - input_reservation)
            if node_id and run_id and run.get("graph", {}).get("loops"):
                with self.store.connect() as db:
                    loop = budget_loop(db, run, run_id, node_id)
                if loop and loop.get("max_tokens") is not None:
                    charged = run.get("loop_tokens", {}).get(loop["id"], 0)
                    loop_remaining = loop["max_tokens"] - charged - input_reservation
                    if loop_remaining < 512:
                        from .loops import LoopBudgetExceeded
                        raise LoopBudgetExceeded("循环 " + loop["id"] + " 的 token 预算不足以预留本次自动输出")
                    max_output = min(max_output, loop_remaining)
            if max_output < 512:
                raise CallTokenBudgetExceeded("剩余 token 预算不足以预留本次输入及自动输出")
        if protocol == "anthropic" and parameters.get("thinking", {}).get("budget_tokens", 0) > max_output:
            raise DomainError("Anthropic 思考预算须不大于本次输出 Token 上限")
        reservation = input_reservation + (max_output or 32768)
        if run_id:
            self.store.reserve_call(run_id, reservation, node_id=node_id)
        secrets = self.secrets()
        system = redact(system, secrets)
        # Keep binary payloads only in the request, never in persisted messages.
        turns = [
            {**turn, "content": redact(turn["content"], secrets)} for turn in turns
        ]
        messages = [{"role": "system", "content": system}] + [
            {
                "role": turn["role"],
                "content": turn["content"],
                **(
                    {
                        "images": [
                            {
                                "id": redact(i["id"], secrets),
                                "mime": redact(i["mime"], secrets),
                            }
                            for i in turn["images"]
                        ]
                    }
                    if turn.get("images")
                    else {}
                ),
            }
            for turn in turns
        ]
        call = self.store.create(
            "call",
            {
                "provider_id": id,
                "model": p["model"],
                "protocol": protocol,
                "messages": messages,
                "status": "running",
                "stream_requested": stream,
                **({"native_output_mode": p["_native_response_format"]["type"]}
                   if p.get("_native_response_format") else {}),
                "response_chunks": 0,
                "output": "",
                "usage": {},
                "usage_known": False,
                "reservation_tokens": reservation,
                "started_at": now(),
                "node_id": node_id,
                "node_attempt": node_attempt,
                "reasoning_effort": p.get("reasoning_effort", "auto"),
                **({"reasoning_effort_requested": p["_requested_reasoning_effort"],
                    "reasoning_effort_effective": "provider_default"}
                   if "_requested_reasoning_effort" in p else {}),
                "request_parameters": parameters,
                "output_token_limit": max_output,
                "requested_output_token_limit": requested_output,
                "image_attachments": [
                    {"id": redact(i["id"], secrets), "mime": redact(i["mime"], secrets)}
                    for i in images
                ],
            },
            project_id=project_id,
            parent_id=run_id or project_id,
        )
        call_id = call["id"]
        started = time.monotonic()
        text = ""
        usage = {}
        finished = False
        anthropic_stop_reason = None
        last_flush = 0
        response_chunks = 0
        reported_chunks = 0
        response_streaming = False
        first_response_at = None
        if run_id:
            self.store.event(
                run_id,
                "call.started",
                {"call_id": call_id, "provider_id": id, "model": p["model"],
                 "output_token_limit": max_output, "requested_output_token_limit": requested_output,
                 "reservation_tokens": reservation},
                node_id,
            )
        if protocol == "responses":
            body = {
                "model": p["model"],
                "instructions": system,
                "input": [
                    {
                        "role": turn["role"],
                        "content": (
                            turn["content"]
                            if turn["role"] == "assistant" and not turn.get("images")
                            else [
                                {
                                    "type": (
                                        "output_text"
                                        if turn["role"] == "assistant"
                                        else "input_text"
                                    ),
                                    "text": turn["content"],
                                }
                            ]
                            + [
                                {
                                    "type": "input_image",
                                    "image_url": "data:"
                                    + i["mime"]
                                    + ";base64,"
                                    + i["data"],
                                }
                                for i in turn.get("images", [])
                            ]
                        ),
                    }
                    for turn in turns
                ],
                "stream": stream,
                "store": False,
            }
            if max_output:
                body["max_output_tokens"] = max_output
        elif protocol == "anthropic":
            body = {
                "model": p["model"],
                "system": system,
                "messages": [
                    {"role": turn["role"], "content": (
                        [{"type": "text", "text": turn["content"]}]
                        + [{"type": "image", "source": {
                            "type": "base64", "media_type": i["mime"], "data": i["data"],
                        }} for i in turn.get("images", [])]
                        if turn.get("images") else turn["content"]
                    )}
                    for turn in turns
                ],
                "max_tokens": max_output,
                "stream": stream,
            }
        elif protocol == "gemini":
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [
                    {
                        "role": "model" if turn["role"] == "assistant" else "user",
                        "parts": [{"text": turn["content"]}]
                        + [
                            {"inlineData": {"mimeType": i["mime"], "data": i["data"]}}
                            for i in turn.get("images", [])
                        ],
                    }
                    for turn in turns
                ],
                "generationConfig": {"maxOutputTokens": max_output} if max_output else {},
            }
            stream = True
            self.store.patch(call_id, {"stream_requested": True})
        else:
            body = {
                "model": p["model"],
                "messages": [{"role": "system", "content": system}]
                + [
                    {
                        "role": turn["role"],
                        "content": (
                            [{"type": "text", "text": turn["content"]}]
                            + [
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": "data:"
                                        + i["mime"]
                                        + ";base64,"
                                        + i["data"]
                                    },
                                }
                                for i in turn["images"]
                            ]
                            if turn.get("images")
                            else turn["content"]
                        ),
                    }
                    for turn in turns
                ],
                "stream": stream,
            }
            if max_output:
                body["max_tokens"] = max_output
            if stream:
                body["stream_options"] = {"include_usage": True}
        if protocol == "gemini":
            body["generationConfig"].update(parameters)
        else:
            body.update(parameters)
        if native_format := p.get("_native_response_format"):
            if protocol == "responses":
                body["text"] = {"format": native_format}
            else:
                body["response_format"] = native_format
                if max_output:
                    body.pop("max_tokens", None)
                    body["max_completion_tokens"] = max_output
        headers = (
            {"x-goog-api-key": key}
            if protocol == "gemini"
            else {"x-api-key": key, "anthropic-version": "2023-06-01"}
            if protocol == "anthropic"
            else {"Authorization": "Bearer " + key}
        )

        def flush(force=False):
            nonlocal last_flush, reported_chunks
            changed = response_chunks != reported_chunks
            if force:
                # Keep the existing completed-call audit record, not a live raw preview.
                self.store.patch(call_id, {"output": redact(text, self.secrets()),
                                           "characters": len(text)})
            if changed and (force or time.monotonic() - last_flush > 0.4):
                self.store.patch(call_id, {"response_chunks": response_chunks, "first_response_at": first_response_at})
                if run_id:
                    self.store.event(run_id, "call.delta", {
                        "call_id": call_id, "response_chunks": response_chunks,
                        "first_response_at": first_response_at,
                    }, node_id)
                reported_chunks = response_chunks
                last_flush = time.monotonic()

        def limit_message():
            # Reasoning tokens count against the same output cap on thinking
            # models. Without this hint an empty answer looks like a provider
            # bug, when the run simply spent its whole budget on reasoning.
            if not max_output:
                return "模型报告达到供应商的输出上限（平台未指定单次上限）"
            if not text:
                return (
                    f"模型报告达到输出上限（请求上限 {max_output:,} Token），"
                    "且没有任何可见输出：推理模型的思考内容也计入该上限，"
                    "可提高单次输出上限或降低思考强度后重试"
                )
            return f"模型报告达到输出上限（请求上限 {max_output:,} Token）"

        def consume(value):
            nonlocal text, usage, finished, anthropic_stop_reason, response_chunks, first_response_at
            # Count received response frames only; they may contain metadata rather than text.
            if isinstance(value, dict) and first_response_at is None:
                first_response_at = now()
                if not response_streaming:
                    self.store.patch(call_id, {"first_response_at": first_response_at})
            if response_streaming and isinstance(value, dict):
                response_chunks += 1
            if protocol == "responses":
                kind = value.get("type", "")
                response = value.get("response") or value
                status = response.get("status")
                if kind == "response.output_text.delta":
                    text += value.get("delta", "")
                if kind == "response.incomplete" or status == "incomplete":
                    reason = (response.get("incomplete_details") or {}).get("reason")
                    if reason == "max_output_tokens":
                        raise OutputLimitReached(limit_message(), 502)
                    if reason == "content_filter":
                        raise ProviderFailure("模型服务因内容过滤停止生成", 502)
                    raise ProviderFailure("模型服务将响应标记为未完成，原因未识别", 502)
                if kind in {"response.failed", "error"} or status == "failed":
                    error = response.get("error") or {}
                    code = error.get("code") if isinstance(error, dict) else None
                    messages = {
                        "rate_limit_exceeded": "模型服务触发限流",
                        "insufficient_quota": "模型服务报告供应商额度不足",
                        "context_length_exceeded": "模型服务报告上下文超出实际支持范围",
                        "server_error": "模型服务报告内部错误",
                    }
                    raise ProviderFailure(
                        messages.get(code, "模型服务报告请求失败，原因未识别")
                        if isinstance(code, str)
                        else "模型服务报告请求失败，原因未识别",
                        502,
                    )
                if kind == "response.completed" or (not kind and "output" in value):
                    if not text:
                        text = "".join(
                            part.get("text", "")
                            for item in response.get("output", [])
                            if item.get("type") == "message"
                            for part in item.get("content", [])
                            if part.get("type") == "output_text"
                        )
                    usage = response.get("usage", {})
                    finished = response.get("status", "completed") == "completed"
            elif protocol == "anthropic":
                kind = value.get("type", "")
                if kind == "error":
                    raise ProviderFailure("模型服务流式返回错误，已保留部分输出", 502)
                if kind == "message_start":
                    usage = (value.get("message") or {}).get("usage") or usage
                elif kind == "content_block_start":
                    block = value.get("content_block") or {}
                    if block.get("type") == "text":
                        text += block.get("text", "")
                elif kind == "content_block_delta":
                    delta = value.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        text += delta.get("text", "")
                elif kind == "message_delta":
                    usage = {**usage, **(value.get("usage") or {})}
                    anthropic_stop_reason = (value.get("delta") or {}).get("stop_reason")
                    if anthropic_stop_reason == "max_tokens":
                        raise OutputLimitReached(limit_message(), 502)
                    if anthropic_stop_reason == "tool_use":
                        raise ProviderFailure("模型返回原生工具调用，当前平台请求未声明该工具", 502)
                elif kind == "message_stop":
                    finished = anthropic_stop_reason == "end_turn"
                elif kind == "message":
                    text += "".join(block.get("text", "") for block in value.get("content", [])
                                    if block.get("type") == "text")
                    usage = value.get("usage") or usage
                    anthropic_stop_reason = value.get("stop_reason")
                    if anthropic_stop_reason == "max_tokens":
                        raise OutputLimitReached(limit_message(), 502)
                    if anthropic_stop_reason == "tool_use":
                        raise ProviderFailure("模型返回原生工具调用，当前平台请求未声明该工具", 502)
                    finished = anthropic_stop_reason == "end_turn"
            elif protocol == "gemini":
                for candidate in value.get("candidates", []):
                    text += "".join(
                        part.get("text", "")
                        for part in candidate.get("content", {}).get("parts", [])
                        if not part.get("thought")
                    )
                    if candidate.get("finishReason") == "MAX_TOKENS":
                        raise OutputLimitReached(limit_message(), 502)
                    if candidate.get("finishReason"):
                        finished = True
                usage = value.get("usageMetadata", usage)
            else:
                usage = value.get("usage") or usage
                for choice in value.get("choices", []):
                    content = (choice.get("delta") or choice.get("message") or {}).get(
                        "content"
                    )
                    if isinstance(content, str):
                        text += content
                    if choice.get("finish_reason") == "length":
                        raise OutputLimitReached(limit_message(), 502)
                    if choice.get("finish_reason"):
                        finished = True
            if len(text) > 1_500_000:
                raise ProviderFailure("单次输出超出平台处理规模", 502)
            if repeated_closing_tail(text):
                error = RepeatedOutput("模型输出陷入闭合字符重复生成，已停止接收并保留原文；没有执行这次工具请求", 502)
                error.call_id = call_id
                raise error
            flush()

        total_timeout = 900 if stream else 240
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(
                    total=total_timeout, connect=20, sock_read=90
                )
            ) as client:
                async with client.post(
                    self.endpoint(p), headers=headers, json=body
                ) as response:
                    if response.status != 200:
                        if response.status == 400 and parameters:
                            detail = await response.content.read(2048)
                            if unsupported_reasoning_error(
                                detail.decode("utf-8", errors="replace"), protocol
                            ):
                                failure = ProviderFailure(
                                    "模型服务 HTTP 400：明确拒绝思考强度参数", 502
                                )
                                failure.category = "unsupported_reasoning"
                                failure.unbilled = True
                                raise failure
                        note = (
                            f"；所请求的思考强度为 {p.get('reasoning_effort')}，请检查模型/网关是否支持该参数"
                            if response.status == 400 and parameters
                            else ""
                        )
                        failure_type = ProviderOutcomeUnknown if response.status >= 500 else ProviderFailure
                        failure = failure_type(
                            f"模型服务 HTTP {response.status}" + note, 502
                        )
                        # A 4xx rejection happens before the supplier processes the
                        # request: no output and no billable usage can exist. Mark it
                        # so the reservation is released instead of being charged.
                        if response.status < 500:
                            failure.unbilled = True
                        raise failure
                    response_streaming = "text/event-stream" in response.headers.get("Content-Type", "")
                    if response_streaming != stream:
                        self.store.patch(call_id, {"stream_requested": response_streaming})
                        if run_id:
                            self.store.event(run_id, "call.delta", {"call_id": call_id,
                                             "response_chunks": response_chunks}, node_id)
                    if response_streaming:
                        event = []
                        event_name = ""
                        async for raw in response.content:
                            line = raw.decode("utf-8").rstrip("\r\n")
                            if line.startswith("event:"):
                                event_name = line[6:].strip()
                            elif line.startswith("data:"):
                                event.append(line[5:].lstrip())
                            elif not line and event:
                                payload = "\n".join(event)
                                event = []
                                if payload != "[DONE]":
                                    value = json.loads(payload)
                                    if (protocol == "anthropic" and isinstance(value, dict)
                                            and "type" not in value and event_name):
                                        value = {"type": event_name, **value}
                                    consume(value)
                                event_name = ""
                        if event and "\n".join(event) != "[DONE]":
                            value = json.loads("\n".join(event))
                            if (protocol == "anthropic" and isinstance(value, dict)
                                    and "type" not in value and event_name):
                                value = {"type": event_name, **value}
                            consume(value)
                    else:
                        consume(await response.json())
            if not finished:
                raise ProviderOutcomeUnknown("响应流中断，未收到完成事件，保留部分输出", 502)
            if not text.strip():
                raise ProviderFailure("模型未返回可见正文", 502)
            flush(True)
            from .telemetry import settled_tokens
            actual = settled_tokens(protocol, usage)
            self.store.patch(
                call_id,
                {
                    "status": "completed",
                    "usage": usage,
                    "usage_known": actual is not None,
                    "ended_at": now(),
                    "seconds": round(time.monotonic() - started, 2),
                },
            )
            if run_id:
                self.store.settle_tokens(
                    run_id,
                    reservation,
                    int(actual) if actual is not None else reservation,
                    node_id=node_id,
                )
                self.store.event(
                    run_id,
                    "call.completed",
                    {
                        "call_id": call_id,
                        "protocol": protocol,
                        "usage": usage,
                        "usage_known": actual is not None,
                        "reservation_tokens": reservation,
                    },
                    node_id,
                )
            return {
                "text": normalize_model_envelope(text),
                "call_id": call_id,
                "usage": usage,
                "model": p["model"],
                "provider_id": id,
            }
        except BaseException as e:
            flush(True)
            # A connect-phase timeout means the request body was never sent, so
            # the supplier cannot have processed or billed it. Treat it as a
            # known, unbilled failure (safe to retry) rather than an unknown
            # outcome, which would demand manual recovery and warn about a
            # possible double charge that cannot exist.
            connect_timeout = (
                _CONNECT_TIMEOUT is not None and isinstance(e, _CONNECT_TIMEOUT)
            )
            if isinstance(e, asyncio.CancelledError):
                message = "模型请求已中断"
            elif connect_timeout:
                message = "模型连接建立超时（上限 20 秒），请求未发出，未产生用量"
            elif isinstance(e, aiohttp.ServerTimeoutError):
                message = f"模型连接或读取超时（连接上限 20 秒，连续无数据上限 90 秒，已收到 {len(text)} 字符）"
            elif isinstance(e, asyncio.TimeoutError):
                message = (
                    f"模型请求达到 {total_timeout} 秒总上限（已收到 {len(text)} 字符）"
                )
            elif isinstance(e, DomainError):
                message = str(e)
            elif isinstance(
                e, (aiohttp.ContentTypeError, json.JSONDecodeError, UnicodeError)
            ):
                message = "模型响应无法按配置的协议解析，已保留收到的输出"
            elif isinstance(e, aiohttp.ClientError):
                message = f"模型连接异常中断（已收到 {len(text)} 字符）"
            else:
                message = "模型响应处理失败，已保留收到的输出"
            unknown = isinstance(e, ProviderOutcomeUnknown) or (
                isinstance(e, (asyncio.TimeoutError, aiohttp.ClientError, json.JSONDecodeError, UnicodeError))
                and not isinstance(e, aiohttp.ClientConnectorError)
                and not connect_timeout
            )
            if unknown:
                message = f"模型调用结果未知（调用 {call_id}），请先核对记录：{message}"
            # Only an explicitly rejected 4xx request, or a timeout before the
            # request body was sent, is known to be unbilled. Every other
            # failure keeps the conservative reservation, so an uncertain
            # outcome cannot silently overspend the run budget.
            unbilled = (
                (getattr(e, "unbilled", False) or connect_timeout)
                and not text.strip()
                and not usage
                and run_id is not None
                and not isinstance(e, asyncio.CancelledError)
            )
            patch = {
                "status": (
                    "interrupted"
                    if isinstance(e, asyncio.CancelledError)
                    else "failed"
                ),
                "error": message,
                "error_category": ProviderOutcomeUnknown.category if unknown else getattr(e, "category", None),
                "ended_at": now(),
                "seconds": round(time.monotonic() - started, 2),
                "usage_known": False,
            }
            if unbilled:
                patch["reservation_released"] = reservation
                # A supplier 4xx rejection, or a connect-phase timeout, processed
                # no output and reported no usage: the zero usage is known, not
                # unknown. Telemetry must not label such calls "用量未确认".
                patch["usage_known"] = True
                patch["usage"] = {}
            self.store.patch(call_id, patch)
            if run_id:
                # The live activity feed pairs call.started with a terminal
                # event to show duration and outcome. Without this record a
                # failed call would hang as "调用模型" forever in the feed.
                # A cancellation is not a failure: keep the terminal status so
                # the UI can say the request was interrupted.
                self.store.event(
                    run_id,
                    "call.failed",
                    {
                        "call_id": call_id,
                        "error": message,
                        "reservation_tokens": reservation,
                        "usage_known": unbilled,
                        "status": (
                            "interrupted"
                            if isinstance(e, asyncio.CancelledError)
                            else "failed"
                        ),
                    },
                    node_id,
                )
            if unbilled:
                self.store.settle_tokens(run_id, reservation, 0, node_id=node_id)
                self.store.event(
                    run_id,
                    "call.budget_released",
                    {
                        "call_id": call_id,
                        "released_tokens": reservation,
                        "reason": message,
                    },
                    node_id,
                )
            # Unknown provider usage retains the conservative reservation.
            if isinstance(e, asyncio.CancelledError):
                raise
            if unknown:
                failure = ProviderOutcomeUnknown(message, 502)
                failure.call_id = call_id
                raise failure from None
            failure = e if isinstance(e, ProviderFailure) else ProviderFailure(message, 502)
            failure.call_id = call_id
            if connect_timeout:
                # Lets generate() retry without matching on message text.
                failure.connect_timeout = True
            raise failure from None


class ModelOutputError(DomainError):
    pass


class InvalidJsonEscape(ModelOutputError):
    """A JSON string contains a backslash escape forbidden by JSON."""


def recover_chat_answer(text, start):
    """Recover prose when a complete action array identifies the end of the answer."""
    if not text.startswith('"', start):
        return None
    body_start = start + 1
    boundaries = list(
        re.finditer(r'(?<!\\)"\s*,\s*"actions"\s*:\s*', text[body_start:])
    )
    if len(boundaries) != 1:
        return None
    boundary = boundaries[0]
    try:
        tail = json.loads('{"actions":' + text[body_start + boundary.end() :])
        if set(tail) != {"actions"} or not isinstance(tail["actions"], list):
            return None
        body = text[body_start : body_start + boundary.start()]
        escaped = re.sub(
            r'\\.|"', lambda match: r'\"' if match[0] == '"' else match[0], body
        )
        return json.loads('"' + escaped + '"')
    except json.JSONDecodeError:
        return None


_XML_TOOL_CALL = re.compile(
    r"<\s*tool_call\s*>(.*?)<\s*/\s*tool_call\s*>", re.IGNORECASE | re.DOTALL
)
_XML_PARAM = re.compile(
    r"<\s*param_key\s*>(.*?)<\s*/\s*param_key\s*>\s*"
    r"<\s*param_value\s*>(.*?)<\s*/\s*param_value\s*>",
    re.IGNORECASE | re.DOTALL,
)
_XML_READONLY = {"read", "find", "search", "view_pdf", "web_search", "job_log"}


def _xml_value(raw):
    text = html.unescape(raw.strip())
    if text in {"true", "false"}:
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text.startswith(("{", "[")):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def xml_tool_request(text):
    """Translate a pure XML tool-call dialect into the platform's JSON request.

    Some gateways print ``<tool_call>read<param_key>ref</param_key>
    <param_value>…</param_value></tool_call>`` instead of JSON. Only read-only
    tools are converted, only when the whole response is such blocks; prose,
    write tools or malformed blocks stay untouched so strict parsing still
    fails closed. The untouched gateway output remains in the call record.
    """
    if not isinstance(text, str) or not re.match(
        r"\s*<\s*tool_call\b", text, re.IGNORECASE
    ):
        return None
    blocks = _XML_TOOL_CALL.findall(text)
    if not blocks or _XML_TOOL_CALL.sub("", text).strip():
        return None
    grouped = {}
    for block in blocks:
        block = block.strip()
        name = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", block)
        if not name:
            return None
        operation = name.group(1).lower()
        if operation not in _XML_READONLY:
            return None
        rest = block[name.end():]
        remaining = rest
        params = {}
        for match in _XML_PARAM.finditer(rest):
            key = match.group(1).strip()
            if not key or key in params:
                return None
            params[key] = _xml_value(match.group(2))
            remaining = remaining.replace(match.group(0), "", 1)
        if not params or remaining.strip():
            return None
        grouped.setdefault(operation, []).append(params)
    result = {}
    for operation, items in grouped.items():
        if operation == "read":
            if not all(
                isinstance(item.get("ref"), str) and item["ref"].strip()
                for item in items
            ):
                return None
            result["read"] = items
        else:
            if len(items) != 1:
                return None
            result[operation] = items[0]
    return json.dumps(result, ensure_ascii=False)


def normalize_model_envelope(text):
    """Drop provider reasoning wrappers that the platform never executes.

    Some Anthropic-compatible gateways put a <think>...</think> reasoning block
    or a lone, unclosed <tool_call> opener inside the text content itself. Only
    a complete reasoning block (or lone opener) followed by exactly one
    standalone JSON object is normalised; prose-wrapped, truncated or multiple
    payloads keep the original text so strict parsing still rejects them. The
    raw output remains in the call record for audit.

    A pure read-only XML tool-call dialect is translated to the equivalent
    JSON request before parsing; write operations are never translated.
    """
    if not isinstance(text, str):
        return text
    source = text.strip()
    translated = xml_tool_request(source)
    if translated is not None:
        return translated
    candidates = []
    if "</think>" in source:
        candidates.append(source.rsplit("</think>", 1)[1].strip())
    opener = re.match(r"<\s*tool_call\s*>", source, re.IGNORECASE)
    if opener:
        candidates.append(source[opener.end():].strip())
    for candidate in candidates:
        translated = xml_tool_request(candidate)
        if translated is not None:
            return translated
        try:
            value, end = json.JSONDecoder().raw_decode(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and end == len(candidate):
            return candidate
    return text


def strict_node_json_output(text, on_missing_edit_outer_brace=None, on_extra_closing_brace=None):
    """Accept exactly one unambiguous, complete node request envelope."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("non-finite JSON number")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    decoder = json.JSONDecoder(object_pairs_hook=unique_object,
                               parse_constant=invalid_constant, parse_float=finite_float)
    clean = text.strip()

    def decode_object(source, start=0):
        value, end = decoder.raw_decode(source, start)
        if not isinstance(value, dict):
            raise ValueError("not a JSON object")
        return value, end

    # Parsing first protects JSON strings containing fence or tool-tag literals.
    try:
        value, end = decode_object(clean)
    except (ValueError, RecursionError):
        value, end = None, 0
    if value is not None:
        suffix = clean[end:].strip()
        if not suffix:
            return value
        # Only known terminal fields are allowed; unknown fields could be
        # current or future tools. Validate the terminal marker as well.
        terminal_fields = {"status", "decision_request", "reason", "summary",
                           "files", "verdict", "issues", "requirements",
                           "required_unread", "handoff", "use_checkpoint",
                           "delete_files"}
        files = value.get("files")
        decision = value.get("decision_request")
        is_terminal = (
            (isinstance(files, dict) and all(
                isinstance(path, str) and isinstance(content, str)
                for path, content in files.items()))
            or (value.get("status") == "needs_input" and isinstance(decision, dict))
        )
        if (on_extra_closing_brace and suffix == "}" and is_terminal
                and not set(value) - terminal_fields
                and ("status" not in value or value["status"] in
                     ("needs_input", "completed", "blocked", "incomplete", "failed", "error"))
                and ("decision_request" not in value or
                     (value.get("status") == "needs_input" and isinstance(decision, dict)))
                and ("verdict" not in value or value["verdict"] in ("pass", "changes_requested"))):
            on_extra_closing_brace()
            return value
        # A model may close the terminal object one brace too early and then
        # append the remaining terminal fields. Repair only when removing that
        # single brace yields one standalone object of whitelisted fields; no
        # prose, tool request or duplicate payload can survive the check.
        if (on_extra_closing_brace and suffix.startswith(",")
                and suffix.rstrip().endswith("}") and end > 0
                and clean[end - 1] == "}"):
            merged = clean[: end - 1] + suffix
            try:
                repaired, repaired_end = decode_object(merged)
            except (ValueError, RecursionError):
                repaired, repaired_end = None, 0
            merge_fields = {"files", "summary", "status", "verdict", "issues", "reason"}
            if (repaired is not None and repaired_end == len(merged)
                    and not set(repaired) - merge_fields
                    and isinstance(repaired.get("files"), dict)
                    and all(isinstance(path, str) and isinstance(body, str)
                            for path, body in repaired["files"].items())):
                on_extra_closing_brace()
                return repaired

    if on_missing_edit_outer_brace and clean.endswith("}"):
        try:
            value, end = decode_object(clean + "}")
            draft = value.get("draft")
            replacements = draft.get("replace") if isinstance(draft, dict) else None
            if (end == len(clean) + 1 and set(value) == {"draft"}
                    and isinstance(draft, dict)
                    and set(draft) == {"action", "replace"} and draft["action"] == "edit"
                    and isinstance(replacements, list) and 1 <= len(replacements) <= 100
                    and all(isinstance(item, dict) and set(item) == {"path", "old", "new"}
                            and all(isinstance(item[field], str) for field in ("path", "old", "new"))
                            for item in replacements)):
                on_missing_edit_outer_brace()
                return value
        except (ValueError, RecursionError):
            pass

    # Surrounding prose can negate or quote a request; its intent cannot be
    # established safely by a parser, so only standalone envelopes execute.
    opening = re.match(r'```json[ \t]*\r?\n|<tool_call>', clean)
    if opening:
        is_fence = opening.group().startswith('```')
        start = opening.end()
        while start < len(clean) and clean[start].isspace():
            start += 1
        try:
            value, end = decode_object(clean, start)
            rest = clean[end:]
            closing = (re.match(r'[ \t]*\r?\n```[ \t]*(?=\r?\n|$)', rest)
                       if is_fence else re.match(r'\s*</tool_call>', rest))
            if closing and not rest[closing.end():].strip():
                return value
        except (ValueError, RecursionError):
            pass

    if re.search(r'<\s*/?\s*tool_call\b', clean, re.IGNORECASE):
        message = "模型输出包含工具调用标签而非平台要求的 JSON；工具请求未执行，原始输出已保留"
    else:
        try:
            json.loads(clean)
        except json.JSONDecodeError as error:
            if error.msg == r"Invalid \escape":
                raise InvalidJsonEscape(
                    "模型输出的 JSON 字符串含非法反斜杠转义，请检查公式、路径和 Markdown；原始输出已保留"
                ) from None
            message = ("模型在 JSON 后附加了额外内容，原始输出已保留"
                       if error.msg == "Extra data" else
                       "模型输出不是有效的 JSON 对象，原始输出已保留"
                       if not clean.startswith(('{', '[')) else
                       "模型输出的 JSON 格式错误或不完整，原始输出已保留")
        else:
            message = ("模型输出的 JSON 格式错误或不完整，原始输出已保留"
                       if clean.startswith('{') else "模型输出应为 JSON 对象")
    raise ModelOutputError(message) from None


def json_output(
    text,
    *,
    strict_node_envelope=False,
    on_extra_closing_brace=None,
    on_read_footer=None,
    on_missing_edit_outer_brace=None,
    allow_extra_data=False,
    allow_fenced_object=False,
    allow_plain_answer=False,
):
    if strict_node_envelope:
        return strict_node_json_output(
            text, on_missing_edit_outer_brace, on_extra_closing_brace
        )
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    if allow_fenced_object:
        blocks = re.findall(r"(?m)^```json[ \t]*\r?\n([\s\S]*?)^```[ \t]*$", text)
        if len(blocks) == 1 and text.count("```") == 2:
            clean = blocks[0].strip()
    try:
        value = json.loads(clean)
    except json.JSONDecodeError as error:
        if re.search(r"<\s*/?\s*tool_call\b", clean, flags=re.IGNORECASE):
            raise ModelOutputError(
                "模型输出包含工具调用标签而非平台要求的 JSON；工具请求未执行，原始输出已保留"
            ) from None
        if (on_missing_edit_outer_brace and error.pos == len(clean)
                and clean.endswith("}")):
            # Only the outer object may be incomplete. Never fill strings,
            # arrays, code, permission decisions, or multiple tool requests.
            try:
                repaired = json.loads(clean + "}")
            except json.JSONDecodeError:
                repaired = None
            draft = repaired.get("draft") if isinstance(repaired, dict) else None
            replacements = draft.get("replace") if isinstance(draft, dict) else None
            if (isinstance(repaired, dict) and set(repaired) == {"draft"}
                    and isinstance(draft, dict) and set(draft) == {"action", "replace"}
                    and draft["action"] == "edit"
                    and isinstance(replacements, list) and 1 <= len(replacements) <= 100
                    and all(isinstance(item, dict) and set(item) == {"path", "old", "new"}
                            and all(isinstance(item[field], str) for field in ("path", "old", "new"))
                            for item in replacements)):
                on_missing_edit_outer_brace()
                return repaired
        def readonly_search(search):
            if not isinstance(search, dict):
                return False
            terms = search.get("queries")
            return isinstance(search.get("query"), str) or (
                isinstance(terms, list) and 0 < len(terms) <= 4
                and all(isinstance(term, str) and term.strip() for term in terms)
            )

        if on_read_footer and error.msg == "Extra data":
            def readonly_request(value):
                if (isinstance(value, dict) and isinstance(value.get("find"), str)
                        and set(value) <= {"find", "index_offset"}
                        and type(value.get("index_offset", 0)) is int
                        and value.get("index_offset", 0) >= 0):
                    return True
                return isinstance(value, dict) and len(value) == 1 and (
                    (isinstance(value.get("read"), list) and bool(value["read"]))
                    or readonly_search(value.get("search"))
                    or isinstance(value.get("find"), str)
                )

            sequence, position = [], 0
            try:
                while position < len(clean) and len(sequence) < 8:
                    item, position = json.JSONDecoder().raw_decode(clean, position)
                    sequence.append(item)
                    while position < len(clean) and clean[position].isspace():
                        position += 1
            except json.JSONDecodeError:
                sequence = []
            if position == len(clean) and len(sequence) > 1 and readonly_request(sequence[0]):
                following = sequence[1:]
                if all(
                    readonly_request(item) or (
                        index == len(following) - 1 and isinstance(item, dict)
                        and item.get("status") == "needs_input"
                        and not set(item) - {"status", "decision_request", "files", "summary", "required_unread"}
                        and isinstance(item.get("files", {}), dict)
                        and isinstance(item.get("decision_request"), dict)
                        and not item["decision_request"].get("permission")
                    )
                    for index, item in enumerate(following)
                ):
                    # Subsequent requests/conclusions guessed tool results that
                    # do not exist yet. Execute only the first read-only request.
                    on_read_footer()
                    return sequence[0]
        if on_read_footer and clean.endswith("}"):
            try:
                readonly = json.loads(clean + "}")
            except json.JSONDecodeError:
                readonly = None
            if isinstance(readonly, dict) and len(readonly) == 1:
                key = next(iter(readonly))
                if (
                    (key == "read" and isinstance(readonly[key], list) and readonly[key])
                    or (key == "search" and readonly_search(readonly[key]))
                ):
                    on_read_footer()
                    return readonly
        if allow_plain_answer and clean and not clean.startswith(('{', '[', '```')):
            # Prose can be displayed, but must never be interpreted as actions.
            return {"answer": clean, "actions": []}
        suffix = clean[error.pos :].strip()
        if on_read_footer and error.msg == "Extra data" and suffix.startswith("{"):
            try:
                prefix = json.loads(clean[:error.pos])
                trailing = json.loads(suffix)
            except json.JSONDecodeError:
                prefix = trailing = None
            if (
                isinstance(prefix, dict) and set(prefix) == {"read"}
                and isinstance(prefix["read"], list) and prefix["read"]
                and isinstance(trailing, dict) and trailing.get("status") == "needs_input"
                and not set(trailing) - {"status", "decision_request", "files", "summary", "required_unread"}
                and trailing.get("files", {}) == {}
                and isinstance(trailing.get("decision_request"), dict)
                and not trailing["decision_request"].get("permission")
            ):
                on_read_footer()
                return prefix
        if on_read_footer and re.fullmatch(
            r'directions\s*=\s*\{\s*"action"\s*:\s*"read"\s*\}', suffix
        ):
            try:
                value = json.loads(clean[:error.pos])
            except json.JSONDecodeError:
                raise ModelOutputError("模型未返回完整 JSON，原始输出已保留") from None
            if not (
                isinstance(value, dict)
                and set(value) == {"read"}
                and isinstance(value["read"], list)
                and value["read"]
            ):
                raise ModelOutputError("模型未返回完整 JSON，原始输出已保留") from None
            on_read_footer()
        elif on_extra_closing_brace and suffix == "}":
            try:
                value = json.loads(clean[:error.pos])
            except json.JSONDecodeError:
                raise ModelOutputError("模型未返回完整 JSON，原始输出已保留") from None
            if not isinstance(value, dict):
                raise ModelOutputError("模型输出应为 JSON 对象") from None
            on_extra_closing_brace()
        elif allow_extra_data:
            if error.msg == "Extra data":
                try:
                    value, end_pos = json.JSONDecoder().raw_decode(clean)
                    if isinstance(value, dict):
                        extra = clean[end_pos:].strip()
                        if (
                            "answer" in value
                            and isinstance(value["answer"], str)
                            and extra
                        ):
                            value["answer"] = (
                                value["answer"] + "\n\n" + extra.strip("` \t\r\n}")
                            ).strip()
                        return value
                except Exception:
                    pass
            first_brace = clean.find("{")
            if first_brace != -1:
                try:
                    value, end_pos = json.JSONDecoder().raw_decode(clean[first_brace:])
                    if isinstance(value, dict):
                        if first_brace > 0 and "actions" in value:
                            # A complete object embedded in prose can be an
                            # example or quoted source, not the model's own
                            # platform response. Preserve its explanation but
                            # never turn embedded actions into operation cards.
                            answer = value.get("answer")
                            if not isinstance(answer, str) or not answer.strip():
                                raise ModelOutputError(
                                    "正文中的 JSON 不能作为操作请求，原始输出已保留"
                                )
                            return {
                                "answer": (clean[:first_brace].strip() + "\n\n" + answer).strip()
                                + "\n\n本次操作建议位于正文示例中，未生成确认卡。",
                                "actions": [],
                            }
                        return value
                except json.JSONDecodeError:
                    answer_field = re.match(r'\{\s*"answer"\s*:\s*', clean[first_brace:])
                    if answer_field:
                        start = first_brace + answer_field.end()
                        try:
                            answer, end_pos = json.JSONDecoder().raw_decode(clean, start)
                        except json.JSONDecodeError:
                            answer, end_pos = None, start
                        if (
                            isinstance(answer, str) and answer.strip()
                            and re.match(r'\s*,\s*"actions"\s*:', clean[end_pos:])
                        ):
                            return {
                                "answer": answer + "\n\n本次操作建议格式有误，未生成确认卡。",
                                "actions": [],
                            }
                        recovered = recover_chat_answer(clean, start)
                        if recovered and recovered.strip():
                            return {
                                "answer": recovered + "\n\n本次回复格式有误。以上为恢复的说明，配置和运行建议均未获确认。",
                                "actions": [],
                            }
            raise ModelOutputError("模型未返回完整 JSON，原始输出已保留") from None
        else:
            message = (
                "模型输出包含工具调用标签而非平台要求的 JSON；工具请求未执行，原始输出已保留"
                if "<tool_call" in clean
                else "模型在 JSON 后附加了额外内容，原始输出已保留"
                if error.msg == "Extra data"
                else "模型输出不是有效的 JSON 对象，原始输出已保留"
                if not clean.startswith(("{", "["))
                else "模型输出的 JSON 格式错误或不完整，原始输出已保留"
            )
            raise ModelOutputError(message) from None
    if not isinstance(value, dict):
        raise ModelOutputError("模型输出应为 JSON 对象")
    return value
