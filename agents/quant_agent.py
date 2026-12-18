"""One vertical selector for timestamped market and modeled chains."""

import sqlite3, math
from datetime import datetime, date
from config import (
    UNDERLYING,
    RISK_LIMITS,
    CONVICTION_WEIGHTS,
    ADX_TREND_THRESHOLD,
    MIN_SPREAD_WIDTH,
    MAX_SPREAD_WIDTH,
    MAX_BID_ASK_SPREAD,
    LONG_LEG_DELTA_MIN,
    LONG_LEG_DELTA_MAX,
    SHORT_LEG_DELTA_MIN,
    SHORT_LEG_DELTA_MAX,
)
from agents.risk_engine import NY, fraction
from agents import data_service


def iv_stats(history):
    h = list(history)[-252:]
    if len(h) < 20:
        return None, None
    lo, hi = min(h), max(h)
    return (
        100 * (h[-1] - lo) / (hi - lo) if hi > lo else 50,
        100 * sum(v < h[-1] for v in h[:-1]) / (len(h) - 1),
    )


def observe_iv(chain, spot, now):
    atm = min(
        (
            x
            for x in chain
            if x.get("implied_volatility", 0) > 0 and valid_quote(x, now)
        ),
        key=lambda x: (abs(x["strike"] - spot), abs(x["dte"] - 15)),
        default=None,
    )
    if not atm:
        return None, None
    with sqlite3.connect("iv.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS atm(day TEXT PRIMARY KEY,iv REAL)")
        db.execute(
            "INSERT OR REPLACE INTO atm VALUES(?,?)",
            (now.date().isoformat(), atm["implied_volatility"]),
        )
        return iv_stats([r[0] for r in db.execute("SELECT iv FROM atm ORDER BY day")])


def valid_quote(c, now):
    try:
        age = (
            now - datetime.fromisoformat(str(c["timestamp"]).replace("Z", "+00:00"))
        ).total_seconds()
        return (
            0 <= age <= 60
            and 0 < c["bid"] <= c["ask"]
            and c["ask"] - c["bid"] <= MAX_BID_ASK_SPREAD
            and 0 < abs(c["delta"]) <= 1
        )
    except (KeyError, ValueError, TypeError):
        return False


def _no_trade(regime, reason="No eligible same-expiry pair"):
    return dict(signal="NO_TRADE", regime=regime, reason=reason)


def _calculate_conviction(metrics, proposal, dte, regime):
    up = regime == "BULLISH"
    aligned = [
        metrics["ema_bullish"] == up,
        metrics["price_above_ema"] == up,
        metrics.get("macd_bullish" if up else "macd_bearish", False),
        metrics["rsi"] > 50 if up else metrics["rsi"] < 50,
    ]
    rank = proposal.get("iv_rank")
    parts = dict(
        regime_strength=max(
            0, min(100, 70 + 3 * (metrics["adx"] - ADX_TREND_THRESHOLD))
        ),
        momentum_align=25 * sum(aligned),
        options_pricing=(
            50 if rank is None else (rank if proposal["net_debit"] < 0 else 100 - rank)
        ),
        liquidity=max(0, 100 - 100 * proposal["bid_ask_spread"] / MAX_BID_ASK_SPREAD),
        risk_reward=min(
            100,
            80
            * proposal["max_profit_per_contract"]
            / proposal["max_loss_per_contract"],
        ),
        time_alignment=100 if 14 <= dte <= 21 else 75,
    )
    return dict(
        score=round(sum(parts[k] * v for k, v in CONVICTION_WEIGHTS.items()), 1),
        breakdown=parts,
    )


def select(chain, spot, regime, credit, now):
    up = regime == "BULLISH"
    call = up != credit
    kind = "call" if call else "put"
    rows = [
        x
        for x in chain
        if x["type"] == kind
        and valid_quote(x, now)
        and (x["delta"] > 0) == call
        and RISK_LIMITS.min_dte <= x["dte"] <= RISK_LIMITS.max_dte
        and (date.fromisoformat(x["expiry"]) - now.date()).days == x["dte"]
    ]

    def leg(c):
        return dict(
            c,
            mid_price=(c["bid"] + c["ask"]) / 2,
            alpaca_symbol=c["symbol"],
            iv=c.get("implied_volatility"),
            greeks={k: c.get(k) for k in ("gamma", "theta", "vega")},
        )

    for long in sorted(
        rows,
        key=lambda x: (
            abs(x["dte"] - 15),
            abs(abs(x["delta"]) - (0.30 if credit else 0.55)),
        ),
    ):
        low, high = (
            (SHORT_LEG_DELTA_MIN, SHORT_LEG_DELTA_MAX)
            if credit
            else (LONG_LEG_DELTA_MIN, LONG_LEG_DELTA_MAX)
        )
        if not low <= abs(long["delta"]) <= high:
            continue
        candidates = [
            c
            for c in rows
            if c["expiry"] == long["expiry"]
            and MIN_SPREAD_WIDTH
            <= (c["strike"] - long["strike"]) * (1 if up else -1)
            <= MAX_SPREAD_WIDTH
            and (
                (LONG_LEG_DELTA_MIN <= abs(c["delta"]) <= LONG_LEG_DELTA_MAX)
                if credit
                else (SHORT_LEG_DELTA_MIN <= abs(c["delta"]) <= SHORT_LEG_DELTA_MAX)
            )
        ]
        for short in sorted(
            candidates, key=lambda x: abs(abs(x["delta"]) - (0.55 if credit else 0.30))
        ):
            a, b = leg(long), leg(short)
            w = abs(a["strike"] - b["strike"])
            mid = a["mid_price"] - b["mid_price"]
            debit = round(a["ask"] - b["bid"], 2)
            if not 0 < abs(debit) < w or (debit < 0) != credit:
                continue
            loss = round((w * credit + debit) * 100, 2)
            return dict(
                signal="PROPOSE",
                structure=("BULL_" if up else "BEAR_") + kind.upper() + "_SPREAD",
                direction="LONG" if up else "SHORT",
                underlying=UNDERLYING,
                current_price=spot,
                long_leg=a,
                short_leg=b,
                dte=a["dte"],
                expiry=a["expiry"],
                mid=mid,
                net_debit=debit,
                spread_width=w,
                max_loss_per_contract=loss,
                max_profit_per_contract=w * 100 - loss,
                bid_ask_spread=round(max(c["ask"] - c["bid"] for c in (a, b)), 4),
            )
    return _no_trade(regime)


def _select_bull_call_spread(chain, current_price):
    return select(chain, current_price, "BULLISH", False, datetime.now(NY))


def _select_bear_put_spread(chain, current_price):
    return select(chain, current_price, "BEARISH", False, datetime.now(NY))


def run(regime_result, portfolio_state=None, *, chain=None, now=None, iv=None):
    regime = regime_result["regime"]
    eq = (portfolio_state or {}).get("equity")
    if (
        regime not in ("BULLISH", "BEARISH")
        or not eq
        or not math.isfinite(eq)
        or eq <= 0
    ):
        return _no_trade(regime, "No trend or equity")
    metrics = regime_result["metrics"]
    spot = metrics["current_price"]
    if chain is None:
        spot = data_service.get_current_price(UNDERLYING)
        if not math.isfinite(spot) or spot <= 0:
            return _no_trade(regime, "Underlying unavailable")
        chain = sum(
            [data_service.get_option_chain(option_type=k) for k in ("call", "put")], []
        )
    now = now or datetime.now(NY)
    rank, pct = iv if iv is not None else observe_iv(chain, spot, now)
    p = select(chain, spot, regime, rank is not None and rank > 50, now)
    if p["signal"] == "NO_TRADE":
        return p
    p.update(iv_rank=rank, iv_percentile=pct, regime=regime)
    c = _calculate_conviction(metrics, p, p["dte"], regime)
    score = c["score"]
    qty = int(
        eq
        * RISK_LIMITS.max_risk_per_trade
        * fraction(score)
        / p["max_loss_per_contract"]
    )
    p.update(
        signal="PROPOSE" if qty else "WATCH",
        quantity=qty,
        recommended_contracts=qty,
        total_risk_proposed=qty * p["max_loss_per_contract"],
        conviction_score=score,
        conviction_breakdown=c["breakdown"],
        max_loss=p["max_loss_per_contract"] * qty,
        max_profit=p["max_profit_per_contract"] * qty,
    )
    return p
