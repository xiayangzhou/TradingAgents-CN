# 股票分析 API 使用指南

独立的多智能体股票分析 HTTP 服务，封装于 [analysis_api.py](../../analysis_api.py)。一次调用即可运行完整的多智能体分析流程，并返回各分析师报告与最终决策（JSON）。

---

## 1. 概述

- **默认研究深度**：5 级（全面分析）
- **默认分析师团队**：市场分析师、新闻分析师、基本面分析师（`market`、`news`、`fundamentals`）
- **默认模型**：GitHub Copilot / `gpt-5.6-sol`
- **市场类型**：根据股票代码自动识别（美股 / 港股 / A股）

> 底层复用与 Web UI 相同的分析管线（`run_stock_analysis`），因此结果一致。

---

## 2. 前置条件

1. 已激活项目虚拟环境，且安装了依赖（`fastapi`、`uvicorn` 等）。
2. 项目根目录的 `.env` 中已配置：
   - `COPILOT_GITHUB_TOKEN`（GitHub 账号 token，用于兑换 Copilot API token）
   - `FINNHUB_API_KEY`（金融数据）

---

## 3. 启动服务

```powershell
# 方式一：uvicorn
python -m uvicorn analysis_api:app --host 127.0.0.1 --port 8010

# 方式二：直接运行
python analysis_api.py
```

启动后可访问：

- 健康检查：`GET http://127.0.0.1:8010/health`
- 交互式文档（Swagger UI）：`http://127.0.0.1:8010/docs`

---

## 4. 接口说明

### 4.1 `GET /health`

健康检查。

**响应**

```json
{ "status": "ok" }
```

### 4.2 `POST /analyze`

运行股票分析。

**请求体字段**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `symbol` | string | ✅ | — | 股票代码，如 `MSFT`、`UAL`、`600519` |
| `analysis_date` | string | ❌ | 今天 | 分析日期 `YYYY-MM-DD` |
| `market_type` | string | ❌ | 自动识别 | `美股` / `港股` / `A股` |
| `research_depth` | int | ❌ | `5` | 研究深度 1–5 |
| `analysts` | string[] | ❌ | `["market","news","fundamentals"]` | 分析师团队 |
| `llm_provider` | string | ❌ | `github_copilot` | LLM 提供商 |
| `llm_model` | string | ❌ | `gpt-5.6-sol` | 模型名 |

**响应体字段**

| 字段 | 类型 | 说明 |
|---|---|---|
| `success` | bool | 是否成功 |
| `symbol` / `analysis_date` / `market_type` | — | 回显本次分析上下文 |
| `research_depth` / `analysts` / `llm_provider` / `llm_model` | — | 回显配置 |
| `decision` | object | 最终决策：`action`、`target_price`、`confidence`、`risk_score`、`reasoning`、`model_info` |
| `reports` | object | 各报告文本，键可能包含 `market_report`、`fundamentals_report`、`news_report`、`investment_plan`、`trader_investment_plan`、`final_trade_decision`、`risk_assessment` |
| `error` / `suggestion` | string | 失败时的错误信息与建议 |
| `session_id` | string | 本次分析会话 ID |

---

## 5. 调用示例

### 5.1 最小请求（全部用默认）

PowerShell：

```powershell
$body = @{ symbol = "MSFT" } | ConvertTo-Json
Invoke-RestMethod -Uri "http://127.0.0.1:8010/analyze" `
  -Method Post -Body $body -ContentType "application/json" -TimeoutSec 1800
```

curl：

```bash
curl -X POST http://127.0.0.1:8010/analyze \
  -H "Content-Type: application/json" \
  -d '{"symbol":"MSFT"}'
```

### 5.2 自定义参数（快速分析 A 股）

```bash
curl -X POST http://127.0.0.1:8010/analyze \
  -H "Content-Type: application/json" \
  -d '{"symbol":"600519","research_depth":1,"analysts":["market","fundamentals"]}'
```

### 5.3 响应示例（节选）

```json
{
  "success": true,
  "symbol": "MSFT",
  "market_type": "美股",
  "research_depth": 5,
  "analysts": ["market", "news", "fundamentals"],
  "llm_provider": "github_copilot",
  "llm_model": "gpt-5.6-sol",
  "decision": {
    "action": "买入",
    "target_price": 455.0,
    "confidence": 0.64,
    "risk_score": 0.5,
    "reasoning": "……",
    "model_info": "ChatCopilot:gpt-5.6-sol"
  },
  "reports": {
    "market_report": "……",
    "fundamentals_report": "……",
    "investment_plan": "……",
    "trader_investment_plan": "……",
    "final_trade_decision": "……",
    "risk_assessment": "……"
  },
  "session_id": "analysis_xxxxxxxx_20260723_075400"
}
```

---

## 6. 报告落盘

除接口返回外，分析结果还会保存到本地：

- 分模块报告：`results/<代码>/<日期>/reports/*.md`
- 完整状态：`eval_results/<代码>/TradingAgentsStrategy_logs/full_states_log.json`

---

## 7. 注意事项

- **耗时**：`research_depth=5` 会进行多轮辩论，每次模型调用约 45–65 秒，完整跑一次通常需要十几分钟。客户端请设置较大的超时（示例用 `-TimeoutSec 1800`）。若只做冒烟验证，用 `research_depth=1` 更快。
- **超时与后台运行**：即便客户端超时，服务端分析可能仍在后台继续，可查看 `logs/tradingagents.log` 跟踪进度，或到 `results/` 目录查看落盘报告。
- **MongoDB / ChromaDB 警告**：本地未启用 MongoDB、或未配置 `OPENAI_API_KEY` 时的相关警告属于正常降级（改用本地文件/备用配置），不影响分析结果。
- **仅支持 GitHub Copilot**：当前项目已限定 LLM 提供商为 `github_copilot`，传入其他 provider 会被拒绝。

---

## 8. 研究深度对照

| 深度 | 说明 | 辩论/风险轮次 |
|---|---|---|
| 1 | 快速分析 | 1 / 1 |
| 2 | 基础分析 | 1 / 1 |
| 3 | 标准分析 | 1 / 2 |
| 4 | 深度分析 | 2 / 2 |
| 5 | 全面分析（默认） | 3 / 3 |
