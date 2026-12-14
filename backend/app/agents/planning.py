"""任务计划、引用和参数校验。工具的 Pydantic Schema 同时用于提示和执行校验。"""

import json
import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import AppError

REFERENCE = re.compile(r"^\$\{([A-Za-z][A-Za-z0-9_-]{0,23})\.(data(?:\.[a-zA-Z0-9_]+)+)\}$")
IMAGE_ARGS = {"image_id", "image_ids", "reference_image_id"}
GPU_TOOLS = {"derain_image", "detect_objects"}
INTENT_TOOL = {
    "image_info": "get_image_info", "detection": "detect_objects", "derain": "derain_image",
    "quality": "assess_image_quality", "knowledge": "search_knowledge",
}
SEQUENCE = re.compile(r"先[^。！？\n]{0,40}去雨[^。！？\n]{0,40}(?:再|然后|之后)[^。！？\n]{0,25}检测")
ACTION = re.compile(r"检测|去雨|读取|质量评估|计算|检索|查询|查阅")
ACTION_TO_TOOL = {
    "检测": "detect_objects", "去雨": "derain_image", "读取": "get_image_info",
    "质量评估": "assess_image_quality", "计算": "assess_image_quality",
    "检索": "search_knowledge", "查询": "search_knowledge", "查阅": "search_knowledge",
}


def explicit_order(tasks: list, user_input: str) -> list[tuple[str, str]]:
    """仅提取‘依次 A、B’和‘先 A 再 B’中可确定的视觉工具顺序。"""
    match = re.search(r"(依次|先)([^。！？\n]+)", user_input)
    if not match:
        return []
    marker, sentence = match.groups()
    separator = r"[、，,]|(?:最后|然后|再)" if marker == "依次" else r"(?:最后|然后|再|之后)"
    clauses = re.split(separator, sentence)
    if len(clauses) < 2:
        return []
    matched = []
    for clause in clauses:
        action = ACTION.search(clause)
        if not action:
            continue
        name = ACTION_TO_TOOL[action[0]]
        candidates = [task for task in tasks if task.tool_name == name and task.task_id not in matched]
        if not candidates:
            continue
        if name == "detect_objects" and len(candidates) > 1:
            # 两次检测按图片来源区分，避免依赖 Planner 的列表顺序。
            restored = "去雨图" in clause or "去雨结果" in clause or "去雨后" in clause
            preferred = [task for task in candidates
                         if bool(REFERENCE.fullmatch(str(task.args.get("image_id")))) == restored]
            candidates = preferred or candidates
        matched.append(candidates[0].task_id)
    return list(zip(matched, matched[1:]))


class Task(BaseModel):
    """支持形如 ${T1.data.derained_image_id} 的参数值。"""

    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")
    tool_name: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=240)
    args: dict[str, Any]
    depends_on: list[str] = Field(default_factory=list, max_length=20)


class Plan(BaseModel):
    """Planner 输出的业务目标和完整 DAG。"""

    model_config = ConfigDict(extra="forbid")
    intent: Literal["chat", "image_info", "detection", "derain", "quality", "knowledge", "mixed"]
    goal: str = Field(min_length=1, max_length=400)
    requires_sources: bool = False
    tasks: list[Task] = Field(default_factory=list, max_length=20)


def map_values(value: Any, transform: Callable[[str], Any]) -> Any:
    """递归转换参数中的字符串，容器和数值类型保持原样。"""
    if isinstance(value, dict):
        return {key: map_values(item, transform) for key, item in value.items()}
    if isinstance(value, list):
        return [map_values(item, transform) for item in value]
    return transform(value) if isinstance(value, str) else value


def parse_reference(value: str) -> re.Match[str] | None:
    if "${" not in value:
        return None
    match = REFERENCE.fullmatch(value)
    if not match:
        raise AppError(422, "INVALID_TASK_REFERENCE", "结果引用必须占据完整参数值")
    return match


def resolve_task_args(args: dict, task_results: dict) -> dict:
    """从已成功的任务中读取字段，支持以数字访问列表元素。"""
    def resolve(value: str) -> Any:
        match = parse_reference(value)
        if not match:
            return value
        task_id, path = match.groups()
        result = task_results.get(task_id)
        if not result or not result.get("success"):
            raise AppError(422, "TASK_RESULT_UNAVAILABLE", f"前置任务 {task_id} 没有可用结果")
        try:
            for key in path.split("."):
                result = result[int(key)] if isinstance(result, list) else result[key]
        except (KeyError, IndexError, TypeError, ValueError):
            raise AppError(422, "MISSING_RESULT_FIELD", f"任务 {task_id} 的结果缺少 {path}") from None
        return result

    return map_values(args, resolve)


class PlanValidator:
    """检查工具白名单、参数类型、图片上下文和依赖图。"""

    def __init__(self, tools: list, max_tasks: int):
        self.schemas = {tool.name: tool.tool_call_schema for tool in tools}
        self.descriptions = [
            {"name": tool.name, "description": tool.description,
             "parameters": self.schemas[tool.name].model_json_schema()}
            for tool in tools
        ]
        self.max_tasks = max_tasks

    def validate_args(self, name: str, args: dict, asset_ids: set[str],
                      deferred: set[str] | None = None) -> dict:
        schema = self.schemas[name]
        if set(args) - schema.model_fields.keys():
            raise AppError(422, "INVALID_TOOL_ARGUMENTS", f"{name} 包含未定义的参数")
        for key in IMAGE_ARGS.intersection(args):
            ids = args[key] if isinstance(args[key], list) else [args[key]]
            if any(item is not None and (not isinstance(item, str) or item not in asset_ids)
                   and not (isinstance(item, str) and item in (deferred or ()))
                   for item in ids):
                raise AppError(404, "IMAGE_NOT_IN_CONTEXT", "请选择本轮或当前会话中的图片")
        try:
            if deferred:
                # 将引用字段的实值检查延迟到 Executor，其余参数仍用同一套 Schema。
                for key, value in args.items():
                    if any(ref in json.dumps(value, ensure_ascii=False) for ref in deferred):
                        continue
                    schema.__pydantic_validator__.validate_assignment(
                        schema.model_construct(), key, value
                    )
                required = {key for key, field in schema.model_fields.items() if field.is_required()}
                if required - args.keys():
                    raise AppError(422, "INVALID_TOOL_ARGUMENTS", f"{name} 缺少必填参数")
                return args
            return schema.model_validate(args).model_dump(exclude_unset=True)
        except ValidationError:
            raise AppError(422, "INVALID_TOOL_ARGUMENTS", f"{name} 参数格式不正确") from None

    def validate(self, plan: Plan, asset_ids: set[str], user_input: str) -> None:
        tasks = {task.task_id: task for task in plan.tasks}
        if len(tasks) != len(plan.tasks) or len(tasks) > self.max_tasks:
            raise AppError(422, "INVALID_PLAN", "任务 ID 重复或任务数超过上限")
        if (plan.requires_sources or plan.intent == "knowledge") and not any(
            task.tool_name == "search_knowledge" for task in plan.tasks
        ):
            raise AppError(422, "INVALID_PLAN", "任务要求文献证据，计划中缺少知识库检索")
        primary = INTENT_TOOL.get(plan.intent)
        if primary and not any(task.tool_name == primary for task in plan.tasks):
            raise AppError(422, "INVALID_PLAN", "计划缺少对应当前意图的主要工具")
        seen = set()
        for task in plan.tasks:
            if task.tool_name not in self.schemas:
                raise AppError(422, "TOOL_NOT_ALLOWED", "计划包含未注册工具")
            deps = set(task.depends_on)
            if task.task_id in deps or not deps.issubset(tasks) or len(deps) != len(task.depends_on):
                raise AppError(422, "INVALID_DEPENDENCY", f"{task.task_id} 依赖缺失、自依赖或重复")
            signature = (task.tool_name, json.dumps(task.args, sort_keys=True, ensure_ascii=False))
            if signature in seen:
                raise AppError(422, "DUPLICATE_TASK", f"{task.task_id} 重复执行同一工具和参数")
            seen.add(signature)
            deferred = set()

            def check(value: str) -> str:
                match = parse_reference(value)
                if match:
                    if match[1] not in deps:
                        raise AppError(422, "INVALID_TASK_REFERENCE", f"{task.task_id} 未声明依赖 {match[1]}")
                    deferred.add(value)
                return value

            map_values(task.args, check)
            self.validate_args(task.tool_name, task.args, asset_ids, deferred)

        # 每轮移除一组无未完成依赖的任务。某一轮无法移除任何节点即存在环。
        remaining = dict(tasks)
        while remaining:
            roots = [key for key, task in remaining.items()
                     if not remaining.keys() & set(task.depends_on)]
            if not roots:
                raise AppError(422, "CYCLIC_PLAN", "任务依赖存在循环")
            for key in roots:
                del remaining[key]
        for parent, key in explicit_order(plan.tasks, user_input):
            upstream = list(tasks[key].depends_on)
            visited = set()
            while upstream:
                item = upstream.pop()
                if item not in visited:
                    visited.add(item)
                    upstream.extend(tasks[item].depends_on)
            if parent not in visited:
                raise AppError(422, "INVALID_PLAN_ORDER", "计划没有保留用户指定的任务先后顺序")
        if SEQUENCE.search(user_input):
            derained = {task.task_id for task in plan.tasks if task.tool_name == "derain_image"}
            detection = [task for task in plan.tasks if task.tool_name == "detect_objects"]
            if not any(
                (match := parse_reference(str(task.args.get("image_id"))))
                and match[1] in derained and match[2] == "data.derained_image_id"
                for task in detection
            ):
                raise AppError(422, "INVALID_PLAN_ORDER", "去雨后检测必须使用去雨任务的真实输出")


def get_ready_tasks(tasks: list[dict], statuses: dict[str, str]) -> list[dict]:
    """按计划顺序返回待执行任务，只有成功的依赖能够解锁下游。"""
    return [
        task for task in tasks
        if statuses.get(task["task_id"]) == "pending"
        and all(statuses.get(parent) == "succeeded" for parent in task["depends_on"])
    ]


def task_batch(ready: list[dict], limit: int) -> list[dict]:
    """最多选择一个 GPU 任务，同批其他位置留给 CPU 或检索任务。"""
    batch = []
    gpu_selected = False
    for task in ready:
        gpu = task["tool_name"] in GPU_TOOLS
        if gpu and gpu_selected:
            continue
        batch.append(task)
        gpu_selected = gpu_selected or gpu
        if len(batch) >= limit:
            break
    return batch
