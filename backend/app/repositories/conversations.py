from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.models.entities import AgentRun, Asset, Conversation, Message, now
from app.repositories.resources import list_owned, owned
from app.schemas.requests import ChatRequest
from app.services.asset_service import present


@dataclass
class PreparedRun:
    run_id: str
    conversation_id: str
    graph_input: dict
    duration_ms: int = 0
    resume_payload: dict | None = None


WAITING = {"waiting_confirmation", "waiting_input"}


def run_info(run: AgentRun) -> dict:
    return {"run_id": run.id, "conversation_id": run.conversation_id,
            "status": run.status, "duration_ms": run.duration_ms,
            "error_code": run.error_code, "interrupt": run.waiting_payload,
            "wait_until": run.lease_until.isoformat() + "Z" if run.status in WAITING and run.lease_until else None}


def conversation_info(row: Conversation) -> dict:
    return {
        "conversation_id": row.id,
        "title": row.title,
        "created_at": row.created_at.isoformat() + "Z",
        "updated_at": row.updated_at.isoformat() + "Z",
    }


def message_info(row: Message) -> dict:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "role": row.role,
        "content": row.content,
        "image_ids": row.asset_ids,
        "report": row.report,
        "created_at": row.created_at.isoformat() + "Z",
    }


class ConversationStore:
    def __init__(self, database: Database, settings: Settings):
        self.database, self.settings = database, settings

    def create(self, user_id: str, title: str) -> dict:
        with self.database.sessions.begin() as db:
            row = Conversation(user_id=user_id, title=title)
            db.add(row)
        return conversation_info(row)

    def list(self, user_id: str, limit: int, offset: int) -> list[dict]:
        with self.database.sessions() as db:
            return [
                conversation_info(row)
                for row in list_owned(db, Conversation, user_id, limit, offset)
            ]

    def messages(
        self, user_id: str, conversation_id: str, limit: int, offset: int
    ) -> list[dict]:
        with self.database.sessions() as db:
            owned(db, Conversation, conversation_id, user_id)
            rows = db.scalars(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(limit)
                .offset(offset)
            )
            return [message_info(row) for row in reversed(list(rows))]

    def _check_active(self, db, conversation_id: str) -> None:
        active = db.scalar(
            select(AgentRun)
            .where(AgentRun.active_slot == conversation_id)
            .with_for_update()
        )
        if active:
            if active.lease_until and active.lease_until > now():
                if active.status in WAITING:
                    raise AppError(409, "RUN_WAITING", "请先恢复或取消当前等待中的任务")
                raise AppError(
                    409, "CONVERSATION_BUSY", "此会话正在执行任务，请等待结束"
                )
            active.error_code = "HUMAN_WAIT_EXPIRED" if active.status in WAITING else "RUN_INTERRUPTED"
            active.status = "failed"
            active.active_slot = None
            active.lease_until = None
            active.interrupt_id = None
            active.waiting_payload = None
            db.flush()

    def delete(self, user_id: str, conversation_id: str) -> list[str]:
        with self.database.sessions.begin() as db:
            item = owned(db, Conversation, conversation_id, user_id, lock=True)
            self._check_active(db, conversation_id)
            run_ids = list(db.scalars(select(AgentRun.id).where(AgentRun.conversation_id == conversation_id)))
            db.delete(item)
            return run_ids

    def _owned_run(self, db, user_id: str, run_id: str, *, lock: bool = False) -> AgentRun:
        query = (select(AgentRun).join(Conversation)
                 .where(AgentRun.id == run_id, Conversation.user_id == user_id))
        row = db.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise AppError(404, "NOT_FOUND", "任务不存在或已删除")
        return row

    def _expire_wait(self, db, run: AgentRun) -> None:
        if run.status in WAITING and (not run.lease_until or run.lease_until <= now()):
            db.execute(update(AgentRun).where(AgentRun.id == run.id, AgentRun.status == run.status,
                                              AgentRun.interrupt_id == run.interrupt_id).values(
                status="failed", error_code="HUMAN_WAIT_EXPIRED", lease_until=None,
                active_slot=None, waiting_payload=None, interrupt_id=None,
            ))
            db.refresh(run)

    def get_run(self, user_id: str, run_id: str) -> dict:
        with self.database.sessions.begin() as db:
            run = self._owned_run(db, user_id, run_id)
            self._expire_wait(db, run)
            return run_info(run)

    def active_run(self, user_id: str, conversation_id: str) -> dict | None:
        with self.database.sessions.begin() as db:
            owned(db, Conversation, conversation_id, user_id)
            run = db.scalar(select(AgentRun).where(AgentRun.active_slot == conversation_id))
            if run:
                self._expire_wait(db, run)
            return run_info(run) if run and run.active_slot else None

    def pause(self, run_id: str, status: str, duration: int, payload: dict) -> dict:
        """计算资源可释放，会话槽继续归本 run，等待采用独立租约。"""
        with self.database.sessions.begin() as db:
            run = db.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
            if run is None or run.status != "running":
                raise AppError(409, "RUN_EXPIRED", "任务执行记录已失效")
            run.status, run.duration_ms = status, duration
            run.interrupt_id, run.waiting_payload = payload["interrupt_id"], payload
            run.lease_until = now() + timedelta(seconds=self.settings.human_wait_seconds)
            return run_info(run)

    def claim_resume(self, user_id: str, run_id: str, interrupt_id: str) -> None:
        """同一个中断只有一个请求可以将等待状态改为运行。"""
        with self.database.sessions.begin() as db:
            run = self._owned_run(db, user_id, run_id, lock=True)
            changed = db.execute(update(AgentRun).where(
                AgentRun.id == run.id, AgentRun.status.in_(WAITING), AgentRun.interrupt_id == interrupt_id,
                AgentRun.lease_until > now(),
            ).values(status="running", waiting_payload=None, interrupt_id=None,
                     lease_until=now() + timedelta(seconds=self.settings.run_timeout + 30)))
            if changed.rowcount != 1:
                raise AppError(409, "RUN_NOT_WAITING", "等待状态已变化，请刷新后查看")

    def cancel_waiting(self, user_id: str, run_id: str) -> dict:
        with self.database.sessions.begin() as db:
            run = self._owned_run(db, user_id, run_id, lock=True)
            changed = db.execute(update(AgentRun).where(
                AgentRun.id == run.id, AgentRun.status.in_(WAITING), AgentRun.lease_until > now(),
            ).values(status="cancelled", error_code="USER_CANCELLED", active_slot=None,
                     waiting_payload=None, interrupt_id=None, lease_until=None))
            if changed.rowcount != 1:
                raise AppError(409, "RUN_NOT_WAITING", "任务当前未等待人工输入")
            db.refresh(run)
            return run_info(run)

    def start(  # 用户每次发送消息时
        self, user_id: str, input_data: ChatRequest
    ) -> PreparedRun:
        with self.database.sessions.begin() as db:
            image_ids = list(dict.fromkeys(str(item) for item in input_data.image_ids))
            reference = (
                str(input_data.reference_image_id)
                if input_data.reference_image_id
                else None
            )
            if reference and reference not in image_ids:
                raise AppError(
                    422, "REFERENCE_NOT_ATTACHED", "请先将参考图添加到本轮附件"
                )
            inputs = [
                present(owned(db, Asset, image_id, user_id)) for image_id in image_ids
            ]
            if input_data.conversation_id:
                convo = owned(
                    db,
                    Conversation,
                    str(input_data.conversation_id),
                    user_id,
                    lock=True,
                )
                self._check_active(db, convo.id)
            else:
                convo = Conversation(user_id=user_id, title=input_data.message[:56])
                db.add(convo)
                db.flush()
            previous = list(
                db.scalars(
                    select(Message)
                    .where(Message.conversation_id == convo.id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(self.settings.history_messages)
                )
            )
            history = [
                (HumanMessage if item.role == "user" else AIMessage)(
                    content=item.content
                )
                for item in reversed(previous)
            ]
            recent_ids: list[str] = []
            recent_reports: list[dict] = []
            for item in previous:
                recent_ids.extend(item.asset_ids)
                if item.report and len(recent_reports) < 2:
                    recent_reports.append(  # 记住工具执行结果
                        {
                            "steps": item.report["steps"],
                            "citations": item.report["citations"],
                        }
                    )
                    recent_ids.extend(  # 记住历史图片
                        step["data"]["asset"]["image_id"]
                        for step in item.report["steps"]
                        if step["success"] and step["data"].get("asset")
                    )
            chosen = list(dict.fromkeys(recent_ids))[:12]
            prior_assets = (
                {
                    row.id: present(row)
                    for row in db.scalars(
                        select(Asset).where(
                            Asset.id.in_(chosen),
                            Asset.user_id == user_id,
                            Asset.deleted_at.is_(None),
                        )
                    )
                }
                if chosen
                else {}
            )
            if convo.title == "新建会话":
                convo.title = input_data.message[:56]
            convo.updated_at = now()
            run = AgentRun(
                conversation_id=convo.id,
                status="running",
                active_slot=convo.id,
                lease_until=now() + timedelta(seconds=self.settings.run_timeout + 30),
            )
            db.add(run)
            db.flush()
            db.add(
                Message(
                    conversation_id=convo.id,
                    run_id=run.id,
                    role="user",
                    content=input_data.message,
                    asset_ids=image_ids,
                )
            )
            return PreparedRun(
                run.id,
                convo.id,
                {
                    "history": history,
                    "user_input": input_data.message,
                    "conversation_id": convo.id,
                    "input_assets": inputs,
                    "previous_assets": [
                        prior_assets[key] for key in chosen if key in prior_assets
                    ],
                    "prior_results": recent_reports,
                    "reference_image_id": reference,
                },
            )

    def finish(  # Agent 完成任务后
        self,
        run_id: str,
        status: str,
        duration: int,
        report: dict | None = None,
        error_code: str | None = None,
    ) -> bool:
        with self.database.sessions.begin() as db:
            run = db.scalar(
                select(AgentRun).where(AgentRun.id == run_id).with_for_update()
            )
            if run is None or run.status != "running":
                return False
            run.status, run.active_slot, run.lease_until = status, None, None
            run.duration_ms, run.error_code = duration, error_code
            if report:
                generated = [
                    step["data"]["asset"]["image_id"]
                    for step in report["steps"]
                    if step["success"] and step["data"].get("asset")
                ]
                db.add(
                    Message(
                        conversation_id=run.conversation_id,
                        run_id=run.id,
                        role="assistant",
                        content=report["answer"],
                        asset_ids=generated,
                        report=report,
                    )
                )
            return True
