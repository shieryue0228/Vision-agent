import importlib.util
import logging
import sys
from threading import Event
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter

from PIL import Image

from app.core.errors import AppError
from app.services.asset_service import AssetService
from app.services.model_service.device import VisionRuntime, check_cancelled

logger = logging.getLogger(__name__)
WINDOW_SIZE = 128


def load_source(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None or not path.is_file():
        raise FileNotFoundError(name)
    module = importlib.util.module_from_spec(spec)
    # The original source directory is read-only, including its Python cache.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


class DerainService:
    def __init__(self, assets: AssetService, runtime: VisionRuntime):
        self.assets, self.runtime = assets, runtime
        self.model = None
        self.device = None
        self.status = "disabled"

    def initialize(self) -> None:
        settings = self.runtime.settings
        if settings.derain_root is None or settings.derain_weights is None:
            return
        try:
            import torch

            device = self.runtime.device()
            architecture = load_source("vision_htmnet", settings.derain_root / "Model/HTMNet.py")
            self.windows = load_source("vision_htmnet_windows", settings.derain_root / "utils/layers.py")
            weights = torch.load(settings.derain_weights, map_location="cpu", weights_only=True)
            if not isinstance(weights, Mapping):
                raise ValueError("Expected a state dictionary")
            model = architecture.HTMNet()
            model.load_state_dict(weights, strict=True)
            self.model = model.to(device).eval()
            self.device = device
            self.status = "ready"
            logger.info("HTMNet initialized on %s", device)
        except Exception as exc:
            self.status = exc.code if isinstance(exc, AppError) else "DERAIN_LOAD_FAILED"
            logger.error("HTMNet initialization failed (%s)", type(exc).__name__)

    def restore(self, image: Image.Image, cancelled: Event | None = None) -> tuple[Image.Image, float]:
        if self.model is None:
            raise AppError(503, "DERAIN_UNAVAILABLE", "去雨模型未配置或未能启动")
        import numpy as np
        import torch
        from torch.nn import functional as F

        width, height = image.size
        tensor = torch.from_numpy(np.array(image.convert("RGB"))).permute(2, 0, 1)
        tensor = tensor.unsqueeze(0).float().div_(255)
        pad_width, pad_height = max(0, WINDOW_SIZE - width), max(0, WINDOW_SIZE - height)
        if pad_width or pad_height:
            tensor = F.pad(tensor, (0, pad_width, 0, pad_height), mode="replicate")
        padded_height, padded_width = tensor.shape[-2:]
        try:
            with self.runtime.lock, torch.inference_mode():
                start = perf_counter()
                tiles, layout = self.windows.window_partitionx(tensor, WINDOW_SIZE)
                restored_tiles = torch.empty_like(tiles)
                for offset in range(0, len(tiles), self.runtime.settings.derain_batch_size):
                    check_cancelled(cancelled)
                    batch = tiles[offset:offset + self.runtime.settings.derain_batch_size].to(self.device)
                    restored = self.model(batch)
                    if restored.shape != batch.shape:
                        raise ValueError("Unexpected HTMNet output dimensions")
                    restored_tiles[offset:offset + len(batch)] = restored.to("cpu")
                output = self.windows.window_reversex(
                    restored_tiles, WINDOW_SIZE, padded_height, padded_width, layout,
                )[:, :, :height, :width]
                if output.shape != (1, 3, height, width) or not torch.isfinite(output).all():
                    raise ValueError("Unexpected HTMNet output")
                pixels = output[0].clamp(0, 1).mul(255).round().byte().permute(1, 2, 0).numpy()
                elapsed = perf_counter() - start
        except torch.cuda.OutOfMemoryError as exc:
            raise AppError(503, "CUDA_OOM", "显存不足，请缩小图片后重试") from exc
        except Exception as exc:
            logger.error("HTMNet inference failed (%s)", type(exc).__name__)
            raise AppError(500, "DERAIN_FAILED", "去雨推理失败") from exc
        return Image.fromarray(pixels), elapsed

    def run(self, user_id: str, image_id: str, *, cancelled: Event | None = None) -> dict:
        image = self.assets.image(user_id, image_id)
        restored, elapsed = self.restore(image, cancelled)
        check_cancelled(cancelled)
        details = {"inference_time": elapsed, "device": self.device, "model": "HTMNet"}
        asset = self.assets.derived(user_id, image_id, "derained", restored, details)
        return {"original_image_id": image_id, "derained_image_id": asset["image_id"],
                "asset": asset, **details}

