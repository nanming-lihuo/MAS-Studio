"""Render primary PDF evidence without interpreting formulas or losing page layout."""

import io
import threading
from contextlib import closing
from pathlib import Path

from .config import DomainError

_render_lock = threading.Lock()


def source(record):
    data = record["data"]
    path = Path(
        data.get("path" if record.get("kind") == "attachment" else "source_path") or ""
    )
    if path.suffix.lower() == ".pdf" and path.is_file():
        return path
    return None


def open_page(path, number=None):
    import pypdfium2 as pdfium

    try:
        # PDFium cannot be used simultaneously by multiple threads in a process.
        with _render_lock, pdfium.PdfDocument(path) as document:
            count = len(document)
            if number is None:
                return count
            if type(number) is not int or not 1 <= number <= count:
                raise DomainError("PDF 页码超出范围", 404)
            with closing(document[number - 1]) as page:
                width, height = page.get_size()
                with closing(
                    page.render(scale=min(3, 1800 / max(width, height)))
                ) as bitmap:
                    image = io.BytesIO()
                    bitmap.to_pil().save(image, format="PNG")
                    return image.getvalue()
    except (OSError, ValueError, pdfium.PdfiumError) as error:
        raise DomainError("PDF 原页无法打开，请重新导入原文件") from error
