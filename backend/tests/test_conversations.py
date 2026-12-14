from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Base, Database
from app.core.errors import AppError
from app.models.entities import AgentRun, User, now
from app.repositories.conversations import ConversationStore
from app.schemas.requests import ChatRequest


@pytest.fixture
def store_and_accounts(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'history.db'}")
    database = Database(settings.database_url)
    Base.metadata.create_all(database.engine)
    first = User(username="first", password_hash="unused")
    second = User(username="second", password_hash="unused")
    with database.sessions.begin() as session:
        session.add_all([first, second])
    try:
        yield database, ConversationStore(database, settings), first.id, second.id
    finally:
        database.engine.dispose()


def test_history_is_owned_persistent_and_ordered(store_and_accounts):
    _, store, first, second = store_and_accounts
    run = store.start(first, ChatRequest(message="第一轮"))
    assert store.finish(run.run_id, "succeeded", 350, {
        "answer": "已完成", "steps": [], "citations": [],
    })
    with pytest.raises(AppError) as error:
        store.messages(second, run.conversation_id, 10, 0)
    assert error.value.code == "NOT_FOUND"
    assert [row["content"] for row in store.messages(first, run.conversation_id, 10, 0)] == ["第一轮", "已完成"]
    second_run = store.start(first, ChatRequest(message="第二轮", conversation_id=run.conversation_id))
    assert [row.content for row in second_run.graph_input["history"]] == ["第一轮", "已完成"]


def test_active_run_prevents_overlap_and_expired_lease_recovers(store_and_accounts):
    db, store, first, _ = store_and_accounts
    run = store.start(first, ChatRequest(message="第一轮"))
    next_input = ChatRequest(message="第二轮", conversation_id=run.conversation_id)
    with pytest.raises(AppError) as error:
        store.start(first, next_input)
    assert error.value.code == "CONVERSATION_BUSY"
    with db.sessions.begin() as session:
        session.get(AgentRun, run.run_id).lease_until = now() - timedelta(seconds=1)
    replacement = store.start(first, next_input)
    assert replacement.run_id != run.run_id
    with db.sessions() as session:
        old = session.scalar(select(AgentRun).where(AgentRun.id == run.run_id))
        assert old.error_code == "RUN_INTERRUPTED"
        assert old.active_slot is None
    assert not store.finish(run.run_id, "succeeded", 0)
