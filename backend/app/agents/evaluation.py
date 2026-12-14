"""执行结果判断与重规划校验。"""

from app.agents.planning import GPU_TOOLS, Plan, PlanValidator, Task, resolve_task_args
from app.core.errors import AppError

# 知识检索是只读操作。模型推理失败可能发生在派生文件写入之后，不能自动重做。
RETRYABLE = {"RETRIEVAL_FAILED"}
USER_INPUT = {"REFERENCE_REQUIRED", "REFERENCE_SIZE_MISMATCH"}
REPLANNABLE = {
    "INVALID_TOOL_ARGUMENTS", "INVALID_TASK_REFERENCE", "MISSING_RESULT_FIELD",
    "TASK_RESULT_UNAVAILABLE", "INVALID_TOOL_RESULT", "NO_KNOWLEDGE_EVIDENCE",
}
KEY_FIELDS = {
    "get_image_info": {"image_id", "width", "height"},
    "derain_image": {"derained_image_id", "original_image_id", "asset"},
    "detect_objects": {"detections", "visualized_image_id", "image_id", "asset"},
    "search_knowledge": {"results"},
    "assess_image_quality": {"images", "metric_help", "reference_image_id"},
}


def checked_result(name: str, args: dict, artifact: object) -> dict:
    """拒绝缺字段、像素来源错误或缺乏结果契约的 artifact。空检测列表有效。"""
    if isinstance(artifact, dict):
        if artifact.get("success") is False and artifact.get("code") and artifact.get("message"):
            return artifact
        data = artifact.get("data")
        if artifact.get("success") is True and isinstance(data, dict) and KEY_FIELDS[name] <= data.keys():
            if name in {"derain_image", "detect_objects"}:
                output = "derained_image_id" if name == "derain_image" else "visualized_image_id"
                source = "original_image_id" if name == "derain_image" else "image_id"
                asset = data["asset"]
                if (isinstance(asset, dict) and asset.get("image_id") == data[output]
                        and isinstance(data[output], str) and data[output] != args["image_id"]
                        and data[source] == asset.get("parent_asset_id") == args["image_id"]
                        and (name == "derain_image" or isinstance(data["detections"], list))):
                    return artifact
            elif name == "search_knowledge":
                if isinstance(data["results"], list) and all(
                    isinstance(row, dict) and {"chunk_id", "source", "page", "content", "score"} <= row.keys()
                    for row in data["results"]
                ):
                    return artifact
            elif name == "assess_image_quality":
                if (data["reference_image_id"] == args.get("reference_image_id")
                        and isinstance(data["metric_help"], dict)
                        and isinstance(data["images"], list)
                        and all(isinstance(row, dict) and isinstance(row.get("metrics"), dict)
                                and set(args.get("metrics") or data["metric_help"]) <= row["metrics"].keys()
                                for row in data["images"])
                        and [row.get("image_id") for row in data["images"]] == args["image_ids"]):
                    return artifact
            elif data["image_id"] == args["image_id"]:
                return artifact
    return {"success": False, "code": "INVALID_TOOL_RESULT", "message": "工具结果缺少必要字段或来源不符"}


def classify(name: str, result: dict, requires_sources: bool) -> tuple[str, str | None]:
    """根据程序错误码或实际证据选择恢复策略。"""
    if result["success"]:
        if requires_sources and name == "search_knowledge" and not result["data"]["results"]:
            return "replan", "NO_KNOWLEDGE_EVIDENCE"
        return "continue", None
    code = result["code"]
    if code == "RUN_CANCELLED":
        return "abort", code
    if code in USER_INPUT:
        return "ask_user", code
    if name == "search_knowledge" and code in RETRYABLE:
        return "retry", code
    if code in REPLANNABLE:
        return "replan", code
    return "stop_task", code


def merge_replan(state: dict, proposal: Plan, validator: PlanValidator, assets: set[str],
                 budget: int) -> tuple[Plan, dict]:
    """把成功任务与替换后的剩余任务合并，再校验完整图。"""
    original = Plan.model_validate(state["original_plan"])
    current = Plan.model_validate(state["plan"])
    statuses = dict(state["task_statuses"])
    completed = [task for task in current.tasks if statuses[task.task_id] == "succeeded"]
    active_ids = {task.task_id for task in current.tasks}
    completed_ids = {task.task_id for task in completed}
    if (original.intent, original.goal, original.requires_sources) != (
        proposal.intent, proposal.goal, proposal.requires_sources
    ):
        raise AppError(422, "REPLAN_GOAL_CHANGED", "重规划不能改变原目标或证据约束")
    if not proposal.tasks or len(proposal.tasks) > budget:
        raise AppError(422, "INVALID_REPLAN", "新计划没有可执行任务或超过剩余调用次数")
    current_by_id = {task.task_id: task for task in current.tasks}
    for task in proposal.tasks:
        if task.task_id in completed_ids or (
            task.task_id in state["used_task_ids"] and task.task_id not in active_ids
        ):
            raise AppError(422, "REUSED_TASK_ID", "新计划占用了已完成或已移除的任务 ID")
        # 同一个已知写入操作可能用引用或实际 UUID 表达，两种写法都要检查。
        if task.tool_name in GPU_TOOLS:
            try:
                arguments = resolve_task_args(task.args, state["task_results"])
            except AppError:
                arguments = task.args
            if any(previous.get("call_id") and previous["name"] == task.tool_name
                   and previous["args"] in (task.args, arguments)
                   for previous in state["steps"]):
                raise AppError(422, "UNSAFE_RETRY", "重规划不能重复已经尝试过的同一派生操作")
        previous_task = current_by_id.get(task.task_id)
        if previous_task and previous_task.tool_name != task.tool_name:
            raise AppError(422, "REUSED_TASK_ID", "新工具必须使用新的任务 ID")
    combined = proposal.model_copy(update={"tasks": [*completed, *proposal.tasks]})
    required_metrics = requested_quality_metrics(original.tasks)
    if required_metrics and not required_metrics <= requested_quality_metrics(combined.tasks):
        raise AppError(422, "METRICS_CHANGED", "新计划必须保留用户要求的指标")
    validator.validate(combined, assets, state["user_input"])
    for key in active_ids - completed_ids:
        if statuses[key] in {"pending", "blocked"}:
            statuses[key] = "skipped"
    statuses.update({task.task_id: "pending" for task in proposal.tasks})
    return combined, statuses


def requested_quality_metrics(tasks: list[Task]) -> set[str]:
    return {metric for task in tasks if task.tool_name == "assess_image_quality"
            for metric in task.args.get("metrics") or []}
