"""
api.py — FastAPI Backend for BullRun

Provides:
- REST API for trade data, positions, audit trail
- WebSocket for real-time trade proposals and market data
- Integration point between Python agents and Next.js frontend
"""

import json
import asyncio
import hmac
import os
from datetime import datetime
from datetime import timedelta, timezone
from typing import Literal, Optional
from fastapi import (
    Depends,
    FastAPI,
    Header,
    WebSocket,
    WebSocketDisconnect,
    HTTPException,
)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from config import RISK_LIMITS, CONVICTION_APPROVE, CONVICTION_WATCH
from audit import get_trade_history, get_trade_summary


from pathlib import Path
from contextlib import asynccontextmanager
import orchestrator, consent_gate, execution, audit
from agents.risk_engine import sessions
from agents.risk_engine import risk_engine, NY
from monitor import monitor


async def watch():
    while True:
        await asyncio.sleep(60)
        try:
            if await asyncio.to_thread(monitor.reconcile):
                await asyncio.to_thread(monitor.check_positions)
        except Exception:
            monitor.alert = "Monitor check failed"


@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(monitor.reconcile)
    task = asyncio.create_task(watch())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="BullRun", lifespan=lifespan)
origins = [
    v.strip()
    for v in os.getenv(
        "BULLRUN_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if v.strip().startswith(("https://", "http://")) and "*" not in v
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "X-API-Token"],
)


def _require_api_token(authorization: str = Header(""), x_api_token: str = Header("")):
    expected = os.getenv("BULLRUN_API_TOKEN")
    if not expected:
        raise HTTPException(503, "Writes disabled")
    if not hmac.compare_digest(
        (x_api_token or authorization.removeprefix("Bearer ")).encode(),
        expected.encode(),
    ):
        raise HTTPException(401, "Unauthorized")


class ConsentDecision(BaseModel):
    trade_number: int
    decision: Literal["APPROVE", "REJECT"]
    reason: str = ""


@app.get("/")
def root():
    return {"service": "BullRun"}


@app.get("/api/portfolio")
def get_portfolio():
    a = orchestrator._get_portfolio_state()
    now = datetime.now(NY)
    window = sessions(now.year).get(now.date())
    positions = a.get("open_positions", [])
    age = max(
        (
            (now - datetime.fromisoformat(p["last_quote"])).total_seconds()
            for p in positions
            if p.get("last_quote")
        ),
        default=None,
    )
    if positions and (
        age is None or age > 60 or any("net_greeks" not in p for p in positions)
    ):
        a["data_health"] = "STALE"
    greeks = (
        {
            k: sum(p["net_greeks"][k] for p in positions)
            for k in ("delta", "theta", "vega", "gamma")
        }
        if a["data_health"] == "LIVE"
        else None
    )
    return dict(
        a,
        mode="DRY_RUN" if execution.DRY_RUN else "PAPER",
        alert=monitor.alert,
        quote_age=age,
        greeks=greeks,
        session="OPEN" if window and window[0] <= now < window[1] else "CLOSED",
    )


@app.get("/api/health")
def health():
    a = get_portfolio()
    return dict(
        data_health=a["data_health"],
        mode=a["mode"],
        reconciled=monitor.reconciled,
        alert=monitor.alert,
    )


@app.get("/api/positions")
@app.get("/api/positions/live")
def get_positions():
    return dict(
        positions=monitor.get_position_details(),
        summary=monitor.get_portfolio_summary(),
    )


@app.get("/api/risk-limits")
def get_risk_limits():
    a = get_portfolio()
    eq = a.get("equity")
    return dict(
        data_health=a["data_health"],
        equity=eq,
        limits=RISK_LIMITS.model_dump(),
        max_trade_risk=eq * RISK_LIMITS.max_risk_per_trade if eq else None,
        max_exposure=eq * RISK_LIMITS.max_portfolio_exposure if eq else None,
    )


@app.get("/api/backtest")
def get_backtest():
    return json.loads(
        Path(__file__)
        .with_name("results")
        .joinpath("backtest_results.json")
        .read_text()
    )


@app.get("/api/replay")
def replay_cases():
    return dict(
        json.loads(
            Path(__file__)
            .with_name("dashboard")
            .joinpath("public/replay_session.json")
            .read_text()
        ),
        examples=json.loads(
            Path(__file__).with_name("replay-results.json").read_text()
        )["examples"],
    )


@app.post("/api/scan", dependencies=[Depends(_require_api_token)])
@app.post("/api/scan-cli", dependencies=[Depends(_require_api_token)])
def trigger_scan():
    return dict(status="completed", result=orchestrator.run_pipeline_web())


@app.post("/api/kill", dependencies=[Depends(_require_api_token)])
def stop_entries(paused: bool = True):
    consent_gate.pause(paused)
    return dict(paused=paused)


@app.post("/api/consent", dependencies=[Depends(_require_api_token)])
def submit_consent(decision: ConsentDecision):
    try:
        r = orchestrator.decide(
            decision.trade_number, decision.decision, decision.reason
        )
        return dict(status=r["status"], execution=r, trade_number=decision.trade_number)
    except consent_gate.Denied as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            503, "Execution unavailable. Check broker reconciliation."
        ) from exc


@app.get("/api/signal-research")
def signal_research_report():
    path = Path(__file__).with_name("results") / "signal_research.json"
    if not path.exists():
        raise HTTPException(404, "Research report unavailable")
    return json.loads(path.read_text())


@app.get("/api/proof")
def proof_dashboard():
    summary = get_trade_summary()
    return dict(
        audit=audit.verify_chain(),
        summary=summary,
        successful_executions=summary["executed"],
        risk_engine=dict(
            checked=risk_engine._total_checked,
            blocked=risk_engine._total_blocked,
            by_gate=risk_engine._blocked_by_gate,
        ),
    )


class ConnectionManager:
    """Manages WebSocket connections for real-time updates."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        dead = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                dead.append(connection)
        for connection in dead:
            self.disconnect(connection)


manager = ConnectionManager()


# ── Connect WebSocket manager to orchestrator on startup ─────────────
# In-memory proposal store for web consent flow
@app.get("/api/trades")
def get_trades():
    """Get all trade history from audit trail."""
    history = get_trade_history()
    return {"trades": history}


@app.get("/api/trades/{trade_number}")
def get_trade(trade_number: int):
    """Get a specific trade's full history."""
    history = get_trade_history()
    events = [e for e in history if e.get("trade_number") == trade_number]
    if not events:
        raise HTTPException(status_code=404, detail="Trade not found")
    return {"trade_number": trade_number, "events": events}


@app.get("/api/conviction")
def get_conviction_thresholds():
    """Get conviction score thresholds."""
    return {
        "approve": CONVICTION_APPROVE,
        "watch": CONVICTION_WATCH,
        "reject": 0,
    }


@app.get("/api/audit-summary")
def get_audit_summary():
    """Get summary statistics from the audit trail."""
    return get_trade_summary()


@app.get("/api/audit/verify")
def verify_audit_chain():
    """Verify the integrity of the hash-chained audit trail."""
    from audit import verify_chain

    return verify_chain()


@app.get("/api/learning/progress")
def get_learning_progress():
    """Return the learner's feature-based progress and current level."""
    from teaching_engine import get_progress

    return get_progress()


@app.post("/api/learning/explore/{feature}", dependencies=[Depends(_require_api_token)])
def explore_learning_feature(feature: str, _: None = Depends(_require_api_token)):
    """Record a lesson that the user deliberately explored."""
    from teaching_engine import record_feature_explored

    try:
        return record_feature_explored(feature)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/learning/journal")
def get_learning_journal():
    """Return post-trade predicted-versus-actual learning reports."""
    from teaching_engine import get_journal

    return {"reports": get_journal()}


@app.get("/api/regime")
def get_current_regime():
    """Get current market regime (cached, refreshes every 5 min)."""
    try:
        from agents.scout_agent import run

        result = run()
        return result
    except Exception as e:
        return {"regime": "UNKNOWN", "error": "Data unavailable"}


@app.get("/api/market/tickers")
def get_market_tickers():
    """Get real-time ticker quotes for the Bloomberg ticker tape."""
    try:
        from agents.data_service import get_ticker_quotes

        return {"tickers": get_ticker_quotes()}
    except Exception as e:
        return {"tickers": []}


@app.get("/api/chart")
def get_chart_data():
    """Get 90 days of SPY OHLCV for the TradingView chart."""
    import time as _time

    now = _time.time()
    if (
        not hasattr(get_chart_data, "_cache")
        or now - get_chart_data._cache.get("ts", 0) > 300
    ):
        try:
            import yfinance as yf

            spy = yf.Ticker("SPY")
            hist = spy.history(period="3mo", interval="1d")
            bars = []
            for idx, row in hist.iterrows():
                bars.append(
                    {
                        "time": idx.strftime("%Y-%m-%d"),
                        "open": round(float(row["Open"]), 2),
                        "high": round(float(row["High"]), 2),
                        "low": round(float(row["Low"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row["Volume"]),
                    }
                )
            get_chart_data._cache = {"ts": now, "data": bars}
        except Exception:
            get_chart_data._cache = {"ts": now, "data": []}
    return {"data": get_chart_data._cache["data"]}


@app.get("/api/market/{symbol}")
def get_market_data(symbol: str):
    """Get current market data for a symbol."""
    try:
        from agents.data_service import get_current_price, get_historical_bars

        price = get_current_price(symbol)
        bars = get_historical_bars(symbol, days=30)
        return {
            "symbol": symbol,
            "price": price,
            "bars": bars.tail(20).reset_index().to_dict(orient="records"),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail="Data unavailable")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Main WebSocket for real-time trade updates."""
    if websocket.headers.get("origin") and websocket.headers["origin"] not in origins:
        return await websocket.close(code=1008)
    await manager.connect(websocket)
    try:
        while True:
            # Keep connection alive and listen for client messages
            data = await websocket.receive_text()
            msg = json.loads(data)

            if msg.get("type") == "ping":
                await websocket.send_json({"type": "pong"})

            elif msg.get("type") == "request_regime":
                try:
                    from agents.scout_agent import run

                    result = await asyncio.to_thread(run)
                    await websocket.send_json(
                        {
                            "type": "regime_update",
                            "data": result,
                        }
                    )
                except Exception as e:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Data unavailable",
                        }
                    )

    except WebSocketDisconnect:
        manager.disconnect(websocket)


# ── Broadcast helpers (called by orchestrator) ──────────────────────────────


@app.get("/api/safety-challenge")
def safety_challenge():
    """Run a demo scenario: oversized proposal that MUST be rejected by risk gates.
    Returns the proposal, the risk-engine verdict, and the resized alternative.
    """
    from agents import risk_engine as _re

    portfolio = dict(
        equity=100000,
        open_positions=[],
        open_position_count=0,
        current_portfolio_exposure=0,
    )
    isolated = _re.RiskEngine(clock=lambda: datetime(2026, 9, 3, 11, tzinfo=NY))
    equity = portfolio["equity"]

    # Create a deliberately oversized proposal (~5.5% risk, exceeding the 2% limit)
    oversized_proposal = {
        "max_loss_per_contract": 552,
        "quantity": 10,
        "total_risk_proposed": 5520,
        "conviction_score": 91,
        "spread_width": 5.0,
        "dte": 14,
        "bid_ask_spread": 0.04,
        "direction": "LONG",
        "underlying": "SPY",
        "structure": "BULL_CALL_SPREAD",
        "net_debit": 5.52,
    }

    # Run through risk engine
    oversized_result = isolated.check(oversized_proposal, portfolio)

    # Create a safe resized alternative (within 2%)
    max_allowed = RISK_LIMITS.max_risk_per_trade * equity * _re.fraction(91)
    safe_qty = max(1, int(max_allowed / 552))
    safe_proposal = {
        **oversized_proposal,
        "quantity": safe_qty,
        "total_risk_proposed": round(552 * safe_qty, 2),
    }
    safe_result = isolated.check(safe_proposal, portfolio)

    return {
        "scenario": "Oversized Position Risk Test",
        "description": "Quant agent proposes 10 spreads risking $5,520 (5.5% of equity). The 2% rule blocks it.",
        "account": {
            "equity": equity,
            "risk_limit_pct": 2.0,
            "max_allowed_risk": round(max_allowed, 2),
        },
        "oversized": {
            "proposal": oversized_proposal,
            "verdict": oversized_result["status"],
            "failed_gates": oversized_result["failed_checks"],
            "risk_pct": round(
                oversized_proposal["total_risk_proposed"] / equity * 100, 2
            ),
        },
        "resized": {
            "proposal": safe_proposal,
            "verdict": safe_result["status"],
            "failed_gates": safe_result["failed_checks"],
            "risk_pct": round(safe_proposal["total_risk_proposed"] / equity * 100, 2),
        },
        "lesson": "Synthetic sizing challenge. The conviction cap permits two contracts.",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


# ── Proof & Safety Dashboard ───────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
