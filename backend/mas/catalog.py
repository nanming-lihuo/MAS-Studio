"""Readable file navigation over existing, provenance-preserving physical paths."""

import json
import re
from pathlib import Path
from .files import file_entries, root_for
from .config import DomainError
from .security import safe_path
from .run_config import delivery_complete, delivery_required


def test_correction_targets(project, run, nodes):
    data = run["data"]
    if data.get("archived_at") or data.get("status") not in {
        "failed", "cancelled", "interrupted", "limit_reached", "waiting_provider", "needs_input",
    } or not data.get("candidate_version") or not data.get("source_baseline_snapshot"):
        return []
    failed_tests = False
    for n in nodes:
        result = n["data"].get("test_result") or {}
        if (
            n["data"].get("code_version") == data["candidate_version"]
            and result.get("passed") is False
            and not result.get("infrastructure_failure")
        ):
            failed_tests = True
            break
    audits = []
    if data.get('status') == 'needs_input':
        audits = [n['data'] for n in nodes
                  if n['data'].get('status') == 'completed'
                  and n['data'].get('audited_candidate') == data['candidate_version']
                  and n['data'].get('audited_scope')
                  and n['data'].get('diagnosis', {}).get('classification') == 'added_test_error']
        if not audits:
            return []
    elif not failed_tests:
        return []
    baseline = Path(data["source_baseline_snapshot"])
    work = root_for(project) / "runs" / run["id"] / "workspace"
    if not baseline.is_dir() or not work.is_dir():
        return []
    protected = file_entries(baseline)
    current = file_entries(work)
    audited_paths = set()
    if data.get('status') == 'needs_input':
        from .test_sources import test_sources_for
        from .test_conflicts import evidence_fingerprint
        scope = evidence_fingerprint(data.get('project_snapshot') or project['data'], data,
                                     test_sources_for(data, work, nodes))
        for audit in audits:
            diagnosis = audit.get('diagnosis', {})
            if (audit.get('status') == 'completed'
                    and audit.get('audited_candidate') == data['candidate_version']
                    and audit.get('audited_scope') == scope
                    and diagnosis.get('classification') == 'added_test_error'):
                audited_paths.update(diagnosis.get('test_paths', []))
        if not audited_paths:
            return []
    return sorted({
        change["path"]
        for node in nodes
        if node["data"].get("definition", {}).get("kind") == "tests"
        for change in node["data"].get("file_changes", [])
        if change.get("status") == "added"
        and change.get("path", "").startswith(("tests/", "src/test/"))
        and change["path"] not in protected
        and change["path"] in current
        and (data.get('status') != 'needs_input' or change['path'] in audited_paths)
    })


def supplemental_checks(project, run):
    root = root_for(project)
    version = run["data"].get("candidate_version")
    if not version:
        return []
    prefix = f"runs/{run['id']}/verification"
    folder = safe_path(root, prefix)
    results = []
    for path in sorted(folder.glob("*.json"))[:20]:
        try:
            path = safe_path(folder, path.name)
            if path.stat().st_size > 40_000:
                continue
            evidence = json.loads(path.read_text(encoding="utf-8"))
            if evidence.get("code_version") == version:
                results.append({**evidence, "path": f"{prefix}/{path.name}"})
        except (DomainError, OSError, ValueError, AttributeError):
            continue
    return results


def current_reviews(nodes, version):
    """Select the latest verdict per review role for the same candidate."""
    latest = {}
    for record in nodes:
        node = record["data"]
        if (
            not node.get("verdict")
            or node.get("code_version") != version
            or node.get("member_of")
        ):
            continue
        stage = node.get("stage_id") or record["id"]
        if (node.get("round") or 1) > 1:
            stage = re.sub(r"_r\d+$", "", stage)
        latest[stage] = node
    return list(latest.values())


def run_evidence(project, run, nodes):
    root = root_for(project)
    data = run["data"]
    version = data.get("candidate_version")
    stage_nodes = [n["data"] for n in nodes if not n["data"].get("member_of")]
    sealed_round = data.get("sealed_round") or 1
    draft_round = max((
        node.get("round", 1) for node in stage_nodes
        if node.get("definition", {}).get("kind") == "implementation"
        and (node.get("draft_checkpoint") or {}).get("paths")
        and node.get("round", 1) > sealed_round
    ), default=None)

    def existing(path):
        try:
            return path if path and safe_path(root, path).is_file() else None
        except (DomainError, OSError):
            return None

    def artifact(node, suffix):
        return next(
            (
                p
                for p in reversed(node.get("artifacts", []))
                if p.endswith(suffix) and existing(p)
            ),
            None,
        )

    tests = next(
        (
            n
            for n in reversed(stage_nodes)
            if n.get("test_result") and n.get("code_version") == version
        ),
        {},
    )
    reviews = current_reviews(nodes, version)
    report = next(
        (
            doc
            for n in reversed(stage_nodes)
            if n.get("definition", {}).get("kind") == "report"
            and (doc := artifact(n, "/docs/report.md"))
        ),
        None,
    )
    prefix = (
        "workspace" if data.get("status") == "passed" else f"runs/{run['id']}/workspace"
    )
    candidates = ["README.md"]
    candidates.extend(
        change["path"]
        for n in reversed(stage_nodes)
        for change in n.get("file_changes", [])
        if change["path"].split("/")[-1].lower() == "readme.md"
    )
    usage = next(
        (p for name in candidates if (p := existing(f"{prefix}/{name}"))), None
    )
    logs = artifact(tests, "/logs/test-execution.txt")
    diagnostic = []
    if logs and not tests["test_result"].get("passed"):
        try:
            with safe_path(root, logs).open(encoding="utf-8", errors="replace") as log:
                diagnostic = list(
                    dict.fromkeys(
                        line.strip()
                        for line in log.read(20_000).splitlines()
                        if line.strip().startswith(
                            (
                                "ModuleNotFoundError:",
                                "ImportError:",
                                "AssertionError:",
                                "OSError:",
                                "PermissionError:",
                                "FAILED",
                            )
                        )
                    )
                )[:5]
        except OSError:
            pass
    return {
        "overall": existing(data.get("report") or f"runs/{run['id']}/report.md"),
        "delivery_overview": existing(f"runs/{run['id']}/delivery.md"),
        "delivery_check": data.get("delivery_check"),
        "unsealed_repair_round": draft_round,
        "summary": report,
        "usage": usage,
        "test_log": logs,
        "tests": tests.get("test_result"),
        "review_count": len(reviews),
        "review_reports": [
            {"title": n["definition"]["title"], "path": path}
            for n in reviews
            if (
                path := artifact(n, "/docs/code-review.md")
                or artifact(n, "/reports/stage.md")
            )
        ],
        "review": (
            "changes_requested"
            if any(n["verdict"] == "changes_requested" for n in reviews)
            else (
                "pass"
                if reviews and all(n["verdict"] == "pass" for n in reviews)
                else None
            )
        ),
        "diagnostic": diagnostic,
        "supplemental_checks": supplemental_checks(project, run),
    }


def delivery_state(project, run, evidence):
    data = run["data"]
    config = {
        **data.get("project_snapshot", project["data"]),
        **(data.get("repair_delivery_config") or {}),
        **(data.get("delivery_supplement") or {}),
    }
    check = data.get("delivery_check") or {}
    graph = data.get("graph") or {}
    version = data.get("candidate_version")
    if config.get("profile") == "adaptive":
        tested = bool(version and data.get("adaptive_accepted_candidate") == version)
    else:
        reviews = sum(node.get("kind") == "review" for node in graph.get("nodes", []))
        tested = bool(
            version and evidence.get("review_count", 0) >= max(1, reviews)
            and evidence.get("review") == "pass"
            and (evidence.get("tests") or {}).get("passed")
        )
    passed = bool(
        check.get("passed")
        and check.get("code_version") == data.get("candidate_version")
    )
    required = delivery_required(config)
    draft_round = evidence.get("unsealed_repair_round") if (
        check and not check.get("passed") and check.get("code_version") == version
    ) else None
    return {
        "required": required,
        "code_accepted": tested,
        "delivery_passed": delivery_complete(data, project["data"]),
        "blocked_by_repair_round": draft_round,
        "can_run": bool(
            tested
            and not draft_round
            and (not passed or data.get("status") != "passed")
            and data.get("candidate_bytes_hash")
            and data.get("candidate_snapshot")
            and not data.get("archived_at")
            and data.get("status") not in {"queued", "running", "paused"}
        ),
        "config": {
            key: config.get(key)
            for key in (
                "delivery_entry",
                "delivery_outputs",
                "execution_config",
                "executor",
                "execution_mode",
            )
        },
    }


def navigation(store, project):
    runs = list(reversed(store.list("run", project_id=project["id"], limit=1000)))
    run_names = {r["id"]: f"运行 {i+1} · {r['id'][:6]}" for i, r in enumerate(runs)}
    nodes = {
        r["id"]: r["data"]
        for r in store.list("node", project_id=project["id"], limit=10000)
    }

    def describe(path):
        parts = path.split("/")
        name = parts[-1]
        category = "history"
        display = "项目配置与其他/" + path
        report_type = None
        if path == "reports/index.md":
            category = "reports"
            display = "报告中心/报告总索引.md"
            report_type = "index"
        elif parts[0] == "supplements":
            category = "reports"
            display = "补充成果/" + "/".join(parts[1:])
        elif parts[0] == "reports" and name.lower().endswith(".png"):
            category = "reports"
            display = "报告图表/" + "/".join(parts[1:])
        elif parts[0] == "workspace":
            relative = "/".join(parts[1:])
            head = parts[1] if len(parts) > 1 else ""
            if head in ("tests", "test", "__tests__"):
                category = "tests"
                display = "测试与执行证据/交付测试/" + relative
            elif head in ("docs", "doc"):
                category = "documents"
                display = "设计与过程文档/交付文档/" + relative
            else:
                category = "code"
                display = "交付代码与使用说明/" + relative
        elif parts[0] == "runs" and len(parts) > 2:
            run = run_names.get(parts[1], "运行 · " + parts[1][:6])
            if len(parts) == 3 and name == "report.md":
                category = "reports"
                display = f"报告中心/{run}/总体报告.md"
                report_type = "overall"
            elif len(parts) > 5 and parts[2] == "artifacts":
                node = nodes.get(parts[3], {})
                definition = node.get("definition", {})
                stage = f"第{node.get('round',1)}轮 · {definition.get('title',parts[3][:6])} · {parts[3][:6]}"
                attempt = parts[4].replace("attempt-", "尝试 ")
                suffix = "/".join(parts[5:])
                if suffix == "reports/stage.md":
                    category = "reports"
                    display = f"报告中心/{run}/{stage}/{attempt} · 阶段报告.md"
                    report_type = "stage"
                elif suffix.startswith("logs/") or definition.get("kind") == "tests":
                    category = "tests"
                    display = f"测试与执行证据/{run}/{stage}/{attempt}/{suffix}"
                elif definition.get("id", "").startswith("delivery_execution_r") and suffix.startswith("outputs/"):
                    category = "tests"
                    display = f"测试与执行证据/{run}/交付实跑产物/{suffix.removeprefix('outputs/')}"
                else:
                    category = "documents"
                    display = f"设计与过程文档/{run}/{stage}/{attempt}/{suffix}"
            else:
                display = f"执行历史与配置/{run}/" + "/".join(parts[2:])
        elif parts[0] == "inputs":
            category = "documents"
            display = "设计与过程文档/导入原文/" + "/".join(parts[1:])
        elif name == "report.md":
            category = "reports"
            display = "报告中心/历史报告/" + path
            report_type = "overall"
        return {
            "category": category,
            "display_path": display,
            "report_type": report_type,
        }

    return describe


def write_report_index(store, project):
    root = root_for(project)
    folder = root / "reports"
    folder.mkdir(exist_ok=True)
    lines = [
        "# 项目报告总索引",
        "本页链接到实际生成的总体报告、阶段报告及其执行证据。未生成报告的阶段不记为完成。",
        "代码与测试在 `workspace/`，运行报告及历史证据在 `runs/`；此索引不移动或覆盖历史产物。",
    ]
    for run in store.list("run", project_id=project["id"], limit=1000):
        rid = run["id"]
        d = run["data"]
        total = root / "runs" / rid / "report.md"
        lines.append(f"## 运行 {rid} · {d.get('status','unknown')}")
        if (total.parent / "delivery.md").is_file():
            lines.append(f"[项目交付总览](../runs/{rid}/delivery.md)")
        if total.is_file():
            lines.append(f"[总体报告](../runs/{rid}/report.md)")
        else:
            lines.append("总体报告尚未生成。")
        for node in reversed(store.list("node", parent_id=rid, limit=1000)):
            n = node["data"]
            if n.get("member_of"):
                continue
            for path in n.get("artifacts", []):
                if path.endswith("/reports/stage.md") and (root / path).is_file():
                    attempt = next(
                        (p for p in path.split("/") if p.startswith("attempt-")), ""
                    )
                    lines.append(
                        f"- [{n['definition']['title']} · 第{n.get('round',1)}轮 · {attempt}](../{path}) · {n.get('status','unknown')}"
                    )
    (folder / "index.md").write_bytes(("\n\n".join(lines) + "\n").encode("utf-8"))
