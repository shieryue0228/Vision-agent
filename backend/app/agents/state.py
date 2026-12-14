from dataclasses import dataclass
from threading import Event
from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict


class AgentState(TypedDict, total=False):
    """可序列化的工作流状态。计划定义、实际结果和每次尝试的日志分别保存。"""

    messages: Annotated[list[AnyMessage], add_messages]
    history: list[AnyMessage]
    user_input: str
    conversation_id: str
    reference_image_id: str | None
    input_assets: list[dict]
    previous_assets: list[dict]
    prior_results: list[dict]
    plan: dict
    original_plan: dict
    used_task_ids: list[str]
    plan_version: int
    replan_count: int
    retries: dict[str, int]
    evaluation: dict
    latest_tasks: list[str]
    task_results: dict[str, dict]
    task_statuses: dict[str, str]
    calls: dict[str, dict]
    tool_count: int
    steps: list[dict]
    final_answer: str
    status: str


@dataclass(frozen=True)
class RunContext:
    """每次连接重新注入的身份和取消信号，由服务端提供。"""

    user_id: str
    run_id: str
    cancelled: Event
