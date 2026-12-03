"""Render source pages from PDFs, passive Office documents and raster images."""

import io
import subprocess
import threading
import zipfile
from contextlib import closing
from pathlib import Path
from xml.etree.ElementTree import ParseError
from PIL import Image, ImageOps

from .config import DomainError
from .office_preview import as_pdf

_render_lock = threading.Lock()
IMAGE_DOCUMENT_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SUPPORTED = {".pdf", ".docx", ".pptx"} | IMAGE_DOCUMENT_EXTS


def source(record):
    data = record["data"]
    path = Path(
        data.get("path" if record.get("kind") == "attachment" else "source_path") or ""
    )
    if path.suffix.lower() in SUPPORTED and path.is_file():
        return path
    return None


def open_page(path, number=None):
    import pypdfium2 as pdfium

    try:
        if path.suffix.lower() in IMAGE_DOCUMENT_EXTS:
            if number is None:
                return 1
            if type(number) is not int or number != 1:
                raise DomainError("图像资料只有一页", 404)
            with Image.open(path) as source_image:
                if source_image.width * source_image.height > 25_000_000:
                    raise ValueError("图像像素超过预览上限")
                image = ImageOps.exif_transpose(source_image)
                image.thumbnail((1800, 1800))
                output = io.BytesIO()
                image.convert("RGBA" if "A" in image.getbands() else "RGB").save(
                    output, format="PNG"
                )
                return output.getvalue()
        # PDFium cannot be used simultaneously by multiple threads in a process.
        with _render_lock:
            if path.suffix.lower() != ".pdf":
                stat = path.stat()
                source_pdf = as_pdf(
                    str(path), (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                )
            else:
                source_pdf = path
            return render_from_pdf(pdfium, source_pdf, number)
    except (
        OSError,
        ValueError,
        ParseError,
        zipfile.BadZipFile,
        Image.DecompressionBombError,
        pdfium.PdfiumError,
        subprocess.TimeoutExpired,
    ) as error:
        reason = (
            str(error)
            if isinstance(error, ValueError)
            else "文档原页无法打开，请重新导入原文件或上传 PDF"
        )
        raise DomainError(reason) from error


def render_from_pdf(pdfium, source_pdf, number):
    with pdfium.PdfDocument(source_pdf) as document:
        count = len(document)
        if number is None:
            return count
        if type(number) is not int or not 1 <= number <= count:
            raise DomainError("文档页码超出范围", 404)
        with closing(document[number - 1]) as page:
            width, height = page.get_size()
            with closing(
                page.render(scale=min(3, 1800 / max(width, height)))
            ) as bitmap:
                image = io.BytesIO()
                bitmap.to_pil().save(image, format="PNG")
                return image.getvalue()
