import pytest
from agents import quant_agent as q, scout_agent
from datetime import datetime, timedelta
from agents.risk_engine import NY

now = datetime(2026, 9, 3, 11, tzinfo=NY)


def option(k, d, price, days=15):
    return dict(
        type="call",
        strike=k,
        delta=d,
        dte=days,
        expiry=str((now + timedelta(days=days)).date()),
        timestamp=now.isoformat(),
        bid=price - 0.02,
        ask=price + 0.02,
        symbol=str(k),
    )


@pytest.mark.parametrize(
    "bad",
    [
        dict(delta=None),
        dict(ask=0),
        dict(bid=0),
        dict(ask=0.01),
        dict(timestamp=(now - timedelta(minutes=2)).isoformat()),
        dict(strike=110),
        dict(expiry="2026-09-19", dte=16),
    ],
)
def test_bad_quotes_or_diagonal(bad):
    assert (
        q.select(
            [option(100, 0.55, 4), dict(option(105, 0.32, 2), **bad)],
            100,
            "BULLISH",
            False,
            now,
        )["signal"]
        == "NO_TRADE"
    )


@pytest.mark.parametrize(
    "up,credit,expected",
    [
        (True, False, "BULL_CALL_SPREAD"),
        (False, False, "BEAR_PUT_SPREAD"),
        (True, True, "BULL_PUT_SPREAD"),
        (False, True, "BEAR_CALL_SPREAD"),
    ],
)
def test_structures(up, credit, expected):
    call = up != credit
    rows = (
        [option(100, 0.55, 4), option(105, 0.32, 2)]
        if call
        else [
            dict(option(100, -0.55, 4), type="put"),
            dict(option(95, -0.32, 2), type="put"),
        ]
    )
    p = q.select(rows, 100, "BULLISH" if up else "BEARISH", credit, now)
    assert p["structure"] == expected and (p["net_debit"] < 0) == credit
    assert p["max_loss_per_contract"] + p["max_profit_per_contract"] == 500


def test_bear_momentum():
    m = dict(
        ema_bullish=False, price_above_ema=False, macd_bearish=True, rsi=30, adx=35
    )
    p = q.select(
        [option(100, 0.55, 4), option(105, 0.32, 2)], 100, "BULLISH", False, now
    )
    assert (
        q._calculate_conviction(m, p, 15, "BEARISH")["breakdown"]["momentum_align"]
        == 100
    )
    assert q.iv_stats(range(22)) == (100, 100)
    assert q.run(dict(regime="BULLISH"))["signal"] == "NO_TRADE"


def test_feed_down(monkeypatch):
    monkeypatch.setattr(q.data_service, "get_historical_bars", lambda *a, **k: None)
    assert scout_agent.run()["signal"] == "NO_TRADE"


def test_partial_bar_filter(monkeypatch):
    import backtest

    data = backtest.fetch_data().iloc[:100][["Open", "High", "Low", "Close"]]

    class Clock(datetime):
        @classmethod
        def now(cls, *args):
            return datetime.combine(
                data.index[-1].date(), datetime.min.time(), tzinfo=NY
            ) + timedelta(hours=12)

    monkeypatch.setattr(scout_agent, "datetime", Clock)
    monkeypatch.setattr(q.data_service, "get_historical_bars", lambda *a, **k: data)
    assert scout_agent.run()["metrics"]["current_price"] == data.iloc[-2].Close
    assert (
        scout_agent.run(allow_partial=True)["metrics"]["current_price"]
        == data.iloc[-1].Close
    )
