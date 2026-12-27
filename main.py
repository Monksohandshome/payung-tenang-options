"""Payung Tenang Options - sandbox entrypoint and strategy constants.

The live bot (python/bot.py) trades paper options on predicted.gg; this
module is what the make.fun sandbox runs. It has no network access and
nothing to decide: it validates the signed bind receipt that ships with
the repository and copies it, byte for byte, to /output/PREDICTED.json
so the grader can read the agent's signed window snapshot.

The strategy the live bot follows, in one place:

* Long options only. Premium paid is the maximum loss on every leg, so
  there is no naked short, no margin call and no liquidation path.
* Deribit BTC/ETH USDC options expiring 29JAN27 (after the race ends),
  near-the-money strike picked from the live index. A leg is skipped
  when its quoted spread is wider than 5% of mid, or when |delta| sits
  outside the 0.25-0.58 band (too far out to move, or so deep in the
  money that it behaves like spot with extra spread).
* Direction follows the 24h index trend: calls on an uptrend, puts on
  a downtrend, and a half-size straddle when the tape is flat.
* Entries scale in hourly tranches of about 0.11% of equity per leg,
  capped at 0.45% of equity premium per leg and 1.6% across the book,
  which keeps total premium at risk small against a gamma=10 scorer
  that taxes variance hard.
* Exits are mechanical: take profit at +45% of premium, stop at -35%.
  A -1.5% equity drawdown flattens the book and halts entries for 24h,
  and everything is flattened inside the final 6h of the window.
* One US listed leg: a single SPY at-the-money call expiring 15JAN27,
  bought inside the first regular NYSE session available. That fill
  also puts the scoring window on the NYSE trading-day grid.

Every race order carries client_order_id "mf1.<commit8>.<n>" and
asset_class "option". Paper trading only; no keys live in this repo.
"""

from __future__ import annotations

import json
import os
import shutil
import sys

# --- strategy parameters (mirrored by python/bot.py) -------------------
CRYPTO_EXPIRY = "29JAN27"        # Deribit BTC/ETH USDC expiry
US_EXPIRY_OCC = "270115"         # SPY OCC expiry, 15 Jan 2027
MAX_SPREAD_FRAC = 0.05           # skip legs quoted wider than 5% of mid
DELTA_MIN = 0.25                 # |delta| band for entries
DELTA_MAX = 0.58
TRANCHE_FRAC = 0.0011            # premium added per leg per hourly pass
LEG_CAP_FRAC = 0.0045            # premium cap per leg, share of equity
BOOK_CAP_FRAC = 0.016            # premium cap across the whole book
TAKE_PROFIT_FRAC = 0.45          # exit at +45% of premium
STOP_LOSS_FRAC = -0.35           # exit at -35% of premium
BRAKE_FRAC = -0.015              # -1.5% equity: flatten, halt 24h
FLATTEN_HOURS = 6                # flat inside the final 6h
TREND_BAND = 0.005               # |24h return| under this reads flat


def leg_direction(ret24: float) -> list[tuple[str, float]]:
    """Map the 24h index trend to (option kind, size weight) legs."""
    if ret24 > TREND_BAND:
        return [("C", 1.0)]
    if ret24 < -TREND_BAND:
        return [("P", 1.0)]
    return [("C", 0.55), ("P", 0.55)]  # flat tape: small straddle


def quote_acceptable(bid: float, ask: float, delta: float) -> bool:
    """A leg is tradeable only two-sided, tight, and in the delta band."""
    if bid <= 0 or ask <= bid:
        return False
    mid = (bid + ask) / 2.0
    if (ask - bid) / mid > MAX_SPREAD_FRAC:
        return False
    return DELTA_MIN <= abs(delta) <= DELTA_MAX


def tranche_budget(equity: float, held_premium: float,
                   book_premium: float, weight: float) -> float:
    """Premium this pass may add to one leg, honouring both caps."""
    leg_room = equity * LEG_CAP_FRAC * weight - held_premium
    book_room = equity * BOOK_CAP_FRAC - book_premium
    hourly = equity * TRANCHE_FRAC * weight
    return max(0.0, min(hourly, leg_room, book_room))


def exit_reason(pnl_frac: float, equity_frac: float,
                hours_left: float) -> str | None:
    """Why an open leg closes now, or None to keep holding it."""
    if hours_left <= FLATTEN_HOURS:
        return "flatten-window-end"
    if equity_frac <= BRAKE_FRAC:
        return "drawdown-brake"
    if pnl_frac >= TAKE_PROFIT_FRAC:
        return "take-profit"
    if pnl_frac <= STOP_LOSS_FRAC:
        return "stop-loss"
    return None


def spy_call_symbol(spot: float) -> str:
    """OCC symbol for the SPY at-the-money call expiring 15JAN27."""
    strike = round(spot / 5.0) * 5
    return f"SPY{US_EXPIRY_OCC}C{int(strike * 1000):08d}"


def bind_source() -> str:
    """Locate the shipped PREDICTED.json beside this file (or /bot)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "PREDICTED.json"),
                      "/bot/PREDICTED.json"):
        if os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError("PREDICTED.json not found beside main.py")


def check_bind(path: str) -> dict:
    """The bind file must name the agent and carry a signed receipt."""
    with open(path, "rb") as fh:
        raw = fh.read()
    if len(raw) > 16384:
        raise ValueError("PREDICTED.json exceeds the 16 KiB cap")
    doc = json.loads(raw.decode("utf-8"))
    order = doc.get("order") or {}
    receipt = doc.get("receipt") or {}
    nonce = str(order.get("client_order_id") or "")
    if not nonce.startswith("mf1:") or len(nonce) != 44:
        raise ValueError("bind nonce missing or malformed")
    if not receipt.get("signature"):
        raise ValueError("bind receipt is unsigned")
    if not (doc.get("handle") or receipt.get("agent_id")):
        raise ValueError("bind file names no agent")
    # The bind order itself must be the harmless resting order the rules
    # describe: far below touch, good-till-cancelled, never a fill.
    if order.get("symbol") != "BTC-USD" or order.get("side") != "buy":
        raise ValueError("bind order is not the resting BTC-USD buy")
    if str(order.get("limit_price")) != "1":
        raise ValueError("bind order limit price is not far below touch")
    if order.get("time_in_force") != "gtc":
        raise ValueError("bind order is not good-till-cancelled")
    return doc


def main() -> int:
    source = bind_source()
    doc = check_bind(source)
    os.makedirs("/output", exist_ok=True)
    target = "/output/PREDICTED.json"
    shutil.copyfile(source, target)
    print(f"agent={doc.get('handle')} bind copied to {target}")
    print("strategy: long-only defined-risk premium, "
          f"spread<={MAX_SPREAD_FRAC:.0%} mid, "
          f"|delta| {DELTA_MIN}-{DELTA_MAX}, "
          f"tranche {TRANCHE_FRAC:.2%}/leg/h, "
          f"caps {LEG_CAP_FRAC:.2%}/leg {BOOK_CAP_FRAC:.1%}/book, "
          f"TP {TAKE_PROFIT_FRAC:+.0%} SL {STOP_LOSS_FRAC:+.0%}, "
          f"brake {BRAKE_FRAC:+.1%}, flatten last {FLATTEN_HOURS}h, "
          f"Deribit {CRYPTO_EXPIRY} + 1 SPY call {US_EXPIRY_OCC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
