"""Measure grounding, abstention, and recovery through the configured Agent."""

import argparse
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import mkdtemp
from time import perf_counter

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.db import Base
from app.main import create_app
from app.models.entities import AgentRun, ToolExecution
from app.rag.ingest import parse_pdf
from evaluation.run import METRIC_PDF, account, fixture_pdf, ratio, upload_image

CASES = Path(__file__).with_name("reliability_cases.jsonl")
SCRATCH = CASES.parent / "local"


def contains_terms(text: str, terms: list[str]) -> bool:
    def normalize(value: str) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()

    evidence_text = normalize(text)
    return all(normalize(term) in evidence_text for term in terms)


def validate_evidence(pdf: bytes, scenarios: list[dict]) -> None:
    chunks, _ = parse_pdf(pdf, METRIC_PDF, "fixture-user", "fixture-document", 10)
    for case in scenarios:
        expected = case["expected"]
        if "page" in expected and not any(
            chunk.metadata["page"] == expected["page"]
            and contains_terms(chunk.page_content, expected["terms"]) for chunk in chunks
        ):
            raise ValueError(f"Gold evidence absent from extracted PDF for {case['id']}")


def upload_fixtures(client, owner, stranger, image: Path, pdf: bytes) -> tuple[dict, str]:
    images = {key: upload_image(client, owner, image) for key in ("target", "reference")}
    images["foreign"] = upload_image(client, stranger, image)
    with Image.open(image) as original:
        wrong_size = original.convert("RGB").resize((max(1, original.width // 2), original.height))
    with BytesIO() as output:
        wrong_size.save(output, format="PNG")
        response = client.post("/api/assets/upload", headers=owner, files={
            "file": ("wrong-size.png", output.getvalue(), "image/png"),
        })
    response.raise_for_status()
    images["wrong_size"] = response.json()["data"]["image_id"]
    upload = client.post("/api/knowledge/documents/upload", headers=owner, files={
        "file": (METRIC_PDF, pdf, "application/pdf"),
    })
    upload.raise_for_status()
    document = upload.json()["data"]
    if document["status"] != "ready":
        raise RuntimeError(f"Evaluation document indexing failed: {document['error_code']}")
    return images, document["document_id"]


def observe(client, database, headers, conversation, request, images) -> dict:
    request_body = {
        "conversation_id": conversation,
        "message": request["message"],
        "image_ids": [images[key] for key in request.get("images", [])],
        "reference_image_id": images[request["reference"]] if "reference" in request else None,
    }
    start = perf_counter()
    with client.stream("POST", "/api/ai/chat/stream", headers=headers, json=request_body) as response:
        http_status = response.status_code
        if http_status == 200:
            events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
            api_code = None
        else:
            events = []
            api_code = json.loads(response.read()).get("code")
    duration = round((perf_counter() - start) * 1000)
    terminal = events[-1] if events else {}
    report = terminal.get("report", {})
    run_id = terminal.get("run_id")
    stored = None
    rejected_run_count = None
    logs: list[dict] = []
    if run_id:
        with database.sessions() as session:
            run = session.get(AgentRun, run_id)
            if run:
                stored = {"conversation_id": run.conversation_id, "status": run.status,
                          "error_code": run.error_code, "active_slot_released": run.active_slot is None}
            rows = session.scalars(select(ToolExecution).where(ToolExecution.run_id == run_id)
                                   .order_by(ToolExecution.created_at, ToolExecution.id))
            logs = [{"name": row.tool_name, "status": row.status, "code": row.error_code}
                    for row in rows]
    elif http_status != 200:
        with database.sessions() as session:
            rejected_run_count = session.scalar(select(func.count(AgentRun.id))
                                                .where(AgentRun.conversation_id == conversation))
    return {
        "message": request["message"], "http_status": http_status, "api_code": api_code,
        "latency_ms": duration, "run_id": run_id, "run": stored, "tool_logs": logs,
        "terminal": terminal.get("type"), "terminal_error": terminal.get("code"),
        "rejected_conversation_run_count": rejected_run_count,
        "tool_names": [item["name"] for item in events if item["type"] == "tool_start"],
        "tool_errors": [item["error_code"] for item in events
                        if item["type"] == "tool_end" and not item["success"]],
        "report": report, "stream_ids_match": bool(run_id) and all(
            event.get("run_id") == run_id and event.get("conversation_id") == conversation
            for event in events
        ),
    }


def cited_numbers(answer: str) -> set[int]:
    plain = unicodedata.normalize("NFKC", answer)
    identifiers = re.findall(r"\[(\d+(?:\s*[,、]\s*\d+)*)\]", plain)
    return {int(value) for match in identifiers for value in re.findall(r"\d+", match)}


def judge(observation: dict, expected: dict, document_id: str, valid_reference_id: str) -> dict:
    report = observation["report"]
    steps = report.get("steps", [])
    citations = report.get("citations", [])
    answer = report.get("answer", "")
    checks = {
        "expected_http_status": observation["http_status"] == expected.get("http_status", 200),
        "expected_tool_sequence": observation["tool_names"] == expected["tools"],
    }
    if expected.get("http_status", 200) == 200:
        checks["completed_stream"] = observation["terminal"] == "done" and observation["stream_ids_match"]
        stored = observation["run"]
        checks["persisted_run_status"] = (stored is not None and stored["active_slot_released"]
                                          and stored["status"] == report.get("execution_status"))
        checks["persisted_tool_audit"] = observation["tool_logs"] == [
            {"name": item["name"], "status": "succeeded" if item["success"] else "failed",
             "code": item.get("code")} for item in steps
        ]
    if "status" in expected:
        checks["expected_agent_status"] = report.get("execution_status") == expected["status"]
    if "error_code" in expected:
        code = expected["error_code"]
        if expected.get("http_status", 200) == 200:
            checks["expected_tool_error"] = (observation["tool_errors"] == [code]
                                              and any(step.get("code") == code for step in steps))
        else:
            checks["expected_api_error"] = observation["api_code"] == code
            checks["no_run_for_rejected_request"] = observation["rejected_conversation_run_count"] == 0
    if "page" in expected:
        terms = expected["terms"]
        matching = [citation["citation_index"] for citation in citations
                    if citation["source"] == METRIC_PDF and citation["document_id"] == document_id
                    and citation["page"] == expected["page"]
                    and contains_terms(citation["content"], terms)]
        cited = cited_numbers(answer)
        allowed = {citation["citation_index"] for citation in citations}
        checks["gold_evidence_found"] = bool(matching)
        checks["answer_cites_gold_evidence"] = bool(cited.intersection(matching)) and cited <= allowed
        if "answer_patterns" in expected:
            checks["expected_answer_terms"] = all(re.search(pattern, answer) is not None
                                                   for pattern in expected["answer_patterns"])
        else:
            checks["expected_answer_terms"] = contains_terms(answer, terms)
    if "max_citations" in expected:
        checks["citation_limit"] = len(citations) <= expected["max_citations"]
        if expected["max_citations"] == 0:
            checks["no_inline_citations"] = not cited_numbers(answer)
    if "answer_pattern" in expected:
        checks["explicit_abstention"] = bool(re.search(expected["answer_pattern"], answer))
    if "forbidden" in expected or "forbidden_patterns" in expected:
        checks["no_disallowed_claim"] = (
            not any(token.casefold() in answer.casefold() for token in expected.get("forbidden", []))
            and not any(re.search(pattern, answer, re.IGNORECASE)
                        for pattern in expected.get("forbidden_patterns", []))
        )
    if expected.get("identical_reference"):
        data = [step["data"] for step in steps if step["name"] == "assess_image_quality" and step["success"]]
        checks["exact_reference_metrics"] = bool(data) and all(
            item["reference_image_id"] == valid_reference_id and item["images"]
            and all(result["metrics"].get("psnr") == "inf" and result["metrics"].get("ssim") == 1.0
                    for result in item["images"])
            for item in data
        )
    if "detection_class" in expected:
        detections = [step["data"]["detections"] for step in steps
                      if step["name"] == "detect_objects" and step["success"]]
        checks["real_detection_filtered_by_class"] = bool(detections) and all(
            hit["class_name"] == expected["detection_class"] for batch in detections for hit in batch
        )
    return checks


def evidence(observation: dict, checks: dict) -> dict:
    report = observation["report"]
    kept = {key: value for key, value in observation.items() if key != "report"}
    kept.update({
        "agent_status": report.get("execution_status"), "answer": report.get("answer"),
        "citations": report.get("citations", []), "checks": checks,
        "passed": all(checks.values()),
    })
    return kept


def run_scenario(client, database, account_headers, images, document_id, case) -> dict:
    headers = account_headers[case.get("tenant", "owner")]
    new = client.post("/api/ai/conversations", headers=headers, json={"title": case["id"]})
    new.raise_for_status()
    conversation = new.json()["data"]["conversation_id"]
    first = observe(client, database, headers, conversation, case["request"], images)
    first_checks = judge(first, case["expected"], document_id, images["reference"])
    result = {"id": case["id"], "group": case["group"], "first": evidence(first, first_checks)}
    if "retry" in case:
        retry = observe(client, database, headers, conversation, case["retry"], images)
        retry_checks = judge(retry, case["retry_expected"], document_id, images["reference"])
        retry_checks["new_run_in_same_conversation"] = (
            bool(retry["run"]) and retry["run"]["conversation_id"] == conversation
            and retry["run_id"] != first["run_id"]
        )
        result["retry"] = evidence(retry, retry_checks)
    result["passed"] = result["first"]["passed"] and result.get("retry", {}).get("passed", True)
    print(json.dumps({"id": case["id"], "passed": result["passed"],
                      "failed_first_checks": [key for key, ok in first_checks.items() if not ok],
                      "failed_retry_checks": [key for key, ok in result.get("retry", {}).get("checks", {}).items()
                                              if not ok]}, ensure_ascii=False), flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=3, choices=[1, 2, 3, 4])
    args = parser.parse_args()
    configured = Settings()
    if not configured.llm_api_key or not configured.llm_model or not configured.yolo_enabled:
        parser.error("configure the real LLM and enable YOLO before running")
    scenarios = [json.loads(line) for line in CASES.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    pdf = fixture_pdf()
    validate_evidence(pdf, scenarios)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    storage = Path(mkdtemp(prefix="reliability-", dir=SCRATCH))
    settings = configured.model_copy(update={
        "data_dir": storage, "database_url": f"sqlite:///{storage / 'reliability.sqlite3'}",
    })
    app = create_app(settings)
    with TestClient(app) as client:
        database = app.state.db
        Base.metadata.create_all(database.engine)
        client.get("/health/ready").raise_for_status()
        _, owner = account(client)
        _, stranger = account(client)
        images, document_id = upload_fixtures(client, owner, stranger, args.image, pdf)
        headers = {"owner": owner, "empty": stranger}

        def evaluate(case):
            return run_scenario(client, database, headers, images, document_id, case)

        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(evaluate, scenarios))

    report = {
        "generated_at": datetime.now(UTC).isoformat(), "parallelism": args.jobs,
        "test_image": {"name": args.image.name, "sha256": sha256(args.image.read_bytes()).hexdigest()},
        "scenario_count": len(results), "chat_requests": sum(1 + ("retry" in row) for row in results),
        "grounded_citation_pass_rate": ratio(results, lambda row: row["passed"], lambda row: row["group"] == "grounding"),
        "no_evidence_abstention_pass_rate": ratio(results, lambda row: row["passed"], lambda row: row["group"] == "abstention"),
        "handled_tool_failures": ratio(results, lambda row: row["first"]["passed"],
                                       lambda row: "expected_tool_error" in row["first"]["checks"]),
        "corrected_input_recovery_rate": ratio(results, lambda row: row["passed"],
                                               lambda row: row["group"] == "recovery"),
        "scenarios": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "scenarios"},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
