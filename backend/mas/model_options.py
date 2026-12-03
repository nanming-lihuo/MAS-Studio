"""Reasoning is a request parameter, not a prompt. Unknown gateways remain explicitly unverified."""

import re
from .config import DomainError

EFFORTS = {"auto", "none", "minimal", "low", "medium", "high", "xhigh", "max"}
LABELS = {
    "none": "关闭（none）",
    "minimal": "最少（minimal）",
    "low": "低（low）",
    "medium": "中（medium）",
    "high": "高（high）",
    "xhigh": "很高（xhigh）",
    "max": "最高（max）",
}


def capabilities(protocol, model):
    name = (model or "").lower()
    known = True
    note = "支持档位依模型而异；中转服务是否接受，以连接测试返回为准。"
    if protocol == "anthropic":
        if name.startswith(("xing4.", "telechat3-")):
            values = ["none", "low", "medium", "high"]
            note = "星辰 Anthropic 格式使用 thinking.type 与 budget_tokens；低 1024、中 4096、高 8192，计入 max_tokens。"
        else:
            values = []
            known = False
            note = "当前未验证此 Anthropic 模型的思考参数；请使用服务默认。"
    elif protocol == "gemini":
        if "gemini-2.5" in name:
            values = ["low", "medium", "high"]
            if "pro" not in name:
                values = ["none"] + values
            note = "Gemini 2.5 使用 thinkingBudget：低 1024、中 4096、高 8192；服务默认不发送参数。"
        elif re.search(r"gemini-[34]", name):
            values = (
                ["minimal", "low", "medium", "high"]
                if "flash" in name
                else ["low", "high"]
            )
            note = "原生 Gemini 使用 generationConfig.thinkingConfig.thinkingLevel。"
        else:
            values = ["low", "medium", "high"]
            known = False
    elif re.search(r"gpt-(6|5\.6)", name):
        values = ["low", "medium", "high", "xhigh", "max"]
    elif re.search(r"gpt-5\.([2-5])", name):
        values = ["none", "low", "medium", "high", "xhigh"]
    elif "gpt-5.1" in name:
        values = ["none", "low", "medium", "high"]
    elif re.search(r"gpt-5(?:$|-)", name):
        values = ["minimal", "low", "medium", "high"]
    elif re.match(r"o[134](?:-|$)", name):
        values = ["low", "medium", "high"]
    elif re.search(r"gpt-4|image|embedding|whisper|tts", name):
        values = []
        note = "此类模型没有已知的 reasoning effort 控制，保留服务默认。"
    else:
        values = ["low", "medium", "high"]
        known = False
        note = "尚未确认此模型的思考参数能力。可显式请求低/中/高，若网关不支持会报错，不会静默忽略。"
    return {
        "model": model,
        "verified_family": known,
        "options": [{"value": v, "label": LABELS[v]} for v in values],
        "note": note,
        "parameter": (
            "reasoning.effort"
            if protocol == "responses"
            else "thinkingConfig" if protocol == "gemini"
            else "thinking.budget_tokens" if protocol == "anthropic" else "reasoning_effort"
        ),
    }


def validate_effort(value):
    if not isinstance(value, str) or value not in EFFORTS:
        raise DomainError("思考强度无效")
    return value


def request_parameters(protocol, model, effort):
    effort = validate_effort(effort or "auto")
    if effort == "auto":
        return {}
    options = capabilities(protocol, model)
    if effort not in {o["value"] for o in options["options"]}:
        raise DomainError(
            f"模型 {model} 不支持配置的思考强度 {effort}，请选择服务默认或可用档位"
        )
    if protocol == "responses":
        return {"reasoning": {"effort": effort}}
    if protocol == "chat":
        return {"reasoning_effort": effort}
    if protocol == "anthropic":
        if effort == "none":
            return {"thinking": {"type": "disabled"}}
        return {"thinking": {"type": "enabled", "budget_tokens": {
            "low": 1024, "medium": 4096, "high": 8192,
        }[effort]}}
    if "gemini-2.5" in model.lower():
        return {
            "thinkingConfig": {
                "thinkingBudget": {
                    "none": 0,
                    "low": 1024,
                    "medium": 4096,
                    "high": 8192,
                }[effort]
            }
        }
    return {"thinkingConfig": {"thinkingLevel": effort}}
