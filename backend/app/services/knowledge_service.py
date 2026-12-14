from __future__ import annotations

import logging
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.models.entities import DocumentRecord, new_id
from app.rag.ingest import parse_pdf
from app.rag.retriever import VectorIndex
from app.repositories.resources import list_owned, owned
from app.services.storage import Storage, read_limited, safe_display_name

logger = logging.getLogger(__name__)


def present(row: DocumentRecord) -> dict:
    return {
        "document_id": row.id,
        "original_filename": row.original_filename,
        "file_size": row.file_size,
        "status": row.status,
        "page_count": row.page_count,
        "chunk_count": row.chunk_count,
        "error_code": row.error_code,
        "created_at": row.created_at.isoformat() + "Z",
        "content_url": f"/api/knowledge/documents/{row.id}/content",
    }


class KnowledgeService:
    def __init__(
        self, db: Database, storage: Storage, settings: Settings, index: VectorIndex
    ):
        self.db, self.storage, self.settings, self.index = db, storage, settings, index

    def ingest(
        self, user: str, filename: str | None, mime: str | None, file: BinaryIO
    ) -> dict:
        name = safe_display_name(filename)
        if Path(name).suffix.lower() != ".pdf" or mime != "application/pdf":
            raise AppError(415, "INVALID_PDF", "仅支持 application/pdf 文件")
        raw = read_limited(file, self.settings.max_pdf_bytes)
        if not raw.startswith(b"%PDF-"):
            raise AppError(415, "INVALID_PDF", "文件内容不符合 PDF 格式")
        doc_id = new_id()
        key = f"documents/{user}/{doc_id}.pdf"
        try:
            self.storage.write(key, raw)
            with self.db.sessions.begin() as db:
                db.add(
                    DocumentRecord(
                        id=doc_id,
                        user_id=user,
                        original_filename=name,
                        storage_key=key,
                        file_size=len(raw),
                        status="parsing",
                    )
                )
        except Exception:
            self.storage.remove(key)
            raise
        index_started = False
        try:
            chunks, pages = parse_pdf(
                raw, name, user, doc_id, self.settings.max_pdf_pages
            )
            with self.db.sessions.begin() as db:
                document = owned(db, DocumentRecord, doc_id, user, lock=True)
                document.status = "indexing"
                document.page_count = pages
            index_started = True
            self.index.add(chunks)
            with self.db.sessions.begin() as db:
                document = owned(db, DocumentRecord, doc_id, user, lock=True)
                document.status = "ready"
                document.chunk_count = len(chunks)
        except Exception as exc:
            logger.warning("PDF ingest failed for %s (%s)", doc_id, type(exc).__name__)
            if index_started:
                try:
                    self.index.remove(user, doc_id)
                except Exception as cleanup_error:
                    logger.warning(
                        "Partial PDF vectors retained for cleanup (%s)",
                        type(cleanup_error).__name__,
                    )
            with self.db.sessions.begin() as db:
                document = owned(db, DocumentRecord, doc_id, user, lock=True)
                document.status = "failed"
                document.error_code = (
                    exc.code if isinstance(exc, AppError) else "INDEX_FAILED"
                )
        return present(document)

    def list(self, user: str, limit: int, offset: int) -> list[dict]:
        with self.db.sessions() as db:
            return [
                present(item)
                for item in list_owned(db, DocumentRecord, user, limit, offset)
            ]

    def get(self, user: str, document_id: str) -> dict:
        with self.db.sessions() as db:
            return present(owned(db, DocumentRecord, document_id, user))

    def content(self, user: str, document_id: str) -> bytes:
        with self.db.sessions.begin() as db:
            document = owned(db, DocumentRecord, document_id, user, lock=True)
            try:
                return self.storage.path(document.storage_key).read_bytes()
            except FileNotFoundError as exc:
                raise AppError(404, "FILE_MISSING", "文档文件已不可用") from exc

    def delete(self, user: str, document_id: str) -> None:
        with self.db.sessions.begin() as db:
            document = owned(db, DocumentRecord, document_id, user, lock=True)
            if document.status in {"parsing", "indexing", "deleting"}:
                raise AppError(409, "DOCUMENT_BUSY", "文档正在处理，请稍后重试")
            indexed = document.page_count is not None
            document.status = "deleting"
        try:
            if indexed:
                self.index.remove(user, document_id)
        except Exception as exc:
            with self.db.sessions.begin() as db:
                document = owned(db, DocumentRecord, document_id, user, lock=True)
                document.status = "failed"
                document.error_code = "INDEX_DELETE_FAILED"
            raise AppError(503, "INDEX_DELETE_FAILED", "索引删除失败，请重试") from exc
        with self.db.sessions.begin() as db:
            document = owned(db, DocumentRecord, document_id, user, lock=True)
            db.delete(document)
        self.storage.remove(document.storage_key)

    def search(self, user: str, query: str, k: int | None = None) -> list[dict]:
        with self.db.sessions() as db:
            active = list(
                db.scalars(
                    select(DocumentRecord.id).where(
                        DocumentRecord.user_id == user,
                        DocumentRecord.status == "ready",
                    )
                )
            )
        try:
            return self.index.search(user, active, query, k or self.settings.rag_top_k)
        except Exception as exc:
            logger.error("Chroma search failed (%s)", type(exc).__name__)
            raise AppError(503, "RETRIEVAL_FAILED", "知识库暂时不可检索") from exc
