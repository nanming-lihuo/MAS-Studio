"""A bounded overview shared by task nodes and repair planners."""


def overall_plan(project, run, definition, round_number=None):
    graph = run.get("graph", {})
    nodes = graph.get("nodes", [])
    current = definition.get("id", "unknown")
    heading = "【总体计划】\n总目标：" + project.get("task", "")[:120]
    heading += '\n以上仅为目标预览；完整原始要求见 evidence:original-task，已确认答复见 evidence:runtime。'
    heading += "\n规划说明：" + graph.get("rationale", "")[:160]
    # Descriptions shrink before identities. Every graph node remains listed.
    for width in (24, 12, 0):
        lines = [
            str(node.get("id", "")) + (
                " · " + str(node.get("title", ""))[:width] + " · " + str(node.get("role", ""))[:width]
                if width else ""
            )
            for node in nodes
        ]
        stable = heading + "\n节点分工：\n" + "\n".join(lines)
        if len(stable) <= 3000:
            break
    dependencies = definition.get("depends_on", [])
    consumers = [node["id"] for node in nodes if current in node.get("depends_on", [])]
    loop = graph.get("feedback_loop") or {}
    maximum = run.get("budget", {}).get("max_rounds", 1)
    repair_until = run.get("repair_delivery_until_round")
    logical = definition.get("logical_stage_id") or current
    artifact_loop = next((item for item in graph.get("loops", []) if logical in [item['driver'], *item['reviewers']]), None)
    if artifact_loop:
        maximum = min(maximum, artifact_loop['max_rounds'])
    elif project.get("profile", "adaptive") == "adaptive":
        maximum = min(maximum, max(loop.get("max_rounds", 1), repair_until or 1))
    if repair_until:
        maximum = min(maximum, repair_until)

    def refs(items):
        kept = []
        for item in items:
            if len(", ".join([*kept, item])) > 240:
                break
            kept.append(item)
        return ", ".join(kept) + (f"（另有 {len(items)-len(kept)} 个，见节点分工）" if len(kept) < len(items) else "")
    dynamic = (
        "\n本节点：" + current
        + "\n上游：" + refs(dependencies)
        + "\n下游：" + refs(consumers)
        + f"\n当前轮次：{round_number or run.get('round', 1)}/{maximum}"
        + "；退出条件：" + str((artifact_loop or loop).get("exit_condition", "按本任务验收条件判断"))[:100]
    )
    if artifact_loop:
        dynamic += "\n本循环：" + artifact_loop['id'] + "；生产者：" + artifact_loop['driver'] + "；审阅者：" + refs(artifact_loop['reviewers'])
    return stable + dynamic
