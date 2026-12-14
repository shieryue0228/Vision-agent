from uuid import UUID

from fastapi import APIRouter, File, Query, Request, Response, UploadFile

from app.api.dependencies import CurrentUser
from app.core.errors import success

router = APIRouter(prefix="/knowledge/documents", tags=["知识文档"])


@router.post("/upload", status_code=201)
def upload(request: Request, user: CurrentUser, file: UploadFile = File(...)):
    return success(request.app.state.knowledge.ingest(user.id, file.filename, file.content_type, file.file))


@router.get("")
def list_documents(request: Request, user: CurrentUser, limit: int = Query(50, ge=1, le=100),
                   offset: int = Query(0, ge=0)):
    return success(request.app.state.knowledge.list(user.id, limit, offset))


@router.get("/{document_id}")
def document(document_id: UUID, request: Request, user: CurrentUser):
    return success(request.app.state.knowledge.get(user.id, str(document_id)))


@router.get("/{document_id}/content")
def content(document_id: UUID, request: Request, user: CurrentUser):
    raw = request.app.state.knowledge.content(user.id, str(document_id))
    return Response(raw, media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="document.pdf"',
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.delete("/{document_id}")
def delete(document_id: UUID, request: Request, user: CurrentUser):
    request.app.state.knowledge.delete(user.id, str(document_id))
    return success()
