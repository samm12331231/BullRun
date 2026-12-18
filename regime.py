"""Classify next-session volatility using time-ordered daily bars."""
from pathlib import Path
import argparse
import json
import math
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from research import load_bars, metrics

def describe(path: Path):
    close = load_bars(path)["Close"]
    returns = close.pct_change()
    features = pd.DataFrame({"momentum_5":close.pct_change(5), "volatility_20":returns.rolling(20).std()})
    features["next_return"] = returns.shift(-1)
    labelled = features.dropna()
    split = int(len(labelled)*0.7)
    if split < 80 or len(labelled)-split < 30:
        raise ValueError("At least 30 holdout sessions and 80 training sessions are required")
    training, holdout = labelled.iloc[:split], labelled.iloc[split:]
    columns = ["momentum_5", "volatility_20"]
    threshold = training["next_return"].abs().quantile(0.75)
    model = make_pipeline(StandardScaler(),LogisticRegression(random_state=0))
    model.fit(training[columns],training["next_return"].abs().gt(threshold))
    probability = model.predict_proba(holdout[columns])[:,1]
    # Historical comparison of a simple equity filter, separate from options execution.
    baseline = holdout["next_return"]
    filtered = baseline.where(probability<0.5,0.0)

    def statistics(series):
        result = metrics(series)
        result["annualized_sharpe_zero_rf"] = float(series.mean()/series.std()*math.sqrt(252)) if series.std()>0 else None
        return result

    return {
        "training_sessions":len(training),
        "holdout_sessions":len(holdout),
        "latest_bar":str(close.index[-1].date()),
        "next_session_high_volatility_probability":float(model.predict_proba(features[columns].iloc[[-1]])[0,1]),
        "underlying_buy_and_hold":statistics(baseline),
        "volatility_filtered_underlying":statistics(filtered),
    }

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bars", type=Path)
    print(json.dumps(describe(parser.parse_args().bars),indent=2))
