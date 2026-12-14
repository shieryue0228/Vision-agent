from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.errors import AppError
from app.core.security import token_subject
from app.models.entities import User

bearer = HTTPBearer(auto_error=False)


def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    if not credentials:
        raise AppError(401, "UNAUTHORIZED", "请登录后继续")
    user_id = token_subject(credentials.credentials, request.app.state.jwt_secret)
    with request.app.state.db.sessions() as db:
        user = db.get(User, user_id)
    if not user:
        raise AppError(401, "UNAUTHORIZED", "登录已失效，请重新登录")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
