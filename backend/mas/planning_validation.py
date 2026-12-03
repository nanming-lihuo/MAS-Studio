"""Machine checks for a planning draft, before any approval or execution."""

from .assistant import normalize_proposal
from .graph import inspect
from .providers import json_output, ModelOutputError


def candidate(text, profile, *, require_graph=True):
    issues, recovered = [], False
    try:
        value = json_output(text)
    except ModelOutputError as error:
        issues.append(str(error))
        try:
            value = json_output(text, allow_extra_data=True)
        except ModelOutputError:
            return {"value": None, "graph": None, "check": None,
                    "issues": issues, "recovered": False}
        recovered = True
    try:
        graph = normalize_proposal(value)
    except (AttributeError, TypeError, ValueError):
        graph = None
        issues.append("graph 字段必须是包含 nodes 列表的拓扑对象")
    check = inspect(graph, profile) if graph else None
    if require_graph and not graph:
        issues.append("缺少完整 graph 对象")
    if check and not check["valid"]:
        issues.extend(check["errors"])
    return {"value": value, "graph": graph, "check": check,
            "issues": issues, "recovered": recovered}
