import pytest
from signal_research import validate_score, break_even, walk_forward, report

def test_quote_and_timestamp():
    args=dict(asset="SPY",model_version="test-v1",cutoff="2025-01-01T00:00:00Z",
              published_at="2026-12-17T00:00:00Z",observed_at="2026-12-17T00:00:01Z",
              scored_at="2026-12-17T00:00:02Z")
    source="SPY guidance raised"
    result=dict(score=1,relevance=1,quote="guidance raised")
    item=validate_score(source,result,**args)
    assert item["post_cutoff"] and item["signal"]>0
    assert validate_score(source,result,previous_hashes=[item["document_hash"]],**args)["signal"]==0
    with pytest.raises(ValueError):validate_score(source,dict(result,quote="invented"),**args)
    with pytest.raises(ValueError):validate_score(source,dict(result,order="BUY"),**args)
    with pytest.raises(ValueError):validate_score(source,result,**dict(args,observed_at="2028-01-01T00:00:00Z"))

def test_break_even():
    assert break_even(1,1,.1)==.55

def test_future_outcome_cannot_calibrate():
    rows=[dict(entry="2026-01-01",exit="2026-01-05",conviction_score=85,pnl=10),
          dict(entry="2026-01-07",exit="2026-01-09",conviction_score=85,pnl=-100)]
    result=walk_forward(rows,min_samples=1)
    assert result[1]["history"]["count"]==0 and result[1]["decision"]=="ABSTAIN"

def test_offline_report():
    r=report()
    assert r["full_sample"]["count"]==73 and r["eligible"]+r["abstained"]==73
    assert not r["execution_enabled"]
