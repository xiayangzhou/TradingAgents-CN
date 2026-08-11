"""
AI 模拟交易追踪 API

提供追踪股票的增删改查、订单历史查看，以及手动触发分析周期（用于测试/立即执行）。
每日 UTC 01:00 的自动周期由调度器触发（见 app/main.py）。
"""

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field
from typing import List, Literal, Optional
import logging

from app.routers.auth_db import get_current_user
from app.core.response import ok
from app.services.ai_trading_service import get_ai_trading_service

router = APIRouter(prefix="/ai-trading", tags=["ai-trading"])
logger = logging.getLogger("webapi")


class AddTrackRequest(BaseModel):
    code: str = Field(..., description="股票代码（支持A股/港股/美股）")
    name: Optional[str] = None
    research_depth: str = Field("快速", description="分析深度：快速/基础/标准/深度/全面")
    quick_model: Optional[str] = None
    deep_model: Optional[str] = None
    position_pct: float = Field(1.0, gt=0, le=1, description="每次买入/卖出使用的资金或持仓比例")
    price_mode: str = Field("close", description="下单价格模式：close(收盘价)/avg(均价)/target(AI目标价)")
    initial_cash: Optional[float] = Field(None, description="初始资金，不传则按市场默认")
    initial_position_qty: Optional[float] = Field(None, description="初始持仓数量，不传则为0")
    initial_position_cost: Optional[float] = Field(None, description="初始持仓成本价，不传则用最近收盘价")
    allow_short: bool = Field(False, description="是否允许 AI 卖空及回补")
    decision_bias: Literal[
        "conservative", "balanced", "active", "bullish", "bearish"
    ] = Field("balanced", description="交易决策倾向")


class StatusRequest(BaseModel):
    status: str = Field(..., description="active 或 paused")


class TradingSettingsRequest(BaseModel):
    allow_short: bool = False
    decision_bias: Literal[
        "conservative", "balanced", "active", "bullish", "bearish"
    ] = "balanced"


class CreateBacktestRequest(BaseModel):
    code: str = Field(..., description="股票代码（支持A股/港股/美股）")
    days: int = Field(30, ge=2, le=365, description="结束日期之前的自然日窗口")
    end_date: Optional[str] = Field(None, description="固定结束日期 YYYY-MM-DD；默认触发当天")
    initial_cash: Optional[float] = Field(None, gt=0, description="初始资金")
    position_pct: float = Field(1.0, gt=0, le=1)
    price_mode: str = Field("close", description="close/avg/target")
    research_depth: str = Field("快速")
    selected_analysts: Optional[List[str]] = None
    allow_short: bool = Field(False, description="是否允许回测卖空及回补")
    decision_bias: Literal[
        "conservative", "balanced", "active", "bullish", "bearish"
    ] = Field("balanced", description="交易决策倾向")


@router.post("/tracks", response_model=dict)
async def add_track(payload: AddTrackRequest, current_user: dict = Depends(get_current_user)):
    """添加一只追踪股票，并初始化独立模拟账户。"""
    svc = get_ai_trading_service()
    try:
        track = await svc.add_track(
            current_user["id"],
            payload.code,
            name=payload.name,
            research_depth=payload.research_depth,
            quick_model=payload.quick_model,
            deep_model=payload.deep_model,
            position_pct=payload.position_pct,
            price_mode=payload.price_mode,
            initial_cash=payload.initial_cash,
            initial_position_qty=payload.initial_position_qty,
            initial_position_cost=payload.initial_position_cost,
            allow_short=payload.allow_short,
            decision_bias=payload.decision_bias,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ok({"track": track})


@router.get("/tracks", response_model=dict)
async def list_tracks(current_user: dict = Depends(get_current_user)):
    svc = get_ai_trading_service()
    items = await svc.list_tracks(current_user["id"])
    return ok({"items": items})


@router.get("/tracks/{track_id}", response_model=dict)
async def get_track(track_id: str, current_user: dict = Depends(get_current_user)):
    svc = get_ai_trading_service()
    detail = await svc.get_track(current_user["id"], track_id)
    if not detail:
        raise HTTPException(status_code=404, detail="追踪不存在")
    return ok({"track": detail})


@router.put("/tracks/{track_id}/status", response_model=dict)
async def set_track_status(track_id: str, payload: StatusRequest,
                           current_user: dict = Depends(get_current_user)):
    svc = get_ai_trading_service()
    try:
        okk = await svc.set_status(current_user["id"], track_id, payload.status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not okk:
        raise HTTPException(status_code=404, detail="追踪不存在")
    return ok({"track_id": track_id, "status": payload.status})


@router.put("/tracks/{track_id}/settings", response_model=dict)
async def set_track_settings(
    track_id: str,
    payload: TradingSettingsRequest,
    current_user: dict = Depends(get_current_user),
):
    updated = await get_ai_trading_service().set_trading_settings(
        current_user["id"],
        track_id,
        allow_short=payload.allow_short,
        decision_bias=payload.decision_bias,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="追踪不存在")
    return ok({
        "track_id": track_id,
        "allow_short": payload.allow_short,
        "decision_bias": payload.decision_bias,
    })


@router.delete("/tracks/{track_id}", response_model=dict)
async def delete_track(track_id: str, current_user: dict = Depends(get_current_user)):
    svc = get_ai_trading_service()
    okk = await svc.delete_track(current_user["id"], track_id)
    if not okk:
        raise HTTPException(status_code=404, detail="追踪不存在")
    return ok({"deleted": True})


@router.post("/tracks/{track_id}/run", response_model=dict)
async def run_track_now(track_id: str, background_tasks: BackgroundTasks,
                        current_user: dict = Depends(get_current_user)):
    """手动立即执行一次该追踪的周期（后台运行，因分析耗时数分钟）。"""
    svc = get_ai_trading_service()
    detail = await svc.get_track(current_user["id"], track_id)
    if not detail:
        raise HTTPException(status_code=404, detail="追踪不存在")

    async def _run():
        try:
            await svc.run_track_cycle(track_id)
        except Exception as e:  # noqa: BLE001
            logger.error(f"🤖 [AI追踪] 手动周期失败 {track_id}: {e}", exc_info=True)

    background_tasks.add_task(_run)
    return ok({"message": "已在后台开始执行分析周期，请稍后刷新查看结果"})


@router.post("/backtests", response_model=dict)
async def create_backtest(
    payload: CreateBacktestRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
):
    """创建一次性回测；结束日期在触发时固化，任务跨天也不会继续扩展。"""
    svc = get_ai_trading_service()
    try:
        task = await svc.create_backtest(
            current_user["id"],
            payload.code,
            days=payload.days,
            end_date=payload.end_date,
            initial_cash=payload.initial_cash,
            position_pct=payload.position_pct,
            price_mode=payload.price_mode,
            research_depth=payload.research_depth,
            selected_analysts=payload.selected_analysts,
            allow_short=payload.allow_short,
            decision_bias=payload.decision_bias,
        )
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))

    async def _run():
        try:
            await svc.run_backtest(
                current_user["id"],
                task["code"],
                days=task["days"],
                end_date=task["end_date"],
                backtest_id=task["backtest_id"],
                initial_cash=task["initial_cash"],
                position_pct=task["position_pct"],
                price_mode=task["price_mode"],
                research_depth=task["research_depth"],
                selected_analysts=task.get("selected_analysts"),
                allow_short=task.get("allow_short", False),
                decision_bias=task.get("decision_bias", "balanced"),
            )
        except Exception as e:  # noqa: BLE001
            await svc.mark_backtest_failed(task["backtest_id"], str(e))
            logger.error(
                f"🧪 [回测] 任务失败 {task['backtest_id']}: {e}",
                exc_info=True,
            )

    background_tasks.add_task(_run)
    return ok({"backtest": task, "message": "回测已在后台开始执行"})


@router.get("/backtests", response_model=dict)
async def list_backtests(current_user: dict = Depends(get_current_user)):
    items = await get_ai_trading_service().list_backtests(current_user["id"])
    return ok({"items": items})


@router.get("/backtests/{backtest_id}", response_model=dict)
async def get_backtest(backtest_id: str, current_user: dict = Depends(get_current_user)):
    detail = await get_ai_trading_service().get_backtest(
        current_user["id"], backtest_id
    )
    if not detail:
        raise HTTPException(status_code=404, detail="回测不存在")
    return ok({"backtest": detail})
