"""Daily walk-forward simulation. VIX is a proxy, not contract-level IV."""

from datetime import datetime, timedelta, date, time
from collections import Counter
from pathlib import Path
from statistics import NormalDist
import math, json, random, hashlib
import pandas as pd
import numpy as np
from agents import scout_agent as scout, quant_agent as quant
from agents.risk_engine import RiskEngine, NY, sessions
from config import RISK_LIMITS as L

ROOT = Path(__file__).parent
START = 100000.0
HALF = 0.02
FEE = 0.65 * 2
N = NormalDist()


def bs(s, k, days, iv, call):
    """Zero carry, per share, theta/day and vega/volatility point."""
    sign = 1 if call else -1
    if days <= 0:
        return max(0, sign * (s - k)), sign * int(sign * (s - k) > 0), 0.0, 0.0, 0.0
    t = days / 365
    v = iv * math.sqrt(t)
    d = math.log(s / k) / v + v / 2
    return (
        sign * (s * N.cdf(sign * d) - k * N.cdf(sign * (d - v))),
        sign * N.cdf(sign * d),
        N.pdf(d) / (s * v),
        -s * N.pdf(d) * iv / (2 * math.sqrt(t) * 365),
        s * N.pdf(d) * math.sqrt(t) / 100,
    )


def chain(s, iv, now, call):
    rows = []
    for days in range(L.min_dte, L.max_dte + 1):
        exp = now.date() + timedelta(days=days)
        if exp.weekday() != 4 or exp not in sessions(exp.year):
            continue
        for k in range(round(s) - 28, round(s) + 29):
            price, delta, gamma, theta, vega = bs(s, k, days + 0.27, iv, call)
            if not 0.24 < abs(delta) < 0.66:
                continue
            rows.append(
                dict(
                    strike=k,
                    expiry=str(exp),
                    dte=days,
                    symbol=f"SPY{exp:%y%m%d}{'C' if call else 'P'}{k*1000:08}",
                    type="call" if call else "put",
                    timestamp=now.isoformat(),
                    bid=round(price - HALF, 2),
                    ask=round(price + HALF, 2),
                    delta=delta,
                    gamma=gamma,
                    theta=theta,
                    vega=vega,
                    implied_volatility=iv,
                )
            )
    return rows


def mark(p, s, days, iv):
    a, b = [
        bs(s, p[k]["strike"], days, iv, p[k]["type"] == "call")
        for k in ("long_leg", "short_leg")
    ]
    w = p["spread_width"]
    credit = p["net_debit"] < 0
    return max(-w * credit, min(w * (not credit), a[0] - b[0])), a[1]


def exit_rule(low, high, p, days, held, delta):
    if low <= -L.stop_loss_pct * p["max_loss_per_contract"]:
        return "STOP"
    if high >= L.take_profit_pct * p["max_profit_per_contract"]:
        return "TARGET"
    if days < L.min_dte_exit:
        return "DTE"
    if abs(delta) < L.min_delta_exit:
        return "DELTA"
    if held >= L.max_hold_days:
        return "MAX_HOLD"


def stats(curve, trades=None):
    e = np.array(curve)
    r = np.diff(e) / e[:-1]
    down = np.minimum(r, 0)

    def annual(sd):
        return round(float(r.mean() / sd * math.sqrt(252)), 4) if sd else None

    result = dict(
        final_equity=round(float(e[-1]), 2),
        return_pct=round(float((e[-1] / e[0] - 1) * 100), 3),
        sharpe=annual(r.std(ddof=1)),
        sortino=annual(math.sqrt(np.mean(down**2))),
        max_drawdown_pct=round(
            float((e / np.maximum.accumulate(e) - 1).min() * 100), 3
        ),
    )
    if trades is None:
        return result
    pnls = [x["pnl"] for x in trades]
    loss = -sum(min(0, x) for x in pnls)
    buckets = {}
    for start, label in zip([60, 70, 80, 90], ["60-69", "70-79", "80-89", "90+"]):
        group = [
            x
            for x in trades
            if start <= x["conviction_score"] < (start + 10 if start < 90 else 101)
        ]
        buckets[label] = dict(
            count=len(group),
            win_rate=(
                round(sum(x["pnl"] > 0 for x in group) / len(group), 4)
                if group
                else None
            ),
        )
    result.update(
        trade_count=len(trades),
        profit_factor=round(sum(max(0, x) for x in pnls) / loss, 4) if loss else None,
        exit_reason_counts=dict(Counter(x["exit_reason"] for x in trades)),
        win_rate_by_conviction=buckets,
    )
    return result


def fetch_data():
    bars = pd.read_csv(ROOT / "SPY-ohlc.csv", index_col=0, parse_dates=True)
    vix = pd.read_csv(ROOT / "VIX.csv", index_col=0, parse_dates=True) / 100
    d = scout.features(bars).join(vix)
    if (
        d[["OPEN", "CLOSE"]].isna().any().any()
        or not d.index.is_monotonic_increasing
        or not d.index.is_unique
    ):
        raise ValueError("Missing or unordered observations")
    return d


def simulate(d, baseline=False, *, entry_filter=None, start_index=90):
    rng = random.Random(731)
    cash = START
    curve = [cash]
    trades = []
    p = None
    engine = RiskEngine(
        clock=lambda: now, earnings=lambda *a, **kw: dict(has_earnings=False)
    )
    engine.limits = L.model_copy(
        update={"market_guard_start_min": 0}
    )  # historical opening auction only
    for i in range(start_index, len(d)):
        r = d.iloc[i]
        day = r.name.date()
        prev = d.iloc[i - 1]
        now = datetime.combine(day, time(9, 30), NY)
        engine.update_equity(curve[-1])
        if p is None and i < len(d) - 1:
            sig = scout.classify(prev, "SPY OHLC")
            if baseline:
                sig["regime"] = rng.choice(["BULLISH", "BEARISH", "NEUTRAL"])
            if sig["regime"] in ("BULLISH", "BEARISH") and (entry_filter is None or entry_filter(day, sig["regime"])):
                iv = quant.iv_stats([*d.CLOSE.iloc[max(0, i - 251) : i], r.OPEN])
                call = (sig["regime"] == "BULLISH") != (iv[0] > 50)
                account = dict(
                    equity=cash,
                    open_positions=[],
                    open_position_count=0,
                    current_portfolio_exposure=0,
                )
                proposal = quant.run(
                    sig, account, chain=chain(r.Open, r.OPEN, now, call), now=now, iv=iv
                )
                if proposal["signal"] == "PROPOSE":
                    qty = min(2, proposal["quantity"])
                    proposal.update(
                        quantity=qty,
                        total_risk_proposed=qty * proposal["max_loss_per_contract"],
                        recommended_contracts=qty,
                        max_loss=qty * proposal["max_loss_per_contract"],
                        max_profit=qty * proposal["max_profit_per_contract"],
                        current_price=float(r.Open),
                    )
                    verdict = engine.check(proposal, account)
                    cost = proposal["total_risk_proposed"]
                    if verdict["all_passed"] and cash >= cost + FEE * qty:
                        cash -= cost + FEE * qty
                        p = dict(
                            proposal,
                            entry=str(day),
                            signal_date=str(prev.name.date()),
                            inputs=sig["metrics"],
                            gates=verdict["checks"],
                            thesis=sig["reason"]
                            + " · "
                            + proposal["structure"].replace("_", " ").lower(),
                            quote_age=0,
                            fill_price=proposal["net_debit"],
                            slippage=round(proposal["net_debit"] - proposal["mid"], 4),
                        )
        equity = cash
        if p:
            days = (date.fromisoformat(p["expiry"]) - day).days
            held = (day - date.fromisoformat(p["entry"])).days
            mid, delta = mark(p, r.Close, days, r.CLOSE)
            # Intraday extrema use opening IV. Gaps through stops fill at the worse open.
            opened = mark(p, r.Open, days + 0.27, r.OPEN)[0]
            values = [opened, mid] + [
                mark(p, s, days + 0.135, r.OPEN)[0] for s in (r.Low, r.High)
            ]
            entry = p["net_debit"]
            reason = exit_rule(
                (min(values) - entry) * 100,
                (max(values) - entry) * 100,
                p,
                days,
                held,
                delta,
            )
            if i == len(d) - 1 and not reason:
                reason = "END"
            equity = cash + cost + (mid - entry) * qty * 100
            if reason:
                if reason == "STOP":
                    mid = min(
                        opened,
                        entry - L.stop_loss_pct * p["max_loss_per_contract"] / 100,
                    )
                elif reason == "TARGET":
                    mid = entry + L.take_profit_pct * p["max_profit_per_contract"] / 100
                fill = mid - 2 * HALF
                realized = (fill - entry) * qty * 100 - FEE * qty
                cash += cost + realized
                equity = cash
                trades.append(
                    dict(
                        p,
                        exit=str(day),
                        exit_reason=reason,
                        exit_fill=round(fill, 4),
                        pnl=round(realized - FEE * qty, 2),
                        fees=2 * FEE * qty,
                    )
                )
                p = None
        engine.update_equity(equity)
        curve.append(round(equity, 2))
    return curve, trades


def run_backtest():
    d = fetch_data()
    curve, trades = simulate(d)
    random_curve, random_trades = simulate(d, True)
    data = d.iloc[89:]
    spy = (START * data.Close / data.Close.iloc[0]).round(2).tolist()
    summary = dict(
        start=str(data.index[0].date()),
        end=str(data.index[-1].date()),
        sessions=len(data),
        strategy=stats(curve, trades),
        spy=stats(spy),
        random_entry=stats(random_curve, random_trades),
    )
    points = [
        dict(
            date=str(t.date()),
            equity=e,
            spy=b,
            random=a,
            drawdown=round(100 * (e / h - 1), 4),
        )
        for t, e, b, a, h in zip(
            data.index, curve, spy, random_curve, np.maximum.accumulate(curve)
        )
    ]
    return dict(
        summary=summary, equity_curve=points, trades=trades, random_trades=random_trades
    )


def publish(result):
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    public = ROOT / "dashboard/public"
    raw = json.dumps(result, allow_nan=False, indent=2)
    (out / "backtest_results.json").write_text(raw)
    (public / "backtest_results.json").write_text(
        json.dumps(result, separators=(",", ":"))
    )
    d = fetch_data()
    btc = pd.read_csv(ROOT / "BTC-USD-ohlc.csv", index_col=0, parse_dates=True)
    events = []
    prev = "GENESIS"
    for n, t in enumerate(result["trades"]):
        for kind in ["entry", "exit"]:
            event = dict(
                sequence=len(events) + 1,
                previous_hash=prev,
                date=t[kind],
                event=kind,
                trade=n,
                record=(
                    t
                    if kind == "exit"
                    else {
                        k: v
                        for k, v in t.items()
                        if k not in ("exit", "exit_fill", "exit_reason", "pnl")
                    }
                ),
            )
            prev = hashlib.sha256(
                json.dumps(event, sort_keys=True).encode()
            ).hexdigest()
            events.append(dict(event, hash=prev))

    def bars(frame):
        return [
            dict(time=str(i.date()), open=r.Open, high=r.High, low=r.Low, close=r.Close)
            for i, r in frame.iterrows()
        ]

    curves = []
    for p in result["trades"]:
        spot = p["current_price"]
        a = p["long_leg"]
        b = p["short_leg"]
        prices = np.linspace(
            min(a["strike"], b["strike"]) - 10, max(a["strike"], b["strike"]) + 10, 81
        )
        points = []
        for price in prices:
            point = {"spot": round(float(price), 2)}
            for key, days in [
                ("today", p["dte"] + 0.27),
                ("week", max(0, p["dte"] - 7 + 0.27)),
                ("expiry", 0),
            ]:
                value = mark(p, price, days, a["implied_volatility"])[0]
                point[key] = round((value - p["net_debit"]) * 100 * p["quantity"], 2)
            points.append(point)
        curves.append(points)
    (public / "replay_session.json").write_text(
        json.dumps(
            dict(
                curves=curves,
                source="Historical bars / simulated options and fills",
                events=events,
                SPY=bars(d),
                BTC=bars(btc),
            ),
            allow_nan=False,
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    result = run_backtest()
    publish(result)
    print(json.dumps(result["summary"], indent=2))
