from uuid import UUID

from fastapi import APIRouter, File, Query, Request, Response, UploadFile

from app.api.dependencies import CurrentUser
from app.core.errors import success
from app.services.asset_service import present

router = APIRouter(prefix="/assets", tags=["图片资源"])


@router.post("/upload", status_code=201)
def upload(request: Request, user: CurrentUser, file: UploadFile = File(...)):
    return success(request.app.state.assets.upload(user.id, file.filename, file.content_type, file.file))


@router.get("")
def list_assets(request: Request, user: CurrentUser, limit: int = Query(50, ge=1, le=100),
                offset: int = Query(0, ge=0)):
    return success(request.app.state.assets.list(user.id, limit, offset))


@router.get("/{asset_id}")
def asset(asset_id: UUID, request: Request, user: CurrentUser):
    return success(present(request.app.state.assets.get(user.id, str(asset_id))))


@router.get("/{asset_id}/related")
def related(asset_id: UUID, request: Request, user: CurrentUser):
    return success(request.app.state.assets.related(user.id, str(asset_id)))


@router.get("/{asset_id}/content")
def content(asset_id: UUID, request: Request, user: CurrentUser):
    raw, mime = request.app.state.assets.content(user.id, str(asset_id))
    return Response(raw, media_type=mime, headers={"Cache-Control": "private, no-store",
                                                   "X-Content-Type-Options": "nosniff"})


@router.delete("/{asset_id}")
def delete(asset_id: UUID, request: Request, user: CurrentUser):
    request.app.state.assets.delete(user.id, str(asset_id))
    return success()

