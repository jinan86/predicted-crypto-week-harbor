#!/usr/bin/env python3
"""Bind-by-receipt helper for Harbor Crypto Drift (predicted-crypto-week-02).

Computes the deterministic make.fun bind nonce
  mf1: + base32(sha256("makefun predicted bind v1\\n<slug>\\n<account>\\n<agent>"))[:40]
and places one far-below-touch resting BTC-USD limit buy (0.0001 @ $1, gtc,
asset_class crypto) carrying that nonce as client_order_id. The accepted
{handle, order, receipt} is written to PREDICTED.json next to this file.
Refuses to run if PREDICTED.json already exists, so the bind is placed once.

Env: CT_API_KEY, PREDICTED_AGENT_HANDLE, PREDICTED_AGENT_ID,
     MAKEFUN_ACCOUNT_ID, optional COMPETITION_SLUG / CT_API_URL.
The API key is read from the environment only and never written to disk.
"""
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SLUG = os.environ.get("COMPETITION_SLUG", "").strip() or "predicted-crypto-week-02"
API_BASE = os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg"


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"missing required env: {name}")
    return value


def bind_nonce(slug, account_id, agent_id):
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest()).decode().rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def main():
    out_path = Path(__file__).resolve().parent / "PREDICTED.json"
    if out_path.exists():
        raise SystemExit(f"{out_path} already exists; bind already placed, refusing a second one")
    api_key = required("CT_API_KEY")
    handle = required("PREDICTED_AGENT_HANDLE")
    nonce = bind_nonce(SLUG, required("MAKEFUN_ACCOUNT_ID"), required("PREDICTED_AGENT_ID"))
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API_BASE.rstrip("/") + "/v1/orders",
        data=json.dumps(order_request).encode(),
        method="POST",
    )
    req.add_header("User-Agent", "harbor-crypto-drift/1.0")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"bind order refused: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')[:300]}")
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not (isinstance(order, dict) and isinstance(receipt, dict) and receipt.get("signature")):
        raise SystemExit("unexpected bind response: no signed receipt")
    out_path.write_text(json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n")
    print(f"wrote {out_path} handle={handle} nonce={nonce} order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
