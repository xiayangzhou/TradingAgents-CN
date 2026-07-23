"""Standalone stock-analysis API.

A minimal, self-contained FastAPI service that runs a full multi-agent stock
analysis and returns the resulting reports as JSON. It reuses the same analysis
pipeline as the web UI (``run_stock_analysis``).

Defaults (per request):
* research depth: 5 (comprehensive)
* analyst team: market, news, fundamentals
* provider/model: GitHub Copilot / gpt-5.6-sol

Run:
    python -m uvicorn analysis_api:app --host 0.0.0.0 --port 8010
or:
    python analysis_api.py
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel, Field

# Ensure the project root and .env are loaded before importing the pipeline.
PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env", override=True)

from tradingagents.utils.stock_utils import StockUtils  # noqa: E402
from web.utils.analysis_runner import run_stock_analysis  # noqa: E402

DEFAULT_ANALYSTS: List[str] = ["market", "news", "fundamentals"]
DEFAULT_RESEARCH_DEPTH = 5
DEFAULT_LLM_PROVIDER = "github_copilot"
DEFAULT_LLM_MODEL = "gpt-5.6-sol"

# String report fields to surface from the analysis state.
_REPORT_FIELDS = (
    "market_report",
    "sentiment_report",
    "news_report",
    "fundamentals_report",
    "investment_plan",
    "trader_investment_plan",
    "final_trade_decision",
    "risk_assessment",
)

app = FastAPI(
    title="TradingAgents-CN Stock Analysis API",
    description="Standalone multi-agent stock analysis endpoint (GitHub Copilot / gpt-5.6-sol).",
    version="1.0.0",
)


class AnalyzeRequest(BaseModel):
    symbol: str = Field(..., description="股票代码，例如 MSFT、UAL、600519")
    analysis_date: Optional[str] = Field(
        default=None, description="分析日期 YYYY-MM-DD，默认今天"
    )
    market_type: Optional[str] = Field(
        default=None, description="市场类型：美股/港股/A股，默认自动识别"
    )
    research_depth: int = Field(default=DEFAULT_RESEARCH_DEPTH, ge=1, le=5)
    analysts: List[str] = Field(default_factory=lambda: list(DEFAULT_ANALYSTS))
    llm_provider: str = Field(default=DEFAULT_LLM_PROVIDER)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL)


class AnalyzeResponse(BaseModel):
    success: bool
    symbol: str
    analysis_date: str
    market_type: str
    research_depth: int
    analysts: List[str]
    llm_provider: str
    llm_model: str
    decision: Any = None
    reports: Dict[str, str] = Field(default_factory=dict)
    error: Optional[str] = None
    suggestion: Optional[str] = None
    session_id: Optional[str] = None


def _detect_market_type(symbol: str) -> str:
    """Map a ticker to the Chinese market label used by the pipeline."""
    if StockUtils.is_china_stock(symbol):
        return "A股"
    if StockUtils.is_hk_stock(symbol):
        return "港股"
    return "美股"


def _extract_reports(state: Dict[str, Any]) -> Dict[str, str]:
    """Pull the human-readable string reports out of the analysis state."""
    reports: Dict[str, str] = {}
    if not isinstance(state, dict):
        return reports
    for field in _REPORT_FIELDS:
        value = state.get(field)
        if isinstance(value, str) and value.strip():
            reports[field] = value
    return reports


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


@app.post("/analyze", response_model=AnalyzeResponse)
def analyze(req: AnalyzeRequest) -> AnalyzeResponse:
    analysis_date = req.analysis_date or date.today().strftime("%Y-%m-%d")
    market_type = req.market_type or _detect_market_type(req.symbol)
    analysts = req.analysts or list(DEFAULT_ANALYSTS)

    result = run_stock_analysis(
        stock_symbol=req.symbol,
        analysis_date=analysis_date,
        analysts=analysts,
        research_depth=req.research_depth,
        llm_provider=req.llm_provider,
        llm_model=req.llm_model,
        market_type=market_type,
    )

    decision = result.get("decision")
    # Drop non-serializable content if decision is unexpectedly complex.
    if not isinstance(decision, (dict, str, list, int, float, type(None))):
        decision = str(decision)

    return AnalyzeResponse(
        success=bool(result.get("success")),
        symbol=req.symbol,
        analysis_date=analysis_date,
        market_type=market_type,
        research_depth=req.research_depth,
        analysts=analysts,
        llm_provider=req.llm_provider,
        llm_model=req.llm_model,
        decision=decision,
        reports=_extract_reports(result.get("state") or {}),
        error=result.get("error"),
        suggestion=result.get("suggestion"),
        session_id=result.get("session_id"),
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8010)
