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
import asyncio
import logging
import uuid
from datetime import datetime, timezone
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
            "initial_cash": cash0,
            "cash": cash0,
            "position": {"quantity": 0, "avg_cost": 0.0},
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
    # 结算逻辑
    # ------------------------------------------------------------------ #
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
        filled = low <= price <= high
        now = _now_iso()

        if not filled:
            await db["ai_trading_orders"].update_one(
                {"_id": order["_id"]},
                {"$set": {
                    "status": "expired",
                    "settled_at": now,
                    "fill_bar_date": next_bar["date"],
                    "fill_bar_low": low,
                    "fill_bar_high": high,
                    "note": "限价未落在下一交易日振幅内，挂单失效",
                }},
            )
            logger.info(f"🤖 [AI追踪] {code} 挂单未成交 price={price} 不在 [{low},{high}]")
            return {"status": "expired", "order_price": price, "bar_date": next_bar["date"], "low": low, "high": high}

        # 成交 -> 更新账户
        acct = await self._apply_fill(track, order, fill_price=price)
        await db["ai_trading_orders"].update_one(
            {"_id": order["_id"]},
            {"$set": {
                "status": "filled",
                "settled_at": now,
                "fill_price": price,
                "fill_bar_date": next_bar["date"],
                "fill_bar_low": low,
                "fill_bar_high": high,
                "realized_pnl_delta": acct.get("realized_pnl_delta", 0.0),
                "note": "成交",
            }},
        )
        logger.info(f"🤖 [AI追踪] {code} 挂单成交 {order['side']} qty={order['quantity']} @ {price}")
        return {
            "status": "filled",
            "side": order["side"],
            "quantity": order["quantity"],
            "fill_price": price,
            "bar_date": next_bar["date"],
            **acct,
        }

    async def _apply_fill(self, track: Dict[str, Any], order: Dict[str, Any], fill_price: float) -> Dict[str, Any]:
        """把一笔成交应用到 track 的独立账户上（现金/持仓/已实现盈亏）。"""
        db = self._db()
        side = order["side"]
        qty = int(order["quantity"])
        cash = float(track.get("cash", 0.0))
        pos = track.get("position", {}) or {}
        pos_qty = int(pos.get("quantity", 0))
        avg_cost = float(pos.get("avg_cost", 0.0))
        realized = float(track.get("realized_pnl", 0.0))
        realized_delta = 0.0

        if side == "buy":
            cost = round(fill_price * qty, 4)
            if cost > cash + 1e-6:
                # 现金不足，按可买数量修正（保底逻辑，正常不会触发）
                qty = int(cash // fill_price)
                cost = round(fill_price * qty, 4)
            new_qty = pos_qty + qty
            new_avg = round((avg_cost * pos_qty + fill_price * qty) / new_qty, 6) if new_qty > 0 else fill_price
            cash = round(cash - cost, 4)
            pos = {"quantity": new_qty, "avg_cost": new_avg}
        else:  # sell
            qty = min(qty, pos_qty)
            proceeds = round(fill_price * qty, 4)
            realized_delta = round((fill_price - avg_cost) * qty, 4)
            realized = round(realized + realized_delta, 4)
            cash = round(cash + proceeds, 4)
            new_qty = pos_qty - qty
            pos = {"quantity": new_qty, "avg_cost": (avg_cost if new_qty > 0 else 0.0)}

        await db["ai_trading_tracks"].update_one(
            {"track_id": track["track_id"]},
            {"$set": {
                "cash": cash,
                "position": pos,
                "realized_pnl": realized,
                "updated_at": _now_iso(),
            }},
        )
        return {
            "cash": cash,
            "position": pos,
            "realized_pnl": realized,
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
        """根据 AI 结论与账户状态确定买卖方向和数量。"""
        market = track["market"]
        lot = MARKET_LOT_SIZE.get(market, 1)
        pct = float(track.get("position_pct", 1.0))
        pos = track.get("position", {}) or {}
        pos_qty = int(pos.get("quantity", 0))
        cash = float(track.get("cash", 0.0))

        if action == "买入":
            budget = cash * pct
            raw_qty = int(budget // price)
            qty = (raw_qty // lot) * lot
            if qty < lot:
                return (None, 0, "现金不足以买入一手")
            return ("buy", qty, "")
        if action == "卖出":
            if pos_qty <= 0:
                return (None, 0, "无持仓可卖出")
            raw_qty = int(pos_qty * pct)
            qty = (raw_qty // lot) * lot if lot > 1 else raw_qty
            if qty < 1:
                qty = pos_qty  # 持仓不足一手时全部卖出
            qty = min(qty, pos_qty)
            return ("sell", qty, "")
        # 持有
        return (None, 0, "AI建议持有")

    # ------------------------------------------------------------------ #
    # 分析调用（复用 SimpleAnalysisService）
    # ------------------------------------------------------------------ #
    async def _run_analysis(self, track: Dict[str, Any]) -> Dict[str, Any]:
        """调用既有分析服务，运行完整分析并读取 decision。"""
        from app.services.simple_analysis_service import get_simple_analysis_service
        from app.models.analysis import SingleAnalysisRequest, AnalysisParameters

        market = track["market"]
        code = track["code"]
        user_id = track["user_id"]

        quick_model, deep_model = await self._resolve_models(track)
        params = AnalysisParameters(
            market_type=MARKET_TYPE_CN.get(market, "美股"),
            research_depth=track.get("research_depth") or "快速",
            selected_analysts=["market", "fundamentals", "news", "social"],
            quick_analysis_model=quick_model,
            deep_analysis_model=deep_model,
        )
        req = SingleAnalysisRequest(symbol=code, stock_code=code, parameters=params)

        svc = get_simple_analysis_service()
        create = await svc.create_analysis_task(user_id, req)
        task_id = create["task_id"]
        logger.info(f"🤖 [AI追踪] {code} 启动分析 task={task_id}")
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
        if qty > 0:
            try:
                klines = await self._get_daily_klines(track["market"], track["code"], limit=3)
                if klines:
                    last_price = float(klines[-1]["close"])
                    market_value = round(last_price * qty, 4)
                    unrealized = round((last_price - avg_cost) * qty, 4)
            except Exception:  # noqa: BLE001
                pass
        equity = round(cash + market_value, 4)
        initial = float(track.get("initial_cash", 0.0))
        total_return_pct = round((equity - initial) / initial * 100, 4) if initial > 0 else 0.0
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
