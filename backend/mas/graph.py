"""Versioned graph contracts, independent of canvas layout and provider transport."""

import copy
import hashlib
import json
import re
from .config import DomainError
from .model_options import EFFORTS
from .loops import validate_loops

STAGES = {
    "requirements": "需求分析",
    "feasibility": "可行性分析",
    "architecture": "概要设计",
    "detailed": "详细设计",
    "interfaces": "接口契约",
    "database": "数据库设计",
    "implementation": "代码实现",
    "review": "代码评审",
    "tests": "测试验收",
}
LIGHT = {"requirements", "architecture", "implementation", "review", "tests"}
PATCH = {"implementation", "review", "tests"}
DIRECT = {"implementation", "tests"}
REQUIRED = {
    "standard": set(STAGES),
    "light": LIGHT,
    "patch": PATCH,
    "direct": DIRECT,
    "adaptive": set(),
}
KINDS = set(STAGES) | {"document", "report", "artifact_review"}


def template(profile="standard"):
    if profile == "direct":
        return {
            "complexity": "simple",
            "rationale": "准备可执行候选，经独立校核、回归与短测后，由平台实跑冻结候选并归档数据、图表和报告。",
            "uses_database": False,
            "engineering_standards": "以真实运行结果与必交产物为准，保留原始日志和图表数据。",
            "feedback_loop": {
                "target": "implementation",
                "sources": ["review", "tests"],
                "max_rounds": 3,
                "exit_condition": "review_and_test_pass",
            },
            "nodes": [
                {
                    "id": "implementation",
                    "kind": "implementation",
                    "title": "代码与执行预检",
                    "role": "核验现有源码、参数配置与依赖，完成必要微调并准备执行入口。",
                    "agent_id": "executor",
                    "depends_on": [],
                    "mode": "single",
                    "owned_files": [],
                    "position": {"x": 50, "y": 110},
                },
                {
                    "id": "review",
                    "kind": "review",
                    "title": "独立校核",
                    "role": "核对真实计算入口、输入与随机种子、求值记录和统计来源；检查能否从原始记录复算，发现示范曲线或常量数据须指出证据。正式运行由平台在校核与测试通过后执行。",
                    "agent_id": "reviewer",
                    "depends_on": ["implementation"],
                    "mode": "single",
                    "owned_files": [],
                    "position": {"x": 300, "y": 110},
                },
                {
                    "id": "tests",
                    "kind": "tests",
                    "title": "回归与短测",
                    "role": "独立编写必要的正确性与来源回归用例；平台执行回归与已配置短测，通过后再实跑正式入口。不得把测试通过称为正式实验完成。",
                    "agent_id": "tester",
                    "depends_on": ["implementation"],
                    "mode": "single",
                    "owned_files": [],
                    "position": {"x": 550, "y": 110},
                },
            ],
        }
    if profile == "adaptive":
        return {
            "complexity": "simple",
            "rationale": "按任务产物与验收条件选择角色、依赖及返工范围。",
            "uses_database": False,
            "engineering_standards": "按已确认的交付要求提交成果，保留可复查的验收证据。",
            "nodes": [{
                "id": "deliverable", "kind": "document", "title": "完成任务",
                "role": "按已确认的需求提交可核查的成果与依据。",
                "agent_id": "producer", "depends_on": [], "mode": "single",
            }],
        }
    order = [k for k in STAGES if k in REQUIRED[profile]]
    deps = {
        "requirements": [],
        "feasibility": ["requirements"],
        "architecture": ["feasibility"],
        "detailed": ["architecture"],
        "interfaces": ["detailed"],
        "database": ["detailed"],
        "implementation": ["interfaces", "database"],
        "review": ["implementation"],
        "tests": ["implementation"],
    }
    if profile == "light":
        deps.update(architecture=["requirements"], implementation=["architecture"])
    if profile == "patch":
        deps["implementation"] = []
    return {
        "complexity": "simple" if profile == "patch" else "medium",
        "rationale": (
            "复用已有契约和测试基线，修改后对同一候选执行独立评审和回归。"
            if profile == "patch"
            else "以需求和契约为基线，设计分支并行，评审与测试验证同一版本。"
        ),
        "uses_database": False,
        "engineering_standards": "清晰命名、明确接口、必要注释；凭证来自环境；以真实构建/测试结果验收。",
        "feedback_loop": {
            "target": "implementation",
            "sources": ["review", "tests"],
            "max_rounds": 3,
            "exit_condition": "review_and_test_pass",
        },
        "nodes": [
            {
                "id": k,
                "kind": k,
                "title": STAGES[k],
                "role": STAGES[k],
                "agent_id": (
                    "designer"
                    if k in {"architecture", "detailed", "interfaces", "database"}
                    else k
                ),
                "depends_on": deps[k],
                "reason": "读取上游产物与交接约定",
                "mode": "single",
                "owned_files": [],
                "position": {"x": i * 230, "y": 110},
            }
            for i, k in enumerate(order)
        ],
    }


ON_DEMAND_EXPERTS = {
    "format_expert": {
        "agent_id": "format_consultant",
        "role": "只读核查格式约束、失败记录与提交协议，给出一项可检验建议。",
    },
    "evidence_expert": {
        "agent_id": "evidence_consultant",
        "role": "只读核查指定证据是否支持当前结论，指出缺口与出处。",
    },
}


def template_for(settings):
    """Pick the confirmed graph template for a settings dict (profile + orchestration)."""
    if settings.get("orchestration") == "on_demand":
        return on_demand_template()
    return template(settings.get("profile", "standard"))


def on_demand_template():
    """One mixed-capability chief owns code and companion documents together."""
    graph = template("adaptive")
    graph["rationale"] = "主智能体围绕同一交付目标完成适用的代码与配套文档；按需自行判断是否委派只读专家。"
    graph["nodes"][0].update({
        "id": "chief", "title": "主智能体", "agent_id": "chief",
        "kind": "implementation",
        # A single mixed chief has no separate tests node, so it must author and
        # run its own tests. Preplanned graphs keep the "no tests/" rule because
        # a dedicated tests node owns them.
        "owns_tests": True,
        "role": (
            "按确认需求完成同一交付目标：软件任务交付可运行源码及配套 README/使用说明，并按平台权限执行适用检查；"
            "非软件任务交付需求相关文件，不生成无关代码。读取证据后自行判断是否需要只读专家核查；"
            "有必要才委派，核实建议后继续并按原验收契约提交。"
        ),
    })
    graph["on_demand"] = {
        "enabled": True,
        "contract": "mixed",
        "experts": copy.deepcopy(ON_DEMAND_EXPERTS),
        "max_delegates": 6,
    }
    return graph


def patch_plan(current):
    graph = template("patch")
    current = current if isinstance(current, dict) else {}
    graph["uses_database"] = current.get("uses_database") is True
    existing = current.get("nodes")
    existing = (
        [node for node in existing if isinstance(node, dict)]
        if isinstance(existing, list)
        else []
    )
    roles = {
        "implementation": ("定位并修复", "沿用现有接口，从失败证据定位根因并提交最小修复和自检记录。"),
        "review": ("独立评审", "检查冻结候选的改动、兼容性和可能的回归，记录具体验证结论。"),
        "tests": ("回归验证", "在同一候选复跑现有测试，为问题补充可执行的回归用例并记录结果。"),
    }
    for node in graph["nodes"]:
        title, role = roles[node["kind"]]
        node.update(title=title, role=role)
        matches = [n for n in existing if n.get("kind") == node["kind"]]
        if len(matches) == 1:
            node.update({
                key: matches[0][key]
                for key in ("provider_id", "model", "reasoning_effort")
                if matches[0].get(key)
            })
    return {
        "graph": graph,
        "summary": "先在已有源码上定位并修复问题，再由独立评审与真实回归并行验证同一份冻结候选。已有接口与测试继续沿用，返工按项目预算执行。配置了交付实跑时，平台在验收通过后执行入口和产物校验。",
    }


def validate(graph, profile="standard"):
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise DomainError("拓扑需要 nodes 数组")
    nodes = graph["nodes"]
    minimum = {"adaptive": 1, "direct": 2, "patch": 3}.get(profile, 5)
    if not minimum <= len(nodes) <= 32:
        raise DomainError(f"阶段节点数量应在 {minimum}–32 之间")
    if any(not isinstance(n, dict) for n in nodes):
        raise DomainError("阶段节点必须是对象")
    ids = [n.get("id") for n in nodes]
    if any(
        not isinstance(i, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", i)
        for i in ids
    ) or len(set(ids)) != len(ids):
        raise DomainError("节点标识不合法或重复")
    by = {n["id"]: n for n in nodes}
    counts = {k: sum(n.get("kind") == k for n in nodes) for k in KINDS}
    required = REQUIRED[profile]
    if any(not counts[k] for k in required):
        raise DomainError(
            "遗漏必要阶段：" + "、".join(STAGES[k] for k in required if not counts[k])
        )
    if counts["tests"] > 1 or (profile != "adaptive" and not counts["tests"]):
        raise DomainError(
            "每轮必须有且只有一个最终测试执行节点；可增设文档型独立验收样例节点"
        )
    writers = [n for n in nodes if n.get("kind") == "implementation"]
    for n in nodes:
        if "required_historical_reads" in n:
            refs = n["required_historical_reads"]
            if (n.get("kind") not in {"document", "report", "artifact_review"}
                    or not graph.get("historical_delivery") or not isinstance(refs, list)
                    or len(refs) > 128 or any(not isinstance(ref, str) or not ref.startswith(
                        ("historical-output:", "historical-source:")) for ref in refs)):
                raise DomainError("历史阅读要求须绑定确认版本以及有限的源码或交付引用")
        if any(key in n for key in ("logical_stage_id", "loop_id")):
            raise DomainError("logical_stage_id 与 loop_id 是运行实例保留字段，不能写入确认拓扑")
        for field in ("provider_id", "model", "reasoning_effort"):
            if n.get(field) is not None and not isinstance(n[field], str):
                raise DomainError("节点模型与思考配置需要字符串")
        if n.get("reasoning_effort") and n["reasoning_effort"] not in EFFORTS:
            raise DomainError("节点思考强度无效")
        if n.get("kind") not in KINDS:
            raise DomainError("不支持的执行类型")
        if n.get("kind") == "artifact_review":
            targets = n.get("review_of")
            if (profile != "adaptive" or not isinstance(n.get("depends_on"), list)
                    or not isinstance(targets, list) or not 1 <= len(targets) <= 8
                    or any(not isinstance(target, str) or target not in by or target == n["id"] for target in targets)
                    or len(set(targets)) != len(targets)):
                raise DomainError("产物审阅仅用于 adaptive，review_of 须指定 1–8 个不同上游节点")
            if any(by[target].get("kind") not in {"document", "report"}
                   or target not in n.get("depends_on", []) or by[target].get("agent_id") == n.get("agent_id") for target in targets):
                raise DomainError("产物审阅须直接依赖文档或报告生产者，并使用独立智能体")
        if not all(
            isinstance(n.get(k), str) and n[k].strip()
            for k in ("title", "role", "agent_id")
        ):
            raise DomainError("节点需要名称、职责和智能体标识")
        if not isinstance(n.get("depends_on"), list) or any(
            not isinstance(d, str) or d not in by or d == n["id"]
            for d in n["depends_on"]
        ):
            raise DomainError("存在无效依赖或自环")
        if len(set(n["depends_on"])) != len(n["depends_on"]):
            raise DomainError("依赖重复")
        if n.get("mode", "single") not in {"single", "parallel", "challenge"}:
            raise DomainError("未知内部协作模式")
        if n.get("mode", "single") != "single" and n["kind"] != "implementation":
            raise DomainError("内部团队仅用于实现工作包")
        if n.get("mode", "single") != "single" and graph.get("complexity") != "complex":
            raise DomainError("只有复杂任务启用内部团队")
        owned = n.get("owned_files", [])
        if not isinstance(owned, list) or any(
            not isinstance(f, str)
            or not f
            or f.startswith(("/", "."))
            or ".." in f.split("/")
            or "\\" in f
            or ":" in f
            for f in owned
        ):
            raise DomainError("文件归属需要安全的相对路径清单")
        if n["kind"] == "tests" and any(
            not (path.startswith(("tests/", "src/test/"))
                 or path in {"docs/test-plan.md", "docs/test-cases.md"})
            for path in owned
        ):
            raise DomainError("测试节点的文件归属须位于 tests/、src/test/ 或测试计划文档，不能声明产品源码或根目录测试")
        if n.get("mode") == "parallel":
            packages = n.get("work_packages", [])
            if not isinstance(packages, list) or len(packages) != 2:
                raise DomainError("并行节点需要两个 work_packages")
            all_files = []
            for p in packages:
                if (
                    not isinstance(p, dict)
                    or not p.get("scope")
                    or not isinstance(p.get("files"), list)
                    or not p["files"]
                ):
                    raise DomainError("工作包需有 scope 和 files")
                for f in p["files"]:
                    if (
                        not isinstance(f, str)
                        or not f
                        or f.startswith(("/", "."))
                        or ".." in f.split("/")
                        or "\\" in f
                        or ":" in f
                    ):
                        raise DomainError("工作包路径不合法")
                all_files += p["files"]
            if len(set(all_files)) != len(all_files):
                raise DomainError("内部并行文件归属重叠")
    if len(writers) > 1:
        owned = []
        for n in writers:
            if not n.get("owned_files"):
                raise DomainError("多个实现节点必须各自声明精确 owned_files")
            owned += n["owned_files"]
        if len(owned) != len(set(owned)):
            raise DomainError("实现节点文件归属重叠")
    writer_agents = {n["agent_id"] for n in writers}
    if any(
        n["agent_id"] in writer_agents
        for n in nodes
        if n["kind"] in {"review", "tests"}
    ):
        raise DomainError("实现与独立评审/测试必须使用不同智能体标识")
    feedback_loop = graph.get("feedback_loop")
    if feedback_loop is not None:
        if not isinstance(feedback_loop, dict):
            raise DomainError("feedback_loop 必须是对象")
        target = feedback_loop.get("target")
        sources = feedback_loop.get("sources", [])
        if target not in by:
            raise DomainError("feedback_loop 目标节点不存在")
        if not isinstance(sources, list) or any(s not in by for s in sources):
            raise DomainError("feedback_loop 包含无效的反馈源节点")
        if profile == "adaptive" and (
            by[target]["kind"] != "implementation"
            or not sources
            or any(by[source]["kind"] not in {"review", "tests"} for source in sources)
        ):
            raise DomainError("自动返工须由评审或测试反馈触发，目标是可修改候选的实现节点")
        max_rounds = feedback_loop.get("max_rounds", 3)
        if not (isinstance(max_rounds, int) and 1 <= max_rounds <= 20):
            raise DomainError("feedback_loop 的 max_rounds 须在 1–20 之间")
    validate_loops(graph, profile, by)
    if "document_experts" in graph:
        from .coordination import validate_pool
        validate_pool(graph)
    if "on_demand" in graph:
        from .coordination import validate_on_demand
        validate_on_demand(graph, profile)
    if graph.get("word_report") is not None:
        from .word_reports import validate as validate_word_report
        validate_word_report(graph, profile)
    done = set()
    ordered = []
    while len(done) < len(nodes):
        ready = [
            n for n in nodes if n["id"] not in done and set(n["depends_on"]) <= done
        ]
        if not ready:
            raise DomainError("通信图存在环；返工需展开为下一轮实例")
        ordered += ready
        done.update(n["id"] for n in ready)
    ancestors = {}
    for n in ordered:
        ancestors[n["id"]] = set(n["depends_on"])
        for dep in n["depends_on"]:
            ancestors[n["id"]] |= ancestors[dep]
    execution_ids = {
        n["id"]
        for n in nodes
        if n["kind"] in {"implementation", "review", "tests", "report"}
    }
    designs = {
        n["id"]
        for n in nodes
        if n["kind"] in set(STAGES) - {"implementation", "review", "tests"}
        or (n["kind"] == "document" and not (ancestors[n["id"]] & execution_ids))
    }
    for n in writers:
        missing = (
            designs - ancestors[n["id"]]
            if profile not in {"adaptive", "patch", "direct"}
            else set()
        )
        if missing:
            raise DomainError(
                "实现节点必须等待需求、必要设计和专项契约就绪："
                + n["id"]
                + " 缺少上游 "
                + "、".join(sorted(missing))
            )
    for n in nodes:
        if (
            n["kind"] in {"review", "tests"}
            and not {w["id"] for w in writers} <= ancestors[n["id"]]
        ):
            raise DomainError("评审和测试必须读取所有实现节点完成后的候选版本")
    return ordered


def semantic(graph):
    value = copy.deepcopy(graph)
    for n in value.get("nodes", []):
        n.pop("position", None)
        n.pop("selected", None)
    return value


def signature(project, graph):
    fields = {
        k: project.get(k)
        for k in (
            "task",
            "standards",
            "profile",
            "orchestration",
            "executor",
            "provider_id",
            "model",
            "reasoning_effort",
            "budget",
            "documents_version",
            "execution_mode",
            "workspace_hash",
        )
    }
    fields["graph"] = semantic(graph)
    for flag in ("require_delegation", "require_code_tests"):
        if project.get(flag):
            fields[flag] = True
    if project.get("context_input_tokens") is not None:
        fields["context_input_tokens"] = project["context_input_tokens"]
    if project.get("delivery_mode") in {"required", "code"}:
        fields["delivery_mode"] = project["delivery_mode"]
    if project.get("delivery_entry") or project.get("delivery_outputs"):
        fields.update(
            delivery_entry=project.get("delivery_entry"),
            delivery_outputs=project.get("delivery_outputs"),
        )
    if project.get("execution_config"):
        fields["execution_config"] = project["execution_config"]
    if project.get("allow_public_search"):
        fields["allow_public_search"] = True
    if project.get("public_search_permission"):
        fields["public_search_permission"] = project["public_search_permission"]
    for key in ("builtin_skills", "skill_ids"):
        if key in project:
            fields[key] = project[key]
    return hashlib.sha256(
        json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def inspect(graph, profile):
    try:
        ordered = validate(graph, profile)
    except (DomainError, TypeError, KeyError) as e:
        return {"valid": False, "errors": [str(e)], "warnings": [], "metrics": {}}
    depth = {}
    for n in ordered:
        depth[n["id"]] = 1 + max((depth[d] for d in n["depends_on"]), default=0)
    warnings = []
    if graph.get("complexity") == "complex" and all(
        n.get("mode", "single") == "single" for n in ordered
    ):
        warnings.append("复杂任务可按具体风险增设独立审查或工作包；不必扩大全部节点。")
    reviewers = [n["id"] for n in ordered if n["kind"] == "review"]
    if any(
        set(n["depends_on"]) & set(reviewers) for n in ordered if n["kind"] == "tests"
    ):
        warnings.append("测试等待评审完成；若无产物依赖可并行。")
    return {
        "valid": True,
        "errors": [],
        "warnings": warnings,
        "metrics": {
            "nodes": len(ordered),
            "agents": len({n["agent_id"] for n in ordered}) + 1,
            "edges": sum(len(n["depends_on"]) for n in ordered),
            "depth": max(depth.values()),
        },
    }
