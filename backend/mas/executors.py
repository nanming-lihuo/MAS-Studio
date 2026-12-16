"""Allowlisted build/test adapters. Local mode is trusted execution, never called a sandbox."""

import asyncio
import codecs
import os
import re
import signal
import shutil
import sys
import uuid
import xml.etree.ElementTree as ET
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile
from .config import DomainError
from .security import redact, safe_path
from .files import IGNORE

IMAGES = {
    "python": os.environ.get("MAS_DOCKER_PYTHON_IMAGE", "python:3.10-slim"),
    "node": os.environ.get("MAS_DOCKER_NODE_IMAGE", "node:22-alpine"),
    "java": os.environ.get("MAS_DOCKER_JAVA_IMAGE", "maven:3.9-eclipse-temurin-21"),
}
LOG_LIMIT = 2_000_000


class ExecutionLog:
    def __init__(self, directory, secrets=()):
        self.file = TemporaryFile(dir=directory)
        self.secrets = secrets
        self.truncated = False

    def capture(self, text):
        clean = redact(text, self.secrets)
        data = clean.encode("utf-8")
        remaining = LOG_LIMIT - self.file.tell()
        if len(data) > remaining:
            self.truncated = True
            data = data[:remaining].decode("utf-8", errors="ignore").encode("utf-8")
        self.file.write(data)
        self.file.flush()
        return clean

    def finish(self):
        with self.file:
            self.file.seek(0)
            return self.file.read()


class LogLimitExceeded(DomainError):
    def __init__(self):
        super().__init__("执行日志超过 2 MB 上限")


class ExecutionUnavailable(DomainError):
    """Execution prerequisites need attention outside the candidate code."""


def execution_manifest(work, permitted=(), protected=None):
    """Track files outside tool caches and explicitly designated output paths."""
    entries = {}
    root = work.resolve()
    cache_parents = {
        parent.as_posix() for name in (protected or {}) for parent in Path(name).parents
    }
    for directory, folders, files in os.walk(work, followlinks=False):
        for name in folders[:]:
            path = Path(directory) / name
            key = path.relative_to(work).as_posix()
            cache_name = name if protected is None else name.casefold()
            if cache_name in IGNORE and key not in cache_parents:
                folders.remove(name)
            elif path.is_symlink() or not path.resolve().is_relative_to(root):
                entries[path.relative_to(work).as_posix()] = ("link",)
                folders.remove(name)
        for name in files:
            path = Path(directory) / name
            relative = path.relative_to(work).as_posix()
            if path.is_symlink() or not path.is_file():
                entries[relative] = ("nonregular",)
                continue
            if (
                protected is not None
                and relative in permitted
                and relative not in protected
            ):
                continue
            with path.open("rb") as stream:
                checksum = sha256()
                while block := stream.read(65536):
                    checksum.update(block)
                entries[relative] = (stream.tell(), checksum.hexdigest())
    return entries


async def read_output(process, callback, secrets):
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    output = []
    pending = []
    size = 0
    interrupted = True

    def emit(text):
        value = redact(text, secrets)
        output.append(value)
        if callback:
            callback(value)

    try:
        while chunk := await process.stdout.read(8192):
            remaining = LOG_LIMIT - size
            decoded = decoder.decode(chunk[:remaining])
            size += len(chunk)
            complete, sep, tail = decoded.rpartition("\n")
            if sep:
                pending.append(complete + sep)
                emit("".join(pending))
                pending.clear()
                decoded = tail
            pending.append(decoded)
            if size > LOG_LIMIT:
                raise LogLimitExceeded()
        interrupted = False
    finally:
        tail = "".join(pending) + decoder.decode(b"", final=True)
        if tail:
            for secret in secrets if interrupted else ():
                if secret and len(secret) > 5:
                    length = next(
                        (
                            i
                            for i in range(len(secret) - 1, 5, -1)
                            if tail.endswith(secret[:i])
                        ),
                        0,
                    )
                    if length:
                        tail = tail[:-length] + "[已脱敏]"
            emit(tail)
    await process.wait()
    return "".join(output)


async def preflight(executor, mode):
    if mode == "trusted_local":
        if not capabilities().get(executor, {}).get("available"):
            raise ExecutionUnavailable("缺少所选语言的构建/测试环境")
        return
    docker = shutil.which("docker")
    if not docker:
        raise ExecutionUnavailable(
            "隔离执行缺少 Docker，请安装启动 Docker Desktop 或明确选择可信本地执行"
        )
    process = await asyncio.create_subprocess_exec(
        docker,
        "image",
        "inspect",
        IMAGES[executor],
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        code = await asyncio.wait_for(process.wait(), 15)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise ExecutionUnavailable("Docker 环境检查超时") from None
    if code:
        raise ExecutionUnavailable(
            "隔离执行环境待配置：启动 Docker，并提前准备镜像 " + IMAGES[executor]
        )


def container_commands(executor, workspace, name, program=None):
    work = Path(workspace)
    if program:
        tests = [program]
    elif executor == "python":
        if not list((work / "tests").glob("test*.py")):
            raise DomainError("没有可执行 Python unittest 用例")
        tests = [["python", "-m", "unittest", "discover", "-s", "tests", "-v"]]
    elif executor == "java":
        tests = [["mvn", "-o", "-B", "test"]]
    else:
        import json

        package = work / "package.json"
        scripts = (
            json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
            if package.exists()
            else {}
        )
        if "test" in scripts:
            tests = ([["npm", "run", "build"]] if "build" in scripts else []) + [
                ["npm", "test"]
            ]
        else:
            files = [
                p.relative_to(work).as_posix()
                for p in (work / "tests").glob("*.test.*")
            ]
            if not files:
                raise DomainError("没有 Node 测试文件")
            tests = [["node", "--test", *files]]
    base = [
        shutil.which("docker") or "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--cpus",
        "1",
        "--memory",
        "512m",
        "--pids-limit",
        "128",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "1000:1000",
        "--tmpfs",
        "/tmp:rw,exec,size=128m",
        "--mount",
        "type=bind,source=" + str(work.resolve()) + ",target=/workspace",
        "--workdir",
        "/workspace",
        "--env",
        "CI=true",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "PYTHONPATH=/workspace",
        IMAGES[executor],
    ]
    return [base + test for test in tests]


def capabilities():
    return {
        "python": {"available": True, "path": sys.executable},
        "node": {"available": bool(shutil.which("node")), "path": shutil.which("node")},
        "java": {
            "available": bool(shutil.which("mvn")),
            "path": shutil.which("mvn"),
            "java": shutil.which("java"),
        },
        "docker": {
            "available": bool(shutil.which("docker")),
            "path": shutil.which("docker"),
        },
    }


def commands(executor, workspace):
    work = Path(workspace)
    if executor == "python":
        if not list((work / "tests").glob("test*.py")):
            raise DomainError("没有可执行 Python unittest 用例")
        return [[sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]]
    if executor == "node":
        node = shutil.which("node")
        if not node:
            raise DomainError("缺少 Node.js 执行环境")
        import json

        package = work / "package.json"
        if package.exists():
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
            if "test" in scripts:
                npm = shutil.which("npm.cmd") or shutil.which("npm")
                if not npm:
                    raise DomainError("缺少 npm")
                return [[npm, "run", "build"]] * ("build" in scripts) + [[npm, "test"]]
        tests = [
            str(p.relative_to(work)) for p in sorted((work / "tests").glob("*.test.*"))
        ]
        if not tests:
            raise DomainError(
                "没有 Node 测试文件：tests/*.test.js 或 package.json test 脚本"
            )
        return [[node, "--test", *tests]]
    if executor == "java":
        mvn = shutil.which("mvn.cmd") or shutil.which("mvn")
        if not mvn:
            raise DomainError(
                "缺少 Maven；请安装并加入 PATH，或配置可用的 Java/Maven 环境"
            )
        if not (work / "pom.xml").exists():
            raise DomainError("Java 项目缺少 pom.xml")
        return [[mvn, "-B", "test"]]
    raise DomainError("不支持的执行环境")


async def execute(
    executor,
    workspace,
    mode,
    timeout=120,
    on_output=None,
    runtime_env=None,
    on_command=None,
    python_launch=None,
    program=None,
    protect_workspace=False,
    permitted_outputs=(),
    permitted_directories=(),
    allow_unlisted_results=True,
    working_directory="",
    on_spawn=None,
    data_env=None,
):
    await preflight(executor, mode)
    if mode != "trusted_local" and data_env:
        raise DomainError("CSV 原件执行输入当前只支持可信本地模式")
    if mode != "trusted_local" and runtime_env:
        raise DomainError(
            "隔离执行当前禁止联网，MySQL 任务请选择明确授权的可信本地模式"
        )
    work = Path(workspace)
    directory_prefixes = tuple(
        safe_path(work, name).relative_to(work.resolve()).as_posix() + "/"
        for name in permitted_directories
    )
    cwd = (work / working_directory).resolve()
    if not cwd.is_relative_to(work.resolve()) or not cwd.is_dir():
        raise DomainError("执行工作目录不存在或超出工作区")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "PATH",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "COMSPEC",
            "JAVA_HOME",
        }
    }
    env.update(
        PYTHONIOENCODING="utf-8",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(work),
        CI="true",
        NO_COLOR="1",
    )
    env.update(data_env or {})
    env.update(
        {
            k: str(v)
            for k, v in (runtime_env or {}).items()
            if k
            in {
                "MYSQL_HOST",
                "MYSQL_PORT",
                "MYSQL_DATABASE",
                "MYSQL_USER",
                "MYSQL_PASSWORD",
            }
        }
    )
    container_name = (
        "mas-test-" + uuid.uuid4().hex[:16] if mode != "trusted_local" else None
    )
    logs = []
    codes = []
    if program:
        if container_name:
            cmds = container_commands(executor, work, container_name, program)
        else:
            binary = sys.executable if executor == "python" else shutil.which("node")
            cmds = [[binary, *program[1:]]]
    elif python_launch:
        if executor != "python" or mode != "trusted_local":
            raise DomainError("自定义 Python 验收入口仅适用于可信本地执行")
        command, extra_env = python_launch
        cmds = [command]
        env.update(extra_env)
    elif container_name:
        cmds = container_commands(executor, work, container_name)
    else:
        cmds = commands(executor, work)
    report_suffix = "mas-" + uuid.uuid4().hex if executor == "java" else None
    if report_suffix:
        cmds = [
            command + ["-Dsurefire.reportNameSuffix=" + report_suffix]
            for command in cmds
        ]
    if container_name and working_directory:
        for command in cmds:
            command[command.index("--workdir") + 1] = (
                "/workspace/" + cwd.relative_to(work.resolve()).as_posix()
            )
    before = execution_manifest(work, permitted_outputs) if protect_workspace else {}
    integrity_changes = []
    for command in cmds:
        # Windows .cmd execution is restricted to the resolved npm/mvn executable and fixed arguments.
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **({"start_new_session": True} if os.name != "nt" else {}),
        )
        try:
            if on_spawn:
                on_spawn(process.pid, container_name)
            if on_command:
                on_command(command)

            log = await asyncio.wait_for(
                read_output(
                    process, on_output, [(runtime_env or {}).get("MYSQL_PASSWORD", "")]
                ),
                timeout,
            )
            code = process.returncode
        except BaseException:
            if os.name == "nt":
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(killer.wait(), 5)
                except asyncio.TimeoutError:
                    killer.kill()
                    if process.returncode is None:
                        process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(process.communicate(), 5)
            except asyncio.TimeoutError:
                pass
            if container_name:
                cleanup = await asyncio.create_subprocess_exec(
                    shutil.which("docker"),
                    "rm",
                    "-f",
                    container_name,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(cleanup.wait(), 5)
                except asyncio.TimeoutError:
                    cleanup.kill()
            raise
        logs.append(log)
        codes.append(code)
        if protect_workspace:
            after = execution_manifest(work, permitted_outputs, protected=before)
            integrity_changes = sorted(
                path
                for path in before.keys() | after.keys()
                if before.get(path) != after.get(path)
                and not (
                    path not in before
                    and after.get(path, (None,))[0] not in ("link", "nonregular")
                    and path.startswith(directory_prefixes)
                )
                and not (
                    allow_unlisted_results
                    and path not in before
                    and after.get(path, (None,))[0] not in ("link", "nonregular")
                    and (
                        path.startswith("results/")
                        or "/results/" in path
                        or Path(path).suffix.lower()
                        in {".csv", ".svg", ".png", ".jpg", ".json", ".md", ".txt"}
                    )
                )
            )
        if code or integrity_changes:
            break
    log = "\n".join(logs)
    count = 0
    skipped = 0
    report_errors = 0
    if executor == "python":
        match = re.search(r"Ran (\d+) tests?", log)
        count = int(match[1]) if match else 0
        skip = re.search(r"skipped=(\d+)", log)
        skipped = int(skip[1]) if skip else 0
    elif executor == "node":
        test_log = logs[-1] if len(codes) == len(cmds) else ""
        match = re.search(r"(?:#|ℹ) tests (\d+)", test_log) or re.search(
            r"(\d+) passed", test_log
        )
        count = int(match[1]) if match else 0
        skip = re.search(r"(?:#|ℹ) skipped (\d+)", test_log)
        skipped = int(skip[1]) if skip else 0
    elif executor == "java":
        for p in work.glob(f"**/TEST-*-{report_suffix}.xml"):
            if not p.is_file() or not p.resolve().is_relative_to(work.resolve()):
                continue
            try:
                tree = ET.parse(p).getroot()
                count += int(tree.get("tests", 0))
                skipped += int(tree.get("skipped", 0))
                report_errors += int(tree.get("failures", 0)) + int(
                    tree.get("errors", 0)
                )
            except (ET.ParseError, ValueError, OSError):
                report_errors += 1
                log += f"\n无法解析本次测试报告 {p.name}"
    if integrity_changes:
        log += (
            "\n验收期间工作区内容发生变化：" + "、".join(integrity_changes[:30])
            + "。测试或脚本产生的中间文件请写入 scratch/ 目录，不要改写候选或交付文件。"
        )
    return {
        "passed": bool(codes)
        and all(c == 0 for c in codes)
        and (bool(program) or count > skipped)
        and not report_errors
        and not integrity_changes,
        "exit_codes": codes,
        "total": count,
        "skipped": skipped,
        "commands": cmds[: len(codes)],
        "log": log,
        "mode": mode,
        **({"integrity_changes": integrity_changes[:30]} if protect_workspace else {}),
    }
