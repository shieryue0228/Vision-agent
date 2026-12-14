"""Evaluate the actual FastAPI graph using configured models and new local test users."""
import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pymupdf
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.db import Base
from app.main import create_app

CASES = Path(__file__).with_name("cases.jsonl")
METRIC_PDF = "指标验证说明.pdf"


def fixture_pdf() -> bytes:
    with pymupdf.open() as pdf:
        pages = [
            ("图像质量评估", "BRISQUE 和 PIQE 是无参考图像质量指标。PSNR 和 SSIM 需要同尺寸、逐像素对齐的干净参考图像。"),
            ("模型推理", "Vision-Agent 使用 HTMNet 做图像去雨，用 Ultralytics YOLO11 进行目标检测。去雨后检测使用去雨输出图像。"),
        ]
        for heading, content in pages:
            page = pdf.new_page()
            page.insert_text((60, 70), heading, fontname="china-s", fontsize=19)
            space_left = page.insert_textbox(
                pymupdf.Rect(60, 110, page.rect.width - 60, 220),
                content, fontname="china-s", fontsize=12,
            )
            if space_left < 0:
                raise ValueError(f"Evaluation page text does not fit: {heading}")
        pdf.set_toc([[1, "质量评估", 1], [1, "模型推理", 2]])
        return pdf.tobytes()


def account(client: TestClient) -> tuple[str, dict]:
    username = "eval_" + uuid4().hex[:12]
    password = uuid4().hex + uuid4().hex
    credentials = {"username": username, "password": password}
    created = client.post("/api/auth/register", json=credentials)
    created.raise_for_status()
    token = client.post("/api/auth/login", json=credentials)
    token.raise_for_status()
    return username, {"Authorization": f"Bearer {token.json()['data']['access_token']}"}


def upload_image(client: TestClient, headers: dict, image: Path) -> str:
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}[image.suffix.lower()]
    with image.open("rb") as file:
        response = client.post("/api/assets/upload", headers=headers, files={"file": (image.name, file, mime)})
    response.raise_for_status()
    return response.json()["data"]["image_id"]


def run_case(client, case: dict, headers: dict, images: dict) -> dict:
    start = perf_counter()
    with client.stream("POST", "/api/ai/chat/stream", headers=headers, json={
        "message": case["message"], "image_ids": [images[key] for key in case.get("images", [])],
    }) as response:
        status = response.status_code
        events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")] if status == 200 else []
        http_error = None if status == 200 else json.loads(response.read()).get("code")
    latency = round((perf_counter() - start) * 1000)
    terminal = events[-1] if events else {}
    report = terminal.get("report", {})
    steps = report.get("steps", [])
    calls = [event["name"] for event in events if event["type"] == "tool_start"]
    finished = [event for event in events if event["type"] == "tool_end"]
    rows = {name: [step for step in steps if step["name"] == name and step["success"]]
            for name in set(calls)}
    citations = report.get("citations", [])
    evidence_hit = (any(item["source"] == METRIC_PDF and item["page"] == case["page"]
                        for item in citations) if "page" in case else None)
    tools_match = calls == case["tools"] if "tools" in case else None
    codes = [step.get("code") for step in steps]
    outcome = status == case.get("http_status", 200)
    if status == 200:
        outcome &= terminal.get("type") == "done"
        outcome &= report.get("execution_status") == case.get("expected_status", "succeeded")
        codes.append(terminal.get("code"))
    else:
        codes.append(http_error)
    if "intent" in case:
        outcome &= report.get("intent") == case["intent"]
    if tools_match is not None:
        outcome &= tools_match
    if evidence_hit is not None:
        outcome &= evidence_hit
    if case.get("empty_library"):
        outcome &= not citations and "证据" in report.get("answer", "")
    if "error_code" in case:
        outcome &= case["error_code"] in codes
    if "classes" in case:
        outcome &= bool(rows.get("detect_objects"))
        outcome &= all(hit["class_name"] in case["classes"] for step in rows.get("detect_objects", [])
                       for hit in step["data"]["detections"])
    if "metrics" in case:
        outcome &= bool(rows.get("assess_image_quality"))
        metrics = [image["metrics"] for step in rows.get("assess_image_quality", []) for image in step["data"]["images"]]
        outcome &= all(set(values) == set(case["metrics"]) for values in metrics)
        if set(case["metrics"]) == {"psnr", "ssim"}:
            outcome &= all(values["psnr"] == "inf" and values["ssim"] == 1 for values in metrics)
    if case.get("chain"):
        derain = rows.get("derain_image", [])
        detect = rows.get("detect_objects", [])
        outcome &= bool(derain and detect and derain[0]["data"]["derained_image_id"] ==
                        detect[0]["data"]["asset"]["parent_asset_id"] == detect[0]["data"]["image_id"])
    if case.get("compare"):
        derain = rows.get("derain_image", [])
        quality = rows.get("assess_image_quality", [])
        observed = {item["image_id"] for step in quality for item in step["data"]["images"]}
        outcome &= bool(derain and {images["rain"], derain[0]["data"]["derained_image_id"]} == observed)
    return {
        "id": case["id"], "group": case["group"], "passed": bool(outcome), "latency_ms": latency,
        "tool_match": tools_match, "tool_started": len(calls), "tool_succeeded": sum(event["success"] for event in finished),
        "retrieval_hit": evidence_hit, "http_status": status,
        "intent": report.get("intent"), "tool_names": calls, "error_codes": [code for code in codes if code],
        "status": report.get("execution_status"), "token_events": sum(event["type"] == "token" for event in events),
    }


def ratio(results: list, numerator, denominator) -> dict:
    selected = [row for row in results if denominator(row)]
    hits = sum(numerator(row) for row in selected)
    return {"matched": hits, "total": len(selected), "value": round(hits / len(selected), 4) if selected else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=2, choices=[1, 2, 3, 4])
    parser.add_argument("--case", action="append")
    parser.add_argument("--no-vision", action="store_true", help="Only for cases without visual inference")
    parser.add_argument("--legacy-flow", action="store_true",
                        help="Use one-shot v1 case semantics (no confirmation, reference pause or replanning)")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run_path = args.output.parent / (args.output.stem + "-data")
    configured = Settings()
    settings = configured.model_copy(update={"data_dir": run_path})
    if args.legacy_flow:
        settings = settings.model_copy(update={"plan_confirmation_tasks": 0,
                                               "review_missing_reference": False, "max_replans": 0})
    if not settings.llm_api_key or not settings.llm_model:
        parser.error("configure the project LLM before evaluating")
    if args.no_vision:
        settings = settings.model_copy(update={"yolo_enabled": False, "derain_root": None, "derain_weights": None})
    if settings.database_url.startswith("sqlite") or "VISION_EVAL_MYSQL" not in os.environ:
        run_path.mkdir(parents=True, exist_ok=True)
        settings = settings.model_copy(update={"database_url": f"sqlite:///{run_path / 'evaluation.db'}"})
    cases = [case for line in CASES.read_text(encoding="utf-8-sig").splitlines()
             if line.strip() and (case := json.loads(line)) and (not args.case or case["id"] in args.case)]
    if not cases:
        parser.error("no evaluation cases matched")
    application = create_app(settings)
    with TestClient(application) as client:
        state = application.state
        if settings.database_url.startswith("sqlite"):
            Base.metadata.create_all(state.db.engine)
        ready = client.get("/health/ready")
        ready.raise_for_status()
        _, headers = account(client)
        _, stranger = account(client)
        ids = {}
        keys = {key for case in cases for key in case.get("images", [])}
        for key in sorted(keys):
            ids[key] = upload_image(client, stranger if key == "foreign" else headers, args.image)
        if any("page" in case for case in cases):
            upload = client.post("/api/knowledge/documents/upload", headers=headers, files={
                "file": (METRIC_PDF, fixture_pdf(), "application/pdf"),
            })
            upload.raise_for_status()
            document = upload.json()["data"]
            if document["status"] != "ready":
                raise RuntimeError(f"Knowledge fixture ingestion failed: {document['error_code']}")
        def execute(case):
            outcome = run_case(client, case, stranger if case.get("empty_library") else headers, ids)
            print(json.dumps(outcome, ensure_ascii=False), flush=True)
            return outcome
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(execute, cases))

    calls = sum(row["tool_started"] for row in results)
    passed_tools = sum(row["tool_succeeded"] for row in results)
    report = {
        "generated_at": datetime.now(UTC).isoformat(), "model_provider_configured": True,
        "cases": results, "parallelism": args.jobs, "top_k": settings.rag_top_k,
        "tool_selection_accuracy": ratio(results, lambda x: x["tool_match"], lambda x: x["tool_match"] is not None),
        "tool_execution_success_rate": {"matched": passed_tools, "total": calls, "value": round(passed_tools / calls, 4) if calls else None},
        "retrieval_hit_at_k": ratio(results, lambda x: x["retrieval_hit"], lambda x: x["retrieval_hit"] is not None),
        "task_completion_rate": ratio(results, lambda x: x["passed"], lambda _: True),
        "average_latency_ms": round(sum(row["latency_ms"] for row in results) / len(results), 1),
    }
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

