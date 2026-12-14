# Windows 部署

按 [README](../README.md) 安装依赖。PowerShell 中可直接使用虚拟环境的 Python 和 Alembic，避免修改脚本执行策略。

## MySQL

使用专用数据库和账户。以下 SQL 在 MySQL 管理客户端执行，先替换密码值。生产环境可用独立迁移账号执行初次迁移，给运行账号配置业务表的查询和更新权限。

```sql
CREATE DATABASE vision_agent CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'vision_user'@'localhost' IDENTIFIED BY '<随机高强度密码>';
GRANT ALL ON vision_agent.* TO 'vision_user'@'localhost';
```

在 `backend/.env` 设置 `VISION_DATABASE_URL`。密码中的 URI 保留字符需编码。用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成 `VISION_JWT_SECRET`。默认无密钥时使用进程级临时密钥，重启会使旧令牌失效。配置 OpenAI 兼容服务的 `VISION_LLM_API_KEY`、`VISION_LLM_BASE_URL` 和 `VISION_LLM_MODEL`，该模型需要支持工具调用。发送对话时，模型供应商会收到自然语言请求、相关历史、图片元数据和用作证据的文档片段。

### 本机 Navicat 连接

Vision-Agent 和 Lab-Agent 使用本机 MySQL 服务的 3306 端口，各自使用 `vision_agent` 与 `lab_agent` 数据库。打开 Navicat 中已有的本机 MySQL 连接，刷新数据库列表并展开 `vision_agent`。使用项目专用连接时，主机填 `127.0.0.1`，端口填 `3306`，用户名填 `vision_local`，密码取自 `backend/.env` 的数据库连接配置。如果本机 MySQL 服务停止，可在具有服务管理权限的 PowerShell 终端运行 `.\scripts\Start-LocalDatabase.ps1`。

### Windows C++ 运行库

Chroma 的原生索引需要加载足够新的 Microsoft VC++ v14 运行库。本机的 Anaconda Python 会优先加载旧版 DLL，给较大的文档索引写入带来崩溃。当前工作区已通过 `VISION_WINDOWS_MSVC_RUNTIME` 指向应用数据目录内的受信任新版 `msvcp140.dll`，只在 Vision-Agent 进程加载。其他机器可使用系统更新后的运行库，或在仍加载嵌入式旧 DLL 时配置该变量。[Microsoft VC++ 运行库](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)

## 本地模型

- YOLO 设置 `VISION_YOLO_ENABLED=true`、`VISION_YOLO_WEIGHTS`。默认名为 `yolo11n.pt`，可配置预先下载好的可信 Ultralytics 权重绝对路径。Ultralytics 提供 AGPL 和 Enterprise 授权。[YOLO11 官方文档](https://docs.ultralytics.com/models/yolo11/)
- HTMNet 设置 `VISION_DERAIN_ROOT` 为原始工程目录，设置 `VISION_DERAIN_WEIGHTS` 为已确认的 `HTMNet_200H.pth` 路径。适配器严格匹配裸 `state_dict`，使用原工程窗口拼接，无须训练或修改科研代码。支持 `VISION_VISION_DEVICE=cpu`、`auto` 或 `cuda:0` 以及 `VISION_CPU_FALLBACK`。权重与原项目源码仅接受管理员配置的可信文件。
- BGE 设置 `VISION_EMBEDDING_MODEL` 为本地目录或已在 Hugging Face 缓存的 `BAAI/bge-small-zh-v1.5`。默认 `VISION_EMBEDDING_LOCAL_ONLY=true`。首次获取模型可临时开启下载。更换嵌入模型后应重新上传需检索的知识文档。
- pyiqa 的 BRISQUE 首次使用需要 SVM 参数文件。可通过 `VISION_IQA_CACHE_DIR` 或 `TORCH_HOME` 指向已经缓存 `hub/pyiqa/brisque_svm_weights.pth` 的目录。PIQE、PSNR 和 SSIM 由本机计算。

## 服务边界

单进程部署由一个后端进程持有 GPU 模型和工作流检查点连接。MySQL 可独立部署。生产前端可使用 `npm.cmd run build`，托管 `dist` 并把 `/api` 反向代理到 FastAPI。前端需用 HTTPS 或本机地址，确保安全上下文中的浏览器 API 可用。配置代理关闭 SSE 缓冲、为上传设置请求体上限，并把空闲读取超时时间设置在心跳间隔之上。

启动后依次检查 `/health`、`/health/ready` 和 `/docs`。本地图片、PDF、Chroma 和 SQLite 检查点位于 `backend/data`。迁移、业务数据与文件存储需要一起备份。当前版本按单实例设计，横向部署需要独立的共享向量服务、文件存储和适配的共享 LangGraph 检查点方案。
