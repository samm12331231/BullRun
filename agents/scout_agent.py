from datetime import datetime, timedelta
import ta
from config import (
    ADX_TREND_THRESHOLD,
    ATR_VOLATILE_MULTIPLIER,
    EMA_FAST,
    EMA_SLOW,
    UNDERLYING,
    LOOKBACK_DAYS,
)
from agents.risk_engine import NY, sessions
from agents import data_service


def features(df):
    d = df.copy()
    c = d.Close
    d["adx"] = ta.trend.adx(d.High, d.Low, c)
    d["atr"] = ta.volatility.average_true_range(d.High, d.Low, c)
    d["avg"] = d.atr.rolling(20).mean()
    d["fast"] = ta.trend.ema_indicator(c, EMA_FAST)
    d["slow"] = ta.trend.ema_indicator(c, EMA_SLOW)
    d["macd"] = ta.trend.macd(c)
    d["histogram"] = ta.trend.macd_diff(c)
    d["change"] = d.histogram.diff()
    d["rsi"] = ta.momentum.rsi(c)
    return d


def classify(r, source):
    ratio = float(r.atr / r.avg) if r.avg > 0 else 1
    up = bool(r.Close > r.fast)
    trend = bool(r.fast > r.slow)
    bull = bool(r.macd > 0 and r.change > 0)
    bear = bool(r.macd < 0 and r.change < 0)
    regime = "NEUTRAL"
    if ratio >= ATR_VOLATILE_MULTIPLIER:
        regime = "VOLATILE"
    elif r.adx > ADX_TREND_THRESHOLD:
        if sum([up, trend, bull, r.rsi > 50]) >= 2:
            regime = "BULLISH"
        elif sum([not up, not trend, bear, r.rsi < 50]) >= 2:
            regime = "BEARISH"
    m = dict(
        adx=float(r.adx),
        atr=float(r.atr),
        atr_ratio=ratio,
        current_price=float(r.Close),
        ema_fast=float(r.fast),
        ema_slow=float(r.slow),
        ema_bullish=trend,
        price_above_ema=up,
        macd=float(r.macd),
        macd_bullish=bull,
        macd_bearish=bear,
        rsi=float(r.rsi),
    )
    return dict(
        regime=regime,
        data_source=source,
        metrics=m,
        confidence=min(1, float(r.adx) / 50),
        reason=f"{regime} · ADX {r.adx:.1f} · RSI {r.rsi:.1f}",
    )


def run(allow_partial=False):
    try:
        d = data_service.get_historical_bars(
            UNDERLYING, days=LOOKBACK_DAYS
        ).sort_index()
        now = datetime.now(NY)
        eligible = [now.date() - timedelta(days=i) for i in range(10)]
        last = next(
            t
            for t in eligible
            if t in sessions(t.year)
            and (allow_partial or sessions(t.year)[t][1] <= now)
        )
        d = d[d.index.date <= last]
        if (
            d.attrs.get("source") != "STALE"
            and len(d) >= max(35, EMA_SLOW)
            and d.index[-1].date() == last
            and d.index.is_unique
        ):
            r = features(d).iloc[-1]
            if not r.isna().any() and r.Close > 0:
                return classify(r, d.attrs.get("source", "historical_bars"))
    except Exception:
        pass
    return dict(
        regime="NO_TRADE",
        signal="NO_TRADE",
        metrics={},
        confidence=0,
        data_source="OFFLINE",
        reason="Missing, partial or stale daily bars",
    )
