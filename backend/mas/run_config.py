"""Structured execution settings shared by draft checks and delivery."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config import DomainError
from .security import safe_path
import os
from pathlib import Path
import re
from typing import Literal

# Directly stated runtime outcomes can be caught even when no assistant was used.
# Requirements that live in imported material are made explicit by the confirmed plan.
RUN_DELIVERY = re.compile(
    r"(?:正式|全量|完整|实际)\s*(?:运行|执行|跑完|跑出|跑一遍).{0,24}(?:实验|基准|评测)"
    r"|(?:提供|生成|输出|提交|交付|给出|拿到|保存|导出|绘制).{0,14}"
    r"(?:实验结果|实验数据|收敛(?:曲线|图)|统计表|统计图|结果图|对比图|CSV\s*(?:文件|数据|表格))"
    r"|(?:执行|运行|完成).{0,12}(?:全量|正式)\s*(?:对比)?实验|实际实验数据"
    r"|(?:run|execute)\s+(?:the\s+)?(?:full|formal)\s+(?:experiments?|benchmarks?)",
    re.I,
)
DELIVERY_NEGATION = re.compile(r"暂不|无需|不需要|不用|不必|不要|不要求|不(?:执行|运行|跑|生成|交付)|\b(?:do not|no need to)\b", re.I)


def delivery_required(project):
    mode = project.get("delivery_mode", "auto")
    return bool(
        project.get("delivery_entry")
        or mode == "required"
        or (
            mode == "auto"
            and any(
                RUN_DELIVERY.search(clause) and not DELIVERY_NEGATION.search(clause)
                for key in ("task", "standards")
                for clause in re.split(r"[，。；;\n]+|\.\s+", project.get(key) or "")
            )
        )
    )


def delivery_gap(project):
    if delivery_required(project) and not (
        project.get("delivery_entry") and project.get("delivery_outputs")
    ):
        return (
            "需求要求实跑成果。请确认运行入口和必交产物，或明确选择先开发并验收代码。"
        )
    if project.get("delivery_mode", "auto") != "code":
        explicit_png = any(
            re.search(r"(?:生成|输出|交付|提供|保存|导出|绘制|generate|export|deliver|save|produce).{0,40}(?<![A-Za-z])PNG(?![A-Za-z])", clause, re.I)
            and not DELIVERY_NEGATION.search(clause)
            for key in ("task", "standards")
            for clause in re.split(r"[，,。；;\n]+", project.get(key) or "")
        )
        if explicit_png and not any(Path(path).suffix.lower() == ".png" for path in project.get("delivery_outputs", [])):
            return "需求明确要求 PNG，但必交产物尚未包含 .png 文件；请由领航补齐实际生成路径后再正式运行。"
    return ""


def delivery_complete(run, project):
    config = {
        **run.get("project_snapshot", project),
        **(run.get("delivery_supplement") or {}),
    }
    check = run.get("delivery_check") or {}
    return run.get("status") == "passed" and not delivery_gap(config) and (
        not delivery_required(config)
        or bool(
            check.get("passed")
            and check.get("code_version") == run.get("candidate_version")
        )
    )


class OutputCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    exact_text: str | None = Field(default=None, max_length=10000)
    min_rows: int | None = Field(default=None, ge=0)
    columns: list[str] = Field(default_factory=list, max_length=100)
    group_by: list[str] = Field(default_factory=list, max_length=12)
    groups: int | None = Field(default=None, ge=1)
    finite: list[str] = Field(default_factory=list, max_length=100)
    mean: dict[str, float] = Field(default_factory=dict, max_length=40)
    tolerance: float = Field(default=1e-8, ge=0)
    source_files: list[str] = Field(default_factory=list, max_length=12)


class ExperimentBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    args: list[str] = Field(default_factory=list, max_length=50)
    outputs: list[str] = Field(min_length=1, max_length=30)
    evaluations: int = Field(default=0, ge=0)


class ExecutionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cwd: str = Field(default="", max_length=500)
    args: list[str] = Field(default_factory=list, max_length=50)
    dependencies: list[str] = Field(default_factory=list, max_length=30)
    evidence_directories: list[str] = Field(default_factory=list, max_length=8)
    short_args: list[str] | None = Field(default=None, max_length=50)
    batch_timeout: int = Field(default=300, ge=5, le=86400)
    max_seconds: int | None = Field(default=None, ge=1, le=604800)
    max_evaluations: int | None = Field(default=None, ge=1)
    batches: list[ExperimentBatch] = Field(default_factory=list, max_length=40)
    output_checks: dict[str, OutputCheck] = Field(default_factory=dict, max_length=30)

    @model_validator(mode="after")
    def validate_batches(self):
        for path in self.evidence_directories:
            if (not path or len(path) > 300 or path.startswith(("/", ".", "-"))
                    or "\\" in path or ":" in path
                    or any(not part or part in {".", ".."} for part in path.split("/"))):
                raise ValueError("实验记录目录须为工作区内的明确相对目录")
        if len({path.casefold() for path in self.evidence_directories}) != len(self.evidence_directories):
            raise ValueError("实验记录目录重复")
        if len({batch.id for batch in self.batches}) != len(self.batches):
            raise ValueError("批次 ID 重复")
        paths = [p.casefold() for batch in self.batches for p in batch.outputs]
        if len(set(paths)) != len(paths):
            raise ValueError("同一成果只能由一个批次负责")
        for args in [
            self.args,
            self.short_args or [],
            *(batch.args for batch in self.batches),
        ]:
            if any(len(arg) > 4000 or "\x00" in arg for arg in args):
                raise ValueError("执行参数无效")
        return self


class Budget(BaseModel):
    max_node_steps: int = Field(default=10, ge=2, le=30)
    max_node_checks: int = Field(default=6, ge=1, le=20)
    max_resource_chars: int = Field(default=48000, ge=4000, le=160000)
    max_resource_rounds: int = Field(default=4, ge=1, le=12)
    concurrency: int = Field(default=2, ge=1, le=16)
    max_rounds: int = Field(default=2, ge=1, le=20)
    max_calls: int | None = Field(default=60, ge=1, le=10000)
    max_tokens: int | None = Field(default=300000, ge=5000, le=50000000)
    output_tokens: int = Field(default=8192, ge=512, le=262144)
    test_timeout: int = Field(default=120, ge=10, le=300)


class ProjectInput(BaseModel):
    builtin_skills: bool = True
    skill_ids: list[str] = Field(default_factory=list, max_length=30)
    name: str = Field(min_length=1, max_length=100)
    task: str = Field(min_length=5, max_length=30000)
    standards: str = Field(default="", max_length=100000)
    executor: str = Field(default="python", pattern="^(python|node|java)$")
    profile: str = Field(
        default="adaptive", pattern="^(adaptive|standard|light|patch|direct)$"
    )
    orchestration: str = Field(
        default="preplanned", pattern="^(preplanned|on_demand)$"
    )
    delivery_mode: Literal["auto", "required", "code"] = "auto"
    require_delegation: bool = False
    require_code_tests: bool = False
    auto_correct_added_tests: bool = False
    delivery_entry: str = Field(default="", max_length=500)
    allow_public_search: bool = False
    public_search_permission: Literal["deny", "ask", "allow"] | None = None
    delivery_outputs: list[str] = Field(default_factory=list, max_length=30)
    execution_config: ExecutionConfig | None = None
    provider_id: str = ""
    model: str = ""
    context_input_tokens: int | None = Field(default=None, ge=4096, le=2_000_000)
    reasoning_effort: str = Field(
        default="", pattern="^(|auto|none|minimal|low|medium|high|xhigh|max)$"
    )
    execution_mode: str = Field(default="sandbox", pattern="^(sandbox|trusted_local)$")
    budget: Budget = Field(default_factory=Budget)
    source_directory: str = ""
    output_directory: str = ""
    version: int | None = None

    @model_validator(mode="after")
    def validate_orchestration_profile(self):
        if self.orchestration == "on_demand" and self.profile != "adaptive":
            raise ValueError("主模型按需调用仅适用于按任务规划模式（adaptive）")
        return self


def config_identity(config):
    value = config.model_dump()
    # Empty newly introduced fields must not invalidate legacy batch checkpoints.
    if not value.get("evidence_directories"):
        value.pop("evidence_directories", None)
    return value


def config_for(project):
    return ExecutionConfig.model_validate(project.get("execution_config") or {})


def entry_program(root, project, args):
    config = config_for(project)
    entry = safe_path(root, project["delivery_entry"])
    cwd = safe_path(root, config.cwd) if config.cwd else root
    if not cwd.is_dir() or not entry.is_file():
        raise DomainError("候选缺少已配置的执行入口或工作目录")
    for dependency in config.dependencies:
        if not safe_path(root, dependency).is_file():
            raise DomainError("缺少执行依赖文件：" + dependency)
    relative = os.path.relpath(entry, cwd).replace(os.sep, "/")
    if args and args[0].replace("\\", "/").removeprefix("./") == project["delivery_entry"]:
        args = args[1:]
    return [project["executor"], "./" + relative, *args]


def validate_config(root, project):
    config = config_for(project)
    for path in config.evidence_directories:
        safe_path(root, path)
    if config.cwd:
        safe_path(root, config.cwd)
    for path in config.dependencies:
        target = safe_path(root, path)
        if "/" not in path and "." not in path and not target.is_file():
            from importlib.metadata import PackageNotFoundError, distribution

            try:
                distribution(path)
            except PackageNotFoundError:
                pass
            else:
                raise DomainError(
                    "执行依赖文件不能填写 Python 包名：" + path
                    + "；此处需要工作区文件路径，软件环境应单独说明"
                )
    outputs = set(project.get("delivery_outputs", []))
    if (
        config.batches
        and {p for batch in config.batches for p in batch.outputs} != outputs
    ):
        raise DomainError("批次产物合并后须与必交产物一致")
    for path, rule in config.output_checks.items():
        if path not in outputs or not set(rule.source_files) <= outputs - {path}:
            raise DomainError("成果校验与来源均须引用已声明的必交产物")
        if rule.groups is not None and not rule.group_by:
            raise DomainError("校验实验组数需要指定分组列")
    if (config.batches or config.short_args is not None) and not project.get(
        "delivery_entry"
    ):
        raise DomainError("批次与短测需要配置执行入口")
    return config
