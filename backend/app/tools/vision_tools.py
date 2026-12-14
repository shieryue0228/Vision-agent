import asyncio
import logging
from collections.abc import Callable
from time import perf_counter
from typing import Annotated, Literal

from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.prebuilt import ToolRuntime
from pydantic import Field, StringConstraints

from app.agents.evaluation import checked_result
from app.agents.state import AgentState, RunContext
from app.core.errors import AppError
from app.models.entities import ToolExecution
from app.services.asset_service import present

logger = logging.getLogger(__name__)
ImageId = Annotated[
    str,
    StringConstraints(
        pattern=(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    ),
]
Category = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, min_length=1, max_length=40
    ),
]
Metric = Literal["brisque", "piqe", "psnr", "ssim"]

LABELS = {
    "get_image_info": "读取图片信息",
    "detect_objects": "运行 YOLO 目标检测",
    "derain_image": "运行 HTMNet 图像去雨",
    "assess_image_quality": "计算图像质量指标",
    "search_knowledge": "检索知识库",
}


def active_asset_ids(state: AgentState) -> set[str]:
    asset_ids = {
        asset["image_id"]
        for key in ("input_assets", "previous_assets")
        for asset in state.get(key, [])
    }
    asset_ids.update(
        step["data"]["asset"]["image_id"]
        for step in state.get("steps", [])
        if step["success"] and step["data"].get("asset")
    )
    return asset_ids


def require_assets(runtime: ToolRuntime[RunContext, AgentState], *ids: str) -> str:
    if runtime.context.cancelled.is_set():
        raise AppError(409, "RUN_CANCELLED", "执行已取消")
    if not set(ids).issubset(active_asset_ids(runtime.state)):
        raise AppError(404, "IMAGE_NOT_IN_CONTEXT", "请选择本轮或当前会话中的图片")
    return runtime.context.user_id


def output(data: dict) -> tuple[dict, dict]:
    result = {"success": True, "data": data}
    return result, result


def build_tools(assets, yolo, derain, quality, knowledge) -> list:
    @tool(response_format="content_and_artifact")
    def get_image_info(image_id: ImageId, runtime: ToolRuntime[RunContext, AgentState]):
        """读取会话图片的实际宽高、格式、文件大小和派生关系。"""
        user_id = require_assets(runtime, image_id)
        return output(present(assets.get(user_id, image_id)))

    @tool(response_format="content_and_artifact")
    def detect_objects(
        image_id: ImageId,
        runtime: ToolRuntime[RunContext, AgentState],
        categories: Annotated[list[Category], Field(max_length=15)] | None = None,
        confidence: Annotated[float, Field(gt=0, lt=1)] | None = None,
    ):
        """用 YOLO11 检测实际图片。类别使用 COCO 英文名，可用 vehicle 代表一组车辆，空列表表示全部。"""
        user_id = require_assets(runtime, image_id)
        return output(
            yolo.run(
                user_id,
                image_id,
                categories or [],
                confidence,
                cancelled=runtime.context.cancelled,
            )
        )

    @tool(response_format="content_and_artifact")
    def derain_image(image_id: ImageId, runtime: ToolRuntime[RunContext, AgentState]):
        """运行配置的 HTMNet 模型。后续任务可使用返回的 derained_image_id。"""
        user_id = require_assets(runtime, image_id)  # 安全检查
        return output(
            derain.run(user_id, image_id, cancelled=runtime.context.cancelled)
        )

    @tool(response_format="content_and_artifact")
    def assess_image_quality(
        image_ids: Annotated[list[ImageId], Field(min_length=1, max_length=4)],
        runtime: ToolRuntime[RunContext, AgentState],
        reference_image_id: ImageId | None = None,
        metrics: (
            Annotated[list[Metric], Field(min_length=1, max_length=4)] | None
        ) = None,
    ):
        """计算 BRISQUE、PIQE。若用户提供同尺寸对齐干净参考图，还可计算 PSNR、SSIM。"""
        ids = [*image_ids, *([reference_image_id] if reference_image_id else [])]
        user_id = require_assets(runtime, *ids)
        return output(quality.run(user_id, image_ids, reference_image_id, metrics))

    @tool(response_format="content_and_artifact")
    def search_knowledge(
        query: Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=2, max_length=600)
        ],
        runtime: ToolRuntime[RunContext, AgentState],
        top_k: Annotated[int, Field(ge=1, le=12)] | None = None,
    ):
        """检索当前用户知识库的真实文档片段、页码和分数。无结果时缺少可引用证据。"""
        user_id = require_assets(runtime)
        return output({"results": knowledge.search(user_id, query, top_k)})

    return [
        get_image_info,
        detect_objects,
        derain_image,
        assess_image_quality,
        search_knowledge,
    ]


def tool_error(call: dict, code: str, message: str) -> ToolMessage:
    payload = {"success": False, "code": code, "message": message}
    return ToolMessage(
        content=message,
        name=call["name"],
        tool_call_id=call["id"],
        status="error",
        artifact=payload,
    )


def auditable_tool(db, offload: Callable):
    async def wrapper(request, execute):
        call, runtime = request.tool_call, request.runtime
        task_id = runtime.state.get("calls", {}).get(call["id"], {}).get("task_id")
        name = call["name"]
        label = LABELS.get(name, "未知工具")
        start = perf_counter()
        await adispatch_custom_event(
            "vision_tool_start",
            {"name": name if name in LABELS else "unknown", "label": label, "task_id": task_id,
             "call_id": call["id"]},
            config=runtime.config,
        )
        try:
            result = await execute(request)
            if result.status == "error" and not result.artifact:
                code = (
                    "INVALID_TOOL_ARGUMENTS" if name in LABELS else "TOOL_NOT_ALLOWED"
                )
                result = tool_error(call, code, "工具不可用或参数校验失败")
        except asyncio.CancelledError:

            def record_interruption() -> None:
                with db.sessions.begin() as session:
                    session.add(
                        ToolExecution(
                            run_id=runtime.context.run_id,
                            task_id=task_id, tool_call_id=call["id"],
                            tool_name=name if name in LABELS else "unknown",
                            status="cancelled",
                            duration_ms=round((perf_counter() - start) * 1000),
                            error_code="TOOL_INTERRUPTED",
                        )
                    )

            try:
                await asyncio.shield(offload(record_interruption))
            except Exception as exc:
                logger.error(
                    "Could not record interrupted tool (%s)", type(exc).__name__
                )
            raise
        except AppError as exc:
            result = tool_error(call, exc.code, exc.message)
        except Exception as exc:
            logger.error(
                "Tool %s failed (%s)",
                name if name in LABELS else "unknown",
                type(exc).__name__,
            )
            result = tool_error(call, "TOOL_FAILED", "工具执行失败")
        duration = round((perf_counter() - start) * 1000)
        if result.status != "error" and name in LABELS:
            checked = checked_result(name, call["args"], result.artifact)
            if not checked["success"]:
                result = tool_error(call, checked["code"], checked["message"])
        payload = result.artifact or {}
        code = payload.get("code")

        def save_log() -> None:
            with db.sessions.begin() as session:
                session.add(
                    ToolExecution(
                        run_id=runtime.context.run_id,
                        task_id=task_id, tool_call_id=call["id"],
                        tool_name=name if name in LABELS else "unknown",
                        status="failed" if code else "succeeded",
                        duration_ms=duration,
                        error_code=code,
                    )
                )

        await offload(save_log)
        await adispatch_custom_event(
            "vision_tool_end",
            {
                "name": name if name in LABELS else "unknown",
                "label": label,
                "success": not code,
                "error_code": code,
                "duration_ms": duration,
                "task_id": task_id, "call_id": call["id"],
            },
            config=runtime.config,
        )
        return result

    return wrapper
