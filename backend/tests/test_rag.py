import pytest
from langchain_core.embeddings import Embeddings

from app.core.config import Settings
from app.core.errors import AppError
from app.rag.ingest import parse_pdf
from app.rag.retriever import VectorIndex
from evaluation.run import fixture_pdf


class UnitVectors(Embeddings):
    """Predictable geometry for testing Chroma permissions, independent of BGE."""
    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return [1.0, 0.0] if "PSNR" in text else [0.0, 1.0]


def test_pdf_index_search_and_tenant_filter(tmp_path):
    binary = fixture_pdf()
    docs, pages = parse_pdf(binary, "science.pdf", "owner", "first-doc", 2)
    assert pages == 2
    assert docs[0].metadata["section"] == "质量评估"
    assert "PSNR" in docs[0].page_content
    index = VectorIndex(Settings(data_dir=tmp_path), UnitVectors())
    index.add(docs)
    assert not index.search("foreign", ["first-doc"], "PSNR", 2)
    result = index.search("owner", ["first-doc"], "PSNR", 2)
    assert result[0]["page"] == 1
    index.remove("owner", "first-doc")
    assert not index.search("owner", ["first-doc"], "PSNR", 2)


def test_parse_rejects_forged_or_oversized_pdf():
    with pytest.raises(AppError, match="PDF 格式"):
        parse_pdf(b"garbage", "bad.pdf", "owner", "test", 10)
    with pytest.raises(AppError, match="页数超过限制"):
        parse_pdf(fixture_pdf(), "large.pdf", "owner", "test", 1)
