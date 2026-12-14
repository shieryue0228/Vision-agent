import asyncio
import json
import re
from uuid import uuid4

from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from langgraph.types import Overwrite, interrupt
from pydantic import ValidationError

from app.agents.evaluation import checked_result, classify, merge_replan
from app.agents.planning import (
    INTENT_TOOL, Plan, PlanValidator, explicit_order, get_ready_tasks, resolve_task_args, task_batch,
)
from app.agents.prompts import ANSWER, PLAN, REPLAN
from app.agents.review import apply_reference_decision, input_review, plan_review
from app.agents.state import AgentState, RunContext
from app.core.errors import AppError
from app.tools.vision_tools import active_asset_ids

REFERENCE_POSITION = re.compile(
    r"第([一二三四五六七八1-8])张(?:图[片像]?)?\s*(?:明确)?(?:为|是|用作|作为)"
    r"\s*(?:(?:干净|无雨)的?)?参考(?:图[片像]?)?"
)
ORDINALS = {character: index for index, character in enumerate("一二三四五六七八")}
ORDINALS.update({str(index + 1): index for index in range(8)})
METRIC_NAMES = re.compile(r"\b(?:PSNR|SSIM|BRISQUE|PIQE)\b", re.IGNORECASE | re.ASCII)

def facts(state: AgentState) -> tuple[list[dict], list[dict]]:
    citations = {}
    for step in state["steps"]:
        if step["name"] == "search_knowledge" and step["success"]:
            for item in step["data"]["results"]:
                if item["chunk_id"] not in citations:
                    citations[item["chunk_id"]] = {"citation_index": len(citations) + 1, **item}
    return state["steps"], list(citations.values())


def report_for(state: AgentState) -> dict:
    steps, citations = facts(state)
    return {
        "answer": state["final_answer"], "inputs": state["input_assets"],
        "steps": steps, "citations": citations, "execution_status": state["status"],
        "intent": state["plan"]["intent"], "plan": state["plan"],
        "task_statuses": state["task_statuses"],
        "plan_version": state.get("plan_version", 1),
    }


def load(state: AgentState) -> dict:
    """新任务才初始化。人工恢复从中断节点重新进入图。"""
    reference = state.get("reference_image_id")
    position = REFERENCE_POSITION.search(state["user_input"])
    if not reference and position:
        index = ORDINALS[position[1]]
        if index < len(state["input_assets"]):
            reference = state["input_assets"][index]["image_id"]
    return {
        "messages": Overwrite([]), "steps": [], "task_results": {}, "task_statuses": {},
        "calls": {}, "tool_count": 0, "plan": {}, "final_answer": "",
        "original_plan": {}, "used_task_ids": [], "plan_version": 1, "replan_count": 0,
        "retries": {}, "evaluation": {}, "latest_tasks": [],
        "status": "running", "reference_image_id": reference,
    }


def dialog(state: AgentState) -> list:
    return [*state["history"], HumanMessage(content=state["user_input"])]


def normalize_plan(plan: Plan, state: AgentState) -> Plan:
    """将明确的参考图与点名指标绑定到质量任务。"""
    reference = state.get("reference_image_id")
    metrics = list(dict.fromkeys(name.lower() for name in METRIC_NAMES.findall(state["user_input"])))
    if plan.intent == "knowledge":
        plan.requires_sources = True
    quality_tasks = [task for task in plan.tasks if task.tool_name == "assess_image_quality"]
    for task in quality_tasks:
        if metrics and len(quality_tasks) == 1:
            task.args["metrics"] = metrics
        if reference:
            task.args["reference_image_id"] = reference
            targets = task.args.get("image_ids")
            if isinstance(targets, list):
                task.args["image_ids"] = [key for key in targets if key != reference]
    tasks = {task.task_id: task for task in plan.tasks}
    for parent, key in explicit_order(plan.tasks, state["user_input"]):
        if parent not in tasks[key].depends_on:
            tasks[key].depends_on.append(parent)
    return plan


def build_graph(model, tools: list, wrapper, saver, max_calls: int, *, max_parallel: int = 1,
                max_retries: int = 2, max_replans: int = 1, retry_delay: float = 0.15,
                confirmation_tasks: int = 0, review_inputs: bool = False):
    """Planner 生成完整计划；Executor 构造工具调用，ToolNode 完成实际执行。"""
    validator = PlanValidator(tools, max_calls)
    planner = model.with_structured_output(Plan, method="function_calling")

    async def plan(state: AgentState) -> dict:
        context = {
            "attachments": state["input_assets"], "recent_assets": state["previous_assets"],
            "reference_image_id": state.get("reference_image_id"), "max_tasks": max_calls,
            "tools": validator.descriptions,
        }
        try:
            proposal = await planner.ainvoke([
                SystemMessage(content=PLAN + "\n" + json.dumps(context, ensure_ascii=False)),
                *dialog(state),
            ])
            proposal = normalize_plan(Plan.model_validate(proposal), state)
        except (ValidationError, OutputParserException):
            raise AppError(502, "INVALID_PLAN", "大模型未返回有效任务计划") from None
        needs_image = INTENT_TOOL.get(proposal.intent) not in {None, "search_knowledge"} or any(
            task.tool_name != "search_knowledge" for task in proposal.tasks
        )
        if needs_image and not active_asset_ids(state):
            return {"plan": proposal.model_dump(), "status": "missing_image"}
        definition = proposal.model_dump()
        statuses = {task.task_id: "pending" for task in proposal.tasks}
        data = {"plan": definition, "original_plan": definition,
                "used_task_ids": list(statuses), "task_statuses": statuses}
        try:
            validator.validate(proposal, active_asset_ids(state), state["user_input"])
        except AppError as exc:
            if exc.code == "IMAGE_NOT_IN_CONTEXT":
                raise
            return {**data, "evaluation": {"action": "replan", "code": exc.code, "reason": exc.message,
                                           "invalid_plan": True}}
        await adispatch_custom_event("vision_plan_created", {"plan": definition, "plan_version": 1,
                                                             "task_statuses": statuses})
        return data

    async def executor(state: AgentState, runtime: Runtime[RunContext]) -> dict:
        """只发出已就绪任务；任务结果引用在进入 ToolNode 前即时解析并校验。"""
        if runtime.context.cancelled.is_set():
            raise AppError(409, "RUN_CANCELLED", "执行已取消")
        statuses = dict(state["task_statuses"])
        steps = list(state["steps"])
        results = dict(state["task_results"])
        tasks = state["plan"]["tasks"]
        budget = max_calls - state["tool_count"]
        ready = get_ready_tasks(tasks, statuses)
        calls = {}
        latest = []
        for task in task_batch(ready, min(max_parallel, budget)) if budget > 0 else []:
            task_id, tool_name = task["task_id"], task["tool_name"]
            try:
                args = resolve_task_args(task["args"], results)
                args = validator.validate_args(tool_name, args, active_asset_ids(state))
            except AppError as exc:
                result = {"success": False, "code": exc.code, "message": exc.message}
                statuses[task_id], results[task_id] = "failed", result
                steps.append({"task_id": task_id, "name": tool_name, **result})
                latest.append(task_id)
                await adispatch_custom_event("vision_task_end", {"task_id": task_id, "status": "failed",
                                                                 "error_code": exc.code})
                continue
            call_id = str(uuid4())
            calls[call_id] = {"task_id": task_id, "name": tool_name, "args": args}
            statuses[task_id] = "running"
            await adispatch_custom_event("vision_task_start", {"task_id": task_id, "name": tool_name})
        if (not calls and not latest and not get_ready_tasks(tasks, statuses)) or budget <= 0:
            for key, value in statuses.items():
                if value == "pending":
                    statuses[key] = "blocked"
        update = {"calls": calls, "steps": steps, "task_statuses": statuses, "latest_tasks": latest,
                  "task_results": results, "tool_count": state["tool_count"] + len(calls)}
        if calls:
            update["messages"] = [AIMessage(content="", tool_calls=[
                {"id": call_id, "name": value["name"], "args": value["args"], "type": "tool_call"}
                for call_id, value in calls.items()
            ])]
        return update

    async def collect(state: AgentState) -> dict:
        """通过 tool_call_id 对应批次内的 ToolMessage 与任务，不依赖消息顺序。"""
        calls = state["calls"]
        outputs = {
            message.tool_call_id: message for message in state["messages"]
            if isinstance(message, ToolMessage) and message.tool_call_id in calls
        }
        results, statuses, steps = dict(state["task_results"]), dict(state["task_statuses"]), list(state["steps"])
        latest = list(state["latest_tasks"])
        for call_id, call in calls.items():
            message = outputs.get(call_id)
            key, name = call["task_id"], call["name"]
            result = checked_result(name, call["args"], message.artifact if message else None)
            results[key] = result
            statuses[key] = "succeeded" if result["success"] else "failed"
            latest.append(key)
            steps.append({"task_id": key, "call_id": call_id, "name": name, "args": call["args"],
                          "attempt": 1 + sum(step.get("task_id") == key and bool(step.get("call_id"))
                                             for step in steps), **result})
            await adispatch_custom_event("vision_task_end", {"task_id": key, "status": statuses[key],
                                                             "error_code": result.get("code")})
        return {"task_results": results, "task_statuses": statuses, "steps": steps, "calls": {},
                "latest_tasks": latest}

    async def evaluator(state: AgentState, runtime: Runtime[RunContext]) -> dict:
        """检查最近执行结果，同时保留并行批次中其他尚未处理的错误。"""
        if runtime.context.cancelled.is_set():
            raise AppError(409, "RUN_CANCELLED", "执行已取消")
        statuses = dict(state["task_statuses"])
        ready = get_ready_tasks(state["plan"]["tasks"], statuses)
        budget = max_calls - state["tool_count"]
        decisions = {}
        for task in state["plan"]["tasks"]:
            key = task["task_id"]
            if statuses[key] not in {"failed", "succeeded"}:
                continue
            result = state["task_results"][key]
            action, code = classify(task["tool_name"], result, state["plan"]["requires_sources"])
            if action == "abort":
                raise AppError(409, "RUN_CANCELLED", "执行已取消")
            if action == "retry" and state["retries"].get(key, 0) >= max_retries:
                action = "stop_task"
            if action in {"retry", "replan", "ask_user"} and action not in decisions:
                decisions[action] = {"action": action, "task_id": key, "code": code,
                                     "reason": result.get("message", "检索结果缺少可引用证据")}
        if budget > 0:
            if "retry" in decisions:
                return {"evaluation": decisions["retry"]}
            if ready:
                return {"evaluation": {"action": "executor"}}
            if "ask_user" in decisions:
                decision = decisions["ask_user"]
                if review_inputs:
                    statuses[decision["task_id"]] = "blocked"
                return {"evaluation": decision, "task_statuses": statuses}
            if "replan" in decisions and state["replan_count"] < max_replans:
                return {"evaluation": decisions["replan"]}
        for key, value in statuses.items():
            if value == "pending":
                statuses[key] = "blocked"
        evaluation = dict(decisions.get("ask_user", {}))
        evaluation["action"] = "answer"
        return {"evaluation": evaluation, "task_statuses": statuses}

    async def retry(state: AgentState) -> dict:
        key = state["evaluation"]["task_id"]
        count = state["retries"].get(key, 0) + 1
        await adispatch_custom_event("vision_task_retry", {"task_id": key, "retry": count,
                                                          "error_code": state["evaluation"]["code"]})
        await asyncio.sleep(retry_delay * count)
        return {"retries": {**state["retries"], key: count},
                "task_statuses": {**state["task_statuses"], key: "pending"}}

    async def replanner(state: AgentState) -> dict:
        evaluation = state["evaluation"]
        count = state["replan_count"] + 1
        await adispatch_custom_event("vision_replanning", {"reason": evaluation["reason"],
                                                          "error_code": evaluation["code"]})
        context = {
            "original_plan": state["original_plan"], "current_plan": state["plan"],
            "task_statuses": state["task_statuses"], "task_results": state["task_results"],
            "error": evaluation, "available_tools": validator.descriptions,
            "image_ids": sorted(active_asset_ids(state)), "remaining_budget": max_calls - state["tool_count"],
        }
        try:
            proposal = Plan.model_validate(await planner.ainvoke([
                SystemMessage(content=REPLAN + "\n" + json.dumps(context, ensure_ascii=False)),
                *dialog(state),
            ]))
            combined, statuses = merge_replan(
                state, proposal, validator, active_asset_ids(state), max_calls - state["tool_count"],
            )
        except (ValidationError, OutputParserException, AppError) as exc:
            reason = exc.message if isinstance(exc, AppError) else "模型返回的调整计划无效"
            decision = {**evaluation, "reason": reason,
                        "action": "replan" if count < max_replans else "answer"}
            statuses = {key: "blocked" if value == "pending" else value
                        for key, value in state["task_statuses"].items()}
            return {"evaluation": decision, "replan_count": count, "task_statuses": statuses}
        version = state["plan_version"] + 1
        plan = combined.model_dump()
        await adispatch_custom_event("vision_plan_updated", {
            "plan": plan, "plan_version": version, "task_statuses": statuses,
            "reason": evaluation["reason"],
        })
        return {"plan": plan, "task_statuses": statuses, "replan_count": count,
                "plan_version": version, "used_task_ids": list(dict.fromkeys([*state["used_task_ids"], *statuses])),
                "evaluation": {"action": "executor"}}

    async def answer(state: AgentState) -> dict:
        steps, citations = facts(state)
        if state["status"] == "missing_image":
            return {"final_answer": "请先上传或选取要处理的图片。", "status": "partial"}
        statuses = state["task_statuses"]
        current = {task["task_id"] for task in state["plan"]["tasks"]}
        status = "partial" if any(statuses.get(key) != "succeeded" for key in current) else "succeeded"
        if state["evaluation"].get("action") == "ask_user":
            return {"final_answer": state["evaluation"]["reason"] + "。请补充符合要求的干净参考图。",
                    "status": "partial"}
        if state["evaluation"].get("invalid_plan"):
            return {"final_answer": "无法生成可执行的任务计划。" + state["evaluation"]["reason"], "status": "partial"}
        if state["plan"]["requires_sources"] and not citations:
            message = "没有检索到能支持本次回答的知识库证据。请上传相关资料，或补充论文名称和章节。"
            if steps and any(step["name"] != "search_knowledge" and step["success"] for step in steps):
                message += "已完成的图像处理与指标见结构化结果。"
            return {"final_answer": message, "status": "partial"}
        evidence = json.dumps({
            "inputs": state["input_assets"], "steps": steps, "citations": citations,
            "recent_results": state["prior_results"], "status": status,
            "task_statuses": statuses, "plan": state["plan"],
        }, ensure_ascii=False)
        chunks = []
        async for chunk in model.astream([SystemMessage(content=ANSWER + "\n执行证据\n" + evidence), *dialog(state)]):
            chunks.append(text_content(chunk))
        final = "".join(chunks).strip()
        if not final:
            raise AppError(502, "EMPTY_LLM_RESPONSE", "大模型未生成报告")
        return {"final_answer": final, "status": status}

    def initial_route(state: AgentState) -> str:
        if state["evaluation"].get("invalid_plan"):
            return "replanner" if max_replans else "answer"
        if confirmation_tasks and len(state["task_statuses"]) >= confirmation_tasks:
            return "review_plan"
        return "executor" if state["task_statuses"] else "answer"

    async def review_plan(state: AgentState) -> dict:
        """恢复时 LangGraph 从节点开头重放；interrupt 之前仅构造展示数据。"""
        decision = interrupt(plan_review(state))
        if decision["action"] != "edit":
            return {}
        plan = decision["plan"]
        statuses = {task["task_id"]: "pending" for task in plan["tasks"]}
        version = state["plan_version"] + 1
        await adispatch_custom_event("vision_plan_updated", {
            "plan": plan, "plan_version": version, "task_statuses": statuses,
            "reason": "用户修改并确认计划",
        })
        return {"plan": plan, "task_statuses": statuses, "plan_version": version,
                "used_task_ids": list(dict.fromkeys([*state["used_task_ids"], *statuses]))}

    async def ask_user(state: AgentState) -> dict:
        """工具失败后的中断独立于 ToolNode，恢复时不会重新执行上游去雨。"""
        decision = interrupt(input_review(state))
        changes = apply_reference_decision(state, decision)
        await adispatch_custom_event("vision_plan_updated", {
            "plan": changes["plan"], "plan_version": changes["plan_version"],
            "task_statuses": changes["task_statuses"], "reason": "用户补充了参考图或确认调整质量指标",
        })
        await adispatch_custom_event("vision_inputs", {"assets": changes["input_assets"]})
        return changes

    def next_after_dispatch(state: AgentState) -> str:
        if state["calls"]:
            return "tools"
        return "evaluator" if state["latest_tasks"] else "answer"

    def evaluation_route(state: AgentState) -> str:
        action = state["evaluation"]["action"]
        if action == "ask_user":
            return "ask_user" if review_inputs else "answer"
        return "replanner" if action == "replan" else action

    def after_replan(state: AgentState) -> str:
        if (state["evaluation"]["action"] == "executor" and not state["tool_count"]
                and confirmation_tasks and len(state["plan"]["tasks"]) >= confirmation_tasks):
            return "review_plan"
        return evaluation_route(state)

    graph = StateGraph(AgentState, context_schema=RunContext)
    graph.add_node("load_session", load)
    graph.add_node("plan_task", plan)
    graph.add_node("executor", executor)
    graph.add_node("tools", ToolNode(tools, awrap_tool_call=wrapper, handle_tool_errors=False))
    graph.add_node("collect", collect)
    graph.add_node("evaluator", evaluator)
    graph.add_node("retry", retry)
    graph.add_node("replanner", replanner)
    graph.add_node("review_plan", review_plan)
    graph.add_node("ask_user", ask_user)
    graph.add_node("answer", answer)
    graph.add_edge(START, "load_session")
    graph.add_edge("load_session", "plan_task")
    graph.add_conditional_edges("plan_task", initial_route, ["executor", "answer", "replanner", "review_plan"])
    graph.add_conditional_edges("executor", next_after_dispatch, ["tools", "evaluator", "answer"])
    graph.add_edge("tools", "collect")
    graph.add_edge("collect", "evaluator")
    graph.add_conditional_edges("evaluator", evaluation_route, ["executor", "retry", "replanner", "ask_user", "answer"])
    graph.add_edge("retry", "executor")
    graph.add_conditional_edges("replanner", after_replan, ["executor", "replanner", "answer", "review_plan"])
    graph.add_edge("review_plan", "executor")
    graph.add_edge("ask_user", "executor")
    graph.add_edge("answer", END)
    return graph.compile(checkpointer=saver, name="vision_workflow")


def text_content(message) -> str:
    value = getattr(message, "content", "")
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            part if isinstance(part, str) else part.get("text", "")
            for part in value
            if isinstance(part, str)
            or (isinstance(part, dict) and part.get("type") in {"text", "output_text"})
        )
    return ""
