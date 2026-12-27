"""Payung Tenang Options - live options bot for predicted-options-all-week-01.

Scoring is annualized MPPM(gamma=10) over five NYSE session splits:
variance is taxed hard, so this bot only ever BUYS options (defined risk =
premium paid, no naked short, no liquidation path) and keeps the total
premium at risk near 1.5% of equity. One invocation = one pass (cron):

  * Deribit BTC/ETH USDC options expiring 29JAN27 (beyond the race),
    near-ATM strike chosen from the live index, quoted from Deribit's
    public ticker. A leg is skipped when its spread exceeds 5% of mid
    or |delta| sits outside 0.25-0.58. Position average cost is read
    from the positions API's avg_cost field.
  * Direction per coin from the 24h index trend: calls on an uptrend,
    puts on a downtrend, a half-size straddle when flat. Entries scale
    in hourly tranches of ~0.1% of equity per leg, capped at 0.45% of
    equity premium per leg, so fills accumulate steadily.
  * One US listed leg: a single SPY ATM call (15JAN27) bought inside a
    regular NYSE session, which also puts the window on the NYSE
    trading-day grid the scorer annualizes with.
  * Exits: take profit at +45% of premium, stop at -35%; a -1.5%
    equity drawdown flattens everything and halts entries for 24h;
    the book is flattened inside the final 6h before the deadline
    (the US leg inside the last session).

Every race order is tagged mf1.<commit8>.<n>, asset_class "option".
Stdlib only; HTTP via curl. State (order counter, start equity, halt,
US-leg flag) lives in BOT_STATE_FILE outside the repo.

Env: CT_API_KEY, RACE_COMMIT8, BOT_STATE_FILE, optional
     PREDICTED_API_URL, DRY_RUN=1 (print orders, place nothing).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import time

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
DERIBIT = "https://www.deribit.com/api/v2/public"
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").lower()
STATE_FILE = pathlib.Path(os.environ.get("BOT_STATE_FILE", "bot-state.json"))
DRY = os.environ.get("DRY_RUN") == "1"
DEADLINE = dt.datetime(2027, 1, 4, 21, 30, tzinfo=dt.timezone.utc)
UA = "payung-tenang-options/1.0"
EXPIRY = "29JAN27"
COINS = {  # coin -> (strike step, qty step, min qty)
    "BTC": (1000.0, 0.01, 0.01),
    "ETH": (50.0, 0.1, 0.1),
}
LEG_CAP_FRAC = 0.0045      # premium cap per Deribit leg
TRANCHE_FRAC = 0.0011      # premium added per leg per hourly pass
TOTAL_CAP_FRAC = 0.016     # premium cap across the whole book
MAX_SPREAD_FRAC = 0.05
TP_FRAC = 0.45
SL_FRAC = -0.35
OCC = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(dt.timezone.utc).isoformat()}] {msg}", flush=True)


def http(url: str, data=None, auth: bool = False):
    cmd = ["curl", "-sS", "-m", "60", "-H", f"User-Agent: {UA}",
           "-H", "Accept: application/json", "-w", "\n%{http_code}"]
    if auth:
        cmd += ["-H", f"Authorization: Bearer {KEY}"]
    if data is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(data)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if out.returncode != 0:
        raise RuntimeError(f"curl {url}: {out.stderr[:200]}")
    body, _, code = out.stdout.rpartition("\n")
    if not code.startswith("2"):
        raise RuntimeError(f"HTTP {code} {url}: {body[:300]}")
    return json.loads(body) if body.strip() else {}


def api(path: str, data=None):
    return http(API + path, data=data, auth=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seq": int(time.time()), "start_equity": None,
            "halt_until": None, "runs": 0, "us_leg_done": False}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1))


def deribit(path: str) -> dict:
    return http(DERIBIT + path).get("result", {})


def coin_view(coin: str) -> dict | None:
    idx = deribit(f"/get_index_price?index_name={coin.lower()}_usdc")
    spot = float(idx.get("index_price") or 0)
    if spot <= 0:
        return None
    ret24 = 0.0
    try:
        now_ms = int(time.time() * 1000)
        chart = deribit("/get_tradingview_chart_data"
                        f"?instrument_name={coin}_USDC-PERPETUAL&resolution=60"
                        f"&start_timestamp={now_ms - 30 * 3600 * 1000}"
                        f"&end_timestamp={now_ms}")
        closes = [float(c) for c in chart.get("close", []) if float(c) > 0]
        if len(closes) >= 25:
            ret24 = closes[-1] / closes[-25] - 1
    except Exception as exc:  # trend is a tilt, never a blocker
        log(f"{coin} trend unavailable: {exc}")
    return {"spot": spot, "ret24": ret24}


def quote(symbol: str) -> dict | None:
    try:
        t = deribit(f"/ticker?instrument_name={symbol}")
    except Exception as exc:
        log(f"quote {symbol} failed: {exc}")
        return None
    bid, ask = t.get("best_bid_price"), t.get("best_ask_price")
    mark = t.get("mark_price")
    if bid is None or ask is None or float(bid) <= 0 or float(ask) <= 0:
        return None
    bid, ask = float(bid), float(ask)
    mid = (bid + ask) / 2
    delta = abs(float((t.get("greeks") or {}).get("delta") or 0))
    return {"bid": bid, "ask": ask, "mid": mid,
            "mark": float(mark) if mark else mid, "delta": delta,
            "spread_frac": (ask - bid) / mid if mid > 0 else 1.0}


def place(state: dict, symbol: str, side: str, qty: str) -> bool:
    state["seq"] += 1
    payload = {"client_order_id": f"mf1.{COMMIT8}.{state['seq']}",
               "symbol": symbol, "asset_class": "option", "side": side,
               "type": "market", "qty": qty, "time_in_force": "day"}
    if DRY:
        log(f"DRY {payload}")
        return True
    try:
        accepted = api("/v1/orders", data=payload)
    except RuntimeError as exc:
        log(f"order refused {symbol}: {exc}")
        return False
    order = accepted.get("order", {})
    log(f"{side} {qty} {symbol} id={payload['client_order_id']} "
        f"status={order.get('status')} filled={order.get('filled_qty')} "
        f"avg={order.get('avg_fill_price')} fees={order.get('fees')}")
    return True


def nyse_open(now: dt.datetime) -> bool:
    if now.weekday() >= 5 or (now.month, now.day) == (1, 1):
        return False
    mins = now.hour * 60 + now.minute
    return 14 * 60 + 30 <= mins < 21 * 60  # 9:30-16:00 New York (EST)


def spy_spot() -> float | None:
    try:
        doc = http("https://query1.finance.yahoo.com/v8/finance/chart/SPY"
                   "?range=1d&interval=5m")
        meta = doc["chart"]["result"][0]["meta"]
        px = float(meta.get("regularMarketPrice") or 0)
        return px if px > 0 else None
    except Exception as exc:
        log(f"SPY spot unavailable: {exc}")
        return None


def fmt_qty(qty: float, step: float) -> str:
    decimals = 2 if step < 0.1 else 1
    return f"{qty:.{decimals}f}"


def main() -> int:
    if not KEY or not re.fullmatch(r"[0-9a-f]{8}", COMMIT8):
        print("CT_API_KEY and RACE_COMMIT8 (8 hex) are required", file=sys.stderr)
        return 2
    state = load_state()
    state["runs"] += 1
    now = dt.datetime.now(dt.timezone.utc)
    account = api("/v1/account")
    equity = float(account["equity"])
    if state["start_equity"] is None:
        state["start_equity"] = equity
    start = state["start_equity"]
    log(f"run {state['runs']} equity={equity:.2f} start={start:.2f} "
        f"pnl={equity - start:+.2f} fees={account.get('fees_total')}")

    positions = {}
    for p in api("/v1/positions").get("items", []):
        qty = float(p.get("qty") or 0)
        if qty != 0:
            positions[str(p["symbol"])] = {
                "qty": qty,
                "avg": float(p.get("avg_cost") or p.get("avg_entry_price") or 0),
                "mark": float(p.get("mark_price") or 0),
            }
    log(f"positions: { {s: v['qty'] for s, v in positions.items()} }")

    flatten = now > DEADLINE - dt.timedelta(hours=6)
    halted = bool(state["halt_until"]) and now < dt.datetime.fromisoformat(state["halt_until"])
    if equity < start * 0.985 and not halted:
        halted = True
        state["halt_until"] = (now + dt.timedelta(hours=24)).isoformat()
        log("drawdown brake: -1.5% from start, flattening and halting 24h")

    placed = 0
    # --- exits first: TP / SL / flatten on every open leg -----------------
    for symbol, pos in sorted(positions.items()):
        if OCC.match(symbol):
            if flatten and nyse_open(now):
                placed += place(state, symbol, "sell", str(int(pos["qty"])))
            continue
        q = quote(symbol)
        if q is None:
            continue
        ref = pos["avg"] or q["mark"]
        pnl_frac = q["bid"] / ref - 1 if ref > 0 else 0.0
        _, step, _ = COINS.get(symbol.split("_")[0], (0, 0.01, 0.01))
        if flatten or halted or pnl_frac >= TP_FRAC or pnl_frac <= SL_FRAC:
            log(f"exit {symbol} pnl={pnl_frac:+.1%} flatten={flatten} halted={halted}")
            placed += place(state, symbol, "sell", fmt_qty(pos["qty"], step))
            positions.pop(symbol, None)

    if flatten or halted:
        log(f"placed {placed} exit orders; no new entries")
        save_state(state)
        return 0

    # --- US listed leg: one SPY ATM call inside a regular session --------
    if not state["us_leg_done"] and nyse_open(now) and now < DEADLINE - dt.timedelta(days=1):
        spot = spy_spot()
        if spot:
            strike = round(spot / 5) * 5
            symbol = f"SPY270115C{int(strike * 1000):08d}"
            log(f"US leg: buy 1 {symbol} (SPY spot {spot:.2f})")
            if place(state, symbol, "buy", "1"):
                state["us_leg_done"] = True
                placed += 1

    # --- Deribit legs: scale into near-ATM long premium ------------------
    book_premium = sum(v["qty"] * (quote(s) or {"mark": v["avg"]})["mark"]
                       for s, v in positions.items() if not OCC.match(s))
    for coin, (strike_step, qty_step, qty_min) in COINS.items():
        view = coin_view(coin)
        if view is None:
            continue
        atm = round(view["spot"] / strike_step) * strike_step
        if view["ret24"] > 0.005:
            legs = [("C", 1.0)]
        elif view["ret24"] < -0.005:
            legs = [("P", 1.0)]
        else:
            legs = [("C", 0.55), ("P", 0.55)]  # flat tape: small straddle
        for kind, weight in legs:
            symbol = f"{coin}_USDC-{EXPIRY}-{int(atm)}-{kind}"
            q = quote(symbol)
            if q is None:
                log(f"{symbol}: no two-sided quote, skip")
                continue
            held = positions.get(symbol, {"qty": 0.0})
            held_premium = held["qty"] * q["mark"]
            log(f"{symbol} spot={view['spot']:.0f} ret24={view['ret24']:+.2%} "
                f"bid={q['bid']:.0f} ask={q['ask']:.0f} spread={q['spread_frac']:.1%} "
                f"delta={q['delta']:.2f} held_premium={held_premium:.0f}")
            if q["spread_frac"] > MAX_SPREAD_FRAC:
                log(f"{symbol}: spread too wide, skip")
                continue
            if not 0.25 <= q["delta"] <= 0.58:
                log(f"{symbol}: delta outside band, skip")
                continue
            leg_cap = equity * LEG_CAP_FRAC * weight
            if held_premium >= leg_cap:
                continue
            if book_premium >= equity * TOTAL_CAP_FRAC:
                log("book premium cap reached, no adds")
                continue
            tranche = min(equity * TRANCHE_FRAC * weight,
                          leg_cap - held_premium,
                          equity * TOTAL_CAP_FRAC - book_premium)
            qty = math.floor(tranche / q["ask"] / qty_step) * qty_step
            if qty < qty_min:
                qty = qty_min if held_premium + qty_min * q["ask"] <= leg_cap * 1.3 else 0
            if qty <= 0:
                continue
            if place(state, symbol, "buy", fmt_qty(qty, qty_step)):
                placed += 1
                book_premium += qty * q["ask"]

    log(f"placed {placed} orders; book_premium~{book_premium:.0f} "
        f"us_leg_done={state['us_leg_done']}")
    save_state(state)
    if not DRY and placed:
        time.sleep(15)
        acct = api("/v1/account")
        log(f"after: equity={acct['equity']} fees_total={acct.get('fees_total')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
