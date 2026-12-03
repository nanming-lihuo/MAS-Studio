from io import BytesIO

import pytest
from docx import Document

from mas.config import DomainError
from mas.delivery import file_evidence, validate_delivery


def test_word_report_is_a_valid_formal_output_and_must_be_a_real_document(tmp_path):
    output = "report/科学智能课程设计报告.docx"
    validate_delivery(tmp_path, "run_experiments.py", ["results/chart.png", output], "python")

    target = tmp_path / output
    target.parent.mkdir()
    target.write_bytes(b"PK\x03\x04not a Word report")
    with pytest.raises(DomainError, match="DOCX 成果格式无效"):
        file_evidence(tmp_path, output)

    document = Document()
    document.add_heading("课程设计报告")
    document.add_paragraph("真实数据实验结果")
    buffer = BytesIO()
    document.save(buffer)
    target.write_bytes(buffer.getvalue())
    info, content = file_evidence(tmp_path, output)
    assert info["validation"] == {"format": "DOCX", "package_checked": True}
    assert info["download"] and content == buffer.getvalue()


def test_unsupported_formal_output_reports_the_format(tmp_path):
    with pytest.raises(DomainError, match="不支持的必交产物文件格式"):
        validate_delivery(tmp_path, "run_experiments.py", ["report/file.exe"], "python")
