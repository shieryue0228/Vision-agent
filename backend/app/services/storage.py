import logging
from pathlib import Path
from typing import BinaryIO

from app.core.errors import AppError

logger = logging.getLogger(__name__)


def read_limited(file: BinaryIO, max_size: int) -> bytes:
    data = file.read(max_size + 1)
    if len(data) > max_size:
        raise AppError(413, "FILE_TOO_LARGE", "文件超过大小限制")
    if not data:
        raise AppError(422, "EMPTY_FILE", "文件为空")
    return data


def safe_display_name(value: str | None) -> str:
    return (value or "").replace("\\", "/").rsplit("/", 1)[-1].strip()[:240] or "未命名"


class Storage:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        result = (self.root / key).resolve()
        if self.root not in result.parents:
            raise AppError(500, "INVALID_STORAGE_KEY", "文件无法读取")
        return result

    def write(self, key: str, data: bytes) -> None:
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)

    def remove(self, key: str) -> None:
        try:
            self.path(key).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not unlink an inaccessible storage object")
