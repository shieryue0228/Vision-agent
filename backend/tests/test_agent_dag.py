"""DAG 流程测试。使用可预期的 Planner 与工具，运行真实 LangGraph / ToolNode。"""
import asyncio
from copy import deepcopy
from threading import Event

import pytest
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.graph import build_graph, report_for
from app.agents.planning import Plan, PlanValidator, get_ready_tasks, resolve_task_args
from app.agents.state import RunContext
from app.core.errors import AppError
from app.tools.vision_tools import build_tools

ORIGINAL = "10000000-0000-0000-0000-000000000001"
RESTORED = "10000000-0000-0000-0000-000000000002"
REFERENCE = "10000000-0000-0000-0000-000000000003"
DETECTION = "10000000-0000-0000-0000-000000000004"


def task(key, tool, args, *parents):
    return dict(task_id=key, tool_name=tool, description=tool, args=args, depends_on=list(parents))


D = task("T1", "derain_image", {"image_id": ORIGINAL})
Y = task("T2", "detect_objects", {"image_id": ORIGINAL})
YD = task("T3", "detect_objects", {"image_id": "${T1.data.derained_image_id}"}, "T1")
Q = task("T4", "assess_image_quality", {"image_ids": [ORIGINAL, "${T1.data.derained_image_id}"]}, "T1")
K = task("T5", "search_knowledge", {"query": "去雨论文"})


class ScriptedModel:
    def __init__(self, tasks, sources=False, *, proposals=None):
        self.plans = iter(proposals or [{"intent": "mixed" if tasks else "chat",
                                        "goal": "执行图像分析", "requires_sources": sources, "tasks": tasks}])
        self.plan_calls = 0

    def with_structured_output(self, *_args, **_kwargs):
        return self

    async def ainvoke(self, _messages):
        self.plan_calls += 1
        return Plan.model_validate(deepcopy(next(self.plans)))

    async def astream(self, _messages):
        yield AIMessageChunk(content="报告完成。")


def graph_input(message="请分析", reference=None):
    return {
        "input_assets": [{"image_id": ORIGINAL}], "previous_assets": [], "conversation_id": "test",
        "reference_image_id": reference, "user_input": message, "history": [], "prior_results": [],
    }


class Services:
    def __init__(self):
        self.calls = []
        self.errors = {}
        self.empty_evidence = False

    def record(self, tool, args):
        self.calls.append((tool, args))
        errors = self.errors.get(tool, [])
        if errors:
            raise errors.pop(0)

    def derain(self, _owner, key, **_kwargs):
        self.record("derain_image", key)
        return {"derained_image_id": RESTORED, "original_image_id": key,
                "asset": {"image_id": RESTORED, "parent_asset_id": key}}

    def detect(self, _owner, key, *_args, **_kwargs):
        self.record("detect_objects", key)
        return {"image_id": key, "detections": [], "visualized_image_id": DETECTION,
                "asset": {"image_id": DETECTION, "parent_asset_id": key}}

    def quality(self, _owner, ids, reference, metrics):
        self.record("assess_image_quality", (ids, reference, metrics))
        selected = metrics or ["piqe"]
        return {"images": [{"image_id": key, "metrics": {name: 1.0 for name in selected}} for key in ids],
                "reference_image_id": reference, "metric_help": {name: "说明" for name in selected}}

    def search(self, _owner, query, _top_k):
        self.record("search_knowledge", query)
        return [] if self.empty_evidence else [{"chunk_id": "chunk", "source": "paper.pdf", "page": 3,
                                                "content": "证据", "score": 0.92}]

    def tools(self):
        from types import SimpleNamespace
        return build_tools(None, SimpleNamespace(run=self.detect), SimpleNamespace(run=self.derain),
                           SimpleNamespace(run=self.quality), self)


async def wrapper(request, execute):
    from app.tools.vision_tools import tool_error
    try:
        return await execute(request)
    except AppError as exc:
        return tool_error(request.tool_call, exc.code, exc.message)


@pytest.mark.parametrize("tasks,order,message,parallel", [
    pytest.param([D], [D], "去雨", 1, id="P01"),
    pytest.param([Y], [Y], "检测", 1, id="P02"),
    pytest.param([D, YD], [D, YD], "先去雨再检测", 1, id="P03"),
    pytest.param([YD, {**D, "depends_on": ["T2"]}, Y], [Y, D, YD], "比较去雨前后检测", 1, id="P04"),
    pytest.param([Q, D], [D, Q], "比较质量", 1, id="P05"),
    pytest.param([D, YD, Q, Y], [Y, D, YD, Q], "请依次检测原图、去雨、检测去雨图、计算 PIQE", 3,
                 id="explicit-order-with-parallel-dispatch"),
    pytest.param([D, YD, Q, K], [D, YD, Q, K], "复合任务", 1, id="P06"),
    pytest.param([D, Y, K], [D, K, Y], "独立任务", 3, id="P07"),
    pytest.param([YD, D, {**Q, "depends_on": ["T1", "T3"]}], [D, YD, Q], "多级依赖", 1, id="P08"),
    pytest.param([Y, D, YD], [Y, D, YD], "重复工具", 1, id="P09"),
    pytest.param([], [], "你好", 1, id="P17"),
    pytest.param([K], [K], "论文证据", 1, id="P18"),
])
def test_graph_dag(tasks, order, message, parallel):
    service = Services()
    model = ScriptedModel(tasks, K in tasks)
    graph = build_graph(model, service.tools(), wrapper, InMemorySaver(), 8, max_parallel=parallel)
    output = asyncio.run(graph.ainvoke(
        graph_input(message), {"configurable": {"thread_id": "test"}},
        context=RunContext("owner", "run", Event()),
    ))
    report = report_for(output)
    assert model.plan_calls == 1
    assert [step["task_id"] for step in report["steps"]] == [item["task_id"] for item in order]
    assert [step["name"] for step in report["steps"]] == [item["tool_name"] for item in order]
    assert set(report["task_statuses"].values()) == ({"succeeded"} if tasks else set())
    assert report["answer"] == "报告完成。"
    assert report["execution_status"] == "succeeded"
    if YD in tasks:
        assert ("detect_objects", RESTORED) in service.calls
    if K in tasks:
        assert report["citations"][0]["page"] == 3
    if Q in tasks:
        assert ("assess_image_quality", ([ORIGINAL, RESTORED], None, ["piqe"] if "PIQE" in message else None)) in service.calls


def test_resolve_nested_and_keep_original_types():
    result = {"T1": {"success": True, "data": {"items": [{"value": 17, "ids": [ORIGINAL]}]}}}
    assert resolve_task_args({"nested": ["${T1.data.items.0.value}", "${T1.data.items.0.ids}"]},
                             result) == {"nested": [17, [ORIGINAL]]}
    with pytest.raises(AppError, match="缺少"):
        resolve_task_args({"key": "${T1.data.bad}"}, result)


@pytest.mark.parametrize("tasks,limit,code", [
    pytest.param([YD], 8, "INVALID_DEPENDENCY", id="P11"),
    pytest.param([{**D, "depends_on": ["T3"]}, YD], 8, "CYCLIC_PLAN", id="P12"),
    pytest.param([{**D, "tool_name": "not_a_tool"}], 8, "TOOL_NOT_ALLOWED", id="P13"),
    pytest.param([D, {**Y, "task_id": "T1"}], 8, "INVALID_PLAN", id="P14"),
    pytest.param([{**D, "args": {"image_id": REFERENCE}}], 8, "IMAGE_NOT_IN_CONTEXT", id="P15"),
    pytest.param([D, Y], 1, "INVALID_PLAN", id="P16"),
    pytest.param([D, {**YD, "depends_on": []}], 8, "INVALID_TASK_REFERENCE", id="undeclared-reference"),
    pytest.param([D, {**D, "task_id": "T7"}], 8, "DUPLICATE_TASK", id="duplicate-task"),
])
def test_validator(tasks, limit, code):
    validator = PlanValidator(Services().tools(), limit)
    plan = Plan(intent="mixed", goal="检查计划", tasks=tasks)
    with pytest.raises(AppError) as error:
        validator.validate(plan, {ORIGINAL}, "执行")
    assert error.value.code == code


def test_ready_requires_successful_dependencies():
    assert get_ready_tasks([D, Q, YD, K], {"T1": "failed", "T4": "pending",
                          "T3": "pending", "T5": "pending"}) == [K]
