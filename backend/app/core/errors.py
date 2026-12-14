import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def success(data: Any = None) -> dict:
    return {"success": True, "code": "OK", "data": data}


def failure(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"success": False, "code": code, "message": message},
        headers=headers,
    )


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def known_error(_: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
        return failure(exc.status, exc.code, exc.message, headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = ", ".join(
            ".".join(str(part) for part in err["loc"]) for err in exc.errors()[:5]
        )
        return failure(422, "INVALID_REQUEST", f"请求参数无效（{fields}）")

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return failure(exc.status_code, "HTTP_ERROR", "请求无法处理", exc.headers)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled %s on %s", type(exc).__name__, request.scope.get("route"))
        return failure(500, "INTERNAL_ERROR", "服务器处理失败")
