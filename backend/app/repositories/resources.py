from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.entities import Asset, Conversation, DocumentRecord, User


def user_by_name(db: Session, username: str) -> User | None:
    return db.scalar(select(User).where(User.username == username))


def owned(db: Session, model, resource_id: str, user_id: str, *, lock: bool = False):
    query = select(model).where(model.id == resource_id, model.user_id == user_id)
    if model is Asset:
        query = query.where(Asset.deleted_at.is_(None))
    result = db.scalar(query.with_for_update() if lock else query)
    if result is None:
        raise AppError(404, "NOT_FOUND", "资源不存在或已删除")
    return result


def list_owned(
    db: Session, model: type[Asset] | type[DocumentRecord] | type[Conversation],
    user_id: str, limit: int, offset: int,
) -> list:
    query = select(model).where(model.user_id == user_id)
    order = model.created_at
    if model is Asset:
        query = query.where(Asset.deleted_at.is_(None))
    if model is Conversation:
        order = model.updated_at
    return list(db.scalars(query.order_by(order.desc(), model.id.desc()).limit(limit).offset(offset)))
