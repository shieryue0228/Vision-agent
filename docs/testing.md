# Vision-Agent 实测报告

验收日期为 2026 年 12 月 7 日。环境为 Windows、Python 3.11.7、RTX 4060 Ti、PyTorch 2.3.0+cu118、MySQL 9.7.4 和项目配置的 OpenAI 兼容服务。完整运行输出见 [逐条 Agent 评测](agent-evaluation.json)。评测使用独立本地测试库、真实推理和真实向量检索。

## 结果

| 指标 | 实测结果 | 计算口径 |
|---|---:|---|
| Tool Selection Accuracy | 17/17，100% | 有预期工具序列的用例中，实际 SSE 工具序列完全匹配的比例 |
| Tool Execution Success Rate | 20/21，95.24% | 成功的工具结束事件除以开始执行的事件。缺失参考图的拒绝计入分母 |
| Retrieval Hit@5 | 3/3，100% | 三条标注来源和页码的正例在前五项中命中。无资料的负例单独验收 |
| Task Completion Rate | 20/20，100% | 所有预期行为均满足，包括应该拒绝或提示的用例 |
| Average Latency | 17.984 秒 | 从请求开始到 SSE 终止或预期 HTTP 错误，评测并行度为 3 |

案例按五条意图、五条工具选择、四条知识检索、三条多工具流程和三条异常划分。视觉输入是一张本地 910×584 雨图。质量指标一致性用例使用同一张图的两个独立上传记录检验 PSNR 和 SSIM 的计算边界。RAG 评测用两页可复现的技术说明检查页码与引用。另在真实 DF TransNet PDF 上执行独立 BGE 测试，解析出 19 页、116 个分块。关闭并重开 Chroma 后，检索返回页码 11、17、19、9、3，最高余弦相似度 0.8718。上述数字描述本次用例与环境。

## 分阶段验收

| 阶段 | 代码与交付物 | 实际验证 |
|---|---|---|
| Phase 0 环境与设计 | [架构与原项目检查](architecture.md) | 读取 Lab-Agent 入口和学习计划，在科研环境核对 HTMNet 输入输出及裸权重。1273 个键严格匹配 |
| Phase 1 初始化 | 配置模块、日志、Python 依赖和 npm 锁文件 | 健康接口、Swagger 和 Vite 构建通过。依赖版本另存 Windows CUDA 锁文件，依赖一致性检查通过 |
| Phase 2 基础设施 | FastAPI API、仓储、认证、图片服务、Alembic 初始版本 | 独立 MySQL 到达迁移版本 0001，Schema 检查通过。测试覆盖认证、损坏图片、跨账号文件访问与删除 |
| Phase 3 视觉推理 | HTMNet、YOLO11 与质量服务 | RTX 4060 Ti 实测保留 910×584 尺寸，去雨约 3.62 秒，YOLO 约 0.27 秒并返回两个框。测试验证检测图片指向去雨输出、小图补边与同图参考指标。HTMNet 另通过 128×128 CPU 推理。Agent 运行了 BRISQUE 和 PIQE |
| Phase 4 文档检索 | PyMuPDF 分块、BGE、Chroma、文档接口 | 真实论文完成持久化重开测试，单元测试覆盖页码、章节、租户过滤、删除和 PDF 校验。Windows 进程使用本地 VC++ 14.51 |
| Phase 5 Agent | LangGraph 状态、ToolNode、工具日志、SQLite 检查点和 MySQL 历史 | 去雨后检测、去雨后读取尺寸、去雨前后质量对比通过。测试验证会话隔离、历史顺序、活动锁及租约恢复 |
| Phase 6 流式交互 | FastAPI SSE、Fetch 缓冲、进度与断连处理 | 三条 Node 测试通过。实际 HTTP 流确认断开后取消落库和会话可重用，非流式对话与历史删除也通过 |
| Phase 7 Web 页面 | 注册登录、工作台、图片和知识库 | Chrome 实测注册、登录、附件与参考图标记、真实去雨检测、恢复会话、查看派生图和完整论文上传。前端生产构建通过 |
| Phase 8 交付 | 测试、20 条评测、README、架构、数据库、API 和部署说明 | 后端 8 条测试及前端 3 条测试通过，20 条端到端用例通过 |

初始评测有四条用例因为重复检索或检测失败。修复后又观察到一次模型遗漏用户已经指明的干净参考图 ID。交付版在服务端约束已完成的工具步骤，并根据附件标记或明确顺序绑定参考图，最终全量复测达到上表结果。现有告警来自依赖弃用和 cuDNN 执行计划回退。应用按单后端进程部署，评测范围为功能与本机集成。

## 复现

后端测试和 Agent 评测在 `backend` 目录下执行。设置 `VISION_TEST_IMAGE` 和 `VISION_TEST_PDF` 可运行两项本地模型集成测试。评测默认使用专用 SQLite 文件，若显式设置 `VISION_EVAL_MYSQL`，则使用 `VISION_DATABASE_URL` 指向的已迁移测试库。真实 Agent 评测会使用配置的大模型服务。

```powershell
..\.venv\Scripts\python.exe -m pytest -q
..\.venv\Scripts\python.exe -m evaluation.run --image <雨图路径> --output evaluation/local/report.json
..\.venv\Scripts\python.exe -m evaluation.live_api
```

前端在 `frontend` 下执行 `npm.cmd test` 和 `npm.cmd run build`。真实浏览器检查脚本为 [verify-browser.mjs](../frontend/scripts/verify-browser.mjs)。运行脚本需要已启动的前后端、Playwright、Chrome 和两个测试输入文件。
