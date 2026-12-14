"""真实 HTTP 接口、SSE、SQLAlchemy 数据库与 SQLite 检查点。Planner、去雨像素使用测试替身。"""

import json
from datetime import timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Base, Database
from app.main import create_app
from app.models.entities import AgentRun, Message, ToolExecution, now

from test_agent_dag import D, K, Q, ScriptedModel, task


def expect(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def events(response):
    assert response.status_code == 200, response.text
    assert "text/event-stream" in response.headers["content-type"]
    return [json.loads(frame[6:]) for frame in response.text.split("\n\n") if frame.startswith("data: ")]


def account(client, name):
    client.post("/api/auth/register", json={"username": name, "password": "password123"})
    data = expect(client.post("/api/auth/login", json={"username": name, "password": "password123"}))
    return {"Authorization": "Bearer " + data["access_token"]}


def upload(client, headers, size=(40, 40), color="silver"):
    image = BytesIO()
    Image.new("RGB", size, color).save(image, format="PNG")
    return expect(client.post("/api/assets/upload", headers=headers,
                              files={"file": ("test.png", image.getvalue(), "image/png")}), 201)["image_id"]


def settings_at(path, **overrides):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{path / 'db.sqlite3'}",
                        data_dir=path, max_active_runs=1, plan_confirmation_tasks=2,
                        jwt_secret="temporary-test-secret-with-more-than-32-bytes", **overrides)
    database = Database(settings.database_url)
    Base.metadata.create_all(database.engine)
    database.engine.dispose()
    return settings


def requests_for(original, comparison=False):
    derain = {**D, "args": {"image_id": original}}
    quality = {**Q, "args": {"image_ids": [original, Q["args"]["image_ids"][1]],
                             "metrics": ["psnr", "ssim"]}}
    inspect = task("T2", "get_image_info", {"image_id": original}, "T1")
    return [derain, quality if comparison else inspect]


def set_derain(app, calls):
    def derive(user_id, image_id, **_kwargs):
        calls.append(image_id)
        source = app.state.assets.image(user_id, image_id)
        asset = app.state.assets.derived(user_id, image_id, "derained", source, {})
        return {"original_image_id": image_id, "derained_image_id": asset["image_id"], "asset": asset}
    app.state.derain.run = derive


def post_resume(client, headers, waiting, action="approve", **kwargs):
    return client.post(f"/api/ai/runs/{waiting['run_id']}/resume", headers=headers,
                       json={"interrupt_id": waiting["interrupt_id"], "action": action, **kwargs})


def start(client, headers, original, **kwargs):
    return client.post("/api/ai/chat/stream", headers=headers,
                       json={"message": "比较去雨结果", "image_ids": [original], **kwargs})


def test_confirmation_edit_authorization_duplicate_refresh_and_isolation(tmp_path):
    model = ScriptedModel([])
    app = create_app(settings_at(tmp_path), chat_model=model)
    with TestClient(app) as client:
        owner, stranger = account(client, "owner"), account(client, "stranger")
        original = upload(client, owner)
        model.plans = iter([{"goal": "处理", "intent": "mixed", "tasks": requests_for(original)},
                            {"goal": "打招呼", "intent": "chat", "tasks": []}])
        calls = []
        set_derain(app, calls)
        feed = events(start(client, owner, original))
        waiting = feed[-1]
        run, convo = waiting["run_id"], waiting["conversation_id"]
        assert waiting["type"] == "interrupt" and waiting["status"] == "waiting_confirmation"
        assert calls == [] and [item["type"] for item in feed].count("plan_created") == 1
        assert not any(item["type"] in {"done", "error", "tool_start"} for item in feed)

        active = expect(client.get(f"/api/ai/conversations/{convo}/active-run", headers=owner))
        assert active["interrupt"]["interrupt_id"] == waiting["interrupt_id"]
        assert expect(client.get(f"/api/ai/runs/{run}", headers=owner))["status"] == "waiting_confirmation"
        assert start(client, owner, original, conversation_id=convo).json()["code"] == "RUN_WAITING"
        assert post_resume(client, stranger, waiting).status_code == 404
        assert client.get(f"/api/ai/runs/{run}", headers=stranger).status_code == 404

        separate = expect(client.post("/api/ai/chat", headers=owner, json={"message": "你好"}))
        assert separate["type"] == "done" and separate["run_id"] != run
        assert separate["conversation_id"] != convo
        edited = waiting["plan"]
        edited["tasks"][0]["depends_on"] = ["T2"]
        assert post_resume(client, owner, waiting, "edit", plan=edited).json()["code"] == "CYCLIC_PLAN"
        edited["tasks"][0]["depends_on"] = []
        edited["tasks"][1]["description"] = "读取原始图像的实际宽高"
        resumed = events(post_resume(client, owner, waiting, "edit", plan=edited))
        assert resumed[-1]["type"] == "done" and resumed[-1]["run_id"] == run
        assert resumed[-1]["report"]["plan_version"] == 2
        assert len(calls) == 1
        assert [row["task_id"] for row in resumed if row["type"] == "tool_end"] == ["T1", "T2"]
        assert post_resume(client, owner, waiting).json()["code"] == "RUN_NOT_WAITING"
        rows = expect(client.get(f"/api/ai/conversations/{convo}/messages", headers=owner))
        assert [(row["run_id"], row["role"]) for row in rows] == [(run, "user"), (run, "assistant")]


def test_restart_and_resume_reference_same_run_and_preserve_derain(tmp_path):
    settings = settings_at(tmp_path)
    model = ScriptedModel([])
    calls = []
    app = create_app(settings, chat_model=model)
    with TestClient(app) as client:
        owner, stranger = account(client, "owner"), account(client, "stranger")
        original, reference = upload(client, owner), upload(client, owner, color="white")
        wrong_size, foreign = upload(client, owner, (64, 64)), upload(client, stranger)
        model.plans = iter([{"goal": "评价", "intent": "mixed", "tasks": requests_for(original, True)}])
        set_derain(app, calls)
        response = expect(client.post("/api/ai/chat", headers=owner, json={
            "message": "去雨并计算 PSNR、SSIM", "image_ids": [original],
        }))
        assert response["type"] == "interrupt" and response["interrupt_type"] == "plan_confirmation"
        approved = events(post_resume(client, owner, response))
        waiting = approved[-1]
        assert waiting["interrupt_type"] == "missing_input"
        assert waiting["error_code"] == "REFERENCE_REQUIRED" and waiting["task_statuses"]["T4"] == "blocked"
        assert waiting["task_statuses"]["T1"] == "succeeded" and calls == [original]
        derained_id = waiting["steps"][0]["data"]["derained_image_id"]
        assert post_resume(client, owner, response).json()["code"] == "RUN_NOT_WAITING"
        assert post_resume(client, owner, waiting, "provide_reference", reference_image_id=wrong_size).status_code == 422
        assert post_resume(client, owner, waiting, "provide_reference", reference_image_id=foreign).status_code == 404

    assert (tmp_path / "workflow.sqlite3").exists()
    restarted = create_app(settings, chat_model=ScriptedModel([]))
    with TestClient(restarted) as client:
        set_derain(restarted, calls)
        run, convo = waiting["run_id"], waiting["conversation_id"]
        active = expect(client.get(f"/api/ai/conversations/{convo}/active-run", headers=owner))
        assert active["status"] == "waiting_input"
        resumed = events(post_resume(client, owner, active["interrupt"], "provide_reference",
                                     reference_image_id=reference))
        assert resumed[-1]["type"] == "done" and resumed[-1]["run_id"] == run
        report = resumed[-1]["report"]
        assert [step["name"] for step in report["steps"]] == ["derain_image", "assess_image_quality", "assess_image_quality"]
        assert report["steps"][-1]["args"] == {"image_ids": [original, derained_id],
                                               "reference_image_id": reference, "metrics": ["psnr", "ssim"]}
        assert all(set(row["metrics"]) == {"psnr", "ssim"} for row in report["steps"][-1]["data"]["images"])
        assert calls == [original]
        with restarted.state.db.sessions() as db:
            records = db.scalars(select(ToolExecution).where(ToolExecution.run_id == run)).all()
            messages = db.scalars(select(Message).where(Message.run_id == run)).all()
            assert sorted(row.role for row in messages) == ["assistant", "user"]
            assert sorted((row.task_id, row.status) for row in records) == [
                ("T1", "succeeded"), ("T4", "failed"), ("T4", "succeeded"),
            ]
            assert len({record.tool_call_id for record in records}) == 3


@pytest.mark.parametrize("expired", [False, True])
def test_waiting_run_cancel_or_expire_releases_conversation(tmp_path, expired):
    model = ScriptedModel([])
    app = create_app(settings_at(tmp_path), chat_model=model)
    with TestClient(app) as client:
        owner = account(client, "owner")
        original = upload(client, owner)
        model.plans = iter([{"goal": "处理", "intent": "mixed", "tasks": requests_for(original)},
                            {"goal": "打招呼", "intent": "chat", "tasks": []}])
        waiting = events(start(client, owner, original))[-1]
        run, convo = waiting["run_id"], waiting["conversation_id"]
        if expired:
            with app.state.db.sessions.begin() as db:
                db.get(AgentRun, run).lease_until = now() - timedelta(seconds=1)
            status = expect(client.get(f"/api/ai/runs/{run}", headers=owner))
            assert status["error_code"] == "HUMAN_WAIT_EXPIRED" and status["status"] == "failed"
        else:
            status = expect(client.post(f"/api/ai/runs/{run}/cancel", headers=owner))
            assert status["status"] == "cancelled"
        assert post_resume(client, owner, waiting).status_code == 409
        assert expect(client.get(f"/api/ai/conversations/{convo}/active-run", headers=owner)) is None
        next_run = expect(client.post("/api/ai/chat", headers=owner, json={
            "message": "你好", "conversation_id": convo,
        }))
        assert next_run["type"] == "done" and next_run["run_id"] != run


def test_resume_keeps_original_budget_and_execution_deadline(tmp_path):
    settings = settings_at(tmp_path, run_timeout=30)
    model = ScriptedModel([])
    app = create_app(settings, chat_model=model)
    with TestClient(app) as client:
        owner = account(client, "owner")
        original = upload(client, owner)
        model.plans = iter([{"goal": "处理", "intent": "mixed", "tasks": requests_for(original)}])
        calls = []
        set_derain(app, calls)
        waiting = events(start(client, owner, original))[-1]
        assert waiting["interrupt_type"] == "plan_confirmation"
        # 模拟前一段执行已经用完预算，等待期间未增加 duration_ms。
        with app.state.db.sessions.begin() as db:
            db.get(AgentRun, waiting["run_id"]).duration_ms = 30_000
        terminal = events(post_resume(client, owner, waiting))[-1]
        assert terminal["type"] == "error" and terminal["code"] == "RUN_TIMEOUT"
        assert expect(client.get(f"/api/ai/runs/{waiting['run_id']}", headers=owner))["status"] == "failed"
        assert not calls


def test_blind_metrics_require_explicit_resume_choice(tmp_path, monkeypatch):
    initial = settings_at(tmp_path, max_tool_calls=2)
    settings = initial.model_copy(update={"plan_confirmation_tasks": 0})
    model = ScriptedModel([])
    app = create_app(settings, chat_model=model)
    with TestClient(app) as client:
        owner = account(client, "owner")
        original = upload(client, owner)
        model.plans = iter([{"goal": "评估", "intent": "quality", "tasks": [{
            "task_id": "T1", "tool_name": "assess_image_quality", "description": "需要参考图的评估",
            "depends_on": [], "args": {"image_ids": [original], "metrics": ["psnr", "ssim"]},
        }]}])
        monkeypatch.setattr(app.state.quality, "blind_metric", lambda name, pixels: 10.0)
        waiting = events(start(client, owner, original))[-1]
        assert waiting["interrupt_type"] == "missing_input"
        assert waiting["plan"]["tasks"][0]["args"]["metrics"] == ["psnr", "ssim"]
        assert post_resume(client, owner, waiting, "approve").status_code == 422
        terminal = events(post_resume(client, owner, waiting, "use_blind_metrics"))[-1]
        assert terminal["type"] == "done"
        steps = terminal["report"]["steps"]
        assert len(steps) == 2 and steps[0]["args"]["metrics"] == ["psnr", "ssim"]
        assert steps[1]["args"]["metrics"] == ["brisque", "piqe"]
        assert terminal["report"]["plan_version"] == 2
