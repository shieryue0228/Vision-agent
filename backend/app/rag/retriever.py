from hashlib import sha256
from threading import Lock
import sys

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from app.core.config import Settings

BGE_QUERY = "为这个句子生成表示以用于检索相关文章："
# 负责向量化和向量数据库操作。


class BgeEmbeddings(Embeddings):  # 负责调用 BGE 模型，将文字转换为向量。
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model = None
        self.lock = Lock()

    def _encode(self, texts: list[str]) -> list[list[float]]:
        with self.lock:
            if self.model is None:
                from sentence_transformers import SentenceTransformer

                self.model = SentenceTransformer(
                    self.settings.embedding_model,
                    device=self.settings.embedding_device,
                    local_files_only=self.settings.embedding_local_only,
                    trust_remote_code=False,
                )
            return self.model.encode(
                texts,
                batch_size=16,
                normalize_embeddings=True,
                show_progress_bar=False,
            ).tolist()

    def embed_query(self, text: str) -> list[float]:  # 将用户问题转换为向量
        return self._encode([BGE_QUERY + text])[0]

    def embed_documents(
        self, texts: list[str]
    ) -> list[list[float]]:  # 将 PDF 文本转换为向量
        return self._encode(texts)


class VectorIndex:  # 负责将向量存入 Chroma，以及从 Chroma 中检索向量。
    def __init__(self, settings: Settings, embedding: Embeddings | None = None):
        self.settings = settings
        self.embedding = embedding or BgeEmbeddings(settings)
        self.collection = None
        self.client = None
        self.lock = Lock()

    def get_collection(self):
        with self.lock:
            if self.collection is None:
                import chromadb
                from chromadb.config import Settings as ChromaSettings

                options = {"anonymized_telemetry": False}
                if sys.platform == "win32":
                    options["chroma_api_impl"] = "chromadb.api.segment.SegmentAPI"
                self.client = chromadb.PersistentClient(
                    path=str(self.settings.data_dir / "chroma_db"),
                    settings=ChromaSettings(**options),
                )
                signature = sha256(self.settings.embedding_model.encode()).hexdigest()[
                    :12
                ]
                self.collection = self.client.get_or_create_collection(
                    f"vision_chunks_{signature}",
                    embedding_function=None,
                    metadata={"hnsw:space": "cosine"},
                )
            return self.collection

    def close(self) -> None:
        with self.lock:
            if self.client is not None:
                self.client.close()
                self.client = None
                self.collection = None

    def add(self, chunks: list[Document]) -> None:  # 将文本、向量、元数据存入 Chroma
        collection = self.get_collection()
        for start in range(0, len(chunks), 64):
            batch = chunks[start : start + 64]
            texts = [doc.page_content for doc in batch]
            collection.upsert(
                ids=[doc.metadata["chunk_id"] for doc in batch],
                documents=texts,
                embeddings=self.embedding.embed_documents(texts),
                metadatas=[doc.metadata for doc in batch],
            )

    def remove(self, user_id: str, document_id: str) -> None:  # 删除指定文档的向量
        self.get_collection().delete(
            where={
                "$and": [{"user_id": user_id}, {"document_id": document_id}],
            }
        )

    def search(  # 从 Chroma 检索相关文本
        self, user_id: str, active_documents: list[str], query: str, k: int
    ) -> list[dict]:
        if not active_documents:
            return []
        collection = self.get_collection()
        matches = collection.query(
            query_embeddings=[self.embedding.embed_query(query)],
            n_results=k,
            where={
                "$and": [
                    {"user_id": user_id},
                    {"document_id": {"$in": active_documents}},
                ]
            },
            include=["metadatas", "documents", "distances"],
        )
        return [
            {
                "content": content,
                "source": meta["source"],
                "page": meta["page"],
                "section": meta["section"],
                "document_id": meta["document_id"],
                "chunk_id": meta["chunk_id"],
                "score": 1 - float(distance),
            }
            for content, meta, distance in zip(
                matches["documents"][0],
                matches["metadatas"][0],
                matches["distances"][0],
            )
            if 1 - float(distance) >= self.settings.rag_min_score
        ]
