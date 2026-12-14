"""暂停载荷与恢复参数。中断节点执行前不写文件或业务数据库。"""

from app.agents.planning import Plan, PlanValidator, resolve_task_args
from app.agents.state import AgentState
from app.core.errors import AppError
from app.tools.vision_tools import active_asset_ids


def plan_review(state: AgentState) -> dict:
    return {"interrupt_type": "plan_confirmation", "message": "请检查任务计划后确认执行",
            "options": ["approve", "edit", "cancel"]}


def input_review(state: AgentState) -> dict:
    evaluation = state["evaluation"]
    return {"interrupt_type": "missing_input", "task_id": evaluation["task_id"],
            "error_code": evaluation["code"], "message": evaluation["reason"],
            "required_fields": ["reference_image_id"],
            "options": ["provide_reference", "use_blind_metrics", "cancel"]}


def validate_edit(state: AgentState, plan: Plan, validator: PlanValidator) -> dict:
    """确认前允许修改待执行任务。在 API 接收时验证，不消耗暂停令牌。"""
    from app.agents.evaluation import requested_quality_metrics

    original = Plan.model_validate(state["original_plan"])
    if (
        (plan.intent, plan.goal, plan.requires_sources) != (original.intent, original.goal, original.requires_sources)
        or not plan.tasks
        or not requested_quality_metrics(original.tasks) <= requested_quality_metrics(plan.tasks)
    ):
        raise AppError(422, "INVALID_PLAN_EDIT", "请保留本次任务的目标、指标和引用要求")
    validator.validate(plan, active_asset_ids(state), state["user_input"])
    return plan.model_dump()


def validate_reference(state: AgentState, reference: dict) -> None:
    """使用执行到当前节点时的真实评估对象检查尺寸与自引用。"""
    key = state["evaluation"]["task_id"]
    task = next(task for task in state["plan"]["tasks"] if task["task_id"] == key)
    ids = resolve_task_args(task["args"], state["task_results"])["image_ids"]
    index = {asset["image_id"]: asset for asset in [*state["previous_assets"], *state["input_assets"]]}
    index.update({
        data["asset"]["image_id"]: data["asset"]
        for step in state["steps"] if step["success"]
        if (data := step["data"]).get("asset")
    })
    if reference["image_id"] in ids or any(
        key not in index or (index[key]["width"], index[key]["height"]) != (reference["width"], reference["height"])
        for key in ids
    ):
        raise AppError(422, "REFERENCE_SIZE_MISMATCH", "请选择另一张与待评估图片尺寸一致的干净参考图")


def apply_reference_decision(state: AgentState, decision: dict) -> dict:
    """补图或明确同意换指标。只修改当前失败任务的输入，保留已完成任务。"""
    key = state["evaluation"]["task_id"]
    tasks = []
    for task in state["plan"]["tasks"]:
        if task["task_id"] != key:
            tasks.append(task)
            continue
        args = dict(task["args"])
        if decision["action"] == "provide_reference":
            args["reference_image_id"] = decision["asset"]["image_id"]
        else:
            args["reference_image_id"] = None
            args["metrics"] = ["brisque", "piqe"]
        tasks.append({**task, "args": args})
    assets = list(state["input_assets"])
    if decision.get("asset") and decision["asset"]["image_id"] not in {asset["image_id"] for asset in assets}:
        assets.append(decision["asset"])
    return {"plan": {**state["plan"], "tasks": tasks}, "plan_version": state["plan_version"] + 1,
            "input_assets": assets, "evaluation": {},
            "task_statuses": {**state["task_statuses"], key: "pending"}}
