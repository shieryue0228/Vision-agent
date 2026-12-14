from sqlalchemy.exc import IntegrityError

from app.core.db import Database
from app.core.errors import AppError
from app.core.security import hash_password, verify_password
from app.models.entities import User
from app.repositories.resources import user_by_name
from app.schemas.requests import Credentials

FALLBACK_DIGEST = b"$2b$12$7HQsMQgyML42jXF5s/5yv.fYfTW14FPrADCZwzDmQmPQ2gEpyAvo6"


def register(database: Database, value: Credentials) -> User:
    result = User(username=value.username, password_hash=hash_password(value.password))
    try:
        with database.sessions.begin() as db:
            db.add(result)
    except IntegrityError as exc:
        raise AppError(409, "USERNAME_EXISTS", "用户名已被使用") from exc
    return result


def authenticate(database: Database, value: Credentials) -> User:
    with database.sessions() as db:
        user = user_by_name(db, value.username)
    valid = verify_password(value.password, user.password_hash if user else FALLBACK_DIGEST)
    if not user or not valid:
        raise AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")
    return user


def account(user: User) -> dict:
    return {"id": user.id, "username": user.username}
