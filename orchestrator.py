"""Shared CLI, API and MCP staging. Human consent is never an MCP tool."""

import math
from agents import scout_agent, quant_agent, data_service
from agents.risk_engine import risk_engine
from brokers import AlpacaOptionsAdapter
from monitor import monitor, render_dashboard
from consent_gate import Denied
import consent_gate, audit
from reflections import recent, sync

adapter = AlpacaOptionsAdapter()


def _get_portfolio_state():
    a = data_service.get_account_info()
    if (
        a.get("data_health") != "LIVE"
        or not all(math.isfinite(a[k]) for k in ("equity", "daily_pnl", "buying_power"))
        or a["equity"] <= 0
        or not monitor.reconcile()
    ):
        return dict(
            data_health="STALE" if a.get("data_health") == "LIVE" else "OFFLINE",
            account_data_available=False,
        )
    positions = monitor.get_open_positions()
    risk_engine.update_equity(a["equity"])
    risk_engine.update_daily_pnl(a["daily_pnl"] - risk_engine._daily_pnl)
    return dict(
        a,
        account_data_available=True,
        open_positions=positions,
        open_position_count=len(positions),
        current_portfolio_exposure=sum(p["max_loss"] for p in positions),
    )


def run_pipeline_web():
    portfolio = _get_portfolio_state()
    if not portfolio["account_data_available"]:
        return dict(decision="NO_TRADE", data_source=portfolio["data_health"])
    sig = scout_agent.run()
    sync()
    previous = recent()
    p = quant_agent.run(sig, portfolio)
    result = dict(
        regime=sig, proposal=p, decision=p["signal"], previous_outcomes=previous
    )
    if p["signal"] != "PROPOSE":
        return result
    p["metrics"] = sig["metrics"]
    verdict = risk_engine.check(p, portfolio)
    result.update(risk_check=verdict, decision="REJECT")
    if not verdict["all_passed"]:
        return result
    n = consent_gate.stage(p)
    audit.log_signal(sig, n)
    audit.log_proposal(p, n)
    audit.log_risk_check(verdict, n)
    result.update(
        trade_number=n,
        decision="AWAITING_CONSENT",
        thesis=dict(what_happening=sig["reason"], why_now=p["structure"]),
    )
    return result


def validate(p):
    a = _get_portfolio_state()
    if not a.get("account_data_available"):
        raise Denied(503, "Account or positions unavailable")
    try:
        fresh, verdict = adapter.verify(p, a, risk_engine)
    except ValueError as exc:
        raise Denied(409, str(exc)) from exc
    if (
        not verdict["all_passed"]
        or len(verdict["checks"]) != 12
        or fresh["total_risk_proposed"] > a["buying_power"]
    ):
        raise Denied(409, "Risk changed")
    return fresh


def decide(n, decision, reason=""):
    p = consent_gate.claim(n, decision, validate)
    consent = dict(decision=decision, reason=reason, proposal_id=p["proposal_id"])
    audit.log_consent(consent, n)
    if decision == "REJECT":
        return dict(status="REJECT")
    r = adapter.submit(p, consent, n)
    audit.log_execution(r, n)
    if r["status"] == "FILLED":
        monitor.add_position(p, r, n)
    consent_gate.finish(n, r["status"])
    if r["status"] not in ("FILLED", "DRY_RUN"):
        raise Denied(502, "Broker fill unconfirmed")
    return r


def run_pipeline():
    result = run_pipeline_web()
    if result.get("trade_number"):
        print(result)
        decision = (
            "APPROVE"
            if input("Type APPROVE to proceed: ").strip() == "APPROVE"
            else "REJECT"
        )
        result["execution"] = decide(result["trade_number"], decision)
    return result


def run_monitor_check():
    return monitor.check_positions()


def run_dashboard():
    render_dashboard(monitor)


def run_summary():
    print(audit.get_trade_summary())
