"""Paper adapters normalize loss in USD before the shared policy check."""

from abc import ABC, abstractmethod
from datetime import datetime, date
from agents import data_service, quant_agent
from agents.risk_engine import NY
import execution


class BrokerAdapter(ABC):
    @abstractmethod
    def refresh(self, p): ...
    @abstractmethod
    def submit(self, p, consent, n): ...
    def verify(self, p, portfolio, engine):
        updated = self.refresh(p)
        return updated, engine.check(updated, portfolio)


class AlpacaOptionsAdapter(BrokerAdapter):
    def refresh(self, p):
        def quote(leg):
            latest = data_service.get_option_quote(leg["alpaca_symbol"], fresh=True)
            if not quant_agent.valid_quote(latest, datetime.now(NY)):
                raise ValueError("Missing or stale quote")
            return {**leg, **latest}

        a, b = [quote(p[k]) for k in ("long_leg", "short_leg")]
        now = datetime.now(NY)
        if not all(quant_agent.valid_quote(x, now) for x in (a, b)):
            raise ValueError("Quotes unavailable or stale")
        d = (date.fromisoformat(p["expiry"]) - now.date()).days
        for x in (a, b):
            x["dte"] = d
        updated = quant_agent.select(
            [a, b], p["current_price"], p["regime"], p["net_debit"] < 0, now
        )
        if (
            updated["signal"] != "PROPOSE"
            or updated["long_leg"]["alpaca_symbol"] != a["alpaca_symbol"]
            or updated["net_debit"] > p["net_debit"]
        ):
            raise ValueError("Spread changed. Scan again.")
        fresh = {**p, **updated}
        score = quant_agent._calculate_conviction(p["metrics"], fresh, d, p["regime"])
        fresh.update(
            conviction_score=min(score["score"], p["conviction_score"]),
            conviction_breakdown=score["breakdown"],
            total_risk_proposed=p["quantity"] * updated["max_loss_per_contract"],
        )
        execution._build_order_details(fresh)
        return fresh

    def submit(self, p, consent, n):
        return execution.run(p, consent, n)


class AlpacaCryptoAdapter(BrokerAdapter):
    """Long spot only. Entire notional at risk. No leverage, no short inventory."""

    def __init__(self, feed):
        self.feed = feed

    def refresh(self, p):
        symbol = p["underlying"]
        if symbol not in ("BTC/USD", "ETH/USD"):
            raise ValueError("Not supported")
        x = self.feed(symbol)
        if (
            not 0 < x["bid"] <= x["ask"] <= p["limit"]
            or not 0 <= (datetime.now(NY) - x["timestamp"]).total_seconds() <= 30
        ):
            raise ValueError("Bad spot quote")
        return dict(
            p,
            direction="LONG",
            spread_width=0,
            dte=0,
            bid_ask_spread=100 * (x["ask"] / x["bid"] - 1),
            max_loss_per_contract=x["ask"],
            total_risk_proposed=x["ask"] * p["quantity"],
            limit=x["ask"],
        )

    def submit(self, p, consent, n):
        from alpaca.trading.requests import LimitOrderRequest

        if (
            consent.get("decision") != "APPROVE"
            or consent.get("proposal_id") != p["proposal_id"]
        ):
            return dict(status="SKIPPED")
        if execution.DRY_RUN:
            return dict(status="DRY_RUN")
        req = LimitOrderRequest(
            symbol=p["underlying"],
            qty=p["quantity"],
            side="buy",
            limit_price=p["limit"],
            time_in_force="ioc",
            client_order_id=execution.order_id(p["proposal_id"]),
        )
        order = data_service._get_trading_client().submit_order(req)
        return dict(status="RECONCILE", order_id=str(order.id))
