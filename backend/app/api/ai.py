import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.api.dependencies import CurrentUser
from app.core.errors import AppError, success
from app.schemas.requests import ChatRequest, ConversationCreate, ResumeRequest

router = APIRouter(prefix="/ai", tags=["视觉智能体"])
SSE_RESPONSE = {200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}}


@router.post("/conversations", status_code=201)
def create_conversation(value: ConversationCreate, request: Request, user: CurrentUser):
    return success(request.app.state.agent.store.create(user.id, value.title))


@router.get("/conversations")
def conversations(request: Request, user: CurrentUser, limit: int = Query(50, ge=1, le=100),
                  offset: int = Query(0, ge=0)):
    return success(request.app.state.agent.store.list(user.id, limit, offset))


@router.get("/conversations/{conversation_id}/messages")
def messages(conversation_id: UUID, request: Request, user: CurrentUser,
             limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0)):
    return success(request.app.state.agent.store.messages(user.id, str(conversation_id), limit, offset))


@router.get("/conversations/{conversation_id}/active-run")
def active_run(conversation_id: UUID, request: Request, user: CurrentUser):
    return success(request.app.state.agent.store.active_run(user.id, str(conversation_id)))


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: UUID, request: Request, user: CurrentUser):
    await request.app.state.agent.delete(user.id, str(conversation_id))
    return success()


def event_stream(agent, user_id: str, run) -> StreamingResponse:
    async def generate() -> AsyncIterator[str]:
        async with aclosing(agent.events(user_id, run)) as events:
            async for event in events:
                if event is None:
                    yield ": heartbeat\n\n"
                else:
                    yield "data: " + json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n\n"

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
                 "X-Run-Id": run.run_id, "X-Conversation-Id": run.conversation_id},
    )


@router.post("/chat/stream", response_class=StreamingResponse, responses=SSE_RESPONSE)
async def stream(value: ChatRequest, request: Request, user: CurrentUser):
    agent = request.app.state.agent
    return event_stream(agent, user.id, await agent.start(user.id, value))


@router.post("/chat")
async def chat(value: ChatRequest, request: Request, user: CurrentUser):
    agent = request.app.state.agent
    run = await agent.start(user.id, value)
    async with aclosing(agent.events(user.id, run)) as events:
        async for event in events:
            if event and event["type"] in {"done", "interrupt"}:
                return success(event)
            if event and event["type"] == "error":
                raise AppError(504 if event["code"] == "RUN_TIMEOUT" else 502,
                               event["code"], event["message"])
    raise AppError(502, "MISSING_REPORT", "系统未取得有效报告")


@router.get("/runs/{run_id}")
def get_run(run_id: UUID, request: Request, user: CurrentUser):
    return success(request.app.state.agent.store.get_run(user.id, str(run_id)))


@router.post("/runs/{run_id}/resume", response_class=StreamingResponse, responses=SSE_RESPONSE)
async def resume(run_id: UUID, value: ResumeRequest, request: Request, user: CurrentUser):
    agent = request.app.state.agent
    return event_stream(agent, user.id, await agent.resume(user.id, str(run_id), value))


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: UUID, request: Request, user: CurrentUser):
    return success(request.app.state.agent.store.cancel_waiting(user.id, str(run_id)))
