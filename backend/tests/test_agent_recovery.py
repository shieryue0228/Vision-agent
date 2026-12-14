import asyncio
from threading import Event

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.graph import build_graph, report_for
from app.agents.evaluation import checked_result
from app.agents.state import RunContext
from app.core.errors import AppError

from test_agent_dag import D, K, Q, YD, ORIGINAL, RESTORED, ScriptedModel, Services, graph_input, task, wrapper


def proposal(tasks, sources=False):
    return {"intent": "mixed", "goal": "执行图像分析", "requires_sources": sources, "tasks": tasks}


def run(tasks, *, services=None, updates=(), max_retries=2, max_replans=1,
        max_calls=8, text="请分析", sources=False, cancelled=None):
    services = services or Services()
    initial = proposal(tasks, sources)
    model = ScriptedModel(tasks, sources, proposals=[initial, *updates])
    graph = build_graph(model, services.tools(), wrapper, InMemorySaver(), max_calls,
                        max_retries=max_retries, max_replans=max_replans, retry_delay=0)
    state = asyncio.run(graph.ainvoke(graph_input(text), {"configurable": {"thread_id": "test"}},
                                      context=RunContext("owner", "run", cancelled or Event())))
    return report_for(state), model.plan_calls, services.calls


def test_success_then_dependency():
    report, _, _ = run([D, YD])
    assert [step["task_id"] for step in report["steps"]] == ["T1", "T3"]
    assert report["steps"][1]["args"]["image_id"] == RESTORED


@pytest.mark.parametrize("failures,retries,max_calls,outcome,attempts", [
    (1, 2, 8, "succeeded", 2), (3, 2, 8, "partial", 3), (2, 2, 1, "partial", 1),
])
def test_retrieval_retry(failures, retries, max_calls, outcome, attempts):
    service = Services()
    service.errors["search_knowledge"] = [AppError(503, "RETRIEVAL_FAILED", "暂时失败")] * failures
    report, plans, _ = run([K], services=service, max_retries=retries, max_calls=max_calls, sources=True)
    assert plans == 1 and report["execution_status"] == outcome
    assert [step["attempt"] for step in report["steps"]] == list(range(1, attempts + 1))
    assert report["steps"][0]["code"] == "RETRIEVAL_FAILED"


def test_permanent_failure_blocks_dependency_but_independent_task_runs():
    service = Services()
    service.errors["derain_image"] = [AppError(503, "DERAIN_UNAVAILABLE", "模型未加载")]
    report, plans, calls = run([D, YD, K], services=service)
    assert plans == 1
    assert report["task_statuses"] == {"T1": "failed", "T3": "blocked", "T5": "succeeded"}
    assert calls == [("derain_image", ORIGINAL), ("search_knowledge", "去雨论文")]


def test_reference_error_reports_required_metric_and_keeps_derained_image():
    service = Services()
    service.errors["assess_image_quality"] = [AppError(422, "REFERENCE_REQUIRED", "需要参考图")]
    report, plans, calls = run([D, Q], services=service, text="去雨并计算 PSNR 和 SSIM")
    assert plans == 1 and report["execution_status"] == "partial"
    assert "参考图" in report["answer"]
    assert report["task_statuses"]["T1"] == "succeeded"
    assert calls[-1][1][2] == ["psnr", "ssim"]


def test_replan_preserves_success_and_references_previous_result():
    bad = task("T3", "detect_objects", {"image_id": "${T1.data.missing}"}, "T1")
    report, plans, calls = run([D, bad], updates=[proposal([YD])])
    assert plans == 2 and report["plan_version"] == 2
    assert calls == [("derain_image", ORIGINAL), ("detect_objects", RESTORED)]
    assert report["task_statuses"] == {"T1": "succeeded", "T3": "succeeded"}


def test_invalid_replan_with_cycle_is_not_executed():
    bad = task("T3", "detect_objects", {"image_id": "${T1.data.missing}"}, "T1")
    first = task("T7", "get_image_info", {"image_id": ORIGINAL}, "T8")
    second = {**K, "task_id": "T8", "depends_on": ["T7"]}
    report, plans, calls = run([D, bad], updates=[proposal([first, second])])
    assert plans == 2 and report["plan_version"] == 1
    assert calls == [("derain_image", ORIGINAL)]
    assert report["task_statuses"]["T3"] == "failed"


def test_replan_limit_and_empty_evidence():
    service = Services()
    service.empty_evidence = True
    next_query = {**K, "args": {"query": "图像复原检测证据"}, "task_id": "T6"}
    report, plans, calls = run([K], services=service, updates=[proposal([next_query], True)], sources=True)
    assert plans == len(calls) == 2
    assert report["execution_status"] == "partial" and report["citations"] == []
    assert "没有检索到" in report["answer"]


def test_replanner_cannot_change_metrics():
    invalid = {**Q, "args": {"image_ids": ["${T1.data.wrong_path}"], "metrics": ["psnr"]}}
    alternate = {**Q, "args": {"image_ids": [ORIGINAL], "metrics": ["piqe"]}}
    report, plans, calls = run([D, invalid], updates=[proposal([alternate])])
    assert plans == 2 and report["plan_version"] == 1
    assert calls == [("derain_image", ORIGINAL)]


def test_cancelled_context_never_dispatches():
    cancelled = Event()
    cancelled.set()
    service = Services()
    with pytest.raises(AppError) as exc:
        run([D, YD], services=service, cancelled=cancelled)
    assert exc.value.code == "RUN_CANCELLED" and service.calls == []


def test_rejects_wrong_derived_lineage_and_accepts_empty_detections():
    malformed = {"success": True, "data": {"derained_image_id": RESTORED, "original_image_id": ORIGINAL,
                                            "asset": {"image_id": RESTORED, "parent_asset_id": RESTORED}}}
    assert checked_result("derain_image", {"image_id": ORIGINAL}, malformed)["code"] == "INVALID_TOOL_RESULT"
    report, _, _ = run([D, YD])
    assert report["steps"][-1]["success"] and not report["steps"][-1]["data"]["detections"]
