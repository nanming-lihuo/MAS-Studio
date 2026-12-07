"""Render a node-authored report and publish the exact independently reviewed Word file."""

import io
import re

from docx import Document
from docx.shared import Inches

from . import delivery_references
from .config import DomainError
from .delivery import file_evidence
from .files import root_for


def validate(graph, profile):
    spec = graph.get("word_report")
    if spec is None:
        return
    if not isinstance(spec, dict) or set(spec) != {"producer", "reviewer", "source", "filename"}:
        raise DomainError("Word 交付须声明生产、审阅节点、正文路径和最终文件名")
    nodes = {n["id"]: n for n in graph["nodes"]}
    if (not all(isinstance(v, str) for v in spec.values()) or profile != "adaptive"
            or any(n["kind"] not in {"report", "document", "artifact_review"} for n in nodes.values())
            or nodes.get(spec["producer"], {}).get("kind") not in {"document", "report"}
            or nodes.get(spec["reviewer"], {}).get("kind") != "artifact_review"
            or spec["producer"] not in nodes[spec["reviewer"]].get("review_of", [])
            or not re.fullmatch(r"docs/[\w.-]+\.md", spec["source"])
            or not re.fullmatch(r"[\w.-]+\.docx", spec["filename"])):
        raise DomainError("Word 交付需要独立审阅报告生产者及明确、安全的文件名")


def render(runner, text):
    if not text.strip():
        raise DomainError("Word 正文为空")
    document = Document()
    table = None
    image_sources = {}
    reference = runner.data().get("delivery_reference")
    if reference:
        source, check, _, root, _ = delivery_references.earlier_delivery(
            runner.store, runner.run, reference["run_id"]
        )
        if source["data"]["candidate_version"] != reference["candidate_version"]:
            raise DomainError("历史图像来源版本已变化")
        image_sources = {item["path"]: item for item in check["outputs"] if item["path"].lower().endswith(".png")}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("|") and line.endswith("|"):
            cells = [s.strip() for s in line[1:-1].split("|")]
            if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
                continue
            if not table or len(table.columns) != len(cells):
                table = document.add_table(rows=0, cols=len(cells))
                table.style = "Table Grid"
            for cell, value in zip(table.add_row().cells, cells):
                cell.text = value
            continue
        table = None
        if not line:
            continue
        if image := re.fullmatch(r"!\[([^\]]*)\]\(historical-output:([^()]+)\)", line):
            caption, name = image.groups()
            if name not in image_sources:
                raise DomainError("图像不在当前运行授权的历史归档：" + name)
            _, blob = delivery_references.verified_output(root, reference["run_id"], image_sources[name])
            document.add_picture(io.BytesIO(blob), width=Inches(6))
            document.add_paragraph(caption, style="Caption")
        elif heading := re.fullmatch(r"(#{1,6})\s+(.+)", line):
            document.add_heading(heading[2], level=len(heading[1]))
        else:
            document.add_paragraph(line)
    result = io.BytesIO()
    document.save(result)
    return result.getvalue()


def publish(runner, spec):
    review = runner.latest()[spec["reviewer"]]["data"]
    targets = review["artifact_targets"]["targets"]
    files = [f for target in targets if target["stage_id"] == spec["producer"] for f in target["files"]
             if f["path"].endswith("/outputs/" + spec["filename"])]
    if len(files) != 1 or review.get("verdict") != "pass":
        raise DomainError("缺少经过独立审阅的唯一最终 Word")
    file = files[0]
    archived = file_evidence(root_for(runner.project), file["path"])
    if not archived or archived[0]["sha256"] != file["sha256"]:
        raise DomainError("最终 Word 与审阅版本不一致")
    output = {**archived[0], "path": spec["filename"], "artifact": file["path"]}
    runner.update(delivery_check={"passed": True, "code_version": runner.data()["candidate_version"],
                                  "outputs": [output], "missing": [], "review_version": review["artifact_version"]})
