# API 与流式协议

Swagger 由 FastAPI 在 `GET /docs` 提供。认证端点以外的业务接口要求 `Authorization: Bearer <JWT>`。成功的 JSON 响应形如 `{"success":true,"code":"OK","data":{…}}`。错误 JSON 包含 `success=false`、`code` 和 `message`，HTTP 状态区分认证、资源、输入、并发和依赖失败。

| 方法 | 路径 | 输入/输出 |
|---|---|---|
| POST | /api/auth/register | 用户名、密码，注册信息 |
| POST | /api/auth/login | 用户名、密码，访问令牌与用户信息 |
| GET | /api/auth/me | 当前用户信息 |
| POST | /api/assets/upload | multipart `file`，原图元数据 |
| GET | /api/assets | `limit`、`offset`，可访问图片 |
| GET | /api/assets/{asset_id} | 图片元数据与派生类型 |
| GET | /api/assets/{asset_id}/content | 认证后的图片字节 |
| GET | /api/assets/{asset_id}/related | 父资源及直接派生资源 |
| DELETE | /api/assets/{asset_id} | 删除图片和派生资源 |
| POST | /api/ai/conversations | 可选 `title`，创建会话 |
| GET | /api/ai/conversations | 分页查询会话 |
| GET | /api/ai/conversations/{conversation_id}/messages | 分页历史，当前页内按时间正序 |
| DELETE | /api/ai/conversations/{conversation_id} | 删除会话、消息和执行记录 |
| POST | /api/ai/chat | 消息与图片 ID，返回报告或等待状态 |
| GET | /api/ai/conversations/{conversation_id}/active-run | 查询会话中的当前任务或返回 null |
| GET | /api/ai/runs/{run_id} | 查询任务状态、累计耗时和人工待办 |
| POST | /api/ai/runs/{run_id}/resume | 提交当前中断 ID 和用户决定，返回 SSE |
| POST | /api/ai/runs/{run_id}/cancel | 取消等待人工输入的任务 |
| POST | /api/ai/chat/stream | 同上，返回 SSE |
| POST | /api/knowledge/documents/upload | multipart `file`，解析与入库状态 |
| GET | /api/knowledge/documents | 分页查询文档 |
| GET | /api/knowledge/documents/{document_id} | 状态、页数、分块数与源文件地址 |
| GET | /api/knowledge/documents/{document_id}/content | 认证后的源文件下载 |
| DELETE | /api/knowledge/documents/{document_id} | 删除文档及其向量 |
| GET | /health | 进程存活 |
| GET | /health/ready | 数据库、表结构和已开启模型就绪情况 |

### 对话请求

```json
{
  "message": "先帮我去雨，然后检测车辆。",
  "conversation_id": null,
  "reference_image_id": null,
  "image_ids": ["d6c5c0bb-6af7-46da-b016-e1aaa22559a4"]
}
```

评估 PSNR 或 SSIM 时可在附件中标记干净参考图，也可用自然语言明确指出第几张是参考图。显式 `reference_image_id` 必须在本轮 `image_ids` 中。

每条 SSE 事件采用 `data: JSON\n\n` 编码，带 `conversation_id` 和 `run_id`。连接空闲时服务器可发送注释心跳。

| type | 主要字段 |
|---|---|
| status | message |
| inputs | assets |
| tool_start | name、label |
| tool_end | name、label、success、error_code、duration_ms |
| plan_created / plan_updated | plan、plan_version、task_statuses；更新时带 reason |
| task_start / task_end / task_retry | task_id；按事件附状态、重试次数或错误码 |
| replanning | reason、error_code |
| interrupt | interrupt_id、interrupt_type、status、options、plan、plan_version、task_statuses |
| token | content |
| done | report、duration_ms |
| error | code、message、duration_ms |

`report` 包含 `answer`、`intent`、`execution_status`、`inputs`、`steps` 和 `citations`，新版也包含 `plan`、`plan_version`、`task_statuses`。工具失败以 `steps[].success=false` 保留，部分报告用 `partial`。初始认证或请求失败使用 HTTP 错误，开启流之后发生的运行失败使用 `error` 事件。无参考图时 PSNR 和 SSIM 不产生分数。完全一致的输入与参考图使用字符串 `"inf"` 表示 PSNR 正无穷。

常见错误码包括 `UNAUTHORIZED`、`INVALID_REQUEST`、`NOT_FOUND`、`INVALID_IMAGE_TYPE`、`FILE_TOO_LARGE`、`LLM_NOT_CONFIGURED`、`CONVERSATION_BUSY`、`RUN_TIMEOUT`、`CUDA_OOM` 和 `RETRIEVAL_FAILED`。

## 人工恢复

发送恢复请求时，使用当前等待事件的 interrupt_id 和对应操作。过期、重复或已取消的中断返回 409 同时保留正常报告历史。

```json
{"interrupt_id":"<当前中断 ID>","action":"provide_reference","reference_image_id":"<干净参考图 UUID>"}
```

计划确认可用 approve。修改用 edit 并附 plan。改用无参考指标时显式提交 use_blind_metrics。取消等待任务走 cancel 路由。
interrupt 是一次 SSE 连接的终帧。重新连接 resume 接口后仍使用同一个 run_id。用户重新发送普通 chat 会创建新 run，已有任务等待输入期间返回 RUN_WAITING。
