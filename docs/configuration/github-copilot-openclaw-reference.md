# GitHub Copilot Provider：OpenClaw 实现参考与迁移规格

> 目标读者：负责在 TradingAgents-CN 中实现 `github_copilot` provider 的代码代理或开发者。
>
> 参考实现：本机 OpenClaw `2026.7.1-2 (0790d9f)` 的 GitHub Copilot built-in provider。
>
> 本文是实现规格，不包含任何真实 GitHub/Copilot token。不要把 token 写入源码、文档、日志、测试快照或 Git。

## 1. 结论先行

OpenClaw 并不是简单地把 GitHub Copilot 当成一个固定 URL 的普通 OpenAI-compatible provider。

它实现了完整的 provider 生命周期：

1. 获取长期 GitHub OAuth token（通常是 `ghu_...`）。
2. 使用 GitHub token 兑换短期 Copilot API token。
3. 缓存短期 token，并在过期前自动刷新。
4. 从短期 token 的 `proxy-ep` 推导账号对应的 API base URL。
5. 使用 Copilot IDE 风格请求头。
6. 从 `${baseUrl}/models` 动态发现账号真正可用的模型和能力。
7. 按模型家族选择 Responses、Chat Completions 或 Anthropic Messages transport。
8. 针对 streaming、tool calls、reasoning、vision 和 agent follow-up 添加兼容逻辑。

TradingAgents-CN 若要与 OpenClaw 的行为基本一致，不能只把 `ChatOpenAI(base_url="https://api.githubcopilot.com")` 包装成新 provider。

## 2. 当前 TradingAgents-CN 实现中必须先修正的事项

### 2.1 默认模型 ID 错误

当前代码使用 `gpt-5.6`，但实际 Copilot `/models` 返回的 GPT-5.6 模型 ID 是带后缀的，例如：

- `gpt-5.6-sol`
- `gpt-5.6-terra`
- `gpt-5.6-luna`

本机账号在 2026-07-22 的实时查询结果中：

- `gpt-5.6`：不存在
- `gpt-5.6-sol`：存在

如果目标是与本机 OpenClaw 当前默认模型一致，应将 TradingAgents-CN 默认模型设为：

```text
gpt-5.6-sol
```

至少检查并修改这些位置：

- `tradingagents/default_config.py`
- `tradingagents/llm_clients/model_catalog.py`
- `app/services/simple_analysis_service.py`
- `web/components/sidebar.py`
- `docs/configuration/config-guide.md`
- `docs/configuration/llm-config.md`

不要继续让 Copilot provider 的 validator 无条件接受任意模型 ID。动态发现成功时，应使用账号返回的模型列表验证；发现失败时才使用静态 fallback catalog。

### 2.2 不要把所有 Copilot 模型都强制交给 `ChatOpenAI`

OpenClaw 按模型选择 transport：

- GPT 和 o-series：OpenAI Responses API
- Gemini：OpenAI Chat Completions API
- Claude：Anthropic Messages API

因此 `gpt-5.6-sol` 不应默认走 `/chat/completions`。应走 Responses transport，并正确处理 reasoning、tools 和流式事件。

如果第一阶段只准备支持 GPT-5.6，可以先明确限制 provider 仅支持 Responses API 模型，而不是假装所有 Copilot 模型都能通过同一个 `ChatOpenAI` 客户端工作。

## 3. 凭据模型

必须区分两种 token。

### 3.1 GitHub 源 token

通常类似：

```text
ghu_...
```

这是长期 GitHub OAuth credential，用来兑换 Copilot API token。它不是应该频繁写入请求或日志的普通应用 API key。

建议环境变量名称：

```text
COPILOT_GITHUB_TOKEN
```

可以兼容以下读取顺序，与 OpenClaw 保持一致：

1. `COPILOT_GITHUB_TOKEN`
2. `GH_TOKEN`
3. `GITHUB_TOKEN`
4. 为兼容现有 TradingAgents-CN 配置，可最后读取 `GITHUB_COPILOT_API_KEY`，但应在文档中标为 legacy alias。

如果数据库中已有 provider API key，则可以把它解释为 GitHub 源 token，但必须明确字段语义，不能要求用户手动维护短期 Copilot token。

### 3.2 短期 Copilot API token

兑换结果通常包含带分号字段的 token，并带有类似以下信息：

```text
exp=...
iat=...
proxy-ep=proxy.enterprise.githubcopilot.com
sku=...
```

它通常只有约 30 分钟寿命。程序必须：

- 解析服务端返回的过期时间，或解析 token 中的 `exp`；
- 在过期前刷新；
- 不能要求用户每 30 分钟更新 `.env`；
- 不能把它作为长期配置保存到数据库。

## 4. GitHub token → Copilot token 兑换

OpenClaw 默认使用：

```http
GET https://api.github.com/copilot_internal/v2/token
Authorization: token <GITHUB_SOURCE_TOKEN>
Accept: application/json
X-Github-Api-Version: 2025-04-01
Editor-Version: vscode/1.107.0
Editor-Plugin-Version: copilot-chat/0.35.0
User-Agent: GitHubCopilotChat/0.35.0
```

注意：授权 scheme 应按 GitHub 端点实际要求实现和测试。参考实现使用 GitHub token 请求该内部端点，响应中返回短期 Copilot token、过期信息及 API 路由信息。

建议定义独立组件，而不是把逻辑塞进 `OpenAIClient.get_llm()`：

```python
@dataclass
class CopilotToken:
    token: str
    expires_at: datetime
    api_base_url: str

class CopilotTokenManager:
    def get_token(self) -> CopilotToken: ...
    def refresh(self) -> CopilotToken: ...
    def invalidate(self) -> None: ...
```

### 4.1 刷新策略

OpenClaw 只有在以下条件满足时才复用缓存：

- token 存在；
- integration ID 与当前实现匹配，例如 `vscode-chat`；
- 距离过期时间超过 5 分钟。

建议：

```python
REFRESH_SKEW_SECONDS = 5 * 60

usable = expires_at > utcnow() + timedelta(seconds=REFRESH_SKEW_SECONDS)
```

必须使用进程内锁避免多个并发分析任务同时刷新 token：

```python
with refresh_lock:
    # 再检查一次缓存，避免锁等待期间其他线程已完成刷新
    if cached_token_is_usable():
        return cached
    return exchange_and_cache()
```

如果 TradingAgents-CN 可能启动多个 worker，最好同时使用文件锁或 Redis 分布式锁；至少保证每个进程内部不会产生 refresh storm。

### 4.2 401 重试

推理请求收到 401 时：

1. 立即使短期 token 缓存失效；
2. 重新兑换一次；
3. 对原请求最多重放一次；
4. 第二次仍失败则向上抛出清晰错误；
5. 不得无限重试。

对流式请求，只有在尚未向调用方输出任何内容时才能安全重放。已经产生流式输出后不能静默重放，否则可能重复内容或 tool call。

## 5. token 缓存与安全

OpenClaw 的短期 token 缓存位于其 credentials 目录。TradingAgents-CN 可以选择：

- 仅进程内缓存；或
- 进程内缓存 + 本地文件缓存。

如果使用文件缓存，建议放到项目外的用户级配置目录，而不是 Git 仓库，例如：

```text
%APPDATA%/TradingAgents-CN/credentials/github-copilot.token.json
```

缓存内容示例：

```json
{
  "token": "<short-lived-token>",
  "expires_at": "2026-07-22T08:03:23Z",
  "api_base_url": "https://api.enterprise.githubcopilot.com",
  "integration_id": "vscode-chat"
}
```

安全要求：

- 文件必须排除 Git；
- Windows 上删除继承 ACL，仅允许当前用户和 SYSTEM；
- 日志不得打印完整 token、Authorization header 或完整响应对象；
- 异常消息进入前端前必须脱敏；
- 测试只能使用伪造 token；
- 不要将源 token 复制到短期 token 缓存；
- 不要在 URL query string 中传递 token。

建议日志最多显示不可逆 fingerprint，例如 token 的 SHA-256 前 8 位；通常连 fingerprint 都没有必要输出。

## 6. 动态 API base URL

不要假设所有账号都应该固定使用：

```text
https://api.githubcopilot.com
```

OpenClaw 从短期 token 的 `proxy-ep` 推导 API URL。规则可实现为：

```text
proxy.individual.githubcopilot.com
    -> https://api.individual.githubcopilot.com

proxy.business.githubcopilot.com
    -> https://api.business.githubcopilot.com

proxy.enterprise.githubcopilot.com
    -> https://api.enterprise.githubcopilot.com
```

通用规则：

1. 解析短期 token 中的 `proxy-ep`；
2. 校验它是受信任的 `*.githubcopilot.com` 主机；
3. 将开头的 `proxy.` 替换为 `api.`；
4. 使用 `https`；
5. 如果字段缺失，fallback 到：

```text
https://api.individual.githubcopilot.com
```

出于 SSRF 安全考虑，不能无条件信任 token 中的任意 URL。必须执行 hostname allowlist 校验。

本机当前账号是 Enterprise SKU，短期 token 的 `proxy-ep` 为：

```text
proxy.enterprise.githubcopilot.com
```

所以 OpenClaw 实际推导：

```text
https://api.enterprise.githubcopilot.com
```

通用 `https://api.githubcopilot.com` 在本机 `/models` 查询中也能返回 HTTP 200，但动态地址更符合 OpenClaw 行为，并能避免错误地把 Enterprise/Business token 发往 Individual endpoint。

## 7. Copilot IDE 请求头

OpenClaw 2026.7.1-2 使用的基础请求头：

```http
Accept-Encoding: identity
Editor-Version: vscode/1.107.0
Editor-Plugin-Version: copilot-chat/0.35.0
User-Agent: GitHubCopilotChat/0.35.0
Copilot-Integration-Id: vscode-chat
Openai-Organization: github-copilot
```

动态请求头：

```http
x-initiator: user
```

或：

```http
x-initiator: agent
```

当请求是用户发起的新消息时使用 `user`；当请求是 tool result 后的 agent follow-up 时使用 `agent`。

请求包含图片时增加：

```http
Copilot-Vision-Request: true
```

token 兑换请求还应包括：

```http
X-Github-Api-Version: 2025-04-01
```

当前 TradingAgents-CN 的：

```http
Editor-Version: TradingAgents-CN/1.0
```

不等同于 OpenClaw 的 IDE 风格 header。若目标是复刻 OpenClaw 行为，应使用符合 Copilot 预期格式的 VS Code editor/plugin headers。

建议集中构建请求头：

```python
def build_copilot_headers(*, initiator: str, has_images: bool) -> dict[str, str]:
    headers = {
        "Accept-Encoding": "identity",
        "Editor-Version": "vscode/1.107.0",
        "Editor-Plugin-Version": "copilot-chat/0.35.0",
        "User-Agent": "GitHubCopilotChat/0.35.0",
        "Copilot-Integration-Id": "vscode-chat",
        "Openai-Organization": "github-copilot",
        "x-initiator": initiator,
    }
    if has_images:
        headers["Copilot-Vision-Request"] = "true"
    return headers
```

不要让调用方通过 `default_headers` 覆盖 `Authorization` 或其他安全关键 header。若允许自定义 header，应先合并用户 header，再由 provider 覆盖安全关键字段。

## 8. 动态模型发现

认证完成后，请求：

```http
GET ${api_base_url}/models
Authorization: Bearer <SHORT_LIVED_COPILOT_TOKEN>
Accept: application/json
<Copilot IDE headers>
```

模型发现的作用：

- 获得账号真正有权使用的模型；
- 识别模型 capability；
- 获取真实 context window；
- 跟随 Copilot 新模型上线，不需要每次发布新版本；
- 防止把不存在的 `gpt-5.6` 当成合法模型。

建议缓存模型目录 5～15 分钟，并在 token/API base URL 变化时使其失效。

### 8.1 过滤

OpenClaw 会过滤非聊天模型和内部/router ID。TradingAgents-CN 至少应：

- 排除 embeddings 模型，除非单独实现 embedding provider；
- 排除明确标为 internal/router 的 ID；
- 只向 LLM 选择器暴露支持对话的模型；
- 保留原始 model ID，不自行删除 `-sol`、`-terra`、`-luna` 后缀。

### 8.2 fallback catalog

只有在以下场景才使用静态 catalog：

- 没有 GitHub token；
- token 兑换失败；
- `/models` 请求失败；
- 用户显式关闭 discovery；
- 离线环境。

静态 catalog 至少应使用真实 ID，例如：

```python
FALLBACK_COPILOT_MODELS = [
    "gpt-5.6-sol",
    "gpt-4o",
]
```

静态 catalog 会过时，所以 UI 应允许输入动态发现到的新模型，不要只依赖硬编码下拉列表。

## 9. Transport 选择

建议定义 transport resolver：

```python
def resolve_copilot_transport(model_id: str, metadata: dict | None) -> str:
    # 优先使用 /models 返回的 capability/metadata。
    # 无 metadata 时再按模型家族 fallback。
    ...
```

OpenClaw 行为：

| 模型家族 | Transport |
|---|---|
| GPT、o-series | OpenAI Responses |
| Gemini | OpenAI Chat Completions |
| Claude | Anthropic Messages |

### 9.1 GPT / Responses

对于 `gpt-5.6-sol`：

- 使用 `${baseUrl}/responses`；
- 支持 input messages/items；
- 支持 tools 与 tool outputs；
- 支持 reasoning 参数和 reasoning 输出；
- 正确处理 Responses API SSE event；
- 不要假设 Chat Completions 的 `choices[].delta` 格式。

可以使用支持 Responses API 的 OpenAI Python SDK，但必须确认 LangChain 包装层不会把请求重新降级为 `/chat/completions`。

### 9.2 Claude / Anthropic Messages

如果第一阶段不准备实现 Claude transport，应在 UI 和 validator 中明确禁用 Claude Copilot 模型，不要把它们错误地交给 `ChatOpenAI`。

### 9.3 Gemini / Chat Completions

Gemini 可走 OpenAI Chat Completions，但仍应使用 Copilot token、动态 base URL 和 Copilot headers。

## 10. Streaming、tool calls、reasoning 与 vision

### 10.1 Streaming

必须为不同 transport 分别解析事件：

- Responses API event；
- Chat Completions SSE chunk；
- Anthropic Messages event。

必须验证：

- 文本不会重复；
- 结束原因正确；
- usage 能被收集；
- tool call arguments 可跨 chunk 拼接；
- 网络中断时不会把半个 JSON 当成完整 tool call；
- 已输出内容后不自动重放请求。

### 10.2 Tool calls

需要处理：

1. assistant 发出 tool call；
2. TradingAgents 执行工具；
3. tool result 作为 follow-up 发回；
4. follow-up 请求设置：

```http
x-initiator: agent
```

工具调用 ID 必须保持稳定，不能在 provider adapter 中丢失或重写。

### 10.3 Reasoning

不要把 reasoning 内容简单拼进最终文本。应分别保存：

- 用户可见 answer/content；
- reasoning metadata/content；
- token usage。

如果 TradingAgents-CN 当前抽象不支持 reasoning，应安全忽略或记录结构化 metadata，但不能破坏主文本和 tool calls。

### 10.4 Vision

消息中出现 image input 时：

- 检查模型 capability；
- 增加 `Copilot-Vision-Request: true`；
- 使用目标 transport 需要的图片格式；
- 不支持 vision 的模型应在发送前返回明确错误。

## 11. 建议的代码结构

不要继续把所有逻辑堆进 `openai_client.py`。建议增加独立 Copilot provider 模块：

```text
tradingagents/llm_clients/github_copilot/
    __init__.py
    auth.py          # 源 token 解析、token exchange
    token_cache.py   # 过期检查、缓存、锁、401 invalidate
    endpoints.py     # proxy-ep -> api base URL，hostname allowlist
    headers.py       # IDE/dynamic headers
    discovery.py     # /models 动态发现和缓存
    transports.py    # model -> responses/chat/anthropic
    client.py        # 对上层暴露统一 LLM client
    errors.py        # 脱敏异常类型
```

如果项目希望保持较少文件，也至少分成：

```text
tradingagents/llm_clients/copilot_auth.py
tradingagents/llm_clients/copilot_client.py
```

建议的调用关系：

```text
TradingGraph
  -> LLM factory
    -> GitHubCopilotClient
      -> CopilotTokenManager
        -> GitHub token exchange
        -> secure cache
      -> CopilotModelDiscovery
      -> transport resolver
      -> Responses / Chat / Anthropic transport
```

`factory.py` 应给 `github_copilot` 独立分支，而不是继续把它和普通 OpenAI-compatible providers 放进完全相同的路径。

## 12. 配置建议

建议配置：

```python
{
    "llm_provider": "github_copilot",
    "deep_think_llm": "gpt-5.6-sol",
    "quick_think_llm": "gpt-5.6-sol",
    # 通常不需要用户手工配置；留空时由 token 的 proxy-ep 推导。
    "backend_url": None,
    "github_copilot_discovery": True,
}
```

环境变量：

```env
COPILOT_GITHUB_TOKEN=ghu_xxx
```

可选高级配置：

```env
GITHUB_COPILOT_DISCOVERY_ENABLED=true
GITHUB_COPILOT_TOKEN_CACHE_ENABLED=true
```

如果允许 `backend_url` override：

- 仅供测试、自建代理或故障排查；
- 默认应从 token 动态推导；
- UI 应标记为高级配置；
- 对生产 URL执行 HTTPS/hostname 校验；
- 自定义本地代理可显式 opt-in 放宽校验。

## 13. 错误处理与用户提示

定义可区分的错误，不要统一变成“模型调用失败”：

- 缺少 GitHub token；
- GitHub token 无效或已撤销；
- 账号没有 Copilot entitlement；
- token exchange 被拒绝；
- 短期 token 过期；
- Copilot model 不在账号 entitlement 中；
- transport 不支持；
- rate limit / quota exceeded；
- 网络或 DNS 错误；
- 企业策略禁止该模型；
- Copilot API 响应格式异常。

HTTP 建议：

- 401：invalidate + refresh + 最多重试一次；
- 403：不要盲目重试，提示 entitlement/organization policy；
- 404：检查 model ID 或 endpoint；
- 421：通常意味着 token/API host 路由不匹配，重新从 `proxy-ep` 推导；
- 429：读取 `Retry-After`，使用有上限的退避；
- 5xx：有限次数指数退避；
- timeout：有限重试，stream 已输出时不重放。

所有错误都必须先脱敏再写日志或返回前端。

## 14. 测试要求

### 14.1 单元测试

至少覆盖：

1. provider key normalization：`github_copilot`、`github`、`copilot`；
2. 环境变量优先级；
3. GitHub token exchange 请求 header；
4. 正常 token response 解析；
5. 缺失/错误 `exp` 的处理；
6. 5 分钟刷新窗口；
7. 并发刷新只执行一次 exchange；
8. `proxy-ep` 到 API base URL 的转换；
9. 非 GitHub Copilot hostname 被拒绝；
10. 401 后刷新并只重试一次；
11. `/models` 发现与 fallback；
12. `gpt-5.6` 被判定为未知；
13. `gpt-5.6-sol` 被接受；
14. GPT/Claude/Gemini transport 选择；
15. IDE header、`x-initiator`、vision header；
16. token 和 Authorization header 不出现在异常及日志中。

网络测试应使用 `respx`、`responses`、`httpx.MockTransport` 等 mock，不允许单元测试消耗真实 Copilot quota。

### 14.2 集成测试

集成测试通过显式环境变量启用，例如：

```text
RUN_GITHUB_COPILOT_INTEGRATION_TESTS=1
```

默认 CI 不运行真实请求。

至少验证：

1. `/models` 能发现配置模型；
2. Responses 非流式最小请求；
3. Responses 流式请求；
4. 一个简单 tool call round trip；
5. token 人为失效后的自动刷新；
6. 错误模型 ID 给出可理解错误。

不要在测试输出中打印 token。

## 15. 验收标准

实现完成必须同时满足：

- [ ] 默认模型为真实存在的 `gpt-5.6-sol`，不再使用裸 `gpt-5.6`。
- [ ] 用户配置长期 GitHub token，不需要人工维护短期 token。
- [ ] 能从 GitHub token 兑换短期 Copilot token。
- [ ] token 到期前 5 分钟自动刷新。
- [ ] 并发调用不会产生 refresh storm。
- [ ] 从 `proxy-ep` 推导正确且经过 allowlist 校验的 API base URL。
- [ ] 请求包含 OpenClaw 对应的 IDE headers。
- [ ] tool result follow-up 使用 `x-initiator: agent`。
- [ ] vision 请求增加 `Copilot-Vision-Request: true`。
- [ ] `/models` 动态发现账号 entitlement，并有静态 fallback。
- [ ] GPT-5.6 使用 Responses API，不是强制走 Chat Completions。
- [ ] streaming、tool calls 和 reasoning 至少有自动化测试。
- [ ] 401 只触发一次安全刷新/重放。
- [ ] 403、421、429 有明确处理。
- [ ] token 不会进入日志、异常、前端响应或 Git。
- [ ] 原有 OpenAI、DeepSeek、Qwen 等 providers 的回归测试通过。
- [ ] 文档明确区分 GitHub 源 token 与短期 Copilot API token。

## 16. 推荐实施顺序

### Phase 1：先做到可用且可靠

1. 把默认模型改成 `gpt-5.6-sol`。
2. 增加独立 `CopilotTokenManager`。
3. 实现 token exchange、缓存、过期前刷新和 401 单次重试。
4. 实现动态 API base URL。
5. 补齐固定 IDE headers。
6. 为 GPT-5.6 接入 Responses API。
7. 添加上述核心单元测试。

### Phase 2：模型与能力发现

1. 实现 `/models` 动态 discovery。
2. UI 根据 entitlement 展示模型。
3. 从模型 metadata 读取 context/capability。
4. 增加 discovery cache 和 fallback catalog。

### Phase 3：完整 OpenClaw 兼容能力

1. Claude/Anthropic transport。
2. Gemini/Chat Completions transport。
3. `x-initiator` 动态判断。
4. vision header 和多模态格式。
5. 更完整的 streaming、reasoning、usage 与 tool-call 适配。

## 17. OpenClaw 本机参考文件

本机 OpenClaw 安装目录：

```text
C:\Users\azureuser\AppData\Roaming\npm\node_modules\openclaw
```

主要参考文件：

```text
docs/providers/github-copilot.md

dist/provider-auth-RO8h-UjC.js
dist/copilot-dynamic-headers-CF9zPORX.js
dist/models-DAAxCAOz.js
dist/provider-request-config-FsDxTAaE.js
dist/oauth-BcZS_BvC.js

dist/extensions/github-copilot/token.js
dist/extensions/github-copilot/models.js
dist/extensions/github-copilot/register.runtime.js
```

文件名中的 hash 可能随 OpenClaw 升级变化。后续代码代理应优先搜索以下符号，而不是依赖固定 hash 文件名：

```text
resolveCopilotApiToken
deriveCopilotApiBaseUrlFromToken
buildCopilotIdeHeaders
buildCopilotDynamicHeaders
fetchCopilotModelCatalog
resolveCopilotForwardCompatModel
wrapCopilotProviderStream
wrapCopilotAnthropicStream
```

## 18. 不应该照搬的内容

OpenClaw 的实现可以作为协议和生命周期参考，但不要机械复制其打包后的 JavaScript：

- 不要复制 minified/bundled 文件；
- 不要复制 OpenClaw 内部存储结构；
- 不要依赖 OpenClaw 用户目录中的 token cache；
- 不要读取本机 OpenClaw 的认证数据库作为 TradingAgents-CN 正式功能；
- 不要在 TradingAgents-CN 中硬编码本机用户名或路径；
- 不要把当前用户的真实 token 写入测试；
- 应按 TradingAgents-CN 的 Python、LangChain、配置和部署架构重新实现。

OpenClaw 最值得复用的是设计原则：长期源凭证、短期 token、提前刷新、动态 endpoint、动态模型发现、按模型选择 transport，以及严格的凭据安全边界。
