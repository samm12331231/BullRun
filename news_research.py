"""Historical text classifier experiment with conservative date-only availability."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.metrics import balanced_accuracy_score

import backtest
from signal_research import payoff_summary, report

ROOT = Path(__file__).parent
SOURCE = "https://github.com/jeffmeredith/stock-news-headlines"
POSITIVE = set("gains gain rise rises rally growth beat beats strong higher upgrade upgrades expansion profit bullish".split())
NEGATIVE = set("loss losses fall falls slump recession weak lower downgrade downgrades inflation cuts bearish layoffs".split())
MODEL = "TF-IDF unigram+bigram / logistic regression C=0.1"
EMBARGO_SESSIONS = 10

def archive(path):
    raw = pd.read_csv(path, usecols=["Date", "Headline"]).dropna()
    raw["date"] = pd.to_datetime(raw.Date, format="%Y/%m/%d", errors="raise")
    raw = raw.sort_values("date", kind="stable")
    raw["normalized"] = raw.Headline.str.lower().str.replace(r"\s+", " ", regex=True).str.strip()
    raw = raw.drop_duplicates("normalized")
    return raw[["date","Headline"]]

def word_score(text):
    tokens=re.findall(r"[a-z]+",text.lower())
    return (sum(t in POSITIVE for t in tokens)-sum(t in NEGATIVE for t in tokens))/max(1,len(tokens))

def build_features(bars, headlines):
    # A date-only record becomes usable at the first session at least two calendar days later.
    # Never use article content or dataset price labels.
    rows={}
    for date, group in headlines.groupby("date"):
        index=bars.index.searchsorted(date+pd.Timedelta(days=2))
        if index<len(bars):
            rows.setdefault(bars.index[index],[]).extend(group.Headline.tolist())
    frame=pd.DataFrame(index=bars.index)
    frame["text"]=["\n".join(rows.get(day,[])) for day in frame.index]
    frame["count"]=[len(rows.get(day,[])) for day in frame.index]
    frame["lexicon"]=frame.text.map(word_score)
    frame["forward"]=bars.Open.shift(-5)/bars.Open-1
    return frame

def walk_forward(frame, start, end):
    scores=[]
    # Refit at monthly boundaries with a ten-session gap, longer than the five-session label.
    for month, block in frame.loc[start:end].groupby(pd.Grouper(freq="MS")):
        if block.empty:continue
        index=frame.index.get_loc(block.index[0])
        train=frame.iloc[:max(0,index-EMBARGO_SESSIONS)]
        train=train.loc[(train["count"]>0)&train.forward.notna()].tail(252)
        eligible=block.loc[block["count"]>0]
        if len(train)<100 or len(eligible)==0 or (train.forward>0).nunique()<2:continue
        model=make_pipeline(TfidfVectorizer(ngram_range=(1,2),min_df=3,max_features=12000,sublinear_tf=True),LogisticRegression(C=.1,max_iter=1000,random_state=731))
        model.fit(train.text,train.forward>0)
        probabilities=model.predict_proba(eligible.text)[:,1]
        for (day,row),probability in zip(eligible.iterrows(),probabilities):
            if pd.isna(row.forward):continue
            scores.append(dict(date=str(day.date()),training_end=str(train.index[-1].date()),
                               headline_count=int(row["count"]),score=float(2*probability-1),
                               probability_up=float(probability),lexicon=float(row.lexicon),
                               forward_return=float(row.forward)))
    return scores

def run(path):
    headlines=archive(path)
    bars=backtest.fetch_data()
    features=build_features(bars,headlines)
    # Coverage ends before 2024. Keep a common fixed test window and preceding warmup.
    start,end="2022-01-03","2023-12-22"
    scores=walk_forward(features,start,end)
    if not scores:raise ValueError("No eligible out-of-sample news scores")
    by_day={x["date"]:x for x in scores}
    def rule(which):
        def check(day,regime):
            row=by_day.get(str(day))
            if row is None:return False
            value=row[which]
            return (value>0 and regime=="BULLISH") or (value<0 and regime=="BEARISH")
        return check
    test=bars.loc[:end]
    start_index=test.index.searchsorted(pd.Timestamp(start))
    results={}
    curves={}
    for name,entry_filter in [("original",None),("text_model",rule("score")),("word_count",rule("lexicon"))]:
        equity,trades=backtest.simulate(test,entry_filter=entry_filter,start_index=start_index)
        results[name]={**backtest.stats(equity,trades),**payoff_summary(trades)}
        curves[name]=equity
    points=[dict(date=str(day.date()),**{name:curve[i] for name,curve in curves.items()})
            for i,day in enumerate(test.index[start_index-1:])]
    labels=[x["forward_return"]>0 for x in scores]
    guesses=[x["score"]>0 for x in scores]
    return dict(source=SOURCE,archive_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                news_rows=len(headlines),news_start=str(headlines.date.min().date()),news_end=str(headlines.date.max().date()),
                date_precision="calendar date; two-calendar-day availability delay",
                model=MODEL,training="Expanding monthly refits; latest 252 eligible sessions",embargo_sessions=EMBARGO_SESSIONS,
                start=start,end=end,scored_sessions=len(scores),balanced_accuracy=float(balanced_accuracy_score(labels,guesses)),
                methods=results,equity_curve=points,scores=scores,
                edge_vs_original=results["text_model"]["return_pct"]-results["original"]["return_pct"],
                edge_vs_word_count=results["text_model"]["return_pct"]-results["word_count"]["return_pct"],
                execution_enabled=False,prior_research=report())

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    args=parser.parse_args()
    result=run(args.archive)
    raw=json.dumps(result,indent=2,allow_nan=False)
    (ROOT/"results/news_research.json").write_text(raw)
    (ROOT/"dashboard/public/news_research.json").write_text(raw)
    print(json.dumps({k:v for k,v in result.items() if k not in ("equity_curve","scores","prior_research")},indent=2))
