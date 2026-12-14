from bisect import bisect_right

import pymupdf
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.core.errors import AppError

SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=650,  # 每个文本块目标长度约为 650 个字符。
    chunk_overlap=100,  # 相邻文本块重叠 100 个字符 重叠是为了避免一句话恰好被切断，导致上下文丢失。
    separators=["\n\n", "\n", "。", "！", "？", "；", ". ", " ", ""],
)


def parse_pdf(
    raw: bytes, filename: str, user_id: str, document_id: str, max_pages: int
) -> tuple[list[Document], int]:
    if not raw.startswith(b"%PDF-"):
        raise AppError(415, "INVALID_PDF", "文件内容不符合 PDF 格式")
    try:
        with pymupdf.open(stream=raw, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise AppError(422, "ENCRYPTED_PDF", "请上传可直接读取的 PDF")
            page_count = pdf.page_count
            if page_count > max_pages:
                raise AppError(413, "PDF_TOO_LONG", "PDF 页数超过限制")
            outline = sorted(
                (page, title.strip()[:160])
                for _, title, page in pdf.get_toc()
                if page > 0
            )
            headings = [page for page, _ in outline]
            pages: list[Document] = []
            total_chars = 0
            for index, page in enumerate(pdf, start=1):
                inside = page.get_text(sort=True).strip()  # 提取 PDF 每一页的文字。
                total_chars += len(inside)
                if total_chars > 600_000:
                    raise AppError(413, "PDF_TEXT_LIMIT", "PDF 提取文本超过限制")
                if not inside:
                    continue
                position = bisect_right(headings, index) - 1
                pages.append(  # 保留来源信息。 这就是为什么后面模型能够回答第几页、来自哪篇文档。
                    Document(
                        page_content=inside,
                        metadata={
                            "user_id": user_id,
                            "document_id": document_id,
                            "source": filename,
                            "page": index,
                            "section": outline[position][1] if position >= 0 else "",
                        },
                    )
                )
    except (pymupdf.FileDataError, RuntimeError, ValueError) as exc:
        raise AppError(422, "INVALID_PDF", "PDF 损坏或无法解析") from exc
    chunks = SPLITTER.split_documents(pages)  # 文本切分。
    if not chunks:
        raise AppError(422, "NO_PDF_TEXT", "未提取到可索引文本，请为扫描件先执行 OCR")
    for index, chunk in enumerate(chunks):
        chunk.metadata["chunk_id"] = f"{document_id}:{index}"
    return chunks, page_count
