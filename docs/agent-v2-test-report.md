# Vision-Agent 工作流升级测试报告

测试日期 2026-12-14（北京时间）。环境为 Windows、Python 3.11、RTX 4060 Ti、CUDA 11.8、项目配置的 OpenAI 兼容模型、HTMNet_200H、YOLO11n、BGE small zh v1.5 和 Chroma。应用业务库的 Alembic 已迁移至 0002。自动化与真实接口评测使用独立业务库和检查点目录。测试浏览器使用独立本地服务与测试账号。

## 分阶段测试

| 测试项目 | 总数 | 通过 | 失败 | 跳过 | 断言和测试依赖 |
|---|---:|---:|---:|---:|---|
| 原有后端功能 | 8 | 8 | 0 | 0 | 认证、资源归属、会话锁、参考指标、Chroma 租户隔离；包含真实 CUDA 与真实 PDF/BGE 两项集成测试 |
| 动态规划、参数引用及 DAG | 22 | 22 | 0 | 0 | P01–P18 的功能要求、明确顺序、重复调用、错误依赖；真实 StateGraph 和 ToolNode，Planner 与视觉结果受控 |
| Evaluator、重试与重规划 | 12 | 12 | 0 | 0 | R01–R15 的功能要求，复用成功结果、有限重试、预算不足、缺证据和拒绝无效计划；受控故障注入 |
| 人工确认与恢复、SSE、数据库 | 6 | 6 | 0 | 0 | H01–H18 的主要路径合并验证；真实 FastAPI、SQLAlchemy、SQLite Checkpointer，质量参考指标真实计算，Planner 与去雨函数使用测试替身 |
| 后端合计 | 48 | 48 | 0 | 0 | pytest |
| 前端事件 | 5 | 5 | 0 | 0 | 沿用 3 项 SSE 解析测试，新增暂停终帧和按任务 ID 恢复状态 |
| 生产构建 | 1 | 1 | 0 | 0 | Vite 生成 dist |
| 浏览器人工确认 | 1 | 1 | 0 | 0 | 测试图片 42×54，工作台提交请求、刷新等待状态、确认并查看报告；Planner 使用测试替身 |
| 真实模型原回归 | 20 | 20 | 0 | 0 | 5 条意图、5 条工具、4 条 RAG、3 条组合任务、3 条异常 |
| 真实模型升级场景 | 2 | 2 | 0 | 0 | 两次真实检测与 RAG、补参考图后恢复原 run |

测试开始时的常规后端基线执行了 8 项，其中 6 项通过，GPU 样本和 PDF 未通过环境变量指定，2 项跳过。DAG 阶段含原用例共 27 项通过，Evaluator 阶段 39 项通过，均保留相同的 2 项可选跳过。最终补齐两项样本后运行全部 48 项。

## 真实模型评测口径

沿用 backend/evaluation/cases.jsonl。图片样本为 910×584 的实际雨图。需要引用的用例上传二页受控 PDF，其中一页是质量指标说明，另一页是模型说明。RAG 的 4 个问题包含 3 个页面已知的查询和 1 个无证据查询。后者验证回答明确表示缺少证据，命中率分母使用前三个有答案样本。为了复用旧断言，兼容评测保留新版 DAG 和工具执行，同时关闭人工等待和 LLM 重规划；两个新版真实场景单独使用开放的人工等待流程。

| 指标 | 含义 | 12 月 8 日旧版记录 | 12 月 14 日新版复测 |
|---|---|---:|---:|
| 任务达标率 | 状态、报告、错误码及其他用例断言全部满足的用例 / 全体用例 | 20/20 | 20/20 |
| 工具序列匹配率 | 实际 tool_start 列表与标注列表完全一致的用例 / 具备序列标注的用例 | 17/17 | 17/17 |
| 工具执行成功率 | 实际成功工具数 / 已执行工具数；E02 缺参考图是预期失败 | 20/21 | 20/21 |
| Retrieval Hit@K | 真实引用包含标注页的用例 / 3 条有证据用例，默认 K=5 | 3/3 | 3/3 |
| 平均端到端耗时 | 从发送 HTTP 到读完最后一个 SSE 事件 | 17.151 秒 | 5.861 秒 |

历史并行请求数 3，新版为 2，两次模型服务和机器负载也存在时间差。耗时记录用于复现单次评测，无法据此归因或承诺加速幅度。17 条序列标注覆盖单工具和组合工具，用例共 20 条。

## 真实升级场景与验收范围

使用 Rain200H 的 input/1.png 与 target/1.png 配对样本。五任务流程先暂停确认，随后实际运行原图检测、去雨、派生图检测、PIQE、知识库检索。两次检测分别收到原图和去雨图，报告包含《指标验证说明.pdf》的第 2 页引用。缺参考图场景运行去雨并进入等待，上传干净参考后用原 run ID 恢复，仅重做质量任务，输出两张图的 PSNR 和 SSIM。最终复测的五任务场景耗时 19.076 秒，补参考图场景耗时 14.297 秒。两个值均为脚本立即响应中断时的端到端耗时。单样本结果用于验证任务链路，图片分布和文档规模仍有限。

执行中断、最大重试和循环依赖的分支采用受控 Planner 或错误注入。服务重启后恢复使用真正的持久化 SQLite 和新的应用实例，留在暂停中断的运行被继续执行。权限用独立的账号验证。多进程共享检查点、长时间并发压测和运行中的进程崩溃后重放未验证。

## 排查记录

- 开发初次真实回归为 13/20。新版模型用自由文本输出意图，影响 I01–I05 和缺图判定。恢复 Pydantic 枚举与意图提示后，六条用例达标。
- R02 初次在同一份文档拆成两次查询，真实引用仍命中目标页但工具序列断言失败。提示明确同文档相关子问题合并检索，正式复测匹配。
- 第一次刷新恢复测试发现 GET 等待快照缺少 run_id。持久化载荷与 SSE 都已带标识，浏览器和服务重启后的恢复测试通过。
- Vite 初次构建被沙箱拒绝写入 node_modules/.vite-temp。在授权进程中构建成功。真实大模型调用同样需出站权限。

## 复现命令

从 backend 启动 PowerShell。把两个图片路径变量设为所选雨图及配对参考图，把 PDF 路径设为 DF TransNet 的可读取文本版论文。

```powershell
$env:VISION_TEST_IMAGE = $visionImage
$env:VISION_TEST_PDF = $visionPdf
..\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
..\.venv\Scripts\python.exe -m alembic current

..\.venv\Scripts\python.exe -m evaluation.run --legacy-flow --image $visionImage --output data/agent-v2-eval/final-legacy.json --jobs 2

..\.venv\Scripts\python.exe -m evaluation.agent_v2 --image $visionPairedInput --reference $visionPairedReference --output data/agent-v2-eval/final-acceptance.json

Set-Location ..\frontend
npm.cmd test
npm.cmd run build
```

逐用例结果见本机 backend/data/agent-v2-eval/final-legacy.json 和 final-acceptance.json。历史数据见 [12 月 8 日基线](resume-baseline-2026-12-08.json)。
