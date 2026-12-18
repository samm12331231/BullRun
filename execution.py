"""Paper-only MLEG transport. No standalone leg submission, including on exit."""

import os, time, hashlib, math
from datetime import datetime, date
from alpaca.trading.requests import (
    LimitOrderRequest,
    MarketOrderRequest,
    OptionLegRequest,
    GetOrderByIdRequest,
)
from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce, PositionIntent
from agents import data_service
from agents.risk_engine import NY
from config import EXECUTION_MAX_RETRIES, ORDER_POLL_TIMEOUT_SEC

DRY_RUN = os.getenv("DRY_RUN", "true").lower() != "false"
POLL_TIMEOUT_SECONDS = ORDER_POLL_TIMEOUT_SEC
POLL_INTERVAL_SECONDS = 0.5


def order_id(identity):
    return "bullrun-" + hashlib.sha256(str(identity).encode()).hexdigest()[:40]


def _build_order_details(p, closing=False):
    if not p.get("proposal_id"):
        raise ValueError("Proposal ID required")
    q = p["quantity"]
    a = p["long_leg"]
    b = p["short_leg"]
    if not isinstance(q, int) or not 1 <= q <= 100:
        raise ValueError("Invalid size")
    if (
        a["expiry"] != b["expiry"]
        or a["expiry"] != p["expiry"]
        or a["type"] != b["type"]
        or a["strike"] == b["strike"]
    ):
        raise ValueError("Invalid vertical")
    if not closing and date.fromisoformat(p["expiry"]) <= datetime.now(NY).date():
        raise ValueError("Expired")
    legs = []
    for c, buy in [(a, not closing), (b, closing)]:
        sym = c["alpaca_symbol"]
        parsed = data_service._parse_option_symbol(sym)
        if (
            not parsed
            or parsed["root"] != p["underlying"]
            or str(parsed["expiry"]) != p["expiry"]
            or parsed["strike"] != c["strike"]
            or parsed["type"] != c["type"]
        ):
            raise ValueError("Contract mismatch")
        legs.append(dict(symbol=sym, quantity=q, side="buy" if buy else "sell"))
    identity = p["proposal_id"] + (
        f":close:{p.get('close_attempt',0)}" if closing else ""
    )
    return dict(
        legs=legs,
        quantity=q,
        closing=closing,
        client_order_id=order_id(identity),
        limit=p["net_debit"],
    )


def status(x):
    return str(getattr(x, "value", x)).lower()


def _all_legs_filled(order, expected_legs):
    if status(order.status) != "filled":
        return False
    legs = {x.symbol: x for x in order.legs or []}
    return len(legs) == len(expected_legs) == 2 and all(
        l["symbol"] in legs
        and status(legs[l["symbol"]].status) == "filled"
        and float(legs[l["symbol"]].filled_qty or 0) == l["quantity"]
        for l in expected_legs
    )


def _resolve(o, d):
    state = status(o.status)
    if _all_legs_filled(o, d["legs"]):

        # Alpaca debit is positive. A sale on close reverses the sign.
        if all(getattr(l, "filled_avg_price", None) is not None for l in o.legs):
            prices = {l.symbol: float(l.filled_avg_price) for l in o.legs}
            price = prices[d["legs"][0]["symbol"]] - prices[d["legs"][1]["symbol"]]
        else:
            price = float(o.filled_avg_price) * (-1 if d["closing"] else 1)
        if not math.isfinite(price):
            raise ValueError("Invalid fill")
        return dict(
            status="FILLED",
            order_id=str(o.id),
            receipt=dict(
                fill_price=price,
                client_order_id=d["client_order_id"],
                quantity=d["quantity"],
            ),
        )
    if state in ("canceled", "expired", "rejected"):
        partial = (
            any(float(x.filled_qty or 0) > 0 for x in o.legs or [])
            or float(getattr(o, "filled_qty", 0) or 0) > 0
        )
        return dict(
            status="RECONCILE" if partial else "FAILED",
            order_id=str(o.id),
            error=state,
            retryable=not partial,
        )


def _poll_for_full_fill(client, order_id, order_details):
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            result = _resolve(
                client.get_order_by_id(
                    order_id, filter=GetOrderByIdRequest(nested=True)
                ),
                order_details,
            )
            if result:
                return result
        except Exception:
            pass
        time.sleep(POLL_INTERVAL_SECONDS)
    try:
        client.cancel_order_by_id(order_id)
    except Exception:
        pass
    for _ in range(3):
        try:
            result = _resolve(
                client.get_order_by_id(
                    order_id, filter=GetOrderByIdRequest(nested=True)
                ),
                order_details,
            )
            if result:
                return result
        except Exception:
            pass
        time.sleep(POLL_INTERVAL_SECONDS)
    return dict(
        status="RECONCILE", order_id=str(order_id), error="Order not confirmed terminal"
    )


def _execute_via_sdk(d):
    client = data_service._get_trading_client()
    if client is None:
        raise ConnectionError("Paper broker offline")
    legs = [
        OptionLegRequest(
            symbol=x["symbol"],
            ratio_qty=1,
            side=OrderSide(x["side"]),
            position_intent=PositionIntent(
                x["side"] + ("_to_close" if d["closing"] else "_to_open")
            ),
        )
        for x in d["legs"]
    ]
    params = dict(
        qty=d["quantity"],
        time_in_force=TimeInForce.DAY,
        order_class=OrderClass.MLEG,
        legs=legs,
        client_order_id=d["client_order_id"],
    )
    req = (
        MarketOrderRequest(**params)
        if d["closing"]
        else LimitOrderRequest(limit_price=d["limit"], **params)
    )
    try:
        order = client.get_order_by_client_id(d["client_order_id"])
    except Exception as exc:
        if getattr(exc, "status_code", None) != 404:
            raise
        order = client.submit_order(req)
    return _poll_for_full_fill(client, str(order.id), d)


def _execute_with_retry(d):
    for attempt in range(EXECUTION_MAX_RETRIES):
        try:
            return _execute_via_sdk(d)
        except Exception:
            if attempt + 1 < EXECUTION_MAX_RETRIES:
                time.sleep(0.25 * 2**attempt)
    return dict(
        status="RECONCILE",
        client_order_id=d["client_order_id"],
        error="Submission uncertain",
    )


def run(proposal, consent, trade_number):
    if consent.get("decision") != "APPROVE" or consent.get(
        "proposal_id"
    ) != proposal.get("proposal_id"):
        return dict(status="SKIPPED")
    d = _build_order_details(proposal)
    if DRY_RUN:
        return dict(status="DRY_RUN", client_order_id=d["client_order_id"])
    return _execute_with_retry(d)


def close_position_alpaca(position):
    if DRY_RUN:
        return dict(status="DRY_RUN")
    return _execute_with_retry(_build_order_details(position, True))
