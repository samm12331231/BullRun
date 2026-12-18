"""Shared pre-trade policy. Only the production singleton persists state."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from functools import lru_cache
from pathlib import Path
import math, json, os, tempfile
import pandas_market_calendars as calendars
from config import RISK_LIMITS, MAX_BID_ASK_SPREAD, MIN_SPREAD_WIDTH
from agents.data_service import check_upcoming_earnings

NY = ZoneInfo("America/New_York")
STATE_FILE = "risk_engine_state.json"
GROUPS = [
    {"SPY", "QQQ", "IWM", "VTI", "VOO", "IVV"},
    {"QQQ", "XLK"},
    {"BTC/USD", "ETH/USD"},
]


@lru_cache
def sessions(year):
    table = calendars.get_calendar("NYSE").schedule(f"{year}-01-01", f"{year}-12-31")
    return {
        i.date(): (r.market_open.to_pydatetime(), r.market_close.to_pydatetime())
        for i, r in table.iterrows()
    }


def fraction(score):
    return 1 if score >= 95 else 0.75 if score >= 90 else 0.5 if score >= 80 else 0


def atomic(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


class RiskEngine:
    def __init__(self, state_file=None, clock=None, earnings=check_upcoming_earnings):
        self.path = Path(state_file) if state_file else None
        self.clock = clock or (lambda: datetime.now(NY))
        self.earnings = earnings
        self.limits = RISK_LIMITS
        self._starting_equity = self._peak_equity = self._current_equity = None
        self._daily_pnl = 0.0
        self.day = None
        self._total_checked = self._total_blocked = 0
        self._blocked_by_gate = {}
        if self.path and self.path.exists():
            data = json.loads(self.path.read_text())
            for k in self.fields:
                if k in data:
                    setattr(self, k, data[k])

    fields = (
        "_starting_equity",
        "_peak_equity",
        "_current_equity",
        "_daily_pnl",
        "day",
        "_total_checked",
        "_total_blocked",
        "_blocked_by_gate",
    )

    def _save_state(self):
        if self.path:
            atomic(self.path, {k: getattr(self, k) for k in self.fields})

    def _reset_daily(self):
        day = self.clock().astimezone(NY).date().isoformat()
        if self.day != day:
            self.day = day
            self._daily_pnl = 0.0

    def update_daily_pnl(self, pnl):
        if not math.isfinite(pnl):
            raise ValueError("P&L unavailable")
        self._reset_daily()
        self._daily_pnl += pnl
        self._save_state()

    def update_equity(self, equity):
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError("Invalid equity")
        self._reset_daily()
        self._starting_equity = self._starting_equity or equity
        self._peak_equity = max(self._peak_equity or equity, equity)
        self._current_equity = equity
        self._save_state()

    def check(self, proposal, portfolio_state=None):
        try:
            return self._check(proposal, portfolio_state)
        except (KeyError, TypeError, ValueError, OverflowError):
            return dict(
                status="REJECT",
                all_passed=False,
                checks=[],
                failed_checks=["MISSING DATA"],
                critical_failures=["MISSING DATA"],
            )

    def _check(self, p, a):
        self._reset_daily()

        def num(obj, k):
            v = float(obj[k])
            if not math.isfinite(v):
                raise ValueError()
            return v

        eq = num(a, "equity")
        ex = num(a, "current_portfolio_exposure")
        count = num(a, "open_position_count")
        if (
            eq <= 0
            or ex < 0
            or count < 0
            or a.get("account_data_available") is False
        ):
            raise ValueError()
        sym = p["underlying"]
        direction = p["direction"]
        crypto = sym in GROUPS[-1]
        q = num(p, "quantity")
        loss = num(p, "max_loss_per_contract")
        risk = num(p, "total_risk_proposed")
        score = num(p, "conviction_score")
        limits = self.limits
        cap = eq * limits.max_risk_per_trade
        valid = (
            q > 0
            and (crypto or q.is_integer())
            and loss > 0
            and risk > 0
            and abs(loss * q - risk) < 0.01
        )
        checks = []

        def gate(name, value, threshold, ok):
            checks.append(
                dict(
                    name=name,
                    actual=value,
                    threshold=threshold,
                    status="PASS" if ok else "REJECT",
                    detail=f"{value} / {threshold}",
                    critical=True,
                )
            )

        gate("2% RULE", risk, cap, valid and risk <= cap)
        allowed = cap * fraction(score)
        gate(
            "CONVICTION SIZING",
            risk,
            allowed,
            valid and score <= 100 and risk <= allowed,
        )
        gate(
            "EXPOSURE",
            ex + risk,
            eq * limits.max_portfolio_exposure,
            ex + risk <= eq * limits.max_portfolio_exposure,
        )
        gate(
            "POSITIONS",
            count + 1,
            limits.max_concurrent_positions,
            count == len(a["open_positions"])
            and count < limits.max_concurrent_positions
            and (count == 0 or ex > 0),
        )
        conflict = any(
            x["direction"] == direction
            and (
                x["underlying"] == sym
                or any({x["underlying"], sym} <= g for g in GROUPS)
            )
            for x in a["open_positions"]
        )
        gate("CORRELATION GUARD", int(conflict), 0, not conflict)
        now = self.clock().astimezone(NY)
        window = sessions(now.year).get(now.date())
        safe = crypto or bool(
            window
            and window[0] + timedelta(minutes=limits.market_guard_start_min)
            <= now
            < window[1] - timedelta(minutes=limits.market_guard_end_min)
        )
        gate("TIME-OF-DAY GUARD", int(safe), 1, safe)
        clear = (
            crypto
            or sym == "SPY"
            or self.earnings(sym, within_days=limits.earnings_buffer_dte).get(
                "has_earnings"
            )
            is False
        )
        gate("EARNINGS GUARD", int(not clear), 0, clear)
        daily = num(a, "daily_pnl") if "daily_pnl" in a else self._daily_pnl
        gate(
            "DAILY LIMIT",
            -daily,
            limits.max_daily_loss * eq,
            -daily < limits.max_daily_loss * eq,
        )
        dd = max(0, 1 - eq / (self._peak_equity or eq))
        gate("DRAWDOWN", dd, limits.max_drawdown, dd < limits.max_drawdown)
        spread = num(p, "bid_ask_spread")
        gate("LIQUIDITY", spread, MAX_BID_ASK_SPREAD, 0 <= spread <= MAX_BID_ASK_SPREAD)
        w = num(p, "spread_width")
        d = num(p, "dte")
        gate(
            "SPREAD WIDTH",
            w,
            0 if crypto else limits.max_spread_width,
            w == 0 if crypto else MIN_SPREAD_WIDTH <= w <= limits.max_spread_width,
        )
        gate(
            "EXPIRATION",
            d,
            0 if crypto else [limits.min_dte, limits.max_dte],
            d == 0 if crypto else limits.min_dte <= d <= limits.max_dte,
        )
        bad = [x["name"] for x in checks if x["status"] == "REJECT"]
        self._total_checked += 1
        self._total_blocked += bool(bad)
        for k in bad:
            self._blocked_by_gate[k] = self._blocked_by_gate.get(k, 0) + 1
        self._save_state()
        return dict(
            status="REJECT" if bad else "PASS",
            all_passed=not bad,
            checks=checks,
            failed_checks=bad,
            critical_failures=bad,
            total_risk=risk,
            max_allowed_risk=cap,
        )


# Historical imports never open the production state file.
def __getattr__(name):
    if name != "risk_engine":
        raise AttributeError(name)
    engine = RiskEngine(STATE_FILE)
    globals()[name] = engine
    return engine
