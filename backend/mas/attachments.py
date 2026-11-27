"""Scoped chat attachments. User uploads are data, never executable instructions."""

import base64
import io
from pathlib import Path
from .config import DATA, DomainError
from .files import extract_document
from .store import uid

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def public(record):
    d = record["data"]
    return {
        "id": record["id"],
        "name": d["name"],
        "mime": d["mime"],
        "size": d["size"],
        "image": d["image"],
        "url": "/api/assistant/attachments/" + record["id"] + "/content",
    }


def save(store, scope, name, blob):
    name = Path(name.replace("\\", "/")).name
    if not name or len(blob) > 10_000_000:
        raise DomainError("附件不能为空且每份最多10 MB")
    suffix = Path(name).suffix.lower()
    image = suffix in IMAGE_TYPES
    text = ""
    mime = IMAGE_TYPES.get(suffix, "application/octet-stream")
    if image:
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(io.BytesIO(blob)) as im:
                if im.width * im.height > 16_000_000:
                    raise DomainError("图片最多1600万像素，请缩小后上传")
                if im.format not in ("PNG", "JPEG", "WEBP"):
                    raise DomainError("图片只支持PNG、JPEG和WebP")
                mime = Image.MIME[im.format]
                im.verify()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise DomainError("无法读取图片，请使用有效的PNG、JPEG或WebP") from None
    else:
        text = extract_document(name, blob)
    id = uid()
    path = DATA / "attachments" / id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return store.create(
        "attachment",
        {
            "name": name,
            "mime": mime,
            "size": len(blob),
            "image": image,
            "text": text,
            "path": str(path),
            "scope": scope,
        },
        id=id,
        project_id=scope,
    )


def resolve(store, ids, scope):
    if (
        not isinstance(ids, list)
        or len(ids) > 6
        or any(not isinstance(i, str) for i in ids)
    ):
        raise DomainError("每条消息最多6份附件")
    records = []
    for id in dict.fromkeys(ids):
        r = store.get(id, "attachment")
        if r["data"]["scope"] != scope:
            raise DomainError("附件属于其他项目，不能混入当前上下文", 403)
        records.append(r)
    if sum(r["data"]["size"] for r in records) > 20_000_000:
        raise DomainError("每条消息附件总大小最多20 MB")
    return records


def images(records):
    return [
        {
            "id": r["id"],
            "mime": r["data"]["mime"],
            "data": base64.b64encode(Path(r["data"]["path"]).read_bytes()).decode(),
        }
        for r in records
        if r["data"]["image"]
    ]


def text(records):
    return "\n\n".join(
        "[用户上传附件：" + r["data"]["name"] + "]\n" + r["data"]["text"][:40000]
        for r in records
        if not r["data"]["image"]
    )
