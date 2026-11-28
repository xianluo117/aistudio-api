# 按聊天会话分配账号

`generateContent` 和 `streamGenerateContent` 都支持可选请求头 `X-Session-ID`。客户端为每个新聊天生成一个随机 ID（例如 UUID），同一聊天的每一轮都传相同 ID。允许的字符是字母、数字、点、下划线和连字符，长度 1–128；重复或非法请求头返回 HTTP 400。不要用邮箱、密码或其他敏感数据作为会话 ID。

例如在 Windows PowerShell 中发送一轮普通生成请求（如果服务没有启用 API Key，可以移除 `x-goog-api-key`）：

```powershell
$sessionId = [guid]::NewGuid().ToString()
$headers = @{ 'X-Session-ID' = $sessionId; 'x-goog-api-key' = $env:GEMINI_API_KEY }
$body = @{ contents = @(@{ role = 'user'; parts = @(@{text = 'Hello'}) }) }
Invoke-RestMethod -Method Post `
  -Uri 'http://localhost:8080/v1beta/models/gemini-3.7-flash:generateContent' `
  -Headers $headers -ContentType 'application/json' -Body ($body | ConvertTo-Json -Depth 8)
```

- 带此头：从对当前模型可用的账号中，优先复用已有绑定。首次分配按活跃会话数、在途生成请求数、原有调度评分依次比较。
- 不带此头：自动使用服务端兜底，不要求 New API 转发额外请求头。如果收到的普通文本历史（包含上一轮回复）与已成功返回的历史完全匹配且无歧义，就优先复用原账号。首次请求、历史被截断或改写、工具与多模态请求、重复历史有歧义时，按可用账号的在途生成请求数优先分配。顺序请求不保证逐个轮换；这也不是并发硬限制。
- 原账号不可用时为本会话重新选账号，不因该分配修改全局活跃账号。流式请求已经发出内容后不换号续接。
- 同一个 API Key 下相同会话 ID 会共享绑定；没有鉴权的部署应使用难以碰撞的随机 ID，不应将会话 ID 当成鉴权凭据。
- 绑定只在当前服务进程内保存，闲置 30 分钟后过期，最多保留最近使用的 4096 条绑定；服务重启或请求分发到另一个进程时不保留原绑定。若部署多副本，需要给同一会话做负载均衡亲和，或另行实现共享存储。
- 服务进程只保留分配关系和有界的历史哈希索引（最多 4096 条，每条 30 分钟过期），不会为此持久化聊天正文。历史匹配不等于聊天记忆；客户端仍须用 `contents` 发送所需历史消息。如果 New API 在转发时不保留历史，本项目依然可以按在途量分摊，但不能保证同一个聊天一直用同一账号。
