import logging
import os
from pathlib import Path
from threading import Event
from time import perf_counter

from PIL import Image

from app.core.errors import AppError
from app.services.asset_service import AssetService
from app.services.model_service.device import VisionRuntime, check_cancelled

logger = logging.getLogger(__name__)
VEHICLES = frozenset({"bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat"})


def selected_classes(names: dict[int, str], categories: list[str]) -> list[int] | None:
    if not categories:
        return None
    requested = set(categories)
    if "vehicle" in requested:
        requested.remove("vehicle")
        requested.update(VEHICLES.intersection(names.values()))
    unknown = requested.difference(names.values())
    if unknown:
        raise AppError(422, "UNSUPPORTED_DETECTION_CLASS", "请求的检测类别不在当前 YOLO 模型中")
    return [index for index, name in names.items() if name in requested]


class YoloService:
    def __init__(self, assets: AssetService, runtime: VisionRuntime):
        self.assets, self.runtime = assets, runtime
        self.model = None
        self.device = None
        self.status = "disabled"

    def initialize(self) -> None:
        settings = self.runtime.settings
        if not settings.yolo_enabled:
            return
        try:
            config_dir = settings.data_dir / "ultralytics"
            config_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("YOLO_CONFIG_DIR", str(config_dir.resolve()))
            os.environ.setdefault("YOLO_AUTOINSTALL", "false")
            from ultralytics import YOLO

            device = self.runtime.device()
            weight = Path(settings.yolo_weights)
            if weight.parent == Path(".") and not weight.is_file():
                weight = config_dir / weight
            model = YOLO(str(weight), task="detect").to(device)
            self.model, self.device, self.status = model, device, "ready"
            logger.info("YOLO initialized on %s", device)
        except Exception as exc:
            self.status = exc.code if isinstance(exc, AppError) else "YOLO_LOAD_FAILED"
            logger.error("YOLO initialization failed (%s)", type(exc).__name__)

    def run(self, user_id: str, image_id: str, categories: list[str],
            confidence: float | None = None, *, cancelled: Event | None = None) -> dict:
        image = self.assets.image(user_id, image_id)
        if self.model is None:
            raise AppError(503, "YOLO_UNAVAILABLE", "YOLO 模型未配置或未能启动")
        import torch

        settings = self.runtime.settings
        classes = selected_classes(self.model.names, categories)
        if classes == []:
            raise AppError(422, "UNSUPPORTED_DETECTION_CLASS", "当前模型没有对应检测类别")
        try:
            with self.runtime.lock, torch.inference_mode():
                check_cancelled(cancelled)
                start = perf_counter()
                result = self.model.predict(
                    source=image, conf=confidence or settings.yolo_confidence,
                    imgsz=settings.yolo_image_size, device=self.device, max_det=100,
                    classes=classes, save=False, verbose=False,
                )[0]
                boxes = result.boxes
                detections = [
                    {"class_id": int(index), "class_name": result.names[int(index)],
                     "confidence": float(score), "bbox_xyxy": [float(value) for value in coords]}
                    for coords, score, index in zip(
                        boxes.xyxy.cpu().tolist(), boxes.conf.cpu().tolist(), boxes.cls.cpu().tolist()
                    )
                ]
                visualization = Image.fromarray(result.plot()[:, :, ::-1].copy())
                elapsed = perf_counter() - start
        except torch.cuda.OutOfMemoryError as exc:
            raise AppError(503, "CUDA_OOM", "显存不足，请缩小图片后重试") from exc
        except Exception as exc:
            logger.error("YOLO prediction failed (%s)", type(exc).__name__)
            raise AppError(500, "YOLO_FAILED", "目标检测推理失败") from exc
        check_cancelled(cancelled)
        details = {"detections": detections, "inference_time": elapsed, "device": self.device}
        asset = self.assets.derived(user_id, image_id, "detection", visualization, details)
        return {"image_id": image_id, "visualized_image_id": asset["image_id"],
                "asset": asset, **details}

