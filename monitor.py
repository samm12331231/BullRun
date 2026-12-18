"""State changes require verified paper fills. Unknown broker inventory blocks entries."""

from datetime import datetime, date
from pathlib import Path
from threading import RLock
import json, math
from agents import data_service
from agents.risk_engine import NY, atomic, risk_engine
from agents.quant_agent import valid_quote
from config import POSITIONS_FILE, RISK_LIMITS as L
import execution, audit


class PositionMonitor:
    def __init__(self, path=POSITIONS_FILE, engine=risk_engine):
        self.path = Path(path)
        self.engine = engine
        self.lock = RLock()
        self.positions = json.loads(self.path.read_text()) if self.path.exists() else []
        if not isinstance(self.positions, list):
            raise ValueError("Position ledger damaged")
        self.reconciled = False
        self.alert = None

    def _save_positions(self):
        atomic(self.path, self.positions)

    def reconcile(self):
        with self.lock:
            self.reconciled = False
            try:
                live = {
                    p["symbol"]: float(p["qty"])
                    for p in data_service.get_open_positions()
                }
                expected = {}
                for p in self.get_open_positions():
                    for k, sign in [("long_leg", 1), ("short_leg", -1)]:
                        sym = p[k]["alpaca_symbol"]
                        expected[sym] = expected.get(sym, 0) + sign * p["quantity"]
                self.reconciled = expected == live
                self.alert = (
                    None
                    if self.reconciled
                    else "Broker mismatch: manual reconciliation required"
                )
            except Exception:
                self.alert = "Broker unavailable or missing leg metadata"
            return self.reconciled

    def add_position(self, proposal, execution, trade_number):
        with self.lock:
            if execution["status"] != "FILLED":
                raise ValueError("Unconfirmed entry")
            if any(
                x.get("proposal_id") == proposal["proposal_id"] for x in self.positions
            ):
                return
            price = float(execution["receipt"]["fill_price"])
            q = proposal["quantity"]
            loss = (
                (price + proposal["spread_width"] * (proposal["net_debit"] < 0))
                * 100
                * q
            )
            if not math.isfinite(price) or loss <= 0:
                raise ValueError("Invalid fill")
            self.positions.append(
                dict(
                    proposal,
                    status="OPEN",
                    entry_time=datetime.now(NY).isoformat(),
                    entry_debit=price,
                    entry_price=price,
                    trade_number=trade_number,
                    max_loss=loss,
                    max_profit=proposal["spread_width"] * 100 * q - loss,
                    unrealized_pnl=0,
                    order_id=execution["order_id"],
                )
            )
            self._save_positions()

    def get_open_positions(self):
        return [p for p in self.positions if p["status"] == "OPEN"]

    def get_closed_positions(self):
        return [p for p in self.positions if p["status"] == "CLOSED"]

    def get_position_details(self):
        return self.get_open_positions()

    def get_portfolio_summary(self):
        return dict(
            open_positions=len(self.get_open_positions()),
            closed_positions=len(self.get_closed_positions()),
            daily_pnl=self.engine._daily_pnl,
            unrealized_pnl=sum(p["unrealized_pnl"] for p in self.get_open_positions()),
            alert=self.alert,
            reconciled=self.reconciled,
        )

    def _check_exit_rules(self, p):
        today = datetime.now(NY).date()
        days = (date.fromisoformat(p["expiry"]) - today).days
        held = (today - datetime.fromisoformat(p["entry_time"]).date()).days
        if days < L.min_dte_exit:
            return "DTE exit"
        if held >= L.max_hold_days:
            return "Time exit"
        if p.get("long_delta") is not None and abs(p["long_delta"]) < L.min_delta_exit:
            return "Greeks exit"
        pnl = p["unrealized_pnl"]
        if pnl <= -L.stop_loss_pct * p["max_loss"]:
            return "Stop loss"
        if pnl >= L.take_profit_pct * p["max_profit"]:
            return "Take profit"
        if days <= 5 and pnl <= -0.2 * p["max_loss"]:
            return "Late-stage stop"
        peak = p.get("peak_value", 0)
        if peak and p["max_loss"] + pnl <= peak * (1 - L.trailing_stop_pct):
            return "Trailing stop"

    def check_positions(self):
        with self.lock:
            results = []
            for p in self.get_open_positions():
                reason = p.get("retry_exit")
                if not reason:
                    quotes = [
                        data_service.get_option_quote(p[k]["alpaca_symbol"], fresh=True)
                        for k in ("long_leg", "short_leg")
                    ]
                    if all(valid_quote(x, datetime.now(NY)) for x in quotes):
                        a, b = quotes
                        p["last_quote"] = min(a["timestamp"], b["timestamp"])
                        p["net_greeks"] = {
                            k: (a[k] - b[k]) * p["quantity"] * 100
                            for k in ("delta", "theta", "gamma", "vega")
                        }
                        p["long_delta"] = a["delta"]
                        p["unrealized_pnl"] = (
                            (a["mid"] - b["mid"] - p["entry_debit"])
                            * 100
                            * p["quantity"]
                        )
                        p["peak_value"] = max(
                            p.get("peak_value", 0), p["max_loss"] + p["unrealized_pnl"]
                        )
                    else:
                        self.alert = "Exit quotes unavailable"
                    reason = self._check_exit_rules(p)
                if reason:
                    results.append(self.close_position(p, reason))
            if self.positions:
                self._save_positions()
            return results

    def close_position(self, position, reason, pnl=None):
        with self.lock:
            p = position
            if p["status"] != "OPEN":
                return p
            try:
                r = execution.close_position_alpaca(p)
            except Exception:
                r = {"status": "RECONCILE"}
            fill = r.get("receipt", {}).get("fill_price")
            if (
                r["status"] != "FILLED"
                or not isinstance(fill, (float, int))
                or not math.isfinite(fill)
            ):
                self.alert = "Unconfirmed MLEG exit"
                p.update(status="OPEN", retry_exit=reason, close_status=r["status"])
                if r.get("retryable"):
                    p["close_attempt"] = p.get("close_attempt", 0) + 1
                self._save_positions()
                audit.log_event(
                    "EXIT_ALERT",
                    dict(
                        reason=reason,
                        status=r["status"],
                        trade_number=p["trade_number"],
                    ),
                )
                return p
            realized = round((fill - p["entry_debit"]) * 100 * p["quantity"], 2)
            p.update(
                status="CLOSED",
                exit_price=fill,
                exit_time=datetime.now(NY).isoformat(),
                realized_pnl=realized,
                exit_reason=reason,
                close_status="FILLED",
            )
            self._save_positions()
            self.engine.update_daily_pnl(realized)
            audit.log_exit(p, reason, realized)
            return p


monitor = PositionMonitor()


def render_dashboard(monitor, equity=None):
    print(monitor.get_portfolio_summary())
