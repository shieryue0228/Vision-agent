import logging
import math
from pathlib import Path
from threading import Lock
from time import perf_counter

from app.core.errors import AppError
from app.services.asset_service import AssetService

logger = logging.getLogger(__name__)
METRICS = {
    "brisque": "无参考指标，通常越低越好。与训练数据分布差异较大时应谨慎解读。",
    "piqe": "无参考指标，通常越低越好。主要反映可见失真。",
    "psnr": "峰值信噪比，需要同尺寸、逐像素对齐的干净参考图。完全一致时为正无穷。",
    "ssim": "结构相似度，需要同尺寸、逐像素对齐的干净参考图。完全一致时为 1。",
}


class QualityService:
    def __init__(self, assets: AssetService, cache_dir: Path):
        self.assets = assets
        self.cache_dir = cache_dir
        self.lock = Lock()
        self.metrics: dict = {}

    def run(
        self, user_id: str, image_ids: list[str], reference_image_id: str | None = None,
        metrics: list[str] | None = None,
    ) -> dict:
        selected = list(dict.fromkeys(metrics or (
            ["brisque", "piqe", "psnr", "ssim"] if reference_image_id else ["brisque", "piqe"]
        )))
        if set(selected) - METRICS.keys():
            raise AppError(422, "UNKNOWN_METRIC", "请求的质量指标无效")
        if ("psnr" in selected or "ssim" in selected) and not reference_image_id:
            raise AppError(422, "REFERENCE_REQUIRED", "PSNR 和 SSIM 需要干净的参考图像")
        images = [(key, self.assets.image(user_id, key)) for key in image_ids]
        reference = self.assets.image(user_id, reference_image_id) if reference_image_id else None
        if reference and any(image.size != reference.size for _, image in images):
            raise AppError(422, "REFERENCE_SIZE_MISMATCH", "待评估图像必须与参考图像尺寸一致")
        if any(min(image.size) < (32 if {"brisque", "piqe"}.intersection(selected) else 7)
               for _, image in images):
            raise AppError(422, "METRIC_IMAGE_TOO_SMALL", "图像尺寸太小，无法计算所选指标")
        start = perf_counter()
        try:
            import numpy as np
            from skimage.metrics import peak_signal_noise_ratio, structural_similarity

            clean = np.asarray(reference) if reference else None
            results = []
            for image_id, image in images:
                values: dict[str, float | str] = {}
                array = np.array(image)
                for name in selected:
                    if name == "psnr":
                        values[name] = ("inf" if np.array_equal(clean, array)
                                        else float(peak_signal_noise_ratio(clean, array, data_range=255)))
                    elif name == "ssim":
                        values[name] = float(structural_similarity(
                            clean, array, channel_axis=2, data_range=255,
                        ))
                    else:
                        values[name] = self.blind_metric(name, array)
                    if isinstance(values[name], float) and not math.isfinite(values[name]):
                        raise ValueError("Non-finite metric")
                results.append({"image_id": image_id, "metrics": values})
        except Exception as exc:
            logger.error("Image quality evaluation failed (%s)", type(exc).__name__)
            raise AppError(503, "QUALITY_UNAVAILABLE", "质量指标计算失败，请检查指标依赖和权重") from exc
        return {"images": results, "reference_image_id": reference_image_id,
                "metric_help": {name: METRICS[name] for name in selected},
                "inference_time": perf_counter() - start}

    def blind_metric(self, name: str, array) -> float:
        import os

        import torch

        os.environ.setdefault("TORCH_HOME", str(self.cache_dir.resolve()))
        import pyiqa

        tensor = torch.from_numpy(array).permute(2, 0, 1).float().div_(255).unsqueeze(0)
        with self.lock, torch.inference_mode():
            if name not in self.metrics:
                self.metrics[name] = pyiqa.create_metric(name, device="cpu").eval()
            return float(self.metrics[name](tensor).item())
