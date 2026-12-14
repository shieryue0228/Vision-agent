from fastapi import APIRouter, Request

from app.api.dependencies import CurrentUser
from app.core.errors import success
from app.core.security import issue_token
from app.schemas.requests import Credentials
from app.services.auth_service import account, authenticate, register

router = APIRouter(prefix="/auth", tags=["身份认证"])


@router.post("/register", status_code=201)
def register_user(value: Credentials, request: Request):
    return success(account(register(request.app.state.db, value)))


@router.post("/login")
def login(value: Credentials, request: Request):
    state = request.app.state
    user = authenticate(state.db, value)
    return success({
        "access_token": issue_token(user.id, state.jwt_secret, state.settings.jwt_minutes),
        "token_type": "bearer",
        "user": account(user),
    })


@router.get("/me")
def me(user: CurrentUser):
    return success(account(user))
