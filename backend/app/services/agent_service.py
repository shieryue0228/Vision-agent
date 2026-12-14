import asyncio
import logging
from contextlib import suppress
from threading import Event
from time import perf_counter
from typing import AsyncIterator

from langchain_openai import ChatOpenAI
from langgraph.types import Command
from sqlalchemy.exc import IntegrityError

from app.agents.graph import build_graph, report_for, text_content
from app.agents.planning import PlanValidator
from app.agents.review import validate_edit, validate_reference
from app.agents.state import RunContext
from app.core.errors import AppError
from app.repositories.conversations import ConversationStore, PreparedRun, WAITING
from app.schemas.requests import ChatRequest, ResumeRequest
from app.services.asset_service import present
from app.tools.vision_tools import auditable_tool, build_tools

logger = logging.getLogger(__name__)
EVENTS = {"tool_start", "tool_end", "plan_created", "plan_updated", "task_start",
          "task_end", "task_retry", "replanning", "inputs"}


class AgentService:
    def __init__(self, app_state, checkpointer, model=None):
        self.settings = settings = app_state.settings
        self.store = ConversationStore(app_state.db, settings)
        self.assets = app_state.assets
        self.slots = asyncio.Semaphore(settings.max_active_runs)
        self.checkpointer = checkpointer
        self.graph = None

        if model is None and settings.llm_api_key and settings.llm_model:
            model = ChatOpenAI(
                api_key=settings.llm_api_key, base_url=settings.llm_base_url,
                model=settings.llm_model, timeout=settings.llm_timeout,
                max_retries=0, temperature=0, max_tokens=3200,
            )
        if model is not None:
            tools = build_tools(app_state.assets, app_state.yolo, app_state.derain,
                                app_state.quality, app_state.knowledge)
            self.validator = PlanValidator(tools, settings.max_tool_calls)
            self.graph = build_graph(
                model, tools, auditable_tool(app_state.db, asyncio.to_thread),
                checkpointer, settings.max_tool_calls,
                max_parallel=settings.max_parallel_tasks, max_retries=settings.max_task_retries,
                max_replans=settings.max_replans, retry_delay=settings.task_retry_delay,
                confirmation_tasks=settings.plan_confirmation_tasks,
                review_inputs=settings.review_missing_reference,
            )

    async def _reserve(self) -> None:
        if self.graph is None:
            raise AppError(503, "LLM_NOT_CONFIGURED", "尚未配置对话模型")
        if self.slots.locked():
            raise AppError(429, "AGENT_BUSY", "当前任务较多，请稍后重试")
        await self.slots.acquire()

    async def start(self, user_id: str, request: ChatRequest) -> PreparedRun:
        await self._reserve()
        task = asyncio.create_task(asyncio.to_thread(self.store.start, user_id, request))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                run = await task
                await asyncio.to_thread(self.store.finish, run.run_id, "cancelled", 0, None, "REQUEST_CANCELLED")
            finally:
                self.slots.release()
            raise
        except IntegrityError as exc:
            self.slots.release()
            raise AppError(409, "CONVERSATION_BUSY", "会话状态已变更，请重试") from exc
        except Exception:
            self.slots.release()
            raise

    def config(self, run_id: str) -> dict:
        """每条 run 有自己的线程。会话历史仍由业务数据库按 conversation_id 管理。"""
        return {
            "configurable": {"thread_id": run_id},
            "recursion_limit": self.settings.max_tool_calls * 7 + self.settings.max_replans * 3 + 12,
        }

    async def resume(self, user_id: str, run_id: str, request: ResumeRequest) -> PreparedRun:
        """先检查归属、暂停令牌和输入，再原子申领执行权。"""
        info = await asyncio.to_thread(self.store.get_run, user_id, run_id)
        waiting = info["interrupt"]
        if info["status"] not in WAITING or not waiting or waiting["interrupt_id"] != request.interrupt_id:
            raise AppError(409, "RUN_NOT_WAITING", "等待状态已变化，请刷新后查看")
        if self.graph is None:
            raise AppError(503, "LLM_NOT_CONFIGURED", "尚未配置对话模型")
        snapshot = await self.graph.aget_state(self.config(run_id))
        if (len(snapshot.interrupts) != 1 or snapshot.interrupts[0].id != request.interrupt_id
                or snapshot.values.get("conversation_id") != info["conversation_id"]):
            raise AppError(409, "CHECKPOINT_UNAVAILABLE", "暂停检查点已失效，请取消当前任务后重新开始")
        if request.action not in waiting["options"]:
            raise AppError(422, "INVALID_RESUME_ACTION", "该动作不适用于当前暂停状态")
        decision = {"action": request.action}
        if request.action == "edit":
            if request.plan is None:
                raise AppError(422, "PLAN_REQUIRED", "请提交修改后的任务计划")
            decision["plan"] = validate_edit(snapshot.values, request.plan, self.validator)
        elif request.action == "provide_reference":
            if request.reference_image_id is None:
                raise AppError(422, "REFERENCE_REQUIRED", "请选择干净参考图")
            reference = present(await asyncio.to_thread(self.assets.get, user_id, str(request.reference_image_id)))
            validate_reference(snapshot.values, reference)
            decision["asset"] = reference

        await self._reserve()
        claim = asyncio.create_task(asyncio.to_thread(self.store.claim_resume, user_id, run_id, request.interrupt_id))
        try:
            await asyncio.shield(claim)
        except asyncio.CancelledError:
            try:
                await claim
                await asyncio.to_thread(self.store.finish, run_id, "cancelled", info["duration_ms"] or 0,
                                        None, "REQUEST_CANCELLED")
            finally:
                self.slots.release()
            raise
        except Exception:
            self.slots.release()
            raise
        return PreparedRun(run_id, info["conversation_id"], snapshot.values,
                           info["duration_ms"] or 0, {request.interrupt_id: decision})

    async def delete(self, user_id: str, conversation_id: str) -> None:
        run_ids = await asyncio.to_thread(self.store.delete, user_id, conversation_id)
        for key in [conversation_id, *run_ids]:
            await self.checkpointer.adelete_thread(key)

    async def events(self, user_id: str, run: PreparedRun) -> AsyncIterator[dict | None]:
        queue: asyncio.Queue[dict | None] = asyncio.Queue(maxsize=128)
        task = asyncio.create_task(self._produce(user_id, run, queue))
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=10)
                except TimeoutError:
                    if task.done():
                        await task
                    yield None
                    continue
                yield event
                if event["type"] in {"error", "done", "interrupt"}:
                    break
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _produce(self, user_id: str, run: PreparedRun, queue: asyncio.Queue) -> None:
        identifiers = {"conversation_id": run.conversation_id, "run_id": run.run_id}
        cancelled = Event()
        clock = perf_counter()
        terminal = False

        async def emit(kind: str, **fields) -> None:
            await queue.put({**fields, "type": kind, **identifiers})

        def duration() -> int:
            return run.duration_ms + round((perf_counter() - clock) * 1000)

        async def finish(status: str, report=None, code=None):
            return await asyncio.to_thread(self.store.finish, run.run_id, status, duration(), report, code)

        try:
            await emit("status", message="正在恢复任务" if run.resume_payload else "正在分析任务")
            await emit("inputs", assets=run.graph_input["input_assets"])
            config = self.config(run.run_id)
            graph_input = Command(resume=run.resume_payload) if run.resume_payload else run.graph_input
            remaining = max(0, self.settings.run_timeout - run.duration_ms / 1000)
            async with asyncio.timeout(remaining):
                async for event in self.graph.astream_events(
                    graph_input, config=config, context=RunContext(user_id, run.run_id, cancelled), version="v2",
                ):
                    kind, name, data = event["event"], event["name"], event["data"]
                    node = event["metadata"].get("langgraph_node")
                    if kind == "on_custom_event" and name.removeprefix("vision_") in EVENTS and name.startswith("vision_"):
                        await emit(name.removeprefix("vision_"), **data)
                    elif kind == "on_chain_start" and name == node == "answer":
                        await emit("status", message="正在整理结果")
                    elif kind == "on_chat_model_stream" and node == "answer":
                        if token := text_content(data.get("chunk")):
                            await emit("token", content=token)
                snapshot = await self.graph.aget_state(config)
            state = snapshot.values
            if snapshot.interrupts:
                interrupted = snapshot.interrupts[0]
                payload = {**interrupted.value, **identifiers, "interrupt_id": interrupted.id,
                           "plan": state["plan"], "task_statuses": state["task_statuses"],
                           "plan_version": state["plan_version"], "inputs": state["input_assets"],
                           "steps": state["steps"]}
                status = "waiting_confirmation" if payload["interrupt_type"] == "plan_confirmation" else "waiting_input"
                paused = await asyncio.to_thread(self.store.pause, run.run_id, status, duration(), payload)
                terminal = True
                await emit("interrupt", **payload, status=status, wait_until=paused["wait_until"])
                return
            if not state.get("final_answer"):
                raise AppError(502, "MISSING_REPORT", "系统未取得有效报告")
            report = report_for(state)
            if not await finish(report["execution_status"], report):
                raise AppError(409, "RUN_EXPIRED", "任务执行记录已失效")
            terminal = True
            await emit("done", report=report, duration_ms=duration())
        except asyncio.CancelledError:
            cancelled.set()
            if not terminal:
                try:
                    await asyncio.shield(finish("cancelled", code="REQUEST_CANCELLED"))
                except Exception as exc:
                    logger.error("Could not record run cancellation %s (%s)", run.run_id, type(exc).__name__)
            raise
        except Exception as exc:
            cancelled.set()
            if isinstance(exc, TimeoutError):
                code, message = "RUN_TIMEOUT", "任务执行超时，请缩小任务范围后重试"
            elif isinstance(exc, AppError):
                code, message = exc.code, exc.message
            else:
                logger.warning("Agent run %s failed (%s)", run.run_id, type(exc).__name__)
                code, message = "AGENT_FAILED", "模型或工作流执行失败，请稍后重试"
            try:
                await finish("failed", code=code)
            except Exception as persistence_error:
                logger.error("Could not record run failure %s (%s)", run.run_id, type(persistence_error).__name__)
            terminal = True
            await emit("error", code=code, message=message, duration_ms=duration())
        finally:
            self.slots.release()
