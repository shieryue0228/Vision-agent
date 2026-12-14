from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.models.entities import Asset, new_id, now
from app.repositories.resources import list_owned, owned
from app.services.storage import Storage, read_limited, safe_display_name

FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def present(asset: Asset) -> dict:
    return {
        "image_id": asset.id, "original_filename": asset.original_filename,
        "file_size": asset.file_size, "width": asset.width, "height": asset.height,
        "format": asset.format, "created_at": asset.created_at.isoformat() + "Z",
        "parent_asset_id": asset.parent_asset_id, "kind": asset.kind,
        "details": asset.details, "content_url": f"/api/assets/{asset.id}/content",
    }


class AssetService:
    def __init__(self, database: Database, storage: Storage, settings: Settings):
        self.database, self.storage, self.settings = database, storage, settings

    def upload(self, user_id: str, filename: str | None, mime: str | None, file: BinaryIO) -> dict:
        name = safe_display_name(filename)
        expected = FORMATS.get(Path(name).suffix.lower())
        if not expected or mime != MIME[expected]:
            raise AppError(415, "INVALID_IMAGE_TYPE", "文件扩展名和 MIME 必须匹配 JPG、PNG 或 WEBP")
        raw = read_limited(file, self.settings.max_image_bytes)
        try:
            with Image.open(BytesIO(raw), formats=list(MIME)) as candidate:
                if candidate.format != expected:
                    raise AppError(415, "INVALID_IMAGE_TYPE", "实际图片格式与声明不匹配")
                if candidate.width * candidate.height > self.settings.max_image_pixels:
                    raise AppError(413, "IMAGE_TOO_LARGE", "图片像素数超过限制")
                if getattr(candidate, "n_frames", 1) != 1:
                    raise AppError(422, "ANIMATED_IMAGE", "请选择单帧图片")
                candidate.verify()
            with Image.open(BytesIO(raw)) as candidate:
                width, height = ImageOps.exif_transpose(candidate).size
        except Image.DecompressionBombError as exc:
            raise AppError(413, "IMAGE_TOO_LARGE", "图片像素数超过限制") from exc
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise AppError(422, "INVALID_IMAGE", "图片内容损坏或无法解码") from exc
        return self._save(user_id, name, expected, raw, (width, height), "original")

    def derived(self, user_id: str, parent: str, kind: str, image: Image.Image, details: dict) -> dict:
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return self._save(user_id, f"{kind}.png", "PNG", buffer.getvalue(), image.size, kind, parent, details)

    def _save(
        self, user_id: str, name: str, fmt: str, raw: bytes, size: tuple[int, int],
        kind: str, parent: str | None = None, details: dict | None = None,
    ) -> dict:
        image_id = new_id()
        directory = "uploads" if kind == "original" else "outputs"
        extension = "jpg" if fmt == "JPEG" else fmt.lower()
        key = f"{directory}/{user_id}/{image_id}.{extension}"
        try:
            self.storage.write(key, raw)
            with self.database.sessions.begin() as db:
                if parent:
                    owned(db, Asset, parent, user_id, lock=True)
                asset = Asset(
                    id=image_id, user_id=user_id, parent_asset_id=parent, original_filename=name,
                    storage_key=key, file_size=len(raw), width=size[0], height=size[1],
                    format=fmt, kind=kind, details=details,
                )
                db.add(asset)
            return present(asset)
        except Exception:
            self.storage.remove(key)
            raise

    def list(self, user_id: str, limit: int, offset: int) -> list[dict]:
        with self.database.sessions() as db:
            return [present(asset) for asset in list_owned(db, Asset, user_id, limit, offset)]

    def get(self, user_id: str, image_id: str) -> Asset:
        with self.database.sessions() as db:
            return owned(db, Asset, image_id, user_id)

    def related(self, user_id: str, image_id: str) -> dict:
        with self.database.sessions() as db:
            asset = owned(db, Asset, image_id, user_id)
            parent = db.scalar(select(Asset).where(
                Asset.id == asset.parent_asset_id, Asset.user_id == user_id, Asset.deleted_at.is_(None),
            )) if asset.parent_asset_id else None
            children = list(db.scalars(select(Asset).where(
                Asset.parent_asset_id == image_id, Asset.user_id == user_id, Asset.deleted_at.is_(None),
            ).order_by(Asset.created_at.desc()).limit(100)))
            return {"parent": present(parent) if parent else None, "children": [present(child) for child in children]}

    def content(self, user_id: str, image_id: str) -> tuple[bytes, str]:
        with self.database.sessions.begin() as db:
            asset = owned(db, Asset, image_id, user_id, lock=True)
            try:
                return self.storage.path(asset.storage_key).read_bytes(), MIME[asset.format]
            except FileNotFoundError as exc:
                raise AppError(404, "FILE_MISSING", "图片文件已不可用") from exc

    def image(self, user_id: str, image_id: str) -> Image.Image:
        raw, _ = self.content(user_id, image_id)
        with Image.open(BytesIO(raw)) as image:
            return ImageOps.exif_transpose(image).convert("RGB")

    def delete(self, user_id: str, image_id: str) -> None:
        with self.database.sessions.begin() as db:
            root = owned(db, Asset, image_id, user_id, lock=True)
            rows = [root]
            parents = [root.id]
            deleted = now()
            while parents:
                children = list(db.scalars(
                    select(Asset).where(
                        Asset.parent_asset_id.in_(parents), Asset.user_id == user_id,
                        Asset.deleted_at.is_(None),
                    ).with_for_update()
                ))
                rows.extend(children)
                parents = [child.id for child in children]
            for row in rows:
                row.deleted_at = deleted
        for row in rows:
            self.storage.remove(row.storage_key)

