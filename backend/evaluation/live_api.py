"""Exercise disconnect and non-streaming chat against a running local instance."""
import argparse
import json
from time import monotonic, sleep
from uuid import uuid4

import httpx

from app.core.config import Settings
from app.core.db import Database
from app.models.entities import AgentRun


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    with httpx.Client(base_url=args.url, timeout=120, trust_env=False) as client:
        password = uuid4().hex + uuid4().hex
        auth = {"username": "live_" + uuid4().hex[:12], "password": password}
        client.post("/api/auth/register", json=auth).raise_for_status()
        login = client.post("/api/auth/login", json=auth)
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['data']['access_token']}"
        with client.stream("POST", "/api/ai/chat/stream", json={"message": "简单介绍一下你自己。"}) as stream:
            stream.raise_for_status()
            first = next(json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: "))
            assert first["type"] == "status"

        database = Database(Settings().database_url)
        try:
            deadline = monotonic() + 8
            while True:
                with database.sessions() as db:
                    run = db.get(AgentRun, first["run_id"])
                if run.status == "cancelled":
                    assert run.active_slot is None
                    break
                if monotonic() >= deadline:
                    raise AssertionError(f"Expected cancellation, observed {run.status}")
                sleep(0.2)
        finally:
            database.engine.dispose()

        conversation_id = first["conversation_id"]
        reply = client.post("/api/ai/chat", json={
            "conversation_id": conversation_id, "message": "用一句话回答：你能操作哪类图片任务？",
        })
        reply.raise_for_status()
        assert reply.json()["data"]["report"]["execution_status"] == "succeeded"
        history = client.get(f"/api/ai/conversations/{conversation_id}/messages")
        history.raise_for_status()
        assert [row["role"] for row in history.json()["data"]] == ["user", "user", "assistant"]
        client.delete(f"/api/ai/conversations/{conversation_id}").raise_for_status()
        assert client.get(f"/api/ai/conversations/{conversation_id}/messages").status_code == 404
    print("Live API verified SSE disconnect, persisted cancellation, single-response chat, history and deletion.")


if __name__ == "__main__":
    main()
