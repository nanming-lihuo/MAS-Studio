"""Confirmed runtime deliverables and independent verification of their files."""

import asyncio
import csv
import io
import json
import math
import os
import posixpath
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from . import database, execution_inputs, experiment_jobs
from .executors import (
    LOG_LIMIT,
    ExecutionLog,
    ExecutionUnavailable,
    LogLimitExceeded,
    execute,
)
from .store import now
from .config import DomainError
from .files import IGNORE, TEXT_EXTS, copy_text, file_entries, root_for
from .git_objects import manifest
from .security import digest, redact, safe_path
from .run_config import ExperimentBatch, config_for, config_identity, entry_program
from .batch_recovery import process_identity, reconcile
from .execution_workspace import execution_workspace

OUTPUT_LIMIT = 32_000_000
BINARY_OUTPUTS = {".png", ".jpg", ".jpeg", ".pdf", ".docx", ".pptx", ".npy", ".npz", ".parquet", ".bin"}


def check_pptx(content):
    """Bound and inspect a passive package before handing it to python-pptx.

    This is not an OOXML schema, rendering, or visual validation.
    """
    from lxml import etree
    from pptx import Presentation
    from .office_preview import check_package

    check_package(content)  # At most 3000 entries and 50 MB uncompressed.
    with zipfile.ZipFile(io.BytesIO(content)) as package:
        entries = package.infolist()
        names = set()
        exact_names = set()
        for entry in entries:
            name = entry.filename
            if (
                not name or name.startswith("/") or "\\" in name
                or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
                or name.casefold() in names or entry.flag_bits & 1
                or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            ):
                raise ValueError("不支持的 ZIP 条目")
            names.add(name.casefold())
            exact_names.add(name)
        if package.testzip() is not None:
            raise ValueError("压缩包内容损坏")
        for required in ("[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml"):
            package.getinfo(required)
        for entry in entries:
            if not entry.filename.lower().endswith((".xml", ".rels")):
                continue
            data = package.read(entry)
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                                     huge_tree=False, recover=False)
            tree = etree.parse(io.BytesIO(data), parser)
            if tree.docinfo.doctype:
                raise ValueError("不支持 XML 文档类型或实体")
            if entry.filename == "ppt/presentation.xml":
                namespace = "http://schemas.openxmlformats.org/presentationml/2006/main"
                root = tree.getroot()
                if root.tag != f"{{{namespace}}}presentation":
                    raise ValueError("演示文稿结构无效")
                slide_ids = root.findall(f"{{{namespace}}}sldIdLst/{{{namespace}}}sldId")
                if not 1 <= len(slide_ids) <= 500:
                    raise ValueError("幻灯片数量超出范围")
            if entry.filename.lower().endswith(".rels"):
                rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
                if tree.getroot().tag != f"{{{rel_ns}}}Relationships":
                    raise ValueError("关系文件结构无效")
                for link in tree.getroot():
                    if link.tag != f"{{{rel_ns}}}Relationship" or link.get("TargetMode", "Internal") != "Internal":
                        raise ValueError("不支持外部或异常关系")
                    target = link.get("Target", "")
                    if not target or "\\" in target or "?" in target or "#" in target or "%" in target:
                        raise ValueError("关系目标无效")
                    rel_dir = posixpath.dirname(entry.filename)
                    base = posixpath.dirname(rel_dir) if rel_dir.endswith("_rels") else ""
                    resolved = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                                  else posixpath.join(base, target))
                    if resolved.startswith("../") or resolved not in exact_names:
                        raise ValueError("关系目标缺失")
        check_package(content, for_render=True)
        presentation = Presentation(io.BytesIO(content))
        count = len(presentation.slides)
        if not 1 <= count <= 500:
            raise ValueError("幻灯片数量超出范围")
        for slide in presentation.slides:
            _ = slide.shapes  # Resolve every referenced slide, not just the list.
    return {"format": "PPTX", "package_checked": True, "parsed": True, "slides": count}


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
        if path.casefold() == entry.casefold() or any(character in path for character in "*?"):
            raise DomainError("必交产物须逐个填写文件路径，不能使用目录或通配符")
        if Path(path).suffix.lower() not in TEXT_EXTS | BINARY_OUTPUTS:
            raise DomainError("不支持的必交产物文件格式：" + path)
        safe_path(root, path)


def file_evidence(root, path, rule=None):
    target = safe_path(root, path)
    if (
        target != root.resolve() / path
        or not target.is_file()
        or not 0 < target.stat().st_size <= OUTPUT_LIMIT
    ):
        return None
    content = target.read_bytes()
    suffix = target.suffix.lower()
    info = {
        "path": path,
        "bytes": len(content),
        "sha256": digest(content),
        "download": suffix in BINARY_OUTPUTS or len(content) > LOG_LIMIT,
    }
    if suffix in BINARY_OUTPUTS:
        signatures = {
            ".png": b"\x89PNG\r\n\x1a\n",
            ".jpg": b"\xff\xd8\xff",
            ".jpeg": b"\xff\xd8\xff",
            ".pdf": b"%PDF-",
            ".npy": b"\x93NUMPY",
            ".npz": b"PK\x03\x04",
            ".pptx": b"PK\x03\x04",
            ".parquet": b"PAR1",
        }
        if not content.startswith(signatures.get(suffix, b"")):
            raise DomainError("二进制成果格式与扩展名不符：" + path)
        if suffix == ".png":
            from PIL import Image
            try:
                with Image.open(io.BytesIO(content)) as image:
                    if image.format != "PNG":
                        raise ValueError("not PNG")
                    image.verify()
                with Image.open(io.BytesIO(content)) as image:
                    image.load()
                    width, height = image.size
                    if width <= 0 or height <= 0:
                        raise ValueError("empty image")
                info["validation"] = {"format": "PNG", "width": width, "height": height,
                                      "decoded": True}
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
                raise DomainError("PNG 成果无法完整解码：" + path) from error
        elif suffix == ".pptx":
            try:
                info["validation"] = check_pptx(content)
            except Exception as error:
                # Parsing third-party packages can raise library-specific exceptions;
                # none should turn an unverified output into accepted evidence.
                raise DomainError("PPTX 成果格式无效或内容损坏：" + path) from error
        elif suffix == ".docx":
            try:
                with zipfile.ZipFile(io.BytesIO(content)) as package:
                    if sum(item.file_size for item in package.infolist()) > 100_000_000:
                        raise ValueError("解压后内容过大")
                    if package.testzip() is not None:
                        raise ValueError("压缩包内容损坏")
                    package.getinfo("[Content_Types].xml")
                    body = package.read("word/document.xml")
                if len(body) > 10_000_000 or b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
                    raise ValueError("Word 正文无效")
                document = ET.fromstring(body)
                if document.tag not in {
                    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
                    "{http://purl.oclc.org/ooxml/wordprocessingml/main}document",
                } or not any(child.tag.endswith("}body") for child in document):
                    raise ValueError("缺少 Word 正文")
                info["validation"] = {"format": "DOCX", "package_checked": True}
            except (zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, RuntimeError) as error:
                raise DomainError("DOCX 成果格式无效或内容损坏：" + path) from error
    else:
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None
        if not decoded.strip():
            return None
        if suffix == ".svg":
            try:
                if (
                    "<!DOCTYPE" in decoded.upper()
                    or ET.fromstring(decoded).tag.split("}")[-1] != "svg"
                ):
                    raise ValueError
            except (ET.ParseError, ValueError) as error:
                raise DomainError("SVG 成果结构无效：" + path) from error
    if rule and rule.exact_text is not None:
        if suffix in BINARY_OUTPUTS:
            raise DomainError("精确文本规则只适用于文本成果：" + path)
        if content != rule.exact_text.encode("utf-8"):
            raise DomainError("成果原始字节与精确文本要求不符：" + path)
        info["validation"] = {"exact_text": True}
    if rule and (
        rule.min_rows is not None
        or rule.columns
        or rule.groups is not None
        or rule.finite
        or rule.mean
    ):
        if suffix != ".csv":
            raise DomainError("行数、实验组与数值规则目前适用于 CSV：" + path)
        info["validation"] = check_csv(path, decoded, rule)
    return info, content


def check_csv(path, text, rule):
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    numbers = set(rule.finite) | rule.mean.keys()
    columns = set(rule.columns) | set(rule.group_by) | numbers
    totals = dict.fromkeys(rule.mean, 0.0)
    groups = set()
    count = 0
    try:
        if not reader.fieldnames or not columns <= set(reader.fieldnames):
            raise ValueError("缺少声明的列")
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("列名重复")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("列数与表头不一致")
            count += 1
            if rule.group_by:
                group = tuple(row[key] for key in rule.group_by)
                if not all(group):
                    raise ValueError("存在空分组")
                groups.add(group)
            for key in numbers:
                value = float(row[key])
                if not math.isfinite(value):
                    raise ValueError("含非有限数值")
                if key in totals:
                    totals[key] += value
        if rule.min_rows is not None and count < rule.min_rows:
            raise ValueError("数据行少于指定下限")
        if rule.groups is not None and len(groups) != rule.groups:
            raise ValueError(f"实验组数为 {len(groups)}，期望 {rule.groups}")
        means = {key: total / count for key, total in totals.items()} if count else {}
        if any(
            key not in means
            or not math.isclose(means[key], target, rel_tol=0, abs_tol=rule.tolerance)
            for key, target in rule.mean.items()
        ):
            raise ValueError("均值与验收标准不符")
    except (ValueError, csv.Error) as error:
        raise DomainError(f"{path} 数据验收失败：{error}") from error
    return {"rows": count, "groups": len(groups), "mean": means}


def output_path_suggestions(expected_paths, actual_paths):
    def filename_key(path):
        name = Path(path)
        return ("".join(ch for ch in name.stem.casefold() if ch.isalnum()), name.suffix.casefold())

    suggestions = {}
    for expected in expected_paths:
        matches = [path for path in actual_paths if filename_key(path) == filename_key(expected)]
        if len(matches) == 1:
            suggestions[expected] = matches[0]
    return suggestions


def resolve_output_file(scratch, expected_path, actual_paths=()):
    if (scratch / expected_path).is_file():
        return expected_path
    def filename_key(path):
        name = Path(path)
        return ("".join(ch for ch in name.stem.casefold() if ch.isalnum()), name.suffix.casefold())
    key = filename_key(expected_path)
    for p in actual_paths:
        if filename_key(p) == key and (scratch / p).is_file():
            return p
    for f in scratch.rglob("*" + Path(expected_path).suffix):
        if f.is_file() and filename_key(f) == key:
            return f.relative_to(scratch).as_posix()
    return None


def diagnose_failure(evidence, previous, configuration):
    if evidence["passed"]:
        return
    kind = evidence.setdefault("failure_kind", evidence.get("blocking", "validation_error"))
    if kind == "path_mismatch":
        evidence["blocking"] = "output_paths"
        evidence["next_action"] = "请核对实际路径。可修正交付配置补跑同一候选，或继续修复导出路径。"
        return
    if kind not in {"no_outputs", "missing_outputs", "unexpected_outputs", "candidate_modified"}:
        return
    fingerprint = digest(json.dumps({
        "configuration": configuration,
        "kind": kind,
        "batch": evidence.get("failed_batch"),
        **{key: sorted(evidence.get(key, [])) for key in (
            "missing", "unexpected_outputs", "modified_candidate_paths"
        )},
    }, ensure_ascii=False, sort_keys=True))
    count = previous.get("consecutive_failures", 1) + 1 if previous.get("failure_fingerprint") == fingerprint else 1
    evidence.update(failure_fingerprint=fingerprint, consecutive_failures=count)
    if count >= 2:
        evidence["blocking"] = "repeated_delivery_failure"
        evidence["next_action"] = "连续实跑出现相同的交付问题，已暂停自动返工。请核对日志与验收要求后继续。"


async def run_batches(
    runner,
    record,
    scratch,
    project,
    config,
    data,
    evidence,
    runtime_env,
    secrets,
    capture,
    started,
    data_env=None,
):
    explicit = bool(config.batches)
    batches = config.batches or [
        ExperimentBatch(id="main", outputs=project["delivery_outputs"])
    ]
    identity = digest(
        json.dumps(
            [
                "fresh-batch-outputs-v1",
                data.get("candidate_bytes_hash", data["candidate_version"]),
                config_identity(config),
                project["delivery_entry"],
                project["delivery_outputs"],
                *([data["execution_input"]] if data_env else []),
            ],
            sort_keys=True,
        )
    )
    previous = data.get("delivery_batches", {})
    if previous.get("pending"):
        previous = reconcile(previous)
        if previous.get("pending"):
            evidence["blocking"] = "orphan_process"
            raise DomainError("上次中断批次的进程尚未确认退出，请稍后再恢复")
        runner.update(delivery_batches=previous)
    checkpoint = (
        previous
        if previous.get("identity") == identity
        else {
            "identity": identity,
            "completed": {},
            "seconds": previous.get("seconds", 0),
            "evaluations": previous.get("evaluations", 0),
            "crash_charged_seconds": previous.get("crash_charged_seconds", 0),
        }
    )
    evidence.update(batches=[], exit_codes=[])
    for batch in batches:
        cached = checkpoint["completed"].get(batch.id) if explicit else None
        if cached:
            for item in cached:
                source = safe_path(root_for(runner.project), item["artifact"])
                if (
                    not source.is_file()
                    or source.stat().st_size != item["bytes"]
                    or digest(source.read_bytes()) != item["sha256"]
                ):
                    evidence["blocking"] = "checkpoint"
                    raise DomainError("已完成的批次产物缺失或发生变化：" + batch.id)
                target = safe_path(scratch, item["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            evidence["outputs"].extend(cached)
            evidence["batches"].append({"id": batch.id, "status": "reused"})
            continue
        existing = [
            path
            for path in batch.outputs
            if (scratch / path).exists() or (scratch / path).is_symlink()
        ]
        if existing:
            evidence["batches"].append({"id": batch.id, "status": "failed"})
            evidence["premature_outputs"] = existing
            raise DomainError(
                f"批次 {batch.id} 启动前已存在其专属成果：" + "、".join(existing)
            )
        timeout = (
            config.batch_timeout
            if project.get("execution_config")
            else data["budget"]["test_timeout"]
        )
        seconds_limit = data.get("delivery_max_seconds", config.max_seconds)
        evaluations_limit = data.get("delivery_max_evaluations", config.max_evaluations)
        if seconds_limit is not None:
            timeout = min(timeout, seconds_limit - checkpoint["seconds"])
        if timeout <= 0 or (
            evaluations_limit is not None
            and checkpoint["evaluations"] + batch.evaluations > evaluations_limit
        ):
            evidence["blocking"] = "experiment_budget"
            raise DomainError("实验执行预算已用完，请追加时长或声明求值预算后继续")
        argv = entry_program(scratch, project, [*config.args, *batch.args])
        before = time.monotonic()
        job = experiment_jobs.begin(runner, record, batch.id)
        if evidence.get("workspace_ref"):
            job["workspace_ref"] = evidence["workspace_ref"]
        runner.event(
            "experiment.job_prepared",
            "实验批次已分配任务 ID",
            record["id"],
            job_id=job["id"],
            batch=batch.id,
        )
        log_path = experiment_jobs.log_path(runner.root, job["id"])
        log_path.parent.mkdir(parents=True, exist_ok=True)
        checkpoint["evaluations"] += batch.evaluations
        checkpoint["pending"] = {
            "id": batch.id,
            "job_id": job["id"],
            "reserved_seconds": timeout,
        }
        runner.update(delivery_batches=checkpoint)
        attempt = {"id": batch.id, "job_id": job["id"], "status": "failed"}
        evidence["batches"].append(attempt)

        def record_process(pid, container_name):
            checkpoint["pending"].update(
                process=process_identity(pid),
                launch_recorded=True,
                container=container_name,
            )
            job.update(
                status="running",
                started_at=now(),
                process=checkpoint["pending"]["process"],
            )
            experiment_jobs.save(
                runner.store, runner.id, job, delivery_batches=checkpoint
            )
            runner.event(
                "experiment.job_started",
                "实验批次已启动",
                record["id"],
                job_id=job["id"],
                batch=batch.id,
            )

        def capture_job(text):
            clean = redact(text, secrets).encode("utf-8")
            with log_path.open("ab") as log:
                remaining = LOG_LIMIT - log.tell()
                log.write(
                    clean[:remaining].decode("utf-8", errors="ignore").encode("utf-8")
                )
            capture(text)

        try:
            result = await runner.guarded(
                record,
                execute(
                    project["executor"],
                    scratch,
                    data["execution_mode"],
                    timeout,
                    runtime_env=runtime_env,
                    data_env=data_env,
                    on_output=capture_job,
                    on_command=started,
                    program=argv,
                    protect_workspace=True,
                    permitted_outputs=batch.outputs,
                    permitted_directories=config.evidence_directories,
                    allow_unlisted_results=explicit,
                    working_directory=config.cwd,
                    on_spawn=record_process,
                ),
            )
            evidence["exit_codes"].extend(result["exit_codes"])
            job["exit_codes"] = result["exit_codes"]
            process_failed = any(result["exit_codes"]) or not result["exit_codes"]
            if process_failed:
                evidence.update(
                    failure_kind="process_error", failed_batch=batch.id,
                    error="交付入口执行失败，请查看退出码和该批次原始日志。",
                )
            modified = []
            unexpected = []
            missing = [path for path in batch.outputs if not (scratch / path).is_file()]
            if result.get("integrity_changes"):
                changes = result["integrity_changes"]
                source_paths = set(file_entries(Path(data["candidate_snapshot"])))
                modified = [path for path in changes if path in source_paths]
                unexpected = [path for path in changes if path not in source_paths]
                missing = [
                    path for path in batch.outputs if not (scratch / path).is_file()
                    or any(path.casefold() == actual.casefold() for actual in unexpected)
                ]
                unauthorized_unexpected = [
                    p
                    for p in unexpected
                    if not (
                        p.startswith("results/")
                        or "/results/" in p
                        or Path(p).suffix.lower()
                        in {".svg", ".csv", ".png", ".md", ".json", ".txt"}
                    )
                ]
                evidence["unexpected_outputs"] = unexpected
                evidence["modified_candidate_paths"] = modified
                suggestions = output_path_suggestions(missing, unexpected)
                evidence["path_suggestions"] = suggestions
                if not process_failed and (modified or unauthorized_unexpected or missing):
                    mismatch = (
                        missing and not modified and len(suggestions) == len(missing)
                        and len(set(suggestions.values())) == len(missing) == len(unexpected)
                    )
                    evidence.update(
                        failure_kind=("candidate_modified" if modified else "path_mismatch" if mismatch else "unexpected_outputs"),
                        failed_batch=batch.id,
                    )
                    details = []
                    if modified:
                        details.append("实跑修改了候选文件：" + "、".join(modified))
                    if unauthorized_unexpected:
                        details.append("实跑写出了未声明的路径：" + "、".join(unauthorized_unexpected))
                    if missing:
                        details.append("缺少配置中的 " + str(len(missing)) + " 项必交成果")
                    evidence["error"] = "。".join(details)
            if modified or process_failed:
                return
            outputs = []
            total_size = 0
            for path in batch.outputs:
                item = file_evidence(scratch, path, config.output_checks.get(path))
                if not item:
                    evidence["missing"].append(path)
                    continue
                info, content = item
                total_size += len(content)
                if total_size > 96_000_000:
                    raise DomainError("单批成果总量超过 96 MB")
                if any(
                    secret and secret.encode("utf-8") in content for secret in secrets
                ):
                    raise DomainError("必交产物含凭据，请修复导出程序后重新验收")
                outputs.append((info, content))
            if evidence["missing"]:
                kind = evidence.get("failure_kind") or ("missing_outputs" if outputs else "no_outputs")
                evidence.update(failure_kind=kind, failed_batch=batch.id)
                evidence["error"] = (
                    "入口已正常退出，但本批次没有有效必交成果。" if kind == "no_outputs"
                    else "入口已正常退出，但本批次仍缺少有效必交成果。"
                )
                return
            saved = []
            for item, content in outputs:
                item["artifact"] = runner.artifact(
                    record, "outputs/" + item["path"], content
                )
                saved.append(item)
            checkpoint["completed"][batch.id] = saved
            evidence["outputs"].extend(saved)
            attempt["status"] = "passed"
        except asyncio.CancelledError:
            job["status"] = "cancelled"
            raise
        finally:
            if job["status"] != "cancelled":
                job["status"] = (
                    "completed" if attempt["status"] == "passed" else "failed"
                )
            job["ended_at"] = now()
            checkpoint.pop("pending", None)
            checkpoint["seconds"] += round(time.monotonic() - before, 3)
            experiment_jobs.save(
                runner.store, runner.id, job, delivery_batches=checkpoint
            )
            runner.event(
                "experiment.job_finished",
                "实验批次已结算",
                record["id"],
                job_id=job["id"],
                batch=batch.id,
                status=job["status"],
            )
    by_path = {item["path"]: item for item in evidence["outputs"]}
    for path, rule in config.output_checks.items():
        if rule.source_files:
            by_path[path]["sources"] = [
                {"path": source, "sha256": by_path[source]["sha256"]}
                for source in rule.source_files
            ]
    evidence["passed"] = True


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
    output = ExecutionLog(runner.root, secrets)

    def capture(text):
        text = output.capture(text)
        runner.event("test.output", text[-2000:], record["id"])

    def started(command):
        evidence.setdefault("commands", []).append(command)
        runner.event(
            "test.command_started", "运行交付入口", record["id"], command=command
        )

    try:
        with execution_workspace(runner.root, preserve=bool(config_for(project).evidence_directories)) as scratch:
            if config_for(project).evidence_directories:
                evidence["workspace_ref"] = scratch.relative_to(root_for(runner.project)).as_posix()
                evidence["evidence_directories"] = config_for(project).evidence_directories
            copy_text(Path(data["candidate_snapshot"]), scratch)
            data_env = execution_inputs.stage(runner.store, data, scratch)
            if data_env:
                evidence["execution_input"] = data["execution_input"]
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
            await run_batches(
                runner,
                record,
                scratch,
                project,
                config_for(project),
                data,
                evidence,
                runtime_env,
                secrets,
                capture,
                started,
                data_env,
            )
    except asyncio.CancelledError:
        interrupted = True
        evidence["error"] = "交付入口运行已中断"
    except LogLimitExceeded as exc:
        evidence.update(error=str(exc), log_truncated=True)
    except asyncio.TimeoutError:
        evidence.update(
            error="交付入口运行超时，已保留通过的批次", blocking="execution_timeout"
        )
    except ExecutionUnavailable as exc:
        evidence.update(error=str(exc), blocking="environment")
    except (DomainError, OSError) as exc:
        evidence["error"] = str(exc) or "交付入口运行超时"
    finally:
        payload = output.finish()
        if output.truncated:
            evidence["log_truncated"] = True
        if evidence.get("commands"):
            evidence["log"] = runner.artifact(
                record, "logs/delivery-execution.txt", payload
            )
        if not interrupted:
            diagnose_failure(evidence, data.get("delivery_check") or {}, {
                "entry": entry, "outputs": project["delivery_outputs"],
                "execution": project.get("execution_config"),
                "mode": data.get("execution_mode"),
            })
        runner.update(delivery_check=evidence)
    if evidence["passed"]:
        message = "交付入口运行成功，已归档本次生成的必交产物"
    elif evidence.get("blocking") == "environment":
        message = "交付入口未能执行（环境）：" + evidence.get(
            "error", "执行环境未就绪，源码与成果未被评估。"
        )
    else:
        message = "交付成果验收未通过。" + evidence.get(
            "error", "请查看运行日志和缺失产物。"
        )
    if evidence.get("next_action"):
        message += " " + evidence["next_action"]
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
                f"可编辑的项目工作目录 `{root / 'workspace'}`。",
                (
                    f"交付快照 `{version.name}` 由 Git 对象保存，可在「项目概览 → 交付版本」下载。"
                    if manifest(version)
                    else f"该次交付的代码目录 `{version}`。"
                ),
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
                f"该次候选快照标识 `{Path(data.get('candidate_snapshot', runner.work)).name}`。",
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
        project = runner.project["data"]
        config = config_for(project)
        if check.get("review_version"):
            lines.append("最终 Word 已通过独立审阅，版本 `" + check["review_version"] + "`。")
        else:
            lines.append(
                f"执行器 `{project['executor']}`，执行模式 `{data['execution_mode']}`，入口 `{check['entry']}`。"
            )
            lines.append("以下是确认的执行配置，参数数组按顺序传递给入口。")
            lines.append(
                "```json\n" + config.model_dump_json(indent=2, exclude_none=True) + "\n```"
            )
        if usage := data.get("delivery_batches"):
            lines.append(
                f"累计执行耗时 {usage['seconds']:.3f} 秒，已预留 {usage['evaluations']} 次声明求值。"
            )
        if "entry" in check:
            lines.append(f"运行退出码 `{check.get('exit_codes', [])}`。")
        if check.get("error"):
            lines.append(check["error"])
        for batch in check.get("batches", []):
            lines.append(f"- 批次 `{batch['id']}` · {batch['status']}")
        for item in check["outputs"]:
            link(item["path"], item["artifact"])
            lines.append(f"  {item['bytes']} 字节，SHA-256 `{item['sha256']}`。")
            if item.get("validation"):
                lines.append(
                    "  数据核验 `"
                    + json.dumps(item["validation"], ensure_ascii=False)
                    + "`。"
                )
            for source in item.get("sources", []):
                lines.append(
                    f"  声明的同次运行数据来源 `{source['path']}`，SHA-256 `{source['sha256']}`。"
                )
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
