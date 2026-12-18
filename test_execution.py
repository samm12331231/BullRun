import pytest
from types import SimpleNamespace as Obj
import execution as ex, monitor, consent_gate as cg, audit, orchestrator as flow, api
from agents.risk_engine import RiskEngine
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(cg, "DB", tmp_path / "db")
    monkeypatch.setattr(audit, "AUDIT_LOG", str(tmp_path / "audit"))
    monkeypatch.setattr(ex.data_service, "_get_trading_client", lambda: None)
    monkeypatch.setattr(
        ex.data_service, "get_account_info", lambda: dict(data_health="OFFLINE")
    )
    monkeypatch.setattr(ex.time, "sleep", lambda x: None)
    monkeypatch.setattr(ex, "DRY_RUN", False)


def sample():
    return dict(
        proposal_id="test",
        expiry="2030-01-18",
        underlying="SPY",
        quantity=1,
        net_debit=2,
        spread_width=5,
        long_leg=dict(
            expiry="2030-01-18",
            strike=500,
            type="call",
            alpaca_symbol="SPY300118C00500000",
        ),
        short_leg=dict(
            expiry="2030-01-18",
            strike=505,
            type="call",
            alpaca_symbol="SPY300118C00505000",
        ),
    )


def order(d):
    return Obj(
        id="paper",
        status="filled",
        filled_avg_price=2,
        legs=[
            Obj(
                symbol=x["symbol"],
                status="filled",
                filled_qty=1,
                filled_avg_price=4 - i * 2,
            )
            for i, x in enumerate(d["legs"])
        ],
    )


def test_cancel_race_and_transient(monkeypatch):
    d = ex._build_order_details(sample())
    completed = order(d)
    partial = order(d)
    partial.status = "partially_filled"
    partial.legs[1].filled_qty = 0
    assert not ex._all_legs_filled(partial, d["legs"])
    calls = []

    class Client:
        def cancel_order_by_id(self, i):
            calls.append(i)

        def get_order_by_id(self, i, filter):
            assert filter.nested
            if len(calls) == 1:
                calls.append("timeout")
                raise TimeoutError
            return completed

    monkeypatch.setattr(ex, "POLL_TIMEOUT_SECONDS", 0)
    assert ex._poll_for_full_fill(Client(), "paper", d)["status"] == "FILLED"
    assert calls == ["paper", "timeout"]


def test_mleg_close_rejected_leg(monkeypatch):
    p = sample()
    d = ex._build_order_details(p, True)
    o = order(d)
    o.status = "rejected"
    o.legs[1].status = "rejected"
    o.legs[1].filled_qty = 0
    reqs = []

    class Missing(Exception):
        status_code = 404

    class Broker:
        def get_order_by_client_id(self, i):
            raise Missing()

        def submit_order(self, r):
            reqs.append(r)
            return o

        def get_order_by_id(self, i, filter):
            assert filter.nested
            return o

    monkeypatch.setattr(ex.data_service, "_get_trading_client", Broker)
    assert ex.close_position_alpaca(p)["status"] == "RECONCILE"
    assert len(reqs) == 1 and reqs[0].order_class.value == "mleg"
    assert [x.position_intent.value for x in reqs[0].legs] == [
        "sell_to_close",
        "buy_to_close",
    ]


def test_restart_reconcile_and_fill_prices(tmp_path, monkeypatch):
    engine = RiskEngine()
    f = tmp_path / "positions"
    m = monitor.PositionMonitor(f, engine)
    p = sample()
    m.add_position(
        p, dict(status="FILLED", order_id="test", receipt=dict(fill_price=1.85)), 2
    )
    m = monitor.PositionMonitor(f, engine)
    x = m.positions[0]
    assert x["entry_debit"] == 1.85
    monkeypatch.setattr(ex.data_service, "get_open_positions", lambda: [])
    assert not m.reconcile()
    monkeypatch.setattr(
        ex.data_service,
        "get_open_positions",
        lambda: [
            dict(symbol=p[k]["alpaca_symbol"], qty=q)
            for k, q in [("long_leg", 1), ("short_leg", -1)]
        ],
    )
    assert m.reconcile()
    monkeypatch.setattr(ex, "close_position_alpaca", lambda p: dict(status="FAILED"))
    assert m.close_position(x, "stop")["status"] == "OPEN"
    monkeypatch.setattr(
        ex,
        "close_position_alpaca",
        lambda p: dict(status="FILLED", receipt=dict(fill_price=1.05)),
    )
    assert (
        m.close_position(x, "stop")["realized_pnl"] == -80 and engine._daily_pnl == -80
    )
    assert audit.verify_chain()["chain_valid"]


def test_duplicate_approval(monkeypatch):
    p = sample()
    n = cg.stage(p)
    assert (
        ex._build_order_details(p)["client_order_id"]
        == ex._build_order_details(dict(p))["client_order_id"]
    )
    assert cg.claim(n, "APPROVE", lambda p: p) == p
    with pytest.raises(cg.Denied):
        cg.claim(n, "APPROVE", lambda p: p)


def test_expiry_and_revalidation(monkeypatch):
    n = cg.stage(sample())
    with pytest.raises(cg.Denied) as err:
        flow.decide(n, "APPROVE")
    assert err.value.code == 503 and not audit.get_trade_history()
    monkeypatch.setattr(cg, "TTL", -1)
    with pytest.raises(cg.Denied) as err:
        flow.decide(n, "APPROVE")
    assert err.value.code == 410 and not audit.get_trade_history()


def test_api_isolation_and_auth(monkeypatch):
    monkeypatch.delenv("BULLRUN_API_TOKEN", raising=False)
    with TestClient(api.app) as c:
        before = api.risk_engine._total_checked
        assert c.post("/api/scan").status_code == 503
        assert c.get("/api/health").json()["data_health"] == "OFFLINE"
        assert c.get("/api/risk-limits").json()["equity"] is None
        assert (
            c.get("/api/safety-challenge").json()["resized"]["proposal"]["quantity"]
            == 2
        )
        assert (
            c.get("/api/proof").status_code == 200
            and api.risk_engine._total_checked == before
        )
        assert c.get("/api/replay").json()["events"]
        assert c.get("/api/backtest").json()["summary"]["strategy"]["trade_count"] > 0


def test_crypto_uses_all_gates():
    from brokers import AlpacaCryptoAdapter
    from datetime import datetime
    from agents.risk_engine import NY

    a = AlpacaCryptoAdapter(
        lambda sym: dict(ask=50000, bid=49990, timestamp=datetime.now(NY))
    )
    p = dict(underlying="BTC/USD", limit=50100, quantity=0.01, conviction_score=95)
    account = dict(
        equity=50000,
        open_positions=[],
        open_position_count=0,
        current_portfolio_exposure=0,
    )
    normalized, v = a.verify(p, account, RiskEngine())
    assert (
        normalized["total_risk_proposed"] == 500
        and v["all_passed"]
        and len(v["checks"]) == 12
    )
    assert (
        "2% RULE"
        in a.verify(dict(p, quantity=1), account, RiskEngine())[1]["failed_checks"]
    )


def test_refuse_stale_requote_without_consuming(monkeypatch):
    n = cg.stage(sample())
    monkeypatch.setattr(
        flow, "_get_portfolio_state", lambda: dict(account_data_available=True)
    )
    monkeypatch.setattr(
        ex.data_service,
        "get_option_quote",
        lambda *a, **kw: dict(
            bid=1, ask=1.02, delta=0.56, timestamp="2020-01-01T12:00:00Z"
        ),
    )
    with pytest.raises(cg.Denied) as err:
        flow.decide(n, "APPROVE")
    assert err.value.code == 409 and not audit.get_trade_history()
    assert flow.decide(n, "REJECT")["status"] == "REJECT"


def test_tamper_detection():
    audit.log_event("TEST", {"qty": 1})
    audit.log_event("TEST", {"qty": 2})
    assert audit.verify_chain()["chain_valid"]
    from pathlib import Path

    path = Path(audit.AUDIT_LOG)
    path.write_text(path.read_text().replace('"qty": 1', '"qty": 9'))
    assert not audit.verify_chain()["chain_valid"]


def test_mcp_uses_shared_pipeline(monkeypatch):
    import mcp_server

    monkeypatch.setattr(
        flow, "run_pipeline_web", lambda: dict(decision="AWAITING_CONSENT")
    )
    assert (
        "AWAITING_CONSENT"
        in mcp_server.handle_tool_call("quant_options_scan", {})["content"][0]["text"]
    )


def test_partial_terminal_and_unknown_close(monkeypatch):
    d = ex._build_order_details(sample(), True)
    o = order(d)
    o.status = "canceled"
    o.legs[0].filled_qty = 0
    assert ex._resolve(o, d)["status"] == "RECONCILE"
    o.status = "accepted"
    assert not ex._all_legs_filled(o, d["legs"])


def test_full_replay_hashes():
    import hashlib, json

    last = "GENESIS"
    for event in api.replay_cases()["events"]:
        assert event["previous_hash"] == last
        last = event.pop("hash")
        assert (
            hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
            == last
        )


def test_authenticated_failure_and_kill(monkeypatch):
    import secrets

    tmp = secrets.token_hex(8)
    monkeypatch.setenv("BULLRUN_API_TOKEN", tmp)
    headers = {"Authorization": "Bearer " + tmp}
    with TestClient(api.app) as c:
        assert c.post("/api/kill", headers=headers).json()["paused"]
        n = cg.stage(sample())
        payload = dict(trade_number=n, decision="APPROVE")
        assert c.post("/api/consent", headers=headers, json=payload).status_code == 409
        assert c.post("/api/kill?paused=false", headers=headers).status_code == 200
        assert c.post("/api/consent", headers=headers, json=payload).status_code == 503
        assert (
            c.post("/api/scan", headers=headers).json()["result"]["decision"]
            == "NO_TRADE"
        )
        monkeypatch.setattr(flow, "validate", lambda p: p)
        monkeypatch.setattr(flow.adapter, "submit", lambda *a: dict(status="FAILED"))
        assert c.post("/api/consent", headers=headers, json=payload).status_code == 502
        assert c.post("/api/consent", headers=headers, json=payload).status_code == 409


def test_ws_regime_and_chart(monkeypatch):
    import pandas as pd, yfinance

    monkeypatch.setattr(yfinance.Ticker, "history", lambda *a, **kw: pd.DataFrame())
    monkeypatch.setattr(flow.scout_agent, "run", lambda: dict(regime="NO_TRADE"))
    with TestClient(api.app) as c:
        assert c.get("/api/regime").json()["regime"] == "NO_TRADE"
        assert c.get("/api/chart").status_code == 200
        with c.websocket_connect("/ws") as ws:
            ws.send_json({"type": "request_regime"})
            assert ws.receive_json()["data"]["regime"] == "NO_TRADE"


def test_retry_recovers_same_client_id(monkeypatch):
    d = ex._build_order_details(sample())
    o = order(d)

    class Missing(Exception):
        status_code = 404

    calls = []

    class Broker:
        def get_order_by_client_id(self, i):
            if calls:
                assert i == calls[0]
                return o
            raise Missing()

        def submit_order(self, req):
            calls.append(req.client_order_id)
            raise TimeoutError()

        def get_order_by_id(self, i, filter):
            assert filter.nested
            return o

    monkeypatch.setattr(ex.data_service, "_get_trading_client", Broker)
    assert ex._execute_with_retry(d)["status"] == "FILLED"
    assert calls == [d["client_order_id"]]


def test_revalidation_at_safe_time(monkeypatch):
    from datetime import datetime
    import brokers
    from agents.risk_engine import NY
    from agents import quant_agent
    import backtest

    now = datetime(2026, 9, 3, 11, tzinfo=NY)

    class Clock(datetime):
        @classmethod
        def now(cls, *args):
            return now

    monkeypatch.setattr(brokers, "datetime", Clock)
    monkeypatch.setattr(ex, "datetime", Clock)
    chain = backtest.chain(400, 0.15, now, True)
    metrics = dict(
        current_price=400,
        adx=42,
        ema_bullish=True,
        price_above_ema=True,
        rsi=62,
        macd_bullish=True,
    )
    account = dict(
        equity=100000,
        open_positions=[],
        open_position_count=0,
        current_portfolio_exposure=0,
        buying_power=100000,
        account_data_available=True,
    )
    p = quant_agent.run(
        dict(regime="BULLISH", metrics=metrics),
        account,
        chain=chain,
        now=now,
        iv=(10, 10),
    )
    assert p["signal"] == "PROPOSE"
    p["metrics"] = metrics
    n = cg.stage(p)
    seen = []

    def feed(sym, fresh):
        assert fresh
        seen.append(sym)
        return next(x for x in chain if x["symbol"] == sym)

    monkeypatch.setattr(ex.data_service, "get_option_quote", feed)
    monkeypatch.setattr(flow, "_get_portfolio_state", lambda: account)
    engine = RiskEngine(clock=lambda: now)
    monkeypatch.setattr(flow, "risk_engine", engine)
    monkeypatch.setattr(ex, "DRY_RUN", True)
    assert flow.decide(n, "APPROVE")["status"] == "DRY_RUN"
    assert len(seen) == 2 and engine._total_checked == 1
    assert audit.get_trade_summary()["executed"] == 0
