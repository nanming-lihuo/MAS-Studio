"""Structured execution settings shared by draft checks and delivery."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .config import DomainError
from .security import safe_path
import os


class OutputCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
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
    short_args: list[str] | None = Field(default=None, max_length=50)
    batch_timeout: int = Field(default=300, ge=5, le=86400)
    max_seconds: int | None = Field(default=None, ge=1, le=604800)
    max_evaluations: int | None = Field(default=None, ge=1)
    batches: list[ExperimentBatch] = Field(default_factory=list, max_length=40)
    output_checks: dict[str, OutputCheck] = Field(default_factory=dict, max_length=30)

    @model_validator(mode="after")
    def validate_batches(self):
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
    return [project["executor"], "./" + relative, *args]


def validate_config(root, project):
    config = config_for(project)
    if config.cwd:
        safe_path(root, config.cwd)
    for path in config.dependencies:
        safe_path(root, path)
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
