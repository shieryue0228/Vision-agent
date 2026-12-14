from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import Settings
from app.core.db import Base, Database
from app.main import create_app


def image_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 48), (30, 90, 180)).save(buffer, "PNG")
    return buffer.getvalue()


def login(client: TestClient, username: str) -> dict:
    value = {"username": username, "password": "sample-password"}
    assert client.post("/api/auth/register", json=value).status_code == 201
    token = client.post("/api/auth/login", json=value).json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_image_upload_and_isolation(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'app.db'}", data_dir=tmp_path,
                        yolo_enabled=False, derain_root=None, derain_weights=None, _env_file=None)
    database = Database(settings.database_url)
    Base.metadata.create_all(database.engine)
    database.engine.dispose()
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health/ready").status_code == 200
        assert client.get("/api/assets").status_code == 401
        alice = login(client, "alice")
        bob = login(client, "bob")
        assert client.post("/api/auth/login", json={
            "username": "missing", "password": "sample-password",
        }).status_code == 401
        assert client.post("/api/assets/upload", headers=alice, files={
            "file": ("fake.png", b"garbage", "image/png"),
        }).status_code == 422
        raw = image_bytes()
        data = client.post("/api/assets/upload", headers=alice, files={
            "file": ("../../valid.png", raw, "image/png"),
        })
        assert data.status_code == 201
        info = data.json()["data"]
        assert info["original_filename"] == "valid.png"
        assert (info["width"], info["height"]) == (64, 48)
        assert "storage_key" not in info
        path = f"/api/assets/{info['image_id']}"
        assert client.get(path, headers=bob).status_code == 404
        assert client.get(path + "/content", headers=bob).status_code == 404
        assert client.delete(path, headers=bob).status_code == 404
        assert client.get(path + "/content", headers=alice).content == raw
        assert client.delete(path, headers=alice).status_code == 200
        assert client.get(path + "/content", headers=alice).status_code == 404

