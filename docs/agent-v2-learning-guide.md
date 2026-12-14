# Vision-Agent 源码学习指南

建议按 API、业务执行服务、状态和计划、图节点、工具、前端的顺序阅读。下面的 T 编号、id 和分数是数据结构示例。实际图片 UUID、耗时和指标来自运行结果。

## 1. 先检测原图，去雨后再检测，评估质量并引用文档

用户上传雨图后输入“先检测原图中的车辆，再去雨、检测去雨图、比较 PIQE，并结合知识库解释指标”。

1. api/ai.py 的 stream 接收 ChatRequest。请求体包含 message、conversation_id、image_ids 和可选 reference_image_id。AgentService.start 从信号量申请执行槽。
2. repositories/conversations.py 的 start 验证附件归属，读取历史消息，写入一条 user Message 和 running 的 AgentRun。PreparedRun.graph_input 包含 history、input_assets、previous_assets 和 prior_results。
3. agents/graph.py 的 load 初始化本轮。plan 把同一会话历史、允许访问的图片、工具的 Pydantic 参数 Schema 放进 Planner 请求。模型通过 with_structured_output 返回 Plan。PlanValidator 再检查业务约束。

```json
{
  "intent": "mixed",
  "goal": "比较去雨前后检测和质量，查证指标含义",
  "requires_sources": true,
  "tasks": [
    {"task_id":"T1","tool_name":"detect_objects","description":"检测原图车辆","args":{"image_id":"<原图 UUID>","categories":["vehicle"]},"depends_on":[]},
    {"task_id":"T2","tool_name":"derain_image","description":"去雨","args":{"image_id":"<原图 UUID>"},"depends_on":["T1"]},
    {"task_id":"T3","tool_name":"detect_objects","description":"检测去雨图车辆","args":{"image_id":"\${T2.data.derained_image_id}","categories":["vehicle"]},"depends_on":["T2"]},
    {"task_id":"T4","tool_name":"assess_image_quality","description":"比较实际 PIQE","args":{"image_ids":["<原图 UUID>","\${T2.data.derained_image_id}"],"metrics":["piqe"]},"depends_on":["T2","T3"]},
    {"task_id":"T5","tool_name":"search_knowledge","description":"检索指标出处","args":{"query":"PIQE 无参考质量评价"},"depends_on":[]}
  ]
}
```

4. 四项及以上的计划默认进入 review_plan。interrupt 把已验证的计划交给前端，SQLite 保存当前状态和等待节点。AgentRun 变为 waiting_confirmation 后，SSE 发送 interrupt 并结束。前端确认后发 POST /runs/{run_id}/resume。
5. Executor 根据 task_statuses 挑选就绪任务。T3 的 T2 依赖成功后，resolve_task_args 从 task_results["T2"]["data"]["derained_image_id"] 读取输出图的实际 UUID。Pydantic 再检查解析好的参数。构造的消息等价于下面的对象。

```python
AIMessage(
    content="",
    tool_calls=[{"id": "<每次调用生成的 UUID>", "type": "tool_call",
                 "name": "detect_objects",
                 "args": {"image_id": "<去雨图 UUID>", "categories": ["vehicle"]}}],
)
```

6. ToolNode 根据 name 调用本来就存在的工具。RunContext 提供当前用户，require_assets 限制图片上下文，AssetService 再查数据库验证归属。YOLO 推理后保存检测图，父资源为输入去雨图。ToolMessage.artifact 是工具真实结果。

```python
ToolMessage(
    content="工具返回内容",
    name="detect_objects",
    tool_call_id="<与 AIMessage 对应的 UUID>",
    artifact={
        "success": True,
        "data": {"image_id": "<去雨图 UUID>",
                 "visualized_image_id": "<检测图 UUID>", "detections": [],
                 "asset": {"image_id": "<检测图 UUID>", "parent_asset_id": "<去雨图 UUID>"}},
    },
)
```

7. collect 以 tool_call_id 找到对应 task_id，将结果写入 task_results，把实际尝试追加到 steps。空检测列表是有效结果。Evaluator 检查结果结构及父图，更新调度决策。
8. 若检索抛出 RETRIEVAL_FAILED，Evaluator 调到 retry，记录次数并退避。若引用字段不存在，Replanner 可以改剩余任务的参数，Validator 再验证新图。已经成功的 T1、T2 仍在计划里，状态保持 succeeded。
9. answer 使用真实图像结果和去重后带页码的引用生成报告。SSE 只转发 answer 节点的聊天模型 token。前端 readSSE 拼接数据帧，reduceRunProgress 按 task_id 更新状态。ConversationStore.finish 原子保存助手消息和最终状态。

## 2. 去雨完成后缺参考图，上传后继续原任务

用户发“对图片去雨，并计算去雨前后的 PSNR 和 SSIM”。Planner 提供 T1 去雨与依赖 T1 的 T2 质量评估，T2 的 image_ids 包含原图和去雨图引用。reference_image_id 缺失时，质量服务返回 REFERENCE_REQUIRED。状态可表示为以下结构。

```python
{
    "plan_version": 1,
    "task_statuses": {"T1": "succeeded", "T2": "blocked"},
    "task_results": {
        "T1": {"success": True, "data": {"derained_image_id": "<派生图 UUID>"}},
        "T2": {"success": False, "code": "REFERENCE_REQUIRED", "message": "PSNR 和 SSIM 需要干净的参考图像"},
    },
    "evaluation": {"action": "ask_user", "task_id": "T2", "code": "REFERENCE_REQUIRED"},
}
```

1. ask_user 节点调用 interrupt。服务读到检查点上的中断对象，保存 waiting_input、interrupt_id 和展示快照。信号量释放，active_slot 保留，等待时间单独计算。
2. 页面刷新时，工作台请求 active-run 获得同一个等待状态。用户上传干净参考图后，页面请求恢复。

```json
{"interrupt_id":"<当前中断 ID>","action":"provide_reference","reference_image_id":"<参考图 UUID>"}
```

3. AgentService.resume 校验用户、当前检查点、同辈任务状态和实际参考图的尺寸。数据库用旧状态和令牌作为条件把相同 run 切回 running。竞争请求只有一条可以成功。
4. AgentService._produce 给 LangGraph 传 Command(resume={interrupt_id: decision})，thread_id 仍等于该 run ID。ask_user 从函数开头重走，interrupt 此时返回 decision。节点修改 T2 的参数和状态，把新参考图元数据加入 input_assets，plan_version 增为 2。
5. Executor 取出 T2。T1 已成功，去雨输出仍能按引用读取，load_session 和 Planner 这次没有重走。原 AgentRun 的工具计数和耗时继续累计，最终助手消息只保存一次。
6. 用户若选择 use_blind_metrics，适用指标改为 BRISQUE、PIQE，并通过 plan_updated 展示改动。用户取消则释放会话槽。新聊天请求仍创建新 run 和新检查点线程。

中断节点开始到 interrupt 之间只有载荷构造。恢复时那部分代码会被重放，文件写入或推理应保留在已经完成的独立节点中。[LangGraph 中断文档](https://docs.langchain.com/oss/python/langgraph/interrupts)
