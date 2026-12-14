import os
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.core.config import Settings
from app.core.db import Base, Database
from app.core.errors import AppError
from app.models.entities import User
from app.services.asset_service import AssetService
from app.services.model_service.derain_service import DerainService
from app.services.model_service.device import VisionRuntime
from app.services.model_service.quality_service import QualityService
from app.services.model_service.yolo_service import YoloService
from app.services.storage import Storage


@pytest.fixture
def services(tmp_path):
    settings = Settings().model_copy(update={
        "data_dir": tmp_path, "database_url": f"sqlite:///{tmp_path / 'images.db'}",
    })
    db = Database(settings.database_url)
    Base.metadata.create_all(db.engine)
    with db.sessions.begin() as session:
        user = User(username="visiontest", password_hash="unused")
        session.add(user)
    try:
        yield settings, AssetService(db, Storage(tmp_path), settings), user.id
    finally:
        db.engine.dispose()


def test_reference_metrics_and_error_contract(services):
    pytest.importorskip("skimage")
    settings, assets, user = services
    buffer = BytesIO()
    Image.new("RGB", (48, 48), (70, 95, 120)).save(buffer, format="PNG")
    raw = buffer.getvalue()
    first = assets.upload(user, "sample.png", "image/png", BytesIO(raw))["image_id"]
    second = assets.upload(user, "reference.png", "image/png", BytesIO(raw))["image_id"]
    service = QualityService(assets, settings.data_dir)
    with pytest.raises(AppError) as exc:
        service.run(user, [first], metrics=["psnr"])
    assert exc.value.code == "REFERENCE_REQUIRED"
    result = service.run(user, [first], second, metrics=["psnr", "ssim"])
    assert result["images"][0]["metrics"] == {"psnr": "inf", "ssim": 1.0}


@pytest.mark.integration
def test_real_gpu_pipeline_preserves_size_and_lineage(services):
    filename = os.getenv("VISION_TEST_IMAGE")
    if not filename:
        pytest.skip("Set VISION_TEST_IMAGE to a real PNG for live inference")
    import torch

    assert torch.cuda.is_available()
    settings, assets, user = services
    runtime = VisionRuntime(settings)
    derain, detector = DerainService(assets, runtime), YoloService(assets, runtime)
    derain.initialize()
    detector.initialize()
    assert derain.status == detector.status == "ready"
    image = Path(filename)
    with image.open("rb") as file:
        original = assets.upload(user, image.name, "image/png", file)
    restored = derain.run(user, original["image_id"])
    assert restored["device"].startswith("cuda:")
    assert original["width"] == restored["asset"]["width"]
    assert original["height"] == restored["asset"]["height"]
    assert assets.content(user, original["image_id"])[0] != assets.content(user, restored["derained_image_id"])[0]
    prediction = detector.run(user, restored["derained_image_id"], [])
    assert prediction["device"].startswith("cuda:")
    assert prediction["image_id"] == prediction["asset"]["parent_asset_id"] == restored["derained_image_id"]
    assert prediction["inference_time"] > 0
    assert all(0 <= item["confidence"] <= 1 for item in prediction["detections"])
    print({"device": restored["device"], "size": (original["width"], original["height"]),
           "objects": len(prediction["detections"]), "derain_seconds": restored["inference_time"],
           "yolo_seconds": prediction["inference_time"]})
    tiny, elapsed = derain.restore(Image.new("RGB", (41, 55), (70, 95, 120)))
    assert tiny.size == (41, 55)
    assert elapsed > 0
