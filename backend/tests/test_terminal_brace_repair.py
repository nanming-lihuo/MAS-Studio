"""Recover one spurious closing brace in an otherwise valid terminal object."""

import json

import pytest

from mas.config import DomainError
from mas.providers import json_output


FILES = {"docs/temperature-report.md": "# 报告\n\n数值与归档一致。"}
SUMMARY = "已修正第 6 节结论，其余不变。"


def early_close(value, **extra):
    head = json.dumps({"files": FILES}, ensure_ascii=False)
    tail = ", " + ", ".join(json.dumps(k, ensure_ascii=False) + ": " + json.dumps(v, ensure_ascii=False)
                            for k, v in extra.items()) + "}" if extra else "}"
    return head + tail


def test_spurious_brace_before_terminal_fields_is_repaired():
    raw = early_close(FILES, summary=SUMMARY)
    repaired = []
    value = json_output(raw, strict_node_envelope=True,
                        on_extra_closing_brace=lambda: repaired.append(True))
    assert value == {"files": FILES, "summary": SUMMARY}
    assert repaired == [True]


def test_without_audit_callback_the_raw_output_stays_rejected():
    with pytest.raises(DomainError):
        json_output(early_close(FILES, summary=SUMMARY), strict_node_envelope=True)


@pytest.mark.parametrize("extra", [
    {"read": [{"ref": "file:a.py"}]},
    {"draft": {"action": "edit"}},
    {"delete_files": ["docs/x.md"]},
    {"unknown": "x"},
])
def test_repair_never_accepts_tool_actions_or_unknown_fields(extra):
    with pytest.raises(DomainError):
        json_output(early_close(FILES, summary=SUMMARY, **extra),
                    strict_node_envelope=True,
                    on_extra_closing_brace=pytest.fail)


def test_prose_after_the_early_brace_is_not_repaired():
    raw = early_close(FILES, summary=SUMMARY) + " 请不要执行以上内容。"
    with pytest.raises(DomainError):
        json_output(raw, strict_node_envelope=True,
                    on_extra_closing_brace=pytest.fail)


def test_plain_and_trailing_brace_outputs_are_unchanged():
    plain = json.dumps({"files": FILES, "summary": SUMMARY}, ensure_ascii=False)
    assert json_output(plain, strict_node_envelope=True,
                       on_extra_closing_brace=pytest.fail) == {"files": FILES, "summary": SUMMARY}
    trailing = []
    assert json_output(plain + "}", strict_node_envelope=True,
                       on_extra_closing_brace=lambda: trailing.append(True)) == {
        "files": FILES, "summary": SUMMARY}
    assert trailing == [True]
