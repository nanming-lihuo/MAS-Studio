"""Execution requirements are checked against platform records, never generated prose."""
import re
from pathlib import PurePosixPath

from .config import DomainError


def creation_requirements(text, args):
    """Preserve explicit user intent even if the navigator paraphrases it away."""
    result = dict(args)
    report_only = re.search(
        r"(?:只|仅)(?:是|需|要|用|编写|写|提交|交付|生成|输出|提供|撰写|做|修改|完善)"
        r"[^，。；,;\n]{0,18}(?:报告|文档|说明书|论文|方案)", text)
    if report_only:
        result.pop("require_code_tests", None)
        result.pop("require_delegation", None)
    # This fallback is deliberately narrow: a description of a call, a
    # suggestion or a diagram does not authorize spending a delegation.
    for clause in re.split(r"[。；;，,\n]", text):
        if re.search(r"不必|不需要|无需|禁止|不要|不调用|不要求|不实际|不允许|不必实际|不用|可选|是否|可以不|自行判断", clause):
            continue
        explicit = re.search(r"(?:要求|务必|必须|请|明确|实际|真实|强制|需要).{0,8}(?:调用|委派|派发给|启用)", clause)
        if not explicit and (report_only or re.search(r"按需|画|描述|介绍|如何|流程图|拓扑图|示意|说明|模拟", clause)):
            continue
        if re.search(r"(?:调用|委派|派发给|启用).{0,12}(?:子智能体|子代理|专家节点|sub.?agent)", clause, re.I):
            result["require_delegation"] = True
    if (result.get("require_delegation") is True and not report_only
            and re.search(r"hello[\s_-]*world|代码|程序|源码|脚本", text, re.I)
            and re.search(r"测试|实跑|运行验证", text)
            and not re.search(r"无需测试|不测试|不运行|不用运行|只写文档|不写代码|无需代码", text)):
        result["require_code_tests"] = True
    if required(result):
        result.update(profile="adaptive", orchestration="on_demand")
    return result


def required(project):
    return project.get("require_delegation") is True or project.get("require_code_tests") is True


def validate_plan(project, graph):
    if not required(project):
        return
    nodes = graph.get("nodes", [])
    if not (project.get("orchestration") == "on_demand"
            and (graph.get("on_demand") or {}).get("enabled") is True
            and len(nodes) == 1 and nodes[0].get("kind") == "implementation"
            and nodes[0].get("owns_tests") is True):
        raise DomainError("本次验收要求主节点实际执行。请切换为按任务规划、主模型按需调用，并重新确认拓扑。", 409)


def needs_existing_data(project):
    task = project.get("task", "")
    return (bool(project.get("source_directory"))
            and bool(re.search(r"(目录|工作区).{0,20}(现有|已有|原有).{0,12}(数据文件|数据集|CSV|表格)", task, re.I))
            and not re.search(r"可为空|允许空|不存在则生成", task))


def validate_inputs(project, entries, documents):
    if needs_existing_data(project) and not entries and not documents:
        raise DomainError("任务要求统计目录中的已有数据，但冻结输入为空。请先导入实际数据文件，再确认新运行；不会用空统计代替。", 409)


def delegated(records, owner):
    return any(n["parent_id"] == owner["parent_id"]
               and n["data"].get("delegated_by") == owner["id"]
               and n["data"].get("status") == "completed"
               and n["data"].get("delegation_fingerprint")
               and (n["data"].get("summary") or "").strip() for n in records)


def has_source(paths, executor):
    suffixes = {"python": {".py"}, "node": {".js", ".mjs", ".cjs"}, "java": {".java"}}
    return any(PurePosixPath(p).suffix in suffixes[executor]
               and not p.startswith(("tests/", "src/test/", "docs/"))
               and not PurePosixPath(p).name.startswith("test_")
               and ".test." not in p for p in paths)


def acceptance_problem(project, records, paths, candidate_hash):
    if not required(project):
        return
    owners = [n for n in records if n["data"].get("stage_id") == "chief"
              and not n["data"].get("delegated_by")]
    if not owners or owners[-1]["data"].get("status") != "completed":
        return "主节点尚未完成，不能交付。"
    owner = owners[-1]
    if project.get("require_delegation") and not delegated(records, owner):
        return "本次运行缺少成功返回的子智能体记录，报告或示意图不能代替委派。"
    if project.get("require_code_tests"):
        d = owner["data"]
        checks = [c for c in d.get("submission_checks", []) if c.get("action") == "regression"
                  and c.get("node_id") == owner["id"] and c.get("attempt") == d.get("attempt")]
        if not has_source(paths, project["executor"]):
            return "缺少独立源码文件，文档中的代码块不能代替源码。"
        if (not checks or checks[-1].get("passed") is not True or not checks[-1].get("log")
                or not candidate_hash or checks[-1].get("checked_workspace_hash") != candidate_hash):
            return "当前主节点缺少提交时通过的回归执行记录。"
