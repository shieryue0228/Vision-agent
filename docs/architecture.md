# Vision-Agent 架构

## Phase 0 与技术选型

空工作区使用独立的 `backend`、`frontend` 和 `docs`。相邻 Lab-Agent 的入口为 `backend/app/main.py` 与 `frontend/src/main.js`。其 FastAPI 路由加服务层、SQLAlchemy/PyMySQL 会话工厂、bcrypt 与 JWT、LangGraph StateGraph/ToolNode、 `astream_events`、Fetch 缓冲和 Axios 拦截器提供了复用模式。Vue 3.5、Vite 8、Element Plus 2、Vue Router 5、FastAPI 0.115、SQLAlchemy 2.0 和 LangGraph 1.2 的具体版本见依赖文件。

《15天AI_Agent转型学习与实习求职执行计划》的主线是独立环境、可运行的工具链、真实来源和可复现评测。Vision-Agent 在此基础上采用 MySQL 和完整 Web 工作台。原 Lab-Agent 与科研目录只作读取。

```mermaid
flowchart LR
    Web["Vue 3 / Element Plus"] -->|"Axios JSON / Fetch SSE"| API["FastAPI 路由"]
    API --> Auth["JWT 与资源权限"]
    API --> Service["AgentService"]
    API --> Library["图片与知识库服务"]
    Service --> Graph["LangGraph StateGraph"]
    Service --> MySQL[("MySQL 用户 / 历史 / 运行 / 资源")]
    Library --> MySQL
    Graph --> Checkpoints[("SQLite 工作流检查点")]
    Graph --> LLM["OpenAI 兼容模型"]
    Graph --> Tools["授权 ToolNode"]
    Tools --> GPU["HTMNet / YOLO11"]
    Tools --> Quality["BRISQUE / PIQE / PSNR / SSIM"]
    Tools --> Library
    Library --> Files[("服务端文件存储")]
    Library --> Index[("BGE / Chroma")]
```

## 请求如何执行

```mermaid
flowchart TD
    Start(["START"]) --> Context["读取 MySQL 历史和已授权的附件 ID"]
    Context --> Plan["LLM 输出结构化计划"]
    Plan --> Validate["校验任务、依赖和工具参数"]
    Validate --> Review{"需要确认"}
    Review -->|是| Pause["中断并保存检查点"]
    Pause -->|"确认后 Command.resume"| Schedule
    Review -->|否| Schedule["DAG 选择就绪任务，解析引用"]
    Schedule -->|"有任务"| Tools["ToolNode 真实执行"]
    Schedule -->|"没有待执行任务"| Answer["生成报告"]
    Tools --> Evaluate["根据任务结果决定下一步"]
    Evaluate -->|"继续或有限重试"| Schedule
    Evaluate -->|"重规划剩余任务"| Validate
    Evaluate -->|"补参考图"| Pause
    Evaluate -->|"任务结束"| Answer
    Answer --> Save["持久化消息与报告，发送 done"]
    Save --> End(["END"])
```

Planner 使用业务问题、附件元数据和工具参数 Schema。Executor 从已完成任务的真实输出解析依赖参数，并按同一个 Schema 再验证。用户身份通过工具运行上下文传递，每个工具仍检查图片归属和可见范围。失败任务的依赖分支阻塞，独立分支可以继续。各运行共享 GPU 推理锁，HTMNet 按窗口分批处理。取消标志可阻止已取消推理在当前内核返回后继续保存派生图。

SSE 转发已校验的业务计划、任务和工具状态，以及回答节点的文本流。最终结构化报告与消息在一个 MySQL 事务内保存。每次 run 持有自己的 SQLite thread_id，恢复请求用原 run ID 和当前中断令牌继续。[工作流升级说明](agent-v2-upgrade.md)

## 知识检索

上传后逐页提取可读 PDF 文本，按最多 650 字符和 100 字符重叠分块，保留页码与书签章节。BGE 查询采用中文检索前缀，向量归一化，Chroma 使用余弦距离。Windows 部署使用 Chroma SegmentAPI 和配套 HNSW，以避开本机 Rust 绑定首次写入时复现的进程崩溃。返回分数为 `1 - distance`，只查询当前用户且 SQL 状态已入库的文档。低于阈值的片段被过滤，缺少证据时返回无可引用资料。控制台提供源文件下载。扫描件需要先执行 OCR。
