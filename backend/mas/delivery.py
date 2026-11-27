"""Confirmed runtime deliverables and independent verification of their files."""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from . import database
from .executors import LOG_LIMIT, LogLimitExceeded, execute
from .store import now
from .config import DomainError
from .files import IGNORE, TEXT_EXTS, copy_text, root_for
from .security import digest, redact, safe_path


def validate_delivery(root, entry, outputs, executor):
    if bool(entry) != bool(outputs):
        raise DomainError("请同时指定验收运行入口和必交产物")
    if not entry:
        return
    allowed = {"python": {".py"}, "node": {".js", ".mjs", ".cjs"}}
    if Path(entry).suffix.lower() not in allowed.get(executor, set()):
        raise DomainError("验收运行入口须为所选 Python 或 Node.js 的脚本路径")
    if len({path.casefold() for path in outputs}) != len(outputs):
        raise DomainError("必交产物路径重复")
    if any(
        not path
        or len(path) > 500
        or path.startswith(("/", "-", "."))
        or "\\" in path
        or any(segment.casefold() in IGNORE for segment in Path(path).parts)
        for path in [entry, *outputs]
    ):
        raise DomainError("运行入口和产物须使用工作区相对路径")
    safe_path(root, entry)
    for path in outputs:
        if (
            Path(path).suffix.lower() not in TEXT_EXTS
            or path.casefold() == entry.casefold()
        ):
            raise DomainError("必交产物需要独立的文本文件路径")
        safe_path(root, path)


def file_evidence(root, path):
    target = safe_path(root, path)
    if (
        target != root.resolve() / path
        or not target.is_file()
        or not 0 < target.stat().st_size <= 500_000
    ):
        return None
    content = target.read_bytes()
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.strip():
        return None
    return {"path": path, "bytes": len(content), "sha256": digest(content)}, content


async def verify(runner):
    project = runner.project["data"]
    entry = project.get("delivery_entry")
    if not entry:
        return True
    data = runner.data()
    round_number = data.get("round", 1)
    record = runner.ensure_node(
        {
            "id": f"delivery_execution_r{round_number}",
            "kind": "report",
            "title": "运行成果验收",
            "role": "实跑已评审与测试的冻结候选，归档必交产物",
            "agent_id": "platform",
            "mode": "single",
            "depends_on": [
                r["data"]["stage_id"]
                for r in runner.records()
                if r["data"].get("code_version") == data["candidate_version"]
                and r["data"]["definition"]["kind"] in {"review", "tests"}
            ],
        },
        round_number,
    )
    runner.store.patch(
        record["id"],
        {
            "status": "running",
            "started_at": now(),
            "ended_at": None,
            "interrupt_requested": False,
            "attempt": record["data"].get("attempt", 0) + 1,
        },
    )
    evidence = {
        "entry": entry,
        "code_version": data["candidate_version"],
        "outputs": [],
        "missing": [],
        "passed": False,
    }
    runtime_env = database.environment(runner.store, runner.id)
    secrets = [*runner.providers.secrets(), runtime_env.get("MYSQL_PASSWORD", "")]
    interrupted = False
    output = TemporaryFile(dir=runner.root)

    def capture(text):
        text = redact(text, secrets)
        chunk = text.encode("utf-8")
        remaining = LOG_LIMIT - output.tell()
        if len(chunk) > remaining:
            evidence["log_truncated"] = True
            chunk = chunk[:remaining].decode("utf-8", errors="ignore").encode("utf-8")
        output.write(chunk)
        output.flush()
        runner.event("test.output", text[-2000:], record["id"])

    def started(command):
        evidence.setdefault("commands", []).append(command)
        runner.event(
            "test.command_started", "运行交付入口", record["id"], command=command
        )

    try:
        with TemporaryDirectory(prefix=".delivery-", dir=runner.root) as temporary:
            scratch = Path(temporary)
            copy_text(Path(data["candidate_snapshot"]), scratch)
            expected = project["delivery_outputs"]
            published = root_for(runner.project) / "workspace"
            candidate_conflicts = [
                path for path in expected if safe_path(scratch, path).exists()
            ]
            workspace_conflicts = [
                path for path in expected if safe_path(published, path).exists()
            ]
            collisions = [
                path
                for path in expected
                if path in candidate_conflicts or path in workspace_conflicts
            ]
            if collisions:
                evidence.update(
                    conflicting_outputs=collisions,
                    candidate_conflicts=candidate_conflicts,
                    workspace_conflicts=workspace_conflicts,
                )
                if workspace_conflicts:
                    raise DomainError(
                        "项目工作目录占用了必交产物路径。请移动同名文件后继续。若调整输出路径，请重新确认配置并开启新运行。冲突文件："
                        + "、".join(workspace_conflicts)
                    )
                raise DomainError(
                    "必交产物路径已被源码或工作目录占用：" + "、".join(collisions)
                )
            if not safe_path(scratch, entry).is_file():
                raise DomainError("冻结候选缺少验收运行入口")
            result = await runner.guarded(
                record,
                execute(
                    project["executor"],
                    scratch,
                    data["execution_mode"],
                    data["budget"]["test_timeout"],
                    runtime_env=runtime_env,
                    on_output=capture,
                    on_command=started,
                    program=[project["executor"], "./" + entry],
                    protect_workspace=True,
                    permitted_outputs=expected,
                ),
            )
            evidence["commands"] = result["commands"]
            evidence["exit_codes"] = result["exit_codes"]
            if result.get("integrity_changes"):
                evidence["error"] = "实跑修改了候选文件：" + "、".join(
                    result["integrity_changes"]
                )
            outputs = {}
            for path in expected:
                item = file_evidence(scratch, path)
                if item:
                    decoded = item[1].decode("utf-8")
                    if decoded != redact(decoded, secrets):
                        raise DomainError("必交产物含凭据，请修复导出程序后重新验收")
                    outputs[path] = item
                else:
                    evidence["missing"].append(path)
            if result["passed"] and not evidence["missing"]:
                for path, (item, content) in outputs.items():
                    item["artifact"] = runner.artifact(
                        record, "outputs/" + path, content
                    )
                    evidence["outputs"].append(item)
                evidence["passed"] = True
    except asyncio.CancelledError:
        interrupted = True
        evidence["error"] = "交付入口运行已中断"
    except LogLimitExceeded as exc:
        evidence.update(error=str(exc), log_truncated=True)
    except (DomainError, OSError, asyncio.TimeoutError) as exc:
        evidence["error"] = str(exc) or "交付入口运行超时"
    finally:
        with output:
            if evidence.get("commands"):
                output.seek(0)
                evidence["log"] = runner.artifact(
                    record, "logs/delivery-execution.txt", output.read()
                )
        runner.update(delivery_check=evidence)
    message = (
        "交付入口运行成功，已归档本次生成的必交产物"
        if evidence["passed"]
        else (
            "交付成果验收未通过。" + evidence.get("error", "请查看运行日志和缺失产物。")
        )
    )
    runner.store.patch(
        record["id"],
        {
            "status": (
                "interrupted"
                if interrupted
                else "completed" if evidence["passed"] else "needs_input"
            ),
            "summary": message,
            "ended_at": now(),
        },
    )
    runner.stage_report(record)
    if interrupted:
        raise asyncio.CancelledError
    if not evidence["passed"]:
        runner.update(status="needs_input", message=message)
    return evidence["passed"]


def write_overview(runner, data, evidence, status):
    root = root_for(runner.project)
    lines = [
        "# 项目交付总览",
        status,
        data.get("message", ""),
        f"冻结候选 `{data['candidate_version']}`",
        "[运行总报告](report.md)",
    ]
    if data["status"] == "passed":
        version = (
            root
            / "versions"
            / (data.get("delivery_snapshot_id") or data["candidate_version"])
        )
        lines.extend(
            [
                "## 代码位置",
                f"该次交付的代码目录 `{version}`。",
                f"可编辑的项目工作目录 `{root / 'workspace'}`。",
            ]
        )
        if data.get("delivery_snapshot_sha256"):
            lines.append(
                f"完整交付快照 SHA-256 `{data['delivery_snapshot_sha256']}`，包含本次交付的源码和测试。"
            )
    else:
        lines.extend(
            [
                "## 候选代码",
                f"该次候选快照 `{data.get('candidate_snapshot', runner.work)}`。",
            ]
        )

    def link(label, path):
        relative = Path(os.path.relpath(root / path, runner.root)).as_posix()
        lines.append(f"- [{label}]({relative})")

    if evidence["usage"]:
        link("项目使用说明", evidence["usage"])
    if evidence["test_log"]:
        link("本次测试原始日志", evidence["test_log"])
    lines.append("## 本次实跑成果归档")
    if check := data.get("delivery_check"):
        lines.append("在候选代码根目录运行以下命令。")
        interpreter = (
            "python" if runner.project["data"]["executor"] == "python" else "node"
        )
        lines.append(f'```text\n{interpreter} "./{check["entry"]}"\n```')
        lines.append(f"运行退出码 `{check.get('exit_codes', [])}`。")
        if check.get("error"):
            lines.append(check["error"])
        for item in check["outputs"]:
            link(item["path"], item["artifact"])
            lines.append(f"  {item['bytes']} 字节，SHA-256 `{item['sha256']}`。")
        for path in check["missing"]:
            lines.append(f"- 待生成 `{path}`")
        if check.get("log"):
            link(
                (
                    "实跑原始日志（已截断）"
                    if check.get("log_truncated")
                    else "实跑原始日志"
                ),
                check["log"],
            )
    elif runner.project["data"].get("delivery_entry"):
        lines.append("交付入口已有配置，实跑验收尚未完成。")
    else:
        lines.append(
            "此运行记录了代码测试。生成数据或报表的任务可配置交付入口及必交产物。"
        )
    (runner.root / "delivery.md").write_text(
        "\n\n".join(lines) + "\n", encoding="utf-8"
    )
