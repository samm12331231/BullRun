from datetime import datetime
import pytest
import backtest as b
from agents.risk_engine import NY


def test_vertical_loses_and_is_capped():
    p = dict(
        long_leg=dict(strike=100, type="call"),
        short_leg=dict(strike=105, type="call"),
        net_debit=2,
        spread_width=5,
    )
    assert b.mark(p, 89, 0, 0.3)[0] == 0
    assert b.mark(p, 110, 0, 0.3)[0] == 5
    assert b.mark(p, 90, 8, 0.3)[0] < b.mark(p, 100, 8, 0.3)[0]
    assert b.bs(100, 100, 8, 0.3, True)[2] > 0 > b.bs(100, 100, 8, 0.3, True)[3]


def test_stop_precedes_target():
    assert (
        b.exit_rule(
            -55,
            200,
            dict(max_loss_per_contract=100, max_profit_per_contract=300),
            6,
            5,
            0.6,
        )
        == "STOP"
    )


def test_walk_forward_cash_and_alignment():
    d = b.fetch_data().iloc[:350]
    curve, trades = b.simulate(d)
    assert trades and all(
        t["signal_date"] < t["entry"] <= t["exit"] and t["fees"] == 2.60 * t["quantity"]
        for t in trades
    )
    assert curve[-1] == pytest.approx(b.START + sum(t["pnl"] for t in trades), abs=0.01)
    assert len(curve) == len(d) - 89


def test_mark_to_market():
    assert b.stats([100, 70, 101])["max_drawdown_pct"] == -30
