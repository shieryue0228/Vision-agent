from threading import Lock

from app.core.config import Settings
from app.core.errors import AppError


class VisionRuntime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.lock = Lock()

    def device(self) -> str:
        import torch

        target = self.settings.vision_device
        if target == "cpu":
            return target
        index = int(target.split(":")[-1]) if ":" in target else 0
        if torch.cuda.is_available() and index < torch.cuda.device_count():
            return f"cuda:{index}"
        if self.settings.cpu_fallback or target == "auto":
            return "cpu"
        raise AppError(503, "CUDA_UNAVAILABLE", "配置的 CUDA 设备不可用")

def check_cancelled(cancelled) -> None:
    if cancelled and cancelled.is_set():
        raise AppError(409, "RUN_CANCELLED", "执行已取消")
