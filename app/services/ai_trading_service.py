"""
AI 模拟交易追踪服务 (AI Simulated Trading Tracker)

功能概述：
- 用户添加一只需要追踪的股票（track）。
- 每天 UTC 01:00（由调度器触发 run_daily_cycle）对每只 active 的股票执行一次分析。
- 将 AI 的分析结论（买入/卖出/持有）转换为一个"下一日生效"的挂单：
    * 交易价格：默认使用"分析当日（最近一个已完成交易日）的收盘价"作为限价
      （可按 track 配置为收盘价 close / 均价 avg / AI 目标价 target）。
    * 交易数量：买入按可用现金比例折算；卖出按持仓比例折算。
- 挂单存在延时：下单后要到"下一交易日"才生效。下一次周期运行时，取下一交易日的
  K 线（high/low）判断限价是否落在当日振幅内：
    * 命中 -> 成交，更新该 track 的独立模拟账户（现金 / 持仓 / 已实现盈亏）。
    * 未命中 -> 挂单失效（expired），根据新一天的数据重新分析并再次下单。

设计约束：
- 每个 track 拥有一个"独立的单币种模拟账户"，与既有 /api/paper 模拟交易系统隔离，
  避免大面积改动既有代码，便于合并。
- 分析复用既有 SimpleAnalysisService（因此会遵循用户在系统里配置/选择的 LLM provider）。
- 集合：ai_trading_tracks（追踪+账户）、ai_trading_orders（挂单/成交历史）。
"""

from __future__ import annotations

import re
import math
import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.database import get_mongo_db

logger = logging.getLogger("webapi")

# 每个市场的初始资金（与既有 paper 模块保持一致）
INITIAL_CASH_BY_MARKET = {
    "CN": 1_000_000.0,   # A股：100万人民币
    "HK": 1_000_000.0,   # 港股：100万港币
    "US": 100_000.0,     # 美股：10万美元
}

MARKET_CURRENCY = {"CN": "CNY", "HK": "HKD", "US": "USD"}
MARKET_TYPE_CN = {"CN": "A股", "HK": "港股", "US": "美股"}
# 交易单位（最小手数）：A股 100 股一手，港股/美股按 1 处理
MARKET_LOT_SIZE = {"CN": 100, "HK": 1, "US": 1}

VALID_PRICE_MODES = ("close", "avg", "target")
VALID_DECISION_BIASES = ("conservative", "balanced", "active", "bullish", "bearish")
DECISION_BIAS_PROMPTS = {
    "conservative": (
        "决策倾向：保守。优先保护本金；证据不充分时可以 HOLD，但有明确趋势时仍应交易。"
    ),
    "balanced": (
        "决策倾向：均衡。平衡机会与风险，基于证据在 BUY、SELL、HOLD 中选择。"
    ),
    "active": (
        "决策倾向：积极。提高交易敏感度；只要方向性证据占优就选择 BUY 或 SELL，"
        "仅在信号真正中性或数据不可用时 HOLD。"
    ),
    "bullish": (
        "决策倾向：偏多。在风险可接受且证据不矛盾时优先 BUY；"
        "只有明显看空证据才 SELL，不得无视实质性下行风险。"
    ),
    "bearish": (
        "决策倾向：偏空。在允许做空且下行证据占优时优先 SELL 开空；"
        "只有明确上行证据才 BUY，不得无视实质性上涨风险。"
    ),
}


def _detect_market_and_code(code: str) -> Tuple[str, str]:
    """检测市场类型并标准化代码（与 app/routers/paper.py 保持一致的规则）。"""
    code = (code or "").strip().upper()
    if code.endswith(".HK"):
        return ("HK", code[:-3].zfill(5))
    if re.match(r"^[A-Z]+$", code):
        return ("US", code)
    if re.match(r"^\d{4,5}$", code):
        return ("HK", code.zfill(5))
    if re.match(r"^\d{6}$", code):
        return ("CN", code)
    return ("CN", code.zfill(6))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_decision_bias(value: Optional[str]) -> str:
    bias = (value or "balanced").strip().lower()
    return bias if bias in VALID_DECISION_BIASES else "balanced"


class AITradingService:
    """AI 模拟交易追踪服务。"""

    def __init__(self):
        self._running = False  # 防止 run_daily_cycle 重入

    def _db(self):
        return get_mongo_db()

    # ------------------------------------------------------------------ #
    # Track 管理
    # ------------------------------------------------------------------ #
    async def add_track(
        self,
        user_id: str,
        code: str,
        *,
        name: Optional[str] = None,
        research_depth: str = "快速",
        quick_model: Optional[str] = None,
        deep_model: Optional[str] = None,
        position_pct: float = 1.0,
        price_mode: str = "close",
        initial_cash: Optional[float] = None,
        initial_position_qty: Optional[float] = None,
        initial_position_cost: Optional[float] = None,
        allow_short: bool = False,
        decision_bias: str = "balanced",
    ) -> Dict[str, Any]:
        """添加一只追踪股票，并初始化其独立模拟账户。"""
        db = self._db()
        market, norm_code = _detect_market_and_code(code)
        currency = MARKET_CURRENCY[market]

        if price_mode not in VALID_PRICE_MODES:
            price_mode = "close"
        try:
            position_pct = float(position_pct)
        except (TypeError, ValueError):
            position_pct = 1.0
        position_pct = min(max(position_pct, 0.01), 1.0)

        # 同一用户同一股票只允许一个 track
        existing = await db["ai_trading_tracks"].find_one(
            {"user_id": user_id, "code": norm_code, "market": market}
        )
        if existing:
            raise ValueError(f"已存在对 {norm_code} ({market}) 的追踪")

        cash0 = float(initial_cash) if initial_cash and initial_cash > 0 else INITIAL_CASH_BY_MARKET[market]
        resolved_name = name or await self._resolve_name(norm_code, market)

        # 初始持仓（可选）：数量按手数取整；成本价缺省用最近收盘价
        init_position = {"quantity": 0, "avg_cost": 0.0}
        try:
            init_qty = float(initial_position_qty) if initial_position_qty else 0.0
        except (TypeError, ValueError):
            init_qty = 0.0
        if init_qty > 0:
            lot = MARKET_LOT_SIZE.get(market, 1)
            init_qty = int(init_qty // lot * lot)
            if init_qty >= lot:
                cost = None
                try:
                    cost = float(initial_position_cost) if initial_position_cost else None
                except (TypeError, ValueError):
                    cost = None
                if not cost or cost <= 0:
                    klines = await self._get_daily_klines(market, norm_code, limit=5)
                    if klines:
                        cost = float(klines[-1].get("close") or 0) or None
                if cost and cost > 0:
                    init_position = {"quantity": init_qty, "avg_cost": round(cost, 6)}
                    logger.info(
                        f"🤖 [AI追踪] 初始持仓 {norm_code}: {init_qty} 股 @ {cost}"
                    )
                else:
                    logger.warning(
                        f"🤖 [AI追踪] 无法确定 {norm_code} 初始成本价，忽略初始持仓"
                    )

        now = _now_iso()
        doc = {
            "track_id": str(uuid.uuid4()),
            "user_id": user_id,
            "code": norm_code,
            "market": market,
            "currency": currency,
            "name": resolved_name,
            "status": "active",
            "research_depth": research_depth or "快速",
            "quick_model": quick_model,
            "deep_model": deep_model,
            "position_pct": position_pct,
            "price_mode": price_mode,
            "allow_short": bool(allow_short),
            "decision_bias": _normalize_decision_bias(decision_bias),
            "initial_cash": cash0,
            "cash": cash0,
            "position": init_position,
            "initial_equity": round(cash0 + init_position["quantity"] * init_position["avg_cost"], 4),
            "realized_pnl": 0.0,
            "last_run_date": None,
            "last_analysis_id": None,
            "last_error": None,
            "created_at": now,
            "updated_at": now,
        }
        await db["ai_trading_tracks"].insert_one(doc)
        logger.info(f"🤖 [AI追踪] 新增追踪: {norm_code} ({market}) user={user_id}")
        return self._clean(doc)

    async def list_tracks(self, user_id: str) -> List[Dict[str, Any]]:
        db = self._db()
        items = await db["ai_trading_tracks"].find({"user_id": user_id}).sort("created_at", -1).to_list(None)
        result = []
        for t in items:
            enriched = self._clean(t)
            enriched["equity"] = await self._compute_equity(t)
            result.append(enriched)
        return result

    async def get_track(self, user_id: str, track_id: str) -> Optional[Dict[str, Any]]:
        db = self._db()
        t = await db["ai_trading_tracks"].find_one({"user_id": user_id, "track_id": track_id})
        if not t:
            return None
        detail = self._clean(t)
        detail["equity"] = await self._compute_equity(t)
        orders = await db["ai_trading_orders"].find(
            {"track_id": track_id}
        ).sort("created_at", -1).limit(100).to_list(None)
        detail["orders"] = [self._clean(o) for o in orders]
        return detail

    async def set_status(self, user_id: str, track_id: str, status: str) -> bool:
        if status not in ("active", "paused"):
            raise ValueError("status 必须是 active 或 paused")
        db = self._db()
        res = await db["ai_trading_tracks"].update_one(
            {"user_id": user_id, "track_id": track_id},
            {"$set": {"status": status, "updated_at": _now_iso()}},
        )
        return res.matched_count > 0

    async def set_trading_settings(
        self,
        user_id: str,
        track_id: str,
        *,
        allow_short: bool,
        decision_bias: str,
    ) -> bool:
        res = await self._db()["ai_trading_tracks"].update_one(
            {"user_id": user_id, "track_id": track_id},
            {"$set": {
                "allow_short": bool(allow_short),
                "decision_bias": _normalize_decision_bias(decision_bias),
                "updated_at": _now_iso(),
            }},
        )
        return res.matched_count > 0

    async def delete_track(self, user_id: str, track_id: str) -> bool:
        db = self._db()
        res = await db["ai_trading_tracks"].delete_one({"user_id": user_id, "track_id": track_id})
        await db["ai_trading_orders"].delete_many({"track_id": track_id})
        return res.deleted_count > 0

    # ------------------------------------------------------------------ #
    # 每日周期
    # ------------------------------------------------------------------ #
    async def run_daily_cycle(self) -> Dict[str, Any]:
        """调度器入口：对所有 active 的 track 依次执行一个周期。"""
        if self._running:
            logger.warning("🤖 [AI追踪] 上一轮周期尚未结束，跳过本次触发")
            return {"skipped": True, "reason": "already_running"}
        self._running = True
        summary = {"processed": 0, "errors": 0, "details": []}
        try:
            db = self._db()
            tracks = await db["ai_trading_tracks"].find({"status": "active"}).to_list(None)
            logger.info(f"🤖 [AI追踪] 每日周期开始，共 {len(tracks)} 只 active 追踪")
            for t in tracks:
                try:
                    res = await self.run_track_cycle(t["track_id"])
                    summary["processed"] += 1
                    summary["details"].append({"track_id": t["track_id"], "code": t.get("code"), **res})
                except Exception as e:  # noqa: BLE001
                    summary["errors"] += 1
                    logger.error(f"🤖 [AI追踪] track {t.get('code')} 周期失败: {e}", exc_info=True)
                    summary["details"].append({"track_id": t["track_id"], "code": t.get("code"), "error": str(e)})
            logger.info(f"🤖 [AI追踪] 每日周期结束: {summary['processed']} 成功 / {summary['errors']} 失败")
        finally:
            self._running = False
        return summary

    async def run_track_cycle(self, track_id: str) -> Dict[str, Any]:
        """
        单只股票的一个完整周期：
          1) 结算上一次的挂单（用下一交易日 high/low 判断是否成交）。
          2) 若无未决挂单可结算冲突，则运行分析并根据结论下新的挂单。
        """
        db = self._db()
        track = await db["ai_trading_tracks"].find_one({"track_id": track_id})
        if not track:
            raise ValueError(f"track 不存在: {track_id}")

        market = track["market"]
        code = track["code"]
        steps: Dict[str, Any] = {"code": code, "market": market}

        # 1) 结算未决挂单
        pending = await db["ai_trading_orders"].find_one({"track_id": track_id, "status": "pending"})
        if pending:
            settle_res = await self._settle_order(track, pending)
            steps["settlement"] = settle_res
            if settle_res.get("status") == "pending":
                # 下一交易日尚未产生（周末/节假日），本轮不再下单，等待结算
                steps["decision"] = {"skipped": True, "reason": "waiting_for_settlement"}
                return steps
            # 重新载入 track（账户已被结算更新）
            track = await db["ai_trading_tracks"].find_one({"track_id": track_id})

        # 2) 运行分析 -> 决策 -> 下单
        decision_res = await self._decide_and_place(track)
        steps["decision"] = decision_res
        return steps

    # ------------------------------------------------------------------ #
    # 回测（backtest）：用历史每日 K 线驱动"逐日分析→下单→次日结算"
    # ------------------------------------------------------------------ #
    async def create_backtest(
        self,
        user_id: str,
        code: str,
        *,
        days: int = 30,
        end_date: Optional[str] = None,
        initial_cash: Optional[float] = None,
        price_mode: str = "close",
        position_pct: float = 1.0,
        research_depth: str = "快速",
        selected_analysts: Optional[List[str]] = None,
        allow_short: bool = False,
        decision_bias: str = "balanced",
    ) -> Dict[str, Any]:
        """创建一次性回测任务，并固化其结束日期。"""
        today = datetime.now(timezone.utc).date()
        try:
            fixed_end = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else today
        except ValueError as exc:
            raise ValueError("结束日期格式必须为 YYYY-MM-DD") from exc
        if fixed_end > today:
            raise ValueError("结束日期不能晚于触发当天")

        days = min(max(int(days), 2), 365)
        market, norm_code = _detect_market_and_code(code)
        if not norm_code:
            raise ValueError("股票代码不能为空")
        backtest_id = str(uuid.uuid4())
        doc = {
            "backtest_id": backtest_id,
            "user_id": user_id,
            "code": norm_code,
            "market": market,
            "currency": MARKET_CURRENCY[market],
            "days": days,
            "end_date": fixed_end.isoformat(),
            "initial_cash": (
                float(initial_cash)
                if initial_cash and initial_cash > 0
                else INITIAL_CASH_BY_MARKET[market]
            ),
            "price_mode": price_mode if price_mode in VALID_PRICE_MODES else "close",
            "position_pct": min(max(float(position_pct), 0.01), 1.0),
            "research_depth": research_depth,
            "selected_analysts": selected_analysts,
            "allow_short": bool(allow_short),
            "decision_bias": _normalize_decision_bias(decision_bias),
            "status": "queued",
            "progress": 0,
            "total_days": 0,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        await self._db()["ai_backtests"].insert_one(dict(doc))
        return self._clean(doc)

    async def list_backtests(self, user_id: str) -> List[Dict[str, Any]]:
        """列出当前用户的回测任务及汇总结果。"""
        docs = await self._db()["ai_backtests"].find(
            {"user_id": user_id}
        ).sort("created_at", -1).limit(100).to_list(None)
        return [self._clean(doc) for doc in docs]

    async def get_backtest(self, user_id: str, backtest_id: str) -> Optional[Dict[str, Any]]:
        """读取回测汇总及逐日步骤。"""
        db = self._db()
        doc = await db["ai_backtests"].find_one(
            {"user_id": user_id, "backtest_id": backtest_id}
        )
        if not doc:
            return None
        steps = await db["ai_backtest_steps"].find(
            {"backtest_id": backtest_id}
        ).sort("seq", 1).to_list(None)
        detail = self._clean(doc)
        detail["steps"] = [self._clean(step) for step in steps]
        return detail

    async def mark_backtest_failed(self, backtest_id: str, error: str) -> None:
        await self._db()["ai_backtests"].update_one(
            {"backtest_id": backtest_id},
            {"$set": {
                "status": "failed",
                "error": error,
                "updated_at": _now_iso(),
            }},
        )

    async def run_backtest(
        self,
        user_id: str,
        code: str,
        *,
        days: int = 30,
        end_date: Optional[str] = None,
        backtest_id: Optional[str] = None,
        initial_cash: Optional[float] = None,
        price_mode: str = "close",
        position_pct: float = 1.0,
        research_depth: str = "快速",
        selected_analysts: Optional[List[str]] = None,
        allow_short: bool = False,
        decision_bias: str = "balanced",
        log_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        对某只股票做一次历史回测（仅用于功能验证）：
          - 从 days 天前开始，逐个"历史交易日 D"运行一次 as-of D 的分析；
          - 按 D 收盘价（或均价/目标价）生成限价单；
          - 用 D 的下一交易日 high/low 判断是否成交，命中则更新独立模拟账户；
          - 直到最后一个有"次日"可结算的交易日。
        结果持久化到 ai_backtests（汇总）与 ai_backtest_steps（逐日）。
        注意：分析对行情/指标按 analysis_date 限制到当日，但新闻/社媒工具可能仍取实时数据，
        存在一定 look-ahead；本回测目的为功能检测。
        """
        import json as _json

        db = self._db()
        market, norm_code = _detect_market_and_code(code)
        currency = MARKET_CURRENCY[market]
        lot = MARKET_LOT_SIZE.get(market, 1)
        if price_mode not in VALID_PRICE_MODES:
            price_mode = "close"
        cash0 = float(initial_cash) if initial_cash and initial_cash > 0 else INITIAL_CASH_BY_MARKET[market]
        decision_bias = _normalize_decision_bias(decision_bias)

        def _log(msg: str):
            line = f"{datetime.now(timezone.utc).isoformat()} | {msg}"
            logger.info(f"🧪 [回测] {line}")
            if log_path:
                try:
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except Exception:  # noqa: BLE001
                    pass

        # 取足够长的历史日线（days 窗口 + 缓冲）
        klines = await self._get_daily_klines(market, norm_code, limit=max(days * 3, 90))
        if not klines:
            raise RuntimeError(f"无法获取 {norm_code} 的历史K线")

        fixed_end = datetime.strptime(
            end_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "%Y-%m-%d",
        )
        start_cut = (fixed_end - timedelta(days=days)).strftime("%Y-%m-%d")
        end_cut = fixed_end.strftime("%Y-%m-%d")
        eligible = [b for b in klines if b.get("date") and b["date"] <= end_cut]
        window = [b for b in eligible if b["date"] >= start_cut]
        if len(window) < 2:
            # 数据不足时只在固定结束日期之前取最近 days 根，绝不扩展到结束日期之后。
            window = eligible[-max(days, 2):]
        if len(window) < 2:
            raise RuntimeError(f"{norm_code} 在 {end_cut} 前没有足够的历史K线")
        _log(f"回测窗口: {window[0]['date']} ~ {window[-1]['date']}，共 {len(window)} 个交易日")

        backtest_id = backtest_id or str(uuid.uuid4())
        account = {"cash": cash0, "position": {"quantity": 0, "avg_cost": 0.0}, "realized_pnl": 0.0}

        bt_doc = {
            "backtest_id": backtest_id,
            "user_id": user_id,
            "code": norm_code,
            "market": market,
            "currency": currency,
            "initial_cash": cash0,
            "price_mode": price_mode,
            "position_pct": position_pct,
            "research_depth": research_depth,
            "allow_short": bool(allow_short),
            "decision_bias": decision_bias,
            "days": days,
            "end_date": end_cut,
            "window_start": window[0]["date"],
            "window_end": window[-1]["date"],
            "total_days": len(window),
            "status": "running",
            "progress": 0,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        existing = await db["ai_backtests"].find_one({"backtest_id": backtest_id})
        if existing:
            await db["ai_backtests"].update_one(
                {"backtest_id": backtest_id},
                {"$set": bt_doc},
            )
        else:
            await db["ai_backtests"].insert_one(dict(bt_doc))
        _log(f"backtest_id={backtest_id} 初始资金={cash0} {currency}")

        # 伪 track（复用定价/数量/账户逻辑，但不落库到 ai_trading_tracks）
        def _pseudo_track():
            return {
                "track_id": backtest_id,
                "user_id": user_id,
                "code": norm_code,
                "market": market,
                "currency": currency,
                "price_mode": price_mode,
                "position_pct": position_pct,
                "research_depth": research_depth,
                "allow_short": bool(allow_short),
                "decision_bias": decision_bias,
                "initial_cash": cash0,
                "initial_equity": cash0,
                "selected_analysts": selected_analysts,
                "quick_model": None,
                "deep_model": None,
                "cash": account["cash"],
                "position": account["position"],
            }

        def _apply_fill_local(side: str, price: float, qty: int):
            updated = self._calculate_fill(
                cash=float(account["cash"]),
                position=account["position"],
                realized_pnl=float(account["realized_pnl"]),
                side=side,
                fill_price=price,
                quantity=qty,
            )
            account.update({
                "cash": updated["cash"],
                "position": updated["position"],
                "realized_pnl": updated["realized_pnl"],
            })
            return updated["realized_pnl_delta"]

        summary = {"filled": 0, "expired": 0, "no_order": 0, "pending": 0, "errors": 0}

        for i, bar in enumerate(window):
            decision_date = bar["date"]
            next_bar = window[i + 1] if i + 1 < len(window) else None
            step = {
                "backtest_id": backtest_id,
                "seq": i + 1,
                "decision_date": decision_date,
                "next_date": (next_bar or {}).get("date"),
                "created_at": _now_iso(),
            }
            try:
                _log(f"[{i+1}/{len(window)}] 分析 as_of {decision_date} ...")
                analysis = await self._run_analysis(_pseudo_track(), analysis_date=decision_date)
                decision = analysis.get("decision") or {}
                action = self._normalize_action(decision.get("action"))
                confidence = float(decision.get("confidence") or 0.5)
                target_price = decision.get("target_price")
                step.update({
                    "analysis_id": analysis.get("analysis_id"),
                    "action": action,
                    "confidence": confidence,
                    "target_price": target_price,
                    "reasoning": (decision.get("reasoning") or "")[:500],
                })

                order_price = self._resolve_order_price(_pseudo_track(), bar, target_price)
                op_valid = order_price is not None and not (isinstance(order_price, float) and math.isnan(float(order_price)))
                if op_valid:
                    side, qty, note = self._resolve_side_quantity(_pseudo_track(), action, float(order_price))
                else:
                    side, qty, note = None, 0, "无有效价格（行情未就绪）"
                step.update({"order_price": (float(order_price) if op_valid else None), "side": side, "quantity": qty, "note": note})

                if side is None:
                    step["result"] = "no_order"
                    summary["no_order"] += 1
                elif next_bar is None:
                    step["result"] = "pending"  # 最后一天没有次日可结算
                    summary["pending"] += 1
                else:
                    lo = float(next_bar["low"]); hi = float(next_bar["high"])
                    step.update({
                        "fill_bar_date": next_bar["date"],
                        "fill_bar_open": next_bar.get("open"),
                        "fill_bar_low": lo,
                        "fill_bar_high": hi,
                    })
                    fill_price = None
                    if math.isnan(lo) or math.isnan(hi):
                        step["result"] = "pending"  # 次日行情未就绪，无法结算
                        summary["pending"] += 1
                        _log(f"    次日 {next_bar['date']} 行情未就绪，挂起结算")
                    else:
                        fill_price = self._resolve_limit_fill_price(
                            side, float(order_price), next_bar
                        )
                    if not math.isnan(lo) and not math.isnan(hi) and fill_price is not None:
                        fill_qty = self._cap_short_fill_quantity(
                            _pseudo_track(), side, fill_price, int(qty)
                        )
                        if fill_qty > 0:
                            if fill_qty != qty:
                                step["requested_quantity"] = qty
                                step["quantity"] = fill_qty
                                step["note"] = "按基础本金保证金上限部分成交"
                            realized_delta = _apply_fill_local(side, fill_price, fill_qty)
                            step["result"] = "filled"
                            step["fill_price"] = fill_price
                            step["realized_delta"] = realized_delta
                            summary["filled"] += 1
                            _log(
                                f"    成交 {side} {fill_qty} @ {fill_price}（限价 {order_price}，"
                                f"次日 {next_bar['date']} 区间 [{lo},{hi}]）"
                            )
                        else:
                            step["result"] = "no_order"
                            step["note"] = "基础本金保证金上限不足以开立空头"
                            summary["no_order"] += 1
                    elif not math.isnan(lo) and not math.isnan(hi):
                        step["result"] = "expired"
                        summary["expired"] += 1
                        _log(f"    作废 {side} {qty} @ {order_price}（不在次日区间 [{lo},{hi}]）")

                # 记录当日收盘后账户快照（用 next_bar 收盘估值，无则用当日收盘；均无效则回退成本价）
                pos_qty = int(account["position"]["quantity"])
                avg_cost = float(account["position"].get("avg_cost", 0.0) or 0.0)
                mark_price = float("nan")
                for cand in ((next_bar or {}).get("close"), bar.get("close"), avg_cost):
                    try:
                        cval = float(cand)
                    except (TypeError, ValueError):
                        continue
                    if not math.isnan(cval):
                        mark_price = cval
                        break
                if math.isnan(mark_price):
                    mark_price = 0.0
                equity = round(float(account["cash"]) + pos_qty * mark_price, 4)
                step["account"] = {
                    "cash": round(float(account["cash"]), 4),
                    "position_quantity": pos_qty,
                    "avg_cost": account["position"]["avg_cost"],
                    "mark_price": mark_price,
                    "market_value": round(pos_qty * mark_price, 4),
                    "realized_pnl": account["realized_pnl"],
                    "equity": equity,
                    "return_pct": round((equity - cash0) / cash0 * 100, 4) if cash0 > 0 else 0.0,
                }
            except Exception as e:  # noqa: BLE001
                step["result"] = "error"
                step["error"] = str(e)
                summary["errors"] += 1
                _log(f"    [{i+1}] 出错: {e}")

            await db["ai_backtest_steps"].insert_one(dict(step))
            await db["ai_backtests"].update_one(
                {"backtest_id": backtest_id},
                {"$set": {"progress": i + 1, "updated_at": _now_iso(),
                          "last_account": step.get("account")}},
            )

        final_equity = float(cash0)
        last_step_doc = await db["ai_backtest_steps"].find(
            {"backtest_id": backtest_id}
        ).sort("seq", -1).to_list(length=len(window) + 1)
        for s in last_step_doc:
            eq = (s.get("account") or {}).get("equity")
            try:
                eqf = float(eq)
            except (TypeError, ValueError):
                continue
            if not math.isnan(eqf):
                final_equity = eqf
                break
        result = {
            "backtest_id": backtest_id,
            "code": norm_code,
            "market": market,
            "window_start": window[0]["date"],
            "window_end": window[-1]["date"],
            "total_days": len(window),
            "initial_cash": cash0,
            "final_cash": round(float(account["cash"]), 4),
            "final_position": account["position"],
            "realized_pnl": account["realized_pnl"],
            "final_equity": final_equity,
            "total_return_pct": round((final_equity - cash0) / cash0 * 100, 4) if cash0 > 0 else 0.0,
            "summary": summary,
        }
        await db["ai_backtests"].update_one(
            {"backtest_id": backtest_id},
            {"$set": {"status": "completed", "result": result, "updated_at": _now_iso()}},
        )
        _log(f"回测完成: {_json.dumps(result, ensure_ascii=False, default=str)}")
        return result

    # ------------------------------------------------------------------ #
    # 结算逻辑
    # ------------------------------------------------------------------ #
    @staticmethod
    def _resolve_limit_fill_price(
        side: str,
        limit_price: float,
        bar: Dict[str, Any],
    ) -> Optional[float]:
        """Return a directional limit fill, using open price for favorable gaps."""
        try:
            low = float(bar["low"])
            high = float(bar["high"])
            limit_price = float(limit_price)
        except (KeyError, TypeError, ValueError):
            return None
        if any(math.isnan(value) for value in (low, high, limit_price)):
            return None

        try:
            open_price = float(bar.get("open"))
            if math.isnan(open_price):
                open_price = None
        except (TypeError, ValueError):
            open_price = None

        if side == "buy":
            if low > limit_price:
                return None
            return round(
                min(limit_price, open_price)
                if open_price is not None
                else limit_price,
                6,
            )
        if side == "sell":
            if high < limit_price:
                return None
            return round(
                max(limit_price, open_price)
                if open_price is not None
                else limit_price,
                6,
            )
        return None

    async def _settle_order(self, track: Dict[str, Any], order: Dict[str, Any]) -> Dict[str, Any]:
        """用"下一交易日"的 high/low 判断挂单是否成交并更新账户。"""
        db = self._db()
        market = track["market"]
        code = track["code"]
        decision_date = order.get("decision_date")

        try:
            klines = await self._get_daily_klines(market, code, limit=15)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"🤖 [AI追踪] 结算取K线失败 {code}: {e}")
            return {"status": "pending", "reason": f"kline_error: {e}"}

        # 找到第一个日期严格大于 decision_date 的交易日（即"下一交易日"）
        next_bar = None
        for bar in klines:
            if bar.get("date") and decision_date and bar["date"] > decision_date:
                next_bar = bar
                break
        if not next_bar:
            # 下一交易日尚未收盘/尚未产生
            return {"status": "pending", "reason": "no_next_session"}

        low = float(next_bar["low"])
        high = float(next_bar["high"])
        price = float(order["order_price"])
        fill_price = self._resolve_limit_fill_price(order["side"], price, next_bar)
        fill_qty = (
            self._cap_short_fill_quantity(
                track, order["side"], fill_price, int(order["quantity"])
            )
            if fill_price is not None
            else int(order["quantity"])
        )
        margin_blocked = fill_price is not None and fill_qty <= 0
        now = _now_iso()

        if fill_price is None or margin_blocked:
            note = (
                "基础本金保证金上限不足以开立空头"
                if margin_blocked
                else "限价未达到可成交条件，挂单失效"
            )
            await db["ai_trading_orders"].update_one(
                {"_id": order["_id"]},
                {"$set": {
                    "status": "expired",
                    "settled_at": now,
                    "fill_bar_date": next_bar["date"],
                    "fill_bar_open": next_bar.get("open"),
                    "fill_bar_low": low,
                    "fill_bar_high": high,
                    "note": note,
                }},
            )
            logger.info(f"🤖 [AI追踪] {code} 挂单未成交 price={price} 不在 [{low},{high}]")
            return {"status": "expired", "order_price": price, "bar_date": next_bar["date"], "low": low, "high": high}

        # 成交 -> 更新账户
        filled_order = {**order, "quantity": fill_qty}
        acct = await self._apply_fill(track, filled_order, fill_price=fill_price)
        requested_qty = int(order["quantity"])
        await db["ai_trading_orders"].update_one(
            {"_id": order["_id"]},
            {"$set": {
                "status": "filled",
                "settled_at": now,
                "fill_price": fill_price,
                "requested_quantity": requested_qty,
                "quantity": fill_qty,
                "fill_bar_date": next_bar["date"],
                "fill_bar_open": next_bar.get("open"),
                "fill_bar_low": low,
                "fill_bar_high": high,
                "realized_pnl_delta": acct.get("realized_pnl_delta", 0.0),
                "note": "成交",
            }},
        )
        logger.info(
            f"🤖 [AI追踪] {code} 挂单成交 {order['side']} "
            f"qty={fill_qty} @ {fill_price} (limit={price}, requested={requested_qty})"
        )
        return {
            "status": "filled",
            "side": order["side"],
            "quantity": fill_qty,
            "fill_price": fill_price,
            "bar_date": next_bar["date"],
            **acct,
        }

    async def _apply_fill(self, track: Dict[str, Any], order: Dict[str, Any], fill_price: float) -> Dict[str, Any]:
        """把一笔成交应用到 track 的独立账户上（现金/持仓/已实现盈亏）。"""
        db = self._db()
        updated = self._calculate_fill(
            cash=float(track.get("cash", 0.0)),
            position=track.get("position", {}) or {},
            realized_pnl=float(track.get("realized_pnl", 0.0)),
            side=order["side"],
            fill_price=fill_price,
            quantity=int(order["quantity"]),
        )

        await db["ai_trading_tracks"].update_one(
            {"track_id": track["track_id"]},
            {"$set": {
                "cash": updated["cash"],
                "position": updated["position"],
                "realized_pnl": updated["realized_pnl"],
                "updated_at": _now_iso(),
            }},
        )
        return updated

    @staticmethod
    def _calculate_fill(
        *,
        cash: float,
        position: Dict[str, Any],
        realized_pnl: float,
        side: str,
        fill_price: float,
        quantity: int,
    ) -> Dict[str, Any]:
        """Apply a fill to a signed position (positive=long, negative=short)."""
        qty = max(int(quantity), 0)
        pos_qty = int(position.get("quantity", 0))
        avg_cost = float(position.get("avg_cost", 0.0) or 0.0)
        delta = qty if side == "buy" else -qty
        new_qty = pos_qty + delta
        realized_delta = 0.0

        if pos_qty == 0 or (pos_qty > 0 and delta > 0) or (pos_qty < 0 and delta < 0):
            total_abs = abs(pos_qty) + abs(delta)
            new_avg = (
                round((avg_cost * abs(pos_qty) + fill_price * abs(delta)) / total_abs, 6)
                if total_abs
                else 0.0
            )
        else:
            closing_qty = min(abs(pos_qty), abs(delta))
            if pos_qty > 0:
                realized_delta = round((fill_price - avg_cost) * closing_qty, 4)
            else:
                realized_delta = round((avg_cost - fill_price) * closing_qty, 4)
            if new_qty == 0:
                new_avg = 0.0
            elif (new_qty > 0) != (pos_qty > 0):
                new_avg = round(fill_price, 6)
            else:
                new_avg = avg_cost

        new_cash = round(float(cash) - fill_price * delta, 4)
        new_realized = round(float(realized_pnl) + realized_delta, 4)
        return {
            "cash": new_cash,
            "position": {"quantity": new_qty, "avg_cost": new_avg},
            "realized_pnl": new_realized,
            "realized_pnl_delta": realized_delta,
        }

    # ------------------------------------------------------------------ #
    # 决策 + 下单
    # ------------------------------------------------------------------ #
    async def _decide_and_place(self, track: Dict[str, Any]) -> Dict[str, Any]:
        """运行分析拿到 AI 结论，并据此生成一个"下一日生效"的挂单。"""
        db = self._db()
        market = track["market"]
        code = track["code"]

        # 取最近一个已完成交易日的 K 线（作为定价与 decision_date 的基准）
        try:
            klines = await self._get_daily_klines(market, code, limit=10)
        except Exception as e:  # noqa: BLE001
            await self._mark_error(track, f"kline_error: {e}")
            return {"skipped": True, "reason": f"kline_error: {e}"}
        if not klines:
            await self._mark_error(track, "no_kline")
            return {"skipped": True, "reason": "no_kline"}

        latest = klines[-1]
        decision_date = latest["date"]

        # 运行 AI 分析拿到 action / target_price / confidence
        try:
            analysis = await self._run_analysis(track)
        except Exception as e:  # noqa: BLE001
            await self._mark_error(track, f"analysis_error: {e}")
            return {"skipped": True, "reason": f"analysis_error: {e}"}

        decision = analysis.get("decision") or {}
        analysis_id = analysis.get("analysis_id")
        action = self._normalize_action(decision.get("action"))
        confidence = float(decision.get("confidence") or 0.5)
        target_price = decision.get("target_price")
        reasoning = decision.get("reasoning") or ""

        await db["ai_trading_tracks"].update_one(
            {"track_id": track["track_id"]},
            {"$set": {
                "last_run_date": decision_date,
                "last_analysis_id": analysis_id,
                "last_error": None,
                "updated_at": _now_iso(),
            }},
        )

        # 定价
        order_price = self._resolve_order_price(track, latest, target_price)
        if not order_price or order_price <= 0:
            return await self._record_no_order(track, action, confidence, target_price, reasoning,
                                               analysis_id, decision_date, "价格无效")

        # 数量
        side, quantity, note = self._resolve_side_quantity(track, action, order_price)
        if side is None:
            return await self._record_no_order(track, action, confidence, target_price, reasoning,
                                               analysis_id, decision_date, note)

        now = _now_iso()
        order_doc = {
            "order_id": str(uuid.uuid4()),
            "track_id": track["track_id"],
            "user_id": track["user_id"],
            "code": code,
            "market": market,
            "currency": track["currency"],
            "side": side,
            "order_price": round(float(order_price), 6),
            "quantity": int(quantity),
            "status": "pending",
            "decision_date": decision_date,
            "action": action,
            "confidence": confidence,
            "target_price": target_price,
            "reasoning": reasoning,
            "analysis_id": analysis_id,
            "created_at": now,
        }
        await db["ai_trading_orders"].insert_one(order_doc)
        logger.info(
            f"🤖 [AI追踪] {code} 生成挂单 {side} qty={quantity} @ {order_price} "
            f"(action={action}, date={decision_date})"
        )
        return {"placed": True, "order": self._clean(order_doc)}

    async def _record_no_order(self, track, action, confidence, target_price, reasoning,
                               analysis_id, decision_date, note) -> Dict[str, Any]:
        """AI 建议持有 / 或无法下单时，记录一条 skipped 决策以便回溯。"""
        db = self._db()
        doc = {
            "order_id": str(uuid.uuid4()),
            "track_id": track["track_id"],
            "user_id": track["user_id"],
            "code": track["code"],
            "market": track["market"],
            "currency": track["currency"],
            "side": None,
            "order_price": None,
            "quantity": 0,
            "status": "skipped",
            "decision_date": decision_date,
            "action": action,
            "confidence": confidence,
            "target_price": target_price,
            "reasoning": reasoning,
            "analysis_id": analysis_id,
            "note": note,
            "created_at": _now_iso(),
        }
        await db["ai_trading_orders"].insert_one(doc)
        logger.info(f"🤖 [AI追踪] {track['code']} 不下单: action={action} ({note})")
        return {"placed": False, "action": action, "note": note}

    def _resolve_order_price(self, track, latest_bar, target_price) -> Optional[float]:
        mode = track.get("price_mode", "close")
        if mode == "target" and target_price:
            try:
                tp = float(target_price)
                if tp > 0:
                    return tp
            except (TypeError, ValueError):
                pass
        if mode == "avg":
            try:
                return round((float(latest_bar["high"]) + float(latest_bar["low"])) / 2.0, 6)
            except (TypeError, ValueError, KeyError):
                pass
        # 默认使用收盘价
        try:
            return float(latest_bar["close"])
        except (TypeError, ValueError, KeyError):
            return None

    def _resolve_side_quantity(self, track, action, price) -> Tuple[Optional[str], int, str]:
        """根据 AI 结论与账户状态确定方向和数量；持仓数量可为负数（空头）。"""
        market = track["market"]
        lot = MARKET_LOT_SIZE.get(market, 1)
        pct = float(track.get("position_pct", 1.0))
        pos = track.get("position", {}) or {}
        pos_qty = int(pos.get("quantity", 0))
        cash = float(track.get("cash", 0.0))
        allow_short = bool(track.get("allow_short", False))

        def _round_lot(raw_qty: int) -> int:
            return (raw_qty // lot) * lot if lot > 1 else raw_qty

        def _position_fraction_qty(quantity: int) -> int:
            raw_qty = int(abs(quantity) * pct)
            qty = _round_lot(raw_qty)
            if qty < 1:
                qty = abs(quantity)
            return min(qty, abs(quantity))

        if action == "买入":
            if pos_qty < 0:
                return ("buy", _position_fraction_qty(pos_qty), "回补空头持仓")
            budget = cash * pct
            raw_qty = int(budget // price)
            qty = _round_lot(raw_qty)
            if qty < lot:
                return (None, 0, "现金不足以买入一手")
            return ("buy", qty, "")
        if action == "卖出":
            if pos_qty > 0:
                return ("sell", _position_fraction_qty(pos_qty), "平多头持仓")
            if not allow_short:
                return (None, 0, "无多头持仓且未启用做空")

            baseline = float(
                track.get("initial_cash")
                or track.get("initial_equity")
                or max(cash + pos_qty * price, 0.0)
            )
            max_short_qty = _round_lot(int((baseline * pct) // price))
            remaining = max(max_short_qty - abs(pos_qty), 0)
            qty = _round_lot(remaining)
            if qty < lot:
                return (None, 0, "空头仓位已达到配置上限")
            return ("sell", qty, "开立空头持仓" if pos_qty == 0 else "增加空头持仓")
        # 持有
        return (None, 0, "AI建议持有")

    @staticmethod
    def _cap_short_fill_quantity(
        track: Dict[str, Any],
        side: str,
        fill_price: float,
        requested_quantity: int,
    ) -> int:
        """Cap new short notional by initial principal at the actual fill price."""
        requested = max(int(requested_quantity), 0)
        pos_qty = int((track.get("position") or {}).get("quantity", 0))
        if side != "sell" or pos_qty > 0 or not track.get("allow_short", False):
            return requested

        market = track.get("market", "US")
        lot = MARKET_LOT_SIZE.get(market, 1)
        baseline = float(
            track.get("initial_cash")
            or track.get("initial_equity")
            or 0.0
        )
        pct = min(max(float(track.get("position_pct", 1.0)), 0.01), 1.0)
        max_total = int((baseline * pct) // float(fill_price))
        if lot > 1:
            max_total = (max_total // lot) * lot
        remaining = max(max_total - abs(pos_qty), 0)
        if lot > 1:
            remaining = (remaining // lot) * lot
        return min(requested, remaining)

    # ------------------------------------------------------------------ #
    # 分析调用（复用 SimpleAnalysisService）
    # ------------------------------------------------------------------ #
    async def _run_analysis(self, track: Dict[str, Any], analysis_date: Optional[str] = None) -> Dict[str, Any]:
        """调用既有分析服务，运行完整分析并读取 decision。

        analysis_date: 可选，"YYYY-MM-DD"。用于回测——让分析以历史某天为基准
        （行情/指标数据会被限制到该日期）。不传则使用当前日期（实时）。
        """
        from app.services.simple_analysis_service import get_simple_analysis_service
        from app.models.analysis import SingleAnalysisRequest, AnalysisParameters

        market = track["market"]
        code = track["code"]
        user_id = track["user_id"]

        quick_model, deep_model = await self._resolve_models(track)
        trading_context = self._build_trading_context(track)
        param_kwargs = dict(
            market_type=MARKET_TYPE_CN.get(market, "美股"),
            research_depth=track.get("research_depth") or "快速",
            selected_analysts=track.get("selected_analysts") or ["market", "fundamentals", "news", "social"],
            quick_analysis_model=quick_model,
            deep_analysis_model=deep_model,
            trading_context=trading_context,
        )
        if analysis_date:
            try:
                param_kwargs["analysis_date"] = datetime.strptime(analysis_date, "%Y-%m-%d")
            except (TypeError, ValueError):
                pass
        params = AnalysisParameters(**param_kwargs)
        req = SingleAnalysisRequest(symbol=code, stock_code=code, parameters=params)

        svc = get_simple_analysis_service()
        create = await svc.create_analysis_task(user_id, req)
        task_id = create["task_id"]
        logger.info(f"🤖 [AI追踪] {code} 启动分析 task={task_id} as_of={analysis_date or 'now'}")
        await svc.execute_analysis_background(task_id, user_id, req)

        # 从 analysis_reports 读取决策（execute 完成后已落库；带小重试）
        db = self._db()
        report = None
        for _ in range(5):
            report = await db["analysis_reports"].find_one({"task_id": task_id})
            if report and report.get("decision"):
                break
            await asyncio.sleep(1)
        if not report:
            raise RuntimeError(f"分析完成但未找到报告 task={task_id}")
        return {
            "analysis_id": report.get("analysis_id") or task_id,
            "task_id": task_id,
            "decision": report.get("decision") or {},
        }

    @staticmethod
    def _build_trading_context(track: Dict[str, Any]) -> str:
        """Build portfolio constraints injected into trader and risk-manager prompts."""
        pos = track.get("position", {}) or {}
        pos_qty = int(pos.get("quantity", 0))
        avg_cost = float(pos.get("avg_cost", 0.0) or 0.0)
        allow_short = bool(track.get("allow_short", False))
        if pos_qty > 0:
            position_text = f"多头 {pos_qty} 股，平均成本 {avg_cost}"
        elif pos_qty < 0:
            position_text = f"空头 {abs(pos_qty)} 股，平均开仓价 {avg_cost}"
        else:
            position_text = "空仓"
        if allow_short:
            short_rule = (
                "允许做空。若判断后续下跌且当前无多仓，SELL 表示开立空头；"
                "若当前为空头，BUY 表示回补。不要把 SELL 仅理解为平多。"
            )
        else:
            short_rule = (
                "禁止做空。当前无多仓时不得建议 SELL 开空；此时应在 BUY 或 HOLD 中选择。"
            )
        decision_bias = _normalize_decision_bias(track.get("decision_bias"))
        bias_rule = DECISION_BIAS_PROMPTS[decision_bias]
        return (
            "\n模拟交易账户与执行约束（最终交易决策必须遵守）：\n"
            f"- 当前现金：{float(track.get('cash', 0.0)):.4f} {track.get('currency', '')}\n"
            f"- 当前持仓：{position_text}\n"
            f"- 执行器单次最大仓位比例：{float(track.get('position_pct', 1.0)):.0%}。"
            "这是下单数量上限，不是要求你强制满仓，也不是选择 HOLD 的理由；"
            "你只负责判断方向，执行器负责仓位控制。\n"
            f"- {short_rule}\n"
            f"- {bias_rule}\n"
            "- 最终建议仍须明确输出 BUY/SELL/HOLD（买入/卖出/持有），执行器会据此下单。"
        )

    async def _resolve_models(self, track: Dict[str, Any]) -> Tuple[str, str]:
        """确定分析使用的模型：优先 track 覆盖，否则取系统启用的默认模型。"""
        quick = track.get("quick_model")
        deep = track.get("deep_model")
        if quick and deep:
            return quick, deep
        default_model = await self._get_default_enabled_model()
        return (quick or default_model, deep or default_model)

    async def _get_default_enabled_model(self) -> str:
        """定期任务默认使用 copilot gpt-5.6-sol；若未启用则回退到任一启用模型。"""
        db = self._db()
        preferred = "gpt-5.6-sol"
        try:
            doc = await db["system_configs"].find_one({"is_active": True}, sort=[("version", -1)])
            if doc:
                configs = doc.get("llm_configs", [])
                # 优先使用 gpt-5.6-sol（若已启用）
                for c in configs:
                    if c.get("enabled") and c.get("model_name") == preferred:
                        return preferred
                # 否则回退到任一启用模型
                for c in configs:
                    if c.get("enabled") and c.get("model_name"):
                        return c["model_name"]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"🤖 [AI追踪] 读取默认模型失败: {e}")
        return preferred

    # ------------------------------------------------------------------ #
    # 工具方法
    # ------------------------------------------------------------------ #
    async def _get_daily_klines(self, market: str, code: str, limit: int = 15) -> List[Dict[str, Any]]:
        """获取日 K 线（升序）。US/HK 走 ForeignStockService；CN 走 A 股数据源。"""
        if market in ("US", "HK"):
            from app.services.foreign_stock_service import ForeignStockService
            service = ForeignStockService(db=self._db())
            data = await service.get_kline(market, code, period="day", limit=limit)
            return self._sort_klines(data)
        # A 股：尝试 AKShare 日线
        try:
            data = await self._get_cn_klines(code, limit)
            return self._sort_klines(data)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"🤖 [AI追踪] A股K线获取失败 {code}: {e}")
            return []

    async def _get_cn_klines(self, code: str, limit: int) -> List[Dict[str, Any]]:
        from datetime import timedelta
        from tradingagents.dataflows.providers.china.akshare import AKShareProvider
        provider = AKShareProvider()
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=max(limit * 2, 30))
        df = await provider.get_historical_data(
            code, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"), period="daily"
        )
        if df is None or getattr(df, "empty", True):
            return []
        rows = []
        for _, row in df.tail(limit).iterrows():
            date_val = row.get("date")
            date_str = date_val.strftime("%Y-%m-%d") if hasattr(date_val, "strftime") else str(date_val)[:10]
            rows.append({
                "date": date_str,
                "open": float(row.get("open") or 0),
                "high": float(row.get("high") or 0),
                "low": float(row.get("low") or 0),
                "close": float(row.get("close") or 0),
            })
        return rows

    @staticmethod
    def _sort_klines(data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not data:
            return []
        cleaned = [d for d in data if d.get("date") and d.get("high") is not None and d.get("low") is not None]
        cleaned.sort(key=lambda d: d["date"])
        return cleaned

    async def _resolve_name(self, code: str, market: str) -> str:
        db = self._db()
        try:
            doc = await db["stock_basic_info"].find_one(
                {"$or": [{"code": code}, {"symbol": code}]}, {"_id": 0, "name": 1}
            )
            if doc and doc.get("name"):
                return doc["name"]
        except Exception:  # noqa: BLE001
            pass
        return code

    async def _compute_equity(self, track: Dict[str, Any]) -> Dict[str, Any]:
        """计算当前市值与总权益（best-effort，取最近收盘价）。"""
        cash = float(track.get("cash", 0.0))
        pos = track.get("position", {}) or {}
        qty = int(pos.get("quantity", 0))
        avg_cost = float(pos.get("avg_cost", 0.0))
        last_price = None
        market_value = 0.0
        unrealized = 0.0
        if qty != 0:
            try:
                klines = await self._get_daily_klines(track["market"], track["code"], limit=3)
                if klines:
                    last_price = float(klines[-1]["close"])
                    market_value = round(last_price * qty, 4)
                    unrealized = round((last_price - avg_cost) * qty, 4)
            except Exception:  # noqa: BLE001
                pass
            if last_price is None:
                market_value = round(avg_cost * qty, 4)
        equity = round(cash + market_value, 4)
        initial = float(track.get("initial_cash", 0.0))
        # 回报基准：优先用 initial_equity（含初始持仓成本），否则回退到 initial_cash
        baseline = float(track.get("initial_equity") or 0.0)
        if baseline <= 0:
            baseline = initial
        total_return_pct = round((equity - baseline) / baseline * 100, 4) if baseline > 0 else 0.0
        return {
            "cash": round(cash, 4),
            "position_quantity": qty,
            "avg_cost": avg_cost,
            "last_price": last_price,
            "market_value": market_value,
            "unrealized_pnl": unrealized,
            "realized_pnl": float(track.get("realized_pnl", 0.0)),
            "equity": equity,
            "initial_cash": initial,
            "initial_equity": round(baseline, 4),
            "total_return_pct": total_return_pct,
        }

    async def _mark_error(self, track: Dict[str, Any], msg: str):
        db = self._db()
        await db["ai_trading_tracks"].update_one(
            {"track_id": track["track_id"]},
            {"$set": {"last_error": msg, "updated_at": _now_iso()}},
        )
        logger.warning(f"🤖 [AI追踪] {track.get('code')} 周期错误: {msg}")

    @staticmethod
    def _normalize_action(action: Optional[str]) -> str:
        if not action:
            return "持有"
        a = str(action).strip().lower()
        mapping = {
            "buy": "买入", "sell": "卖出", "hold": "持有",
            "买入": "买入", "卖出": "卖出", "持有": "持有",
        }
        return mapping.get(a, mapping.get(str(action).strip(), "持有"))

    @staticmethod
    def _clean(doc: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in doc.items() if k != "_id"}


_ai_trading_service: Optional[AITradingService] = None


def get_ai_trading_service() -> AITradingService:
    global _ai_trading_service
    if _ai_trading_service is None:
        _ai_trading_service = AITradingService()
    return _ai_trading_service
