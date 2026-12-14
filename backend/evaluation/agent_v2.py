"""复用真实配置，在隔离目录通过 HTTP 验证复杂计划和补参考图恢复。"""

import argparse
import json
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.db import Base
from app.main import create_app
from evaluation.run import METRIC_PDF, account, fixture_pdf, upload_image


def collect(client: TestClient, path: str, headers: dict, body: dict) -> list[dict]:
    with client.stream("POST", path, headers=headers, json=body) as response:
        response.raise_for_status()
        return [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]


def resume(client, headers, paused, action, **fields):
    return collect(client, f"/api/ai/runs/{paused['run_id']}/resume", headers,
                   {"interrupt_id": paused["interrupt_id"], "action": action, **fields})


def observed(events: list[dict], checks: dict[str, bool], begin: float) -> dict:
    """记录所有实际步骤、终态和断言，不将测试图上的结论推广到其他图片。"""
    terminal = events[-1]
    report = terminal.get("report", terminal)
    return {
        "passed": all(checks.values()), "checks": checks, "elapsed_ms": round((perf_counter() - begin) * 1000),
        "terminal": terminal["type"], "error_code": terminal.get("code"),
        "task_statuses": report.get("task_statuses"), "plan_version": report.get("plan_version"),
        "tool_calls": [event["name"] for event in events if event["type"] == "tool_start"],
        "interrupts": [event["interrupt_type"] for event in events if event["type"] == "interrupt"],
        "report": report if terminal["type"] == "done" else None,
    }


def complex_case(client, headers, image_id):
    begin = perf_counter()
    first = collect(client, "/api/ai/chat/stream", headers, {
        "message": ("请依次检测原图中的车辆、对原图去雨、检测去雨结果中的车辆、计算两张图的 PIQE。"
                    "查阅知识库《指标验证说明》，引用所用模型和指标的页码。对比本图的检测数量和置信度。"),
        "image_ids": [image_id],
    })
    wait = first[-1]
    initial_pause = wait["type"] == "interrupt" and wait["interrupt_type"] == "plan_confirmation"
    events = first + (resume(client, headers, wait, "approve") if initial_pause else [])
    report = events[-1].get("report", {})
    steps = report.get("steps", [])
    restored = next((step["data"]["derained_image_id"] for step in steps
                     if step["name"] == "derain_image" and step["success"]), None)
    targets = [step["data"]["image_id"] for step in steps if step["name"] == "detect_objects" and step["success"]]
    images = {item["image_id"] for step in steps if step["name"] == "assess_image_quality" and step["success"]
              for item in step["data"]["images"] if set(item["metrics"]) == {"piqe"}}
    return observed(events, {
        "confirmation_before_inference": initial_pause and not any(row["type"] == "tool_start" for row in first),
        "same_run": all(event["run_id"] == wait["run_id"] for event in events),
        "complete": report.get("execution_status") == "succeeded",
        "ordered_vision_tasks": [step["name"] for step in steps if step["name"] != "search_knowledge"] == [
            "detect_objects", "derain_image", "detect_objects", "assess_image_quality",
        ],
        "image_lineage": bool(restored) and targets == [image_id, restored] and images == {image_id, restored},
        "knowledge_citation": any(item["source"] == METRIC_PDF and item["page"] == 2 for item in report.get("citations", [])),
    }, begin)


def reference_case(client, headers, image_id, reference_id):
    begin = perf_counter()
    first = collect(client, "/api/ai/chat/stream", headers, {
        "message": "先对附件去雨，然后对比去雨前后图像的 PSNR、SSIM。我还没有上传干净参考图。",
        "image_ids": [image_id],
    })
    wait = first[-1]
    paused = wait["type"] == "interrupt" and wait["interrupt_type"] == "missing_input"
    events = first + (resume(client, headers, wait, "provide_reference", reference_image_id=reference_id) if paused else [])
    report = events[-1].get("report", {})
    steps = report.get("steps", [])
    quality = next((row["data"] for row in steps if row["name"] == "assess_image_quality" and row["success"]), {})
    return observed(events, {
        "reference_pause": paused and wait.get("error_code") == "REFERENCE_REQUIRED",
        "same_run": all(event["run_id"] == wait["run_id"] for event in events),
        "no_duplicate_derain": sum(event.get("name") == "derain_image" for event in events if event["type"] == "tool_start") == 1,
        "complete": report.get("execution_status") == "succeeded",
        "reference_and_metrics": (quality.get("reference_image_id") == reference_id
                                  and len(quality.get("images", [])) == 2
                                  and all(set(row["metrics"]) == {"psnr", "ssim"} for row in quality["images"])),
    }, begin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    folder = args.output.resolve().parent / (args.output.stem + "-data")
    folder.mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir=folder, database_url=f"sqlite:///{folder / 'evaluation.db'}",
                        plan_confirmation_tasks=4, review_missing_reference=True, max_parallel_tasks=1)
    if not settings.llm_api_key or not settings.llm_model:
        parser.error("请先配置真实 LLM")
    app = create_app(settings)
    with TestClient(app) as client:
        Base.metadata.create_all(app.state.db.engine)
        client.get("/health/ready").raise_for_status()
        _, headers = account(client)
        image_id = upload_image(client, headers, args.image)
        reference_id = upload_image(client, headers, args.reference)
        upload = client.post("/api/knowledge/documents/upload", headers=headers,
                             files={"file": (METRIC_PDF, fixture_pdf(), "application/pdf")})
        upload.raise_for_status()
        outcomes = {"complex_dag": complex_case(client, headers, image_id),
                    "reference_resume": reference_case(client, headers, image_id, reference_id)}
        args.output.write_text(json.dumps(outcomes, ensure_ascii=False, indent=2), encoding="utf-8")
        for name, result in outcomes.items():
            print(name, {key: value for key, value in result.items() if key != "report"})
        if not all(result["passed"] for result in outcomes.values()):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
