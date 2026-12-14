# Vision-Agent

Vision-Agent 是一个通过自然语言调用视觉模型与专业知识库的工作台。FastAPI 负责身份、资源和运行记录，LangGraph 管理执行顺序，Python 工具计算真实结果，Vue 同步呈现对话和证据。

- 视觉模型支持 Ultralytics YOLO11 和本地 HTMNet。去雨后检测使用去雨工具返回的实际派生图片 ID。
- 图像质量支持 BRISQUE、PIQE，以及需要对齐参考图的 PSNR、SSIM。
- 知识库使用 PyMuPDF、中文 BGE 和持久化 Chroma，引用保留源文件、页码、章节及匹配片段。
- MySQL 保存用户、资源和会话。LangGraph 使用单实例异步 SQLite 检查点。Agent 的历史输入从业务数据库重建。

## 在 Windows 启动

要求 Python 3.11、Node.js 22.18+ 或 24.12+、MySQL 及 OpenAI 兼容模型服务。推荐在项目根目录使用 PowerShell。

```powershell
if (-not (Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt -r backend/requirements-test.txt
# 本机 RTX 4060 Ti 已验证这组 CUDA 11.8 wheel
.\.venv\Scripts\python.exe -m pip install torch==2.3.0 torchvision==0.18.0 --index-url https://download.pytorch.org/whl/cu118
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-vision.txt
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
```

首次复制后，按 [Windows 部署说明](docs/deployment.md) 创建独立数据库、填写 LLM 和模型配置。如果已存在 `backend/.env`，直接编辑其中的配置。新装环境需要准备本地 BGE 文件和 BRISQUE 的预训练参数。

### 后端终端

```powershell
Set-Location backend
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

### 前端终端

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

访问 [工作台](http://127.0.0.1:5173)，注册账号后上传图片和 PDF。Swagger 在 [后端 /docs](http://127.0.0.1:8000/docs)，依赖状态见 [就绪接口](http://127.0.0.1:8000/health/ready)。

## 测试和文档

- [架构与工作流](docs/architecture.md) 覆盖服务职责、流式消息和两类存储。
- [接口与 SSE 协议](docs/api.md) 覆盖主要端点、响应和错误码。
- [数据库设计](docs/database.md) 描述外键、状态与事务。
- [Windows 部署说明](docs/deployment.md) 提供 MySQL、权重、BGE 及本地服务配置。
- [工作流升级说明](docs/agent-v2-upgrade.md) 包含 DAG、重规划、中断恢复、配置和新接口。
- [源码学习指南](docs/agent-v2-learning-guide.md) 逐步跟踪去雨后检测和补参考图两个案例。
- [升级测试报告](docs/agent-v2-test-report.md) 记录复测结果、真实环境与测试替身的范围。
- [历史测试报告](docs/testing.md) 保留升级前的评测记录。
