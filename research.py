"""Walk-forward comparison of long-only strategies on historical daily bars."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


def load_bars(path):
    bars = pd.read_csv(path, usecols=["Date", "Open", "Close"])
    bars["Date"] = pd.to_datetime(bars["Date"], format="%Y-%m-%d", errors="raise")
    bars = bars.set_index("Date").sort_index()
    prices = bars[["Open", "Close"]].apply(pd.to_numeric, errors="raise")
    if bars.index.has_duplicates or not np.isfinite(prices).all().all() or (prices <= 0).any().any():
        raise ValueError(f"{path}: dates must be unique and prices finite and positive")
    return prices


def market_features(bars):
    close = bars["Close"]
    previous_close = close.shift(1)
    mean = close.rolling(20).mean().shift(1)
    momentum = close.pct_change(20).shift(1)
    dip = close.pct_change(5).shift(1)
    signals = pd.DataFrame({
        "cash": 0.0,
        "buy_and_hold": 1.0,
        "trend_following": previous_close.gt(mean).astype(float),
        "momentum": momentum.gt(0).astype(float),
        "short_term_reversal": dip.lt(-0.02).astype(float),
    }, index=bars.index)
    next_open_return = bars["Open"].shift(-1).div(bars["Open"]).sub(1)
    return signals.iloc[21:-1], next_open_return.iloc[21:-1]


def net_returns(weights, market_returns, cost, close_position=False):
    turnover = weights.diff().abs()
    turnover.iloc[0] = weights.iloc[0].abs()
    if close_position:
        turnover.iloc[-1] += weights.iloc[-1].abs()
    return (weights * market_returns - cost * turnover).mean(axis=1)


def metrics(returns):
    equity = (1 + returns).cumprod()
    peak = equity.cummax().clip(lower=1)
    return {
        "total_return_pct": round(float((equity.iloc[-1] - 1) * 100), 4),
        "max_drawdown_pct": round(float((1 - equity.div(peak)).max() * 100), 4),
    }


def evaluate(paths, train_days=126, test_days=21, cost_bps=10, exposure=0.25):
    if train_days < 2 or test_days < 1 or not 0 <= cost_bps <= 100 or not 0 < exposure <= 1:
        raise ValueError("Invalid window, transaction cost, or exposure")
    if len(paths) < 2 or len({path.stem for path in paths}) != len(paths):
        raise ValueError("Provide at least two CSVs with distinct symbol filenames")
    bars = {path.stem: load_bars(path) for path in paths}
    shared_dates = next(iter(bars.values())).index
    for frame in bars.values():
        shared_dates = shared_dates.intersection(frame.index)
    data = {symbol: market_features(frame.loc[shared_dates]) for symbol, frame in bars.items()}
    market = pd.concat({symbol: returns for symbol, (_, returns) in data.items()}, axis=1).dropna()
    if len(market) < train_days + test_days + 1:
        raise ValueError("Insufficient overlapping market history for one complete fold")
    signals = {
        name: pd.DataFrame({symbol: frame[name] for symbol, (frame, _) in data.items()})
        .loc[market.index].mul(exposure)
        for name in next(iter(data.values()))[0].columns
    }
    cost = cost_bps / 10_000
    folds = []
    selected_weights = []
    test_market = []
    names = list(signals)
    for start in range(train_days + 1, len(market) - test_days + 1, test_days):
        train = market.iloc[start - train_days - 1:start - 1]
        test = market.iloc[start:start + test_days]
        scores = {
            name: metrics(net_returns(weights.loc[train.index], train, cost, close_position=True))
            for name, weights in signals.items()
        }
        # Select using past observations only. Penalize losses from peak equity.
        best = max(names, key=lambda name: scores[name]["total_return_pct"] - scores[name]["max_drawdown_pct"])
        selected_weights.append(signals[best].loc[test.index])
        test_market.append(test)
        folds.append({"train_end": train.index[-1].date().isoformat(),
                      "test_start": test.index[0].date().isoformat(),
                      "test_end": test.index[-1].date().isoformat(), "selected": best})

    holdout = pd.concat(test_market)
    results = {
        name: metrics(net_returns(weights.loc[holdout.index], holdout, cost, close_position=True))
        for name, weights in signals.items()
    }
    results["walk_forward_selector"] = metrics(
        net_returns(pd.concat(selected_weights), holdout, cost, close_position=True)
    )
    return {"symbols": list(data), "cost_bps_per_side": cost_bps,
            "max_gross_exposure": exposure, "test_days": len(holdout),
            "folds": folds, "out_of_sample": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csvs", nargs="+", type=Path, help="One Date,Open,Close CSV per symbol")
    parser.add_argument("--train-days", type=int, default=126)
    parser.add_argument("--test-days", type=int, default=21)
    parser.add_argument("--cost-bps", type=float, default=10)
    parser.add_argument("--exposure", type=float, default=0.25)
    args = parser.parse_args()
    try:
        report = evaluate(args.csvs, args.train_days, args.test_days, args.cost_bps, args.exposure)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
