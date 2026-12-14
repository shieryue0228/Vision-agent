# Vision-Agent 工作流升级

原工作流让模型先设置几个流程布尔值，再为每次工具调用生成参数。复杂组合需要扩充条件分支，F01 的第二轮还曾在生成结构化工具调用时失败。新版由 Planner 在任务开始时给出带依赖的任务表，Executor 从验证过的计划创建工具调用。真实推理、检索及归属检查继续由原来的 Python 服务负责。

## 工作流

```mermaid
flowchart TD
    A[读取会话] --> B[Planner 生成任务 DAG]
    B --> C[校验工具、资源、参数与依赖]
    C --> H{需要人工确认}
    H -->|是| I[interrupt 暂停计划]
    I -->|Command resume| D[挑选依赖已完成的任务]
    H -->|否| D
    D --> E[解析引用并构造 AIMessage]
    E --> F[ToolNode 执行]
    F --> G[按 tool_call_id 收集 ToolMessage]
    G --> J[Evaluator 检查结构化结果]
    J -->|还有就绪任务| D
    J -->|检索临时异常| K[有限退避重试]
    K --> D
    J -->|计划可调整| L[Replanner 保留已成功结果]
    C -->|可修正的无效计划| L
    L --> C
    J -->|缺少合格参考图| M[interrupt 等待补充]
    M -->|参考图或明确同意无参考指标| D
    J -->|执行结束| N[最终报告]
```

## 核心文件

| 文件 | 改动 |
|---|---|
| backend/app/agents/planning.py | Pydantic Plan/Task、白名单、引用解析、DAG 校验、就绪筛选与有限批次 |
| backend/app/agents/evaluation.py | 工具结果契约、错误分类、重规划合并和指标约束 |
| backend/app/agents/review.py | 两种中断载荷、用户修改计划校验、参考图尺寸校验和补参 |
| backend/app/agents/graph.py、state.py、prompts.py | 连接节点，保存计划版本、任务状态、真实结果及尝试记录 |
| backend/app/tools/vision_tools.py | 保留现有工具和审计包装，按任务和工具调用 ID 关联日志 |
| backend/app/services/agent_service.py | 统一 SSE、累计执行时间、恢复原检查点、转换业务状态 |
| backend/app/repositories/conversations.py | 原 run 的等待租约、恢复申领、取消和会话锁 |
| backend/app/api/ai.py、schemas/requests.py | 状态查询、恢复和取消接口及入参验证 |
| backend/app/core/config.py、models/entities.py、migrations/versions/0002_agent_run_interrupts.py | 管理新策略和可空持久化字段 |
| frontend/src/views/WorkbenchView.vue、components/TaskPlanPanel.vue | 任务进度、计划确认和编辑、补图以及刷新找回 |
| frontend/src/api、utils/sse.js、utils/runProgress.js | 普通 HTTP 与流式恢复、暂停终态解析和任务状态更新 |
| backend/tests/test_agent_*.py、frontend/test/runProgress.test.js、backend/evaluation/agent_v2.py | 分阶段测试与真实场景验收 |

计划中的工具参数仅包含业务数据。服务端通过 RunContext 注入登录用户和取消事件。相同工具执行两次会有不同的 task_id；同一任务重试保留 task_id，每次请求生成新的 tool_call_id。

版本号从 1 开始。大模型重规划、用户确认修改或补充输入后递增。旧任务可为 succeeded、failed、blocked 或 skipped，steps 保留全部真实尝试。最终报告保留旧字段，同时附上当前计划、版本和任务状态。

## 运行与接口

先在 backend 执行 ..\.venv\Scripts\python.exe -m alembic upgrade head，再按 README 启动 8000 端口后端和 5173 端口前端。此次迁移增加 agent_runs 的 interrupt_id、waiting_payload，以及 tool_execution_logs 的 task_id、tool_call_id。业务表数量、历史消息和资产数据保持原样。

| 方法与路径 | 用途 |
|---|---|
| GET /api/ai/conversations/{conversation_id}/active-run | 刷新后获取当前运行或等待中的任务 |
| GET /api/ai/runs/{run_id} | 查看状态、耗时、错误码和待办 |
| POST /api/ai/runs/{run_id}/resume | 传入 interrupt_id 和恢复动作，返回新的 SSE 连接 |
| POST /api/ai/runs/{run_id}/cancel | 取消等待任务，释放会话槽 |

恢复动作是 approve、edit、provide_reference 或 use_blind_metrics。edit 同时提交完整 plan，provide_reference 同时提交 reference_image_id。重复、过期或错误的中断令牌返回 409。上传非本人图片返回 404。暂停期间非流式 chat 返回 type=interrupt，SSE 将 interrupt 作为本次连接的终帧。停止运行中的流仍使用工作台的停止按钮。

## 配置与范围

| 环境变量 | 默认 | 作用 |
|---|---:|---|
| VISION_MAX_PARALLEL_TASKS | 1 | 就绪批次最大并发；每批最多一项 GPU 工具 |
| VISION_MAX_TASK_RETRIES | 2 | 只读检索临时错误的单任务额外尝试次数 |
| VISION_TASK_RETRY_DELAY | 0.15 | 重试退避基数，单位秒 |
| VISION_MAX_REPLANS | 1 | 单次 run 的重规划次数 |
| VISION_PLAN_CONFIRMATION_TASKS | 4 | 达到该任务数需确认；0 关闭计划确认 |
| VISION_REVIEW_MISSING_REFERENCE | true | 缺少或不匹配参考图时允许暂停补充 |
| VISION_HUMAN_WAIT_SECONDS | 86400 | 人工等待租约，单位秒 |
| VISION_MAX_TOOL_CALLS / VISION_RUN_TIMEOUT | 8 / 180 | 原 run 全部真实调用和执行时间预算，跨恢复累计 |

SQLite 检查点当前适用于单后端实例。进程在等待期间重启后可恢复，运行中断开的请求会按取消或租约过期处理。派生文件写入和 MySQL、SQLite 各自提交，因此运行中崩溃不自动重放推理。相同尺寸只能验证参考图形状，干净程度和像素对齐仍需用户确认。模型重规划仅调整工具和依赖，无法保证模型对任意自然语言和长任务的理解都准确。GPU 服务锁继续负责跨请求互斥。正式模型 API 与样本测试结果见测试报告。[LangGraph 中断文档](https://docs.langchain.com/oss/python/langgraph/interrupts)
