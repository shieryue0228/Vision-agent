"""Measure a warmed-up GPU restoration-to-detection chain on a fixed input."""

import argparse
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.db import Base
from app.main import create_app
from evaluation.run import account, upload_image


def measure(image: Path, repetitions: int) -> dict:
    with TemporaryDirectory(prefix="vision-latency-") as temporary:
        directory = Path(temporary)
        settings = Settings().model_copy(update={
            "data_dir": directory, "database_url": f"sqlite:///{directory / 'latency.sqlite3'}",
            "llm_api_key": None, "llm_model": "",
        })
        app = create_app(settings)
        with TestClient(app) as client:
            state = app.state
            Base.metadata.create_all(state.db.engine)
            client.get("/health/ready").raise_for_status()
            for service in (state.derain, state.yolo):
                if service.status != "ready" or not service.device.startswith("cuda"):
                    raise RuntimeError("The HTMNet and YOLO services must both be on CUDA")
            import torch

            gpu = torch.cuda.get_device_name(state.derain.device)
            _, headers = account(client)
            response = client.get("/api/auth/me", headers=headers)
            response.raise_for_status()
            user = response.json()["data"]["id"]
            original = upload_image(client, headers, image)
            metadata = state.assets.get(user, original)

            def predict() -> dict:
                start = perf_counter()
                restored = state.derain.run(user, original)
                derived_id = restored["derained_image_id"]
                detection = state.yolo.run(user, derived_id, [])
                elapsed = perf_counter() - start
                if (detection["image_id"] != derived_id
                    or detection["asset"]["parent_asset_id"] != derived_id
                    or restored["asset"]["width"] != metadata.width
                    or restored["asset"]["height"] != metadata.height):
                    raise RuntimeError("Unexpected image lineage or dimensions")
                return {"htmnet_seconds": restored["inference_time"],
                        "yolo_seconds": detection["inference_time"],
                        "chain_seconds": elapsed, "detections": len(detection["detections"])}

            predict()
            samples = [predict() for _ in range(repetitions)]
    return {
        "generated_at": datetime.now(UTC).isoformat(), "gpu": gpu,
        "image": {"name": image.name, "sha256": sha256(image.read_bytes()).hexdigest(),
                  "width": metadata.width, "height": metadata.height},
        "warmup_runs": 1, "measured_runs": repetitions,
        "median_seconds": {key: median([sample[key] for sample in samples])
                           for key in ("htmnet_seconds", "yolo_seconds", "chain_seconds")},
        "samples": samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    report = measure(args.image, args.runs)
    content = json.dumps(report, ensure_ascii=False, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content + "\n", encoding="utf-8")
    print(content)


if __name__ == "__main__":
    main()
