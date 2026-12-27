"""Bind-by-receipt for predicted-options-all-week-01 (stdlib only).

Computes the deterministic bind nonce, places one far-below-touch resting
limit buy on BTC-USD (asset_class crypto, qty 0.0001, limit 1, gtc) that
never fills, and writes {handle, order, receipt} to ../PREDICTED.json.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
     PREDICTED_AGENT_HANDLE, optional PREDICTED_API_URL, PREDICTED_OUT.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SLUG = "predicted-options-all-week-01"


def nonce(slug: str, account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    ).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    key = os.environ["CT_API_KEY"]
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    out = pathlib.Path(os.environ.get("PREDICTED_OUT", "../PREDICTED.json")).resolve()
    payload = {"client_order_id": nonce(SLUG, account_id, agent_id),
               "symbol": "BTC-USD", "asset_class": "crypto", "side": "buy",
               "type": "limit", "qty": "0.0001", "limit_price": "1",
               "time_in_force": "gtc"}
    cmd = ["curl", "-sS", "-m", "60", "-H", "User-Agent: payung-tenang-options/1.0",
           "-H", "Accept: application/json", "-H", "Content-Type: application/json",
           "-H", f"Authorization: Bearer {key}", "-d", json.dumps(payload),
           "-w", "\n%{http_code}", API + "/v1/orders"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    body, _, code = proc.stdout.rpartition("\n")
    if not code.startswith("2"):
        print(f"HTTP {code}: {body[:400]}", file=sys.stderr)
        return 1
    accepted = json.loads(body)
    out.write_text(json.dumps({"handle": handle, "order": accepted["order"],
                               "receipt": accepted["receipt"]}, indent=2) + "\n")
    print(f"wrote {out} nonce={payload['client_order_id']} "
          f"order={accepted['receipt'].get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
