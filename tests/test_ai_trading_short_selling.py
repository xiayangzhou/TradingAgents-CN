import asyncio

from app.services.ai_trading_service import AITradingService
from tradingagents.graph.propagation import Propagator


def _track(*, quantity=0, allow_short=False, position_pct=1.0):
    return {
        "market": "US",
        "cash": 100_000.0,
        "initial_cash": 100_000.0,
        "initial_equity": 100_000.0,
        "position": {"quantity": quantity, "avg_cost": 100.0 if quantity else 0.0},
        "position_pct": position_pct,
        "allow_short": allow_short,
    }


def test_sell_from_flat_requires_short_permission():
    service = AITradingService()

    assert service._resolve_side_quantity(
        _track(allow_short=False), "卖出", 100.0
    )[:2] == (None, 0)
    assert service._resolve_side_quantity(
        _track(allow_short=True), "卖出", 100.0
    )[:2] == ("sell", 1000)


def test_short_position_is_capped_and_buy_covers_it():
    service = AITradingService()
    short_track = _track(quantity=-1000, allow_short=True, position_pct=1.0)

    assert service._resolve_side_quantity(short_track, "卖出", 100.0)[:2] == (
        None,
        0,
    )
    assert service._resolve_side_quantity(short_track, "买入", 100.0)[:2] == (
        "buy",
        1000,
    )


def test_short_fill_and_cover_realize_correct_pnl():
    opened = AITradingService._calculate_fill(
        cash=100_000.0,
        position={"quantity": 0, "avg_cost": 0.0},
        realized_pnl=0.0,
        side="sell",
        fill_price=100.0,
        quantity=1000,
    )
    assert opened["cash"] == 200_000.0
    assert opened["position"] == {"quantity": -1000, "avg_cost": 100.0}

    covered = AITradingService._calculate_fill(
        cash=opened["cash"],
        position=opened["position"],
        realized_pnl=opened["realized_pnl"],
        side="buy",
        fill_price=80.0,
        quantity=500,
    )
    assert covered["cash"] == 160_000.0
    assert covered["position"] == {"quantity": -500, "avg_cost": 100.0}
    assert covered["realized_pnl_delta"] == 10_000.0
    assert covered["realized_pnl"] == 10_000.0
    assert covered["cash"] + covered["position"]["quantity"] * 80.0 == 120_000.0


def test_trading_context_reaches_initial_graph_state():
    state = Propagator().create_initial_state(
        "MSFT", "2026-08-05", trading_context="允许做空；SELL 可以开空"
    )
    assert state["trading_context"] == "允许做空；SELL 可以开空"


def test_active_short_context_does_not_treat_position_limit_as_forced_full_size():
    track = _track(allow_short=True, position_pct=1.0)
    track.update({
        "currency": "USD",
        "decision_bias": "active",
    })

    context = AITradingService._build_trading_context(track)

    assert "最大仓位比例：100%" in context
    assert "不是要求你强制满仓" in context
    assert "只要方向性证据占优就选择 BUY 或 SELL" in context
    assert "SELL 表示开立空头" in context
    assert "BUY 表示回补" in context


def test_bearish_bias_and_short_permission_produce_an_open_short_order():
    service = AITradingService()
    track = _track(allow_short=True, position_pct=0.5)
    track.update({
        "currency": "USD",
        "decision_bias": "bearish",
    })

    context = service._build_trading_context(track)
    side, quantity, note = service._resolve_side_quantity(track, "卖出", 100.0)

    assert "优先 SELL 开空" in context
    assert (side, quantity) == ("sell", 500)
    assert note == "开立空头持仓"


def test_partial_short_limit_uses_initial_principal_not_sale_proceeds():
    service = AITradingService()
    track = _track(allow_short=True, position_pct=0.25)
    track["cash"] = 200_000.0

    side, quantity, _ = service._resolve_side_quantity(track, "卖出", 100.0)

    assert (side, quantity) == ("sell", 250)
    assert quantity * 100.0 == track["initial_cash"] * 0.25


def test_directional_limit_orders_fill_on_favorable_gaps():
    service = AITradingService()
    bar = {"open": 314.0, "low": 311.0, "high": 316.0}

    assert service._resolve_limit_fill_price("sell", 303.0, bar) == 314.0
    assert service._resolve_limit_fill_price("sell", 320.0, bar) is None
    assert service._resolve_limit_fill_price("buy", 320.0, bar) == 314.0
    assert service._resolve_limit_fill_price("buy", 300.0, bar) is None


def test_short_quantity_is_recapped_at_favorable_gap_fill_price():
    service = AITradingService()
    track = _track(allow_short=True, position_pct=0.25)

    quantity = service._cap_short_fill_quantity(
        track, "sell", fill_price=120.0, requested_quantity=250
    )

    assert quantity == 208
    assert quantity * 120.0 <= track["initial_cash"] * 0.25


def test_short_equity_uses_cost_when_quote_is_unavailable():
    service = AITradingService()

    async def no_quote(*args, **kwargs):
        raise RuntimeError("quote unavailable")

    service._get_daily_klines = no_quote
    track = _track(quantity=-1000, allow_short=True)
    track["cash"] = 200_000.0
    equity = asyncio.run(service._compute_equity(track))

    assert equity["last_price"] is None
    assert equity["market_value"] == -100_000.0
    assert equity["equity"] == 100_000.0
