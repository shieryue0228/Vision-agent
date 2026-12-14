from datetime import UTC, datetime, timedelta
from uuid import UUID

import bcrypt
import jwt
from pydantic import SecretStr

from app.core.errors import AppError

ISSUER = "vision-agent"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, hashed: str | bytes) -> bool:
    digest = hashed.encode("ascii") if isinstance(hashed, str) else hashed
    return bcrypt.checkpw(password.encode("utf-8"), digest)


def issue_token(user_id: str, secret: SecretStr, minutes: int) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {"sub": user_id, "iat": now, "exp": now + timedelta(minutes=minutes), "iss": ISSUER},
        secret.get_secret_value(), algorithm="HS256",
    )


def token_subject(token: str, secret: SecretStr) -> str:
    try:
        claims = jwt.decode(
            token, secret.get_secret_value(), algorithms=["HS256"], issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
        return str(UUID(claims["sub"]))
    except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
        raise AppError(401, "UNAUTHORIZED", "登录已失效，请重新登录") from exc
