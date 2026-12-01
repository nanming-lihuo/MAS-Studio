"""Preserve original requirements when adding revision feedback."""

from .config import DomainError


def append_feedback(task, feedback, label="需求调整"):
    value = task + "\n\n" + label + "：\n" + feedback
    if len(value) > 30000:
        raise DomainError("原始需求与本次修改合计超过 30,000 字符，未保存修改，也未截断原始需求；请缩短修改意见或将长资料导入参考文档。", 422)
    return value
