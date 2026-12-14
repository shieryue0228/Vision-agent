import os
from pathlib import Path

import pytest

from app.core.config import Settings
from app.rag.ingest import parse_pdf
from app.rag.retriever import VectorIndex


@pytest.mark.integration
def test_local_research_pdf_has_real_bge_matches_after_reopen(tmp_path):
    source = os.getenv("VISION_TEST_PDF")
    if not source:
        pytest.skip("Set VISION_TEST_PDF to an accessible text PDF")
    path = Path(source)
    settings = Settings(data_dir=tmp_path)
    chunks, page_count = parse_pdf(path.read_bytes(), path.name, "eval-owner", "actual-paper", 200)
    index = VectorIndex(settings)
    index.add(chunks)
    index.close()
    reopened = VectorIndex(settings)
    try:
        results = reopened.search(
            "eval-owner", ["actual-paper"], "DF TransNet Dual-channel Fusion Transformer image deraining", 5,
        )
        assert results and all(1 <= item["page"] <= page_count for item in results)
        assert all(item["source"] == path.name for item in results)
        assert "TransNet" in " ".join(item["content"] for item in results)
        assert all(settings.rag_min_score <= item["score"] <= 1.00001 for item in results)
        print({"pages": page_count, "chunks": len(chunks), "retrieved_pages": [item["page"] for item in results],
               "best_score": round(results[0]["score"], 4)})
    finally:
        reopened.close()
