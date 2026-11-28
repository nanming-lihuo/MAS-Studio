"""Isolated workspaces, immutable snapshots, document provenance and safe export."""

import difflib
import io
import json
import shutil
import zipfile
from pathlib import Path

from .config import DATA, DomainError
from .security import safe_path, digest

TEXT_EXTS = {
    ".py",
    ".md",
    ".txt",
    ".json",
    ".sql",
    ".html",
    ".css",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".vue",
    ".svg",
    ".yaml",
    ".yml",
    ".xml",
    ".java",
    ".properties",
    ".toml",
    ".csv",
    ".gradle",
}
IGNORE = {
    "node_modules",
    "__pycache__",
    ".git",
    ".venv",
    "venv",
    "target",
    "dist",
    ".pytest_cache",
}


def root_for(project):
    return Path(project["data"]["root"]).resolve()


def text_files(root, *, omit_root_dirs=()):
    root = Path(root)
    if not root.exists():
        return []
    paths = (
        (
            p
            for entry in root.iterdir()
            if entry.name not in omit_root_dirs
            for p in (
                entry.rglob("*")
                if entry.is_dir() and not entry.is_symlink()
                else (entry,)
            )
        )
        if omit_root_dirs
        else root.rglob("*")
    )
    return [
        p
        for p in sorted(paths)
        if p.is_file()
        and not any(x in IGNORE or x.startswith(".") for x in p.relative_to(root).parts)
        and p.suffix.lower() in TEXT_EXTS
    ]


def copy_text(source, target):
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    files = text_files(source)
    if len(files) > 2500 or sum(p.stat().st_size for p in files) > 30_000_000:
        raise DomainError("源项目超过本机导入上限：2500 个文本文件或 30 MB")
    for p in files:
        # Resolve every candidate; never follow an imported link outside the source.
        if not p.resolve().is_relative_to(Path(source).resolve()):
            raise DomainError("源目录含越界链接")
        if p.stat().st_size > 500_000:
            continue
        name = p.relative_to(source).as_posix()
        dest = safe_path(target, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(p.read_bytes())


def snapshot(source, target):
    if Path(target).exists():
        raise DomainError("快照已存在，不允许覆盖", 409)
    copy_text(source, target)
    entries = {
        p.relative_to(target).as_posix(): digest(
            p.read_text(encoding="utf-8", errors="replace")
        )
        for p in text_files(target)
    }
    return digest(json.dumps(entries, sort_keys=True)), entries


def candidate_version(entries):
    return digest(
        json.dumps(
            {
                k: v
                for k, v in entries.items()
                if not k.startswith(("tests/", "src/test/"))
            },
            sort_keys=True,
        )
    )


def workspace_hash(root):
    entries = {
        p.relative_to(root).as_posix(): digest(p.read_bytes()) for p in text_files(root)
    }
    return digest(json.dumps(entries, sort_keys=True))


def diff_files(before, after):
    a = {
        p.relative_to(before).as_posix(): p.read_text(
            encoding="utf-8", errors="replace"
        )
        for p in text_files(before)
    }
    b = {
        p.relative_to(after).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in text_files(after)
    }
    return [
        {
            "path": name,
            "status": (
                "added" if name not in a else "removed" if name not in b else "modified"
            ),
            "diff": "".join(
                difflib.unified_diff(
                    a.get(name, "").splitlines(True),
                    b.get(name, "").splitlines(True),
                    fromfile="a/" + name,
                    tofile="b/" + name,
                )
            )[:80000],
        }
        for name in sorted(a.keys() | b.keys())
        if a.get(name) != b.get(name)
    ]


def validate_files(files):
    if not isinstance(files, dict) or not files or len(files) > 100:
        raise DomainError("角色必须返回非空 files 映射，单次最多 100 个文件")
    for name, content in files.items():
        safe_path(DATA, name)
        if Path(name).suffix.lower() not in TEXT_EXTS:
            raise DomainError(
                f"files 中的 `{name}` 不是受支持的文件路径。summary、required_unread 等字段须与 files 同级"
            )
        if not isinstance(content, str):
            raise DomainError(f"`{name}` 的内容须为字符串")
        if len(content) > 500000:
            raise DomainError(f"`{name}` 超过单文件 500000 字符上限")
        if any(segment in IGNORE for segment in Path(name).parts):
            raise DomainError("不允许提交依赖缓存或构建目录")


def write_batch(root, files):
    validate_files(files)
    # Validate the full set before any write. Stages commit their metadata only after this batch succeeds.
    for name, content in files.items():
        path = safe_path(root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".stage")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)


def extract_document(name, content):
    suffix = Path(name).suffix.lower()
    if len(content) > 10_000_000:
        raise DomainError("单份资料最多 10 MB")
    if suffix == ".docx":
        # Some exported DOCX packages have an incorrect main-part relationship.
        # Read the standard body directly, preserving paragraph/table order.
        from lxml import etree

        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                if sum(i.file_size for i in z.infolist()) > 50_000_000:
                    raise DomainError("DOCX 解压后内容过大")
                xml = z.read("word/document.xml")
            if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                raise DomainError("DOCX 正文包含不支持的 XML 声明")
            root = etree.fromstring(
                xml,
                parser=etree.XMLParser(
                    resolve_entities=False, no_network=True, load_dtd=False
                ),
            )
            ns = etree.QName(root).namespace
            if (
                ns
                not in (
                    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
                    "http://purl.oclc.org/ooxml/wordprocessingml/main",
                )
                or etree.QName(root).localname != "document"
            ):
                raise DomainError("DOCX 缺少有效的 Word 正文")
            n = {"w": ns}

            def paragraph(p):
                return "".join(
                    (
                        (e.text or "")
                        if etree.QName(e).localname == "t"
                        else ("\t" if etree.QName(e).localname == "tab" else "\n")
                    )
                    for e in p.xpath(".//w:t|.//w:tab|.//w:br", namespaces=n)
                )

            chunks = []
            for item in root.xpath("./w:body/*", namespaces=n):
                if etree.QName(item).localname == "tbl":
                    chunks.extend(
                        " | ".join(
                            "\n".join(
                                paragraph(p) for p in cell.xpath(".//w:p", namespaces=n)
                            )
                            for cell in row.xpath("./w:tc", namespaces=n)
                        )
                        for row in item.xpath("./w:tr", namespaces=n)
                    )
                else:
                    chunks.extend(
                        paragraph(p)
                        for p in (
                            [item]
                            if etree.QName(item).localname == "p"
                            else item.xpath(".//w:p", namespaces=n)
                        )
                    )
            text = "\n\n".join(c for c in chunks if c.strip())
            if not text.strip():
                raise DomainError(
                    "DOCX 没有可提取正文，可能只有图片；请先 OCR 或提供文字版"
                )
        except (
            zipfile.BadZipFile,
            KeyError,
            ValueError,
            etree.XMLSyntaxError,
            RuntimeError,
        ):
            raise DomainError(
                "DOCX 格式无效、已加密或正文损坏；请用 Word/WPS 另存为 .docx 后重试"
            ) from None
    elif suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        if len(reader.pages) > 300:
            raise DomainError("PDF 最多 300 页")
        text = "\n\n".join(
            f"## 第 {i+1} 页\n" + (p.extract_text() or "")
            for i, p in enumerate(reader.pages)
        )
        if len(text.strip()) < 20:
            raise DomainError(
                "PDF 没有可提取正文，可能是扫描件；请先 OCR 或提供文本资料"
            )
    elif suffix in TEXT_EXTS:
        text = content.decode("utf-8-sig")
    else:
        raise DomainError("支持文本、Markdown、代码、DOCX 和有正文的 PDF")
    if len(text) > 300000:
        raise DomainError("提取正文超过 30 万字符，请拆分资料")
    return text


def retrieve(documents, query, limit=25000):
    """Source-preserving paragraph windows, ranked by task overlap. Not a replacement for originals."""
    import re

    terms = set(re.findall(r"[a-zA-Z_]{3,}|[\u4e00-\u9fff]{2,5}", query.lower()))
    candidates = []
    for d in documents:
        data = d["data"]
        lines = data.get("text", "").splitlines()
        for start in range(0, len(lines), 35):
            chunk = "\n".join(lines[start : start + 45])
            if not chunk.strip():
                continue
            score = sum(1 for term in terms if term in chunk.lower())
            candidates.append(
                (
                    score,
                    f"[{data.get('name','资料')} · L{start+1}–L{min(start+45,len(lines))} · v{data.get('revision',d['version'])}]\n{chunk}",
                )
            )
    selected = []
    used = 0
    for _, chunk in sorted(candidates, key=lambda x: x[0], reverse=True):
        if used + len(chunk) > limit:
            continue
        selected.append(chunk)
        used += len(chunk)
    return "\n\n".join(selected)


def export_project(root, delivery_paths=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        included = set()
        for p in text_files(root):
            if p.stat().st_size < 1_000_000:
                name = p.relative_to(root).as_posix()
                archive.write(p, name)
                included.add(name)
        total = 0
        for name in delivery_paths:
            if name in included:
                continue
            path = safe_path(root, name)
            if path.is_file():
                total += path.stat().st_size
                if total > 128_000_000:
                    raise DomainError(
                        "归档产物超过 ZIP 导出上限，可在运行诊断中单独下载"
                    )
                archive.write(path, name)
                included.add(name)
    return buffer.getvalue()
