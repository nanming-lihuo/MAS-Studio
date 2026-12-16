"""Isolated workspaces, immutable snapshots, document provenance and safe export."""

import difflib
import io
import json
import os
import shutil
import stat
import uuid
import zipfile
from pathlib import Path
from contextlib import contextmanager
from tempfile import mkdtemp

from .config import DATA, DomainError
from .security import safe_path, digest
from . import git_objects

def discard_tree(path):
    """Best-effort cleanup of a superseded directory.

    Leftovers stay under the gitignored data tree; a cleanup failure must never
    abort the run (or, when raised as SystemExit by a host delete guard, kill
    the worker process while other runs are still active).
    """
    try:
        shutil.rmtree(path, ignore_errors=True)
    except (OSError, SystemExit):
        pass


@contextmanager
def safe_temporary(prefix="tmp", directory=None):
    """Temporary directory whose cleanup can never terminate the process.

    TemporaryDirectory's cleanup calls shutil.rmtree directly; a host delete
    guard raising SystemExit (or OSError) would escape the context manager.
    """
    path = Path(mkdtemp(prefix=prefix, dir=directory))
    try:
        yield path
    finally:
        discard_tree(path)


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
IMAGE_EXTS = {".png"}
SCRATCH_DIR = "scratch"
IGNORE = {
    "node_modules",
    "__pycache__",
    ".git",
    ".venv",
    "venv",
    "target",
    "dist",
    ".pytest_cache",
    SCRATCH_DIR,
}


def checked_manifest(root):
    stored = git_objects.manifest(root)
    if stored and any(path.name != git_objects.MARKER for path in Path(root).iterdir()):
        raise DomainError("虚拟工作区含有未合并的本地文件，不能按旧索引读取或封存")
    return stored


def root_for(project):
    return Path(project["data"]["root"]).resolve()


def text_files(root, *, omit_root_dirs=(), extensions=None):
    root = Path(root)
    extensions = TEXT_EXTS if extensions is None else extensions
    result = []
    for base, directories, names in os.walk(root):
        folder = Path(base)
        excluded = IGNORE.union(omit_root_dirs) if folder == root else IGNORE
        directories[:] = [
            name
            for name in directories
            if name not in excluded and not name.startswith(".")
        ]
        for name in names:
            file = folder / name
            if (
                not name.startswith(".")
                and file.suffix.lower() in extensions
                and file.is_file()
            ):
                result.append(file)
    return sorted(result)


def file_entries(root, *, include_images=False, omit_root_dirs=()):
    root = Path(root)
    if frozen := checked_manifest(root):
        return {name: entry["size"] for name, entry in frozen[1].items()}
    extensions = TEXT_EXTS | IMAGE_EXTS if include_images else TEXT_EXTS
    result = {}

    def walk(folder, prefix, top=False):
        try:
            with os.scandir(folder) as scan:
                entries = list(scan)
        except OSError:
            return
        excluded = IGNORE.union(omit_root_dirs) if top else IGNORE
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    # Match os.walk(followlinks=False) for directory links.
                    if name not in excluded and not entry.is_symlink():
                        walk(entry.path, prefix + name + "/")
                elif Path(name).suffix.lower() in extensions:
                    details = entry.stat()
                    if stat.S_ISREG(details.st_mode):
                        result[prefix + name] = details.st_size
            except OSError:
                continue

    walk(root, "", True)
    return dict(sorted(result.items()))


def file_bytes(root, name, limit=500_000):
    if frozen := checked_manifest(root):
        content = git_objects.read_path(root, name, frozen)
    else:
        with safe_path(root, name).open("rb") as stream:
            content = stream.read(limit + 1)
    if len(content) > limit:
        raise DomainError("文件超过读取上限")
    return content


def copy_text(source, target, *, allow_snapshot=True):
    source = Path(source)
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    if allow_snapshot and (frozen := checked_manifest(source)):
        repository, entries = frozen
        for name, entry in entries.items():
            dest = safe_path(target, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(git_objects.read_blob(repository, entry))
        return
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


def snapshot(source, target, repository):
    source = Path(source).resolve()
    if stored := checked_manifest(source):
        original_repository, objects = stored
        if original_repository != repository.resolve():
            git_objects.initialize(repository)
            objects = {
                name: git_objects.write_blob(
                    repository, git_objects.read_blob(original_repository, entry)
                )
                for name, entry in objects.items()
            }
    else:
        files = file_entries(source)
        if len(files) > 2500 or sum(files.values()) > 30_000_000:
            raise DomainError("源项目超过本机快照上限：2500 个文本文件或 30 MB")
        git_objects.initialize(repository)
        objects = {
            name: git_objects.write_blob(repository, file_bytes(source, name))
            for name, size in files.items()
            if size <= 500_000
        }
    git_objects.save_manifest(target, repository, objects)
    entries = {name: data["sha256"] for name, data in objects.items()}
    return digest(json.dumps(entries, sort_keys=True)), entries


def materialize_workspace(folder, source=None):
    folder = Path(folder)
    if not git_objects.manifest(folder):
        if source is not None:
            copy_text(source, folder)
        return
    with safe_temporary(prefix=".checkout-", directory=folder.parent) as temporary:
        staging = temporary / "workspace"
        copy_text(source if source is not None else folder, staging)
        if {path.name for path in folder.iterdir()} != {git_objects.MARKER}:
            raise DomainError("虚拟工作区含有额外本地文件，请先将其移出再检出", 409)
        # Keep the original marker recoverable if restoring it after a failed swap also fails.
        placeholder = folder.with_name(".checkout-backup-" + uuid.uuid4().hex)
        folder.rename(placeholder)
        try:
            staging.rename(folder)
        except BaseException:
            placeholder.rename(folder)
            raise
        (placeholder / git_objects.MARKER).unlink()
        placeholder.rmdir()


def archive_workspace(folder, frozen, repository):
    """Release a completed run checkout only if every file is in the verified delivery."""
    folder = Path(folder).resolve()
    if git_objects.manifest(folder):
        return not any(path.name != git_objects.MARKER for path in folder.iterdir())
    expected = set(file_entries(frozen))

    def same_paths(directory):
        paths = list(directory.rglob("*"))
        return (
            not any(
                path.is_symlink()
                or (
                    getattr(path.lstat(), "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                )
                for path in paths
            )
            and {
                path.relative_to(directory).as_posix()
                for path in paths
                if path.is_file()
            }
            == expected
        )

    if not same_paths(folder):
        return False
    fingerprint = workspace_hash(frozen, verify=True)
    if workspace_hash(folder) != fingerprint:
        return False
    staging = folder.with_name(".archive-" + uuid.uuid4().hex)
    snapshot(frozen, staging, repository)
    backup = folder.with_name(".archive-backup-" + uuid.uuid4().hex)
    try:
        if backup.resolve().parent != folder.parent or backup.exists():
            raise DomainError("无法核验工作区归档位置", 409)
        folder.rename(backup)
        try:
            if not same_paths(backup) or workspace_hash(backup) != fingerprint:
                backup.rename(folder)
                return False
            staging.rename(folder)
        except BaseException:
            if backup.exists() and not folder.exists():
                backup.rename(folder)
            raise
        if backup.resolve().parent == folder.parent and not backup.is_symlink():
            # The swap already succeeded and the frozen folder is verified;
            # failing the run over a leftover backup would discard a real
            # delivery. The backup stays under .archive-backup-* inside the
            # gitignored data tree for manual removal.
            discard_tree(backup)
    finally:
        if staging.is_dir() and (staging / git_objects.MARKER).is_file():
            (staging / git_objects.MARKER).unlink()
            staging.rmdir()
    return True


def virtualize_workspace(folder, repository):
    """Freeze a physical checkout into Git objects and keep only the manifest.

    Unlike archive_workspace no frozen twin is required, but the freeze refuses
    to lose anything the snapshot format cannot represent, so directories with
    binaries, oversized files or links keep their files untouched.
    """
    folder = Path(folder).resolve()
    if git_objects.manifest(folder):
        return False
    if not folder.is_dir():
        raise DomainError("工作区目录不存在，无法封存", 409)
    inventory = {}
    for base, directories, names in os.walk(folder):
        directories[:] = [
            name for name in directories if name not in IGNORE and not name.startswith(".")
        ]
        for name in names:
            if name.startswith("."):
                continue
            path = Path(base) / name
            details = path.lstat()
            if stat.S_ISLNK(details.st_mode) or (
                getattr(details, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise DomainError("工作区包含链接，不能封存", 409)
            if path.is_file():
                inventory[path.relative_to(folder).as_posix()] = details.st_size
    storable = {
        name
        for name, size in file_entries(folder).items()
        if size <= 500_000
    }
    if set(inventory) - storable:
        raise DomainError("工作区含二进制或超过 500KB 的文件，快照无法无损封存", 409)
    staging = folder.with_name(".virtualize-" + uuid.uuid4().hex)
    snapshot(folder, staging, repository)
    fingerprint = workspace_hash(folder)
    backup = folder.with_name(".virtualize-backup-" + uuid.uuid4().hex)
    try:
        if backup.exists() or staging == folder:
            raise DomainError("无法核验工作区封存位置", 409)
        folder.rename(backup)
        try:
            staging.rename(folder)
            if workspace_hash(folder) != fingerprint:
                raise DomainError("封存后的快照与原工作区校验不一致")
        except BaseException:
            if backup.exists() and not folder.exists():
                backup.rename(folder)
            raise
        discard_tree(backup)
    finally:
        if staging.is_dir() and (staging / git_objects.MARKER).is_file():
            discard_tree(staging)
    return True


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


def workspace_hash(root, *, verify=False):
    if frozen := checked_manifest(root):
        repository, objects = frozen
        entries = {
            name: (
                digest(git_objects.read_blob(repository, entry))
                if verify
                else entry["sha256"]
            )
            for name, entry in objects.items()
        }
    else:
        entries = {
            p.relative_to(root).as_posix(): digest(p.read_bytes())
            for p in text_files(root)
        }
    return digest(json.dumps(entries, sort_keys=True))


def diff_files(before, after):
    a = {
        name: file_bytes(before, name, limit=2_000_000).decode(
            "utf-8", errors="replace"
        )
        for name, size in file_entries(before).items()
        if size <= 2_000_000
    }
    b = {
        name: file_bytes(after, name, limit=2_000_000).decode("utf-8", errors="replace")
        for name, size in file_entries(after).items()
        if size <= 2_000_000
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


def written_size(content):
    """UTF-8 bytes write_batch stores for this text; newlines are never converted."""
    return len(content.encode("utf-8"))


def normalize_newlines(content):
    """Canonical platform text newline is LF; CRLF output is folded on entry."""
    return content.replace("\r\n", "\n") if isinstance(content, str) else content


def normalize_file_texts(value):
    """Fold CRLF in a model response's files mapping to the canonical LF form."""
    if not isinstance(value, dict) or not isinstance(value.get("files"), dict):
        return value
    return {
        **value,
        "files": {
            path: normalize_newlines(content)
            for path, content in value["files"].items()
        },
    }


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
        if written_size(content) > 500_000:
            raise DomainError(
                f"`{name}` 超过单文件 500KB（500000 字节）上限；"
                "快照无法保存，请精简内容后重试"
            )
        parts = Path(name).parts
        if SCRATCH_DIR in parts:
            raise DomainError(
                "scratch/ 仅用于运行期中间产物，不进入候选快照，也不得提交；"
                "最终交付产物由交付入口按固定路径生成"
            )
        if any(segment in IGNORE for segment in parts):
            raise DomainError("不允许提交依赖缓存或构建目录")


def write_batch(root, files):
    validate_files(files)
    # Validate the full set before any write. Stages commit their metadata only after this batch succeeds.
    for name, content in files.items():
        path = safe_path(root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".stage")
        # Binary write keeps the stored bytes identical to the validated UTF-8
        # text, so Windows never expands LF to CRLF behind the size checks.
        tmp.write_bytes(content.encode("utf-8"))
        tmp.replace(path)


def extract_document(name, content):
    suffix = Path(name).suffix.lower()
    if len(content) > 10_000_000:
        raise DomainError("单份资料最多 10 MB")
    from .pdf_pages import IMAGE_DOCUMENT_EXTS

    if suffix in IMAGE_DOCUMENT_EXTS:
        from PIL import Image, UnidentifiedImageError

        expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}[suffix]
        try:
            with Image.open(io.BytesIO(content)) as image:
                if (image.format != expected or image.width * image.height > 25_000_000
                        or image.width < 1 or image.height < 1):
                    raise ValueError("图像格式或尺寸无效")
                width, height = image.size
                image.verify()
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise DomainError("图像资料格式无效或内容损坏：" + name) from error
        text = (f"[图像资料：{name}，{width}×{height} 像素。原图已保留。"
                "文字与图表以原图为准；需要时查看原图或按需转写，不要仅凭此索引推断图中数据。]")
    elif suffix == ".docx":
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
                text = "[此 Word 文档没有可提取的文字，请查看原页]"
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
    elif suffix == ".pptx":
        from pptx import Presentation
        from lxml.etree import XMLSyntaxError
        from .office_preview import check_package

        def slide_text(shapes):
            for shape in shapes:
                if hasattr(shape, "shapes"):
                    yield from slide_text(shape.shapes)
                elif shape.has_table:
                    for row in shape.table.rows:
                        yield " | ".join(cell.text for cell in row.cells)
                elif shape.has_text_frame:
                    yield shape.text

        try:
            check_package(content)
            deck = Presentation(io.BytesIO(content))
            if len(deck.slides) > 300:
                raise DomainError("PowerPoint 最多 300 张幻灯片")
            text = "\n\n".join(
                f"## 第 {i} 张幻灯片\n"
                + (
                    "\n".join(slide_text(slide.shapes)).strip()
                    or "[此幻灯片没有文字层，请查看原页]"
                )
                for i, slide in enumerate(deck.slides, 1)
            )
        except (
            zipfile.BadZipFile,
            KeyError,
            ValueError,
            RuntimeError,
            OSError,
            XMLSyntaxError,
        ) as error:
            raise DomainError(
                "PPTX 正文无法读取，请另存为 PPTX 或 PDF 后重试"
            ) from error
    elif suffix == ".pdf":
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                raise DomainError("PDF 已加密，请解锁后导入")
            if len(reader.pages) > 300:
                raise DomainError("PDF 最多 300 页")
            text = "\n\n".join(
                f"## 第 {i+1} 页\n"
                + (
                    (p.extract_text() or "").strip()
                    or "[此页没有文字层，请查看 PDF 原页]"
                )
                for i, p in enumerate(reader.pages)
            )
        except (PdfReadError, ValueError, OSError) as error:
            raise DomainError("PDF 格式无效或已损坏，请重新导入原文件") from error
    elif suffix in TEXT_EXTS:
        text = content.decode("utf-8-sig")
    else:
        raise DomainError(
            "支持文本、Markdown、代码、DOCX、PPTX、PDF、PNG、JPEG 和 WebP；旧版 DOC/PPT 请先另存为新版格式"
        )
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
    root = Path(root)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        included = set()
        total = 0
        for folder in (
            root,
            root / "workspace",
            *root.glob("runs/*/workspace"),
            *root.glob("versions/*"),
        ):
            if frozen := checked_manifest(folder):
                prefix = (
                    "" if folder == root else folder.relative_to(root).as_posix() + "/"
                )
                for name in frozen[1]:
                    archive.writestr(
                        prefix + name, git_objects.read_path(folder, name, frozen)
                    )
                    included.add(prefix + name)
        for p in text_files(root, omit_root_dirs=("iterations",), extensions=TEXT_EXTS | IMAGE_EXTS):
            image = p.suffix.lower() in IMAGE_EXTS
            size = p.stat().st_size
            if image or size < 1_000_000:
                name = p.relative_to(root).as_posix()
                if name not in included:
                    if image:
                        total += size
                        if total > 128_000_000:
                            raise DomainError("图片及归档产物超过 ZIP 导出上限，可单独下载")
                    archive.write(p, name)
                    included.add(name)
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
