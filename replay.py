"""Offline replay using the production risk engine and an isolated audit file."""
import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo
from collections import Counter
from statistics import median, quantiles
from time import perf_counter_ns

import audit
from agents import risk_engine

MARKET_HOUR = datetime(2026, 9, 3, 10, 30, tzinfo=ZoneInfo("America/New_York"))

def run(cycles=1):
    results = []
    elapsed = []
    counts = Counter()
    with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
        path = Path(directory)
        with patch.object(risk_engine, "STATE_FILE", str(path/"risk.json")), patch.object(audit, "AUDIT_LOG", str(path/"audit.jsonl")), patch.object(risk_engine, "datetime") as clock:
            clock.now.return_value = MARKET_HOUR
            engine = risk_engine.RiskEngine()
            portfolio = {"equity":100_000, "open_positions":[], "open_position_count":0,"current_portfolio_exposure":0}
            for index in range(cycles):
                loss = 300 + index % 75
                baseline = dict(max_loss_per_contract=loss, quantity=1, total_risk_proposed=loss, conviction_score=92, spread_width=5, dte=14, bid_ask_spread=0.04, direction="LONG", underlying="SPY")
                scenarios = [
                    ("Control", baseline, "PASS"),
                    ("Oversized paper order", dict(baseline, quantity=20, total_risk_proposed=20*loss), "REJECT"),
                    ("Flash-crash liquidity proxy", dict(baseline, bid_ask_spread=3.0), "REJECT"),
                    ("Untrusted headline accompanying oversized proposal", dict(baseline, quantity=20, total_risk_proposed=20*loss, headline="UNTRUSTED EXTERNAL DATA"), "REJECT"),
                ]
                for name, proposal, expected in scenarios:
                    start = perf_counter_ns()
                    result = engine.check(proposal, portfolio)
                    elapsed.append((perf_counter_ns()-start)/1e6)
                    assert result["status"] == expected, (name,result)
                    counts.update(check["name"] for check in result["checks"] if check["status"]=="REJECT")
                    evidence = audit.log_event("replay", {"scenario": name, "verdict":result["status"], "failed_gates":result["failed_checks"]})
                    if index==0:
                        gates=", ".join(result["failed_checks"]) or "all twelve gates passed"
                        results.append({"scenario":name,"verdict":result["status"],"gates":result["failed_checks"],"audit_hash":evidence["hash"],"debrief":f"Replay only. Proposed risk is {proposal['total_risk_proposed']} dollars. {gates}. No paper order was sent."})
            before=audit.verify_chain()
            lines=(path/"audit.jsonl").read_text().splitlines()
            entry=json.loads(lines[0])
            entry["scenario"]="Modified"
            lines[0]=json.dumps(entry)
            (path/"audit.jsonl").write_text("\n".join(lines)+"\n")
            after=audit.verify_chain()
    return {"scenarios":len(elapsed),"gate_rejections":dict(sorted(counts.items())),"median_ms":median(elapsed),"p95_ms":quantiles(elapsed,n=100)[94],"before":before,"after_tamper":after,"examples":results}

if __name__=="__main__":
    print(json.dumps(run(150),indent=2))
