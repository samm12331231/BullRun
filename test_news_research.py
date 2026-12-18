import pandas as pd
from news_research import build_features, word_score, EMBARGO_SESSIONS
import backtest

def test_conservative_news_availability():
    dates=pd.to_datetime(["2022-01-03","2022-01-04","2022-01-05","2022-01-06","2022-01-07","2022-01-10"])
    bars=pd.DataFrame({"Open":[100]*6},index=dates)
    news=pd.DataFrame({"date":pd.to_datetime(["2022-01-03"]),"Headline":["Markets rise"]})
    frame=build_features(bars,news)
    assert list(frame["count"])==[0,0,1,0,0,0]
    assert word_score("rise")>0>word_score("loss")
    assert EMBARGO_SESSIONS>=5

def test_filter_abstention():
    data=backtest.fetch_data().iloc[:140]
    curve,trades=backtest.simulate(data,entry_filter=lambda *_:False)
    assert not trades and all(x==backtest.START for x in curve)
