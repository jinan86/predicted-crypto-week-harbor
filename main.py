#!/usr/bin/env python3
"""Sandbox entrypoint for Harbor Crypto Drift (predicted-crypto-week-02).

Copies the bind-by-receipt file PREDICTED.json sitting next to this script
(or at /bot/PREDICTED.json in the grader sandbox) to /output/PREDICTED.json,
byte for byte. Offline, stdlib only, no secrets.
"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")
MAX_BYTES = 16384


def validate(data: bytes) -> dict:
    """Check the bind file shape the grader's bind_file gate expects."""
    if len(data) > MAX_BYTES:
        raise ValueError(f"PREDICTED.json is {len(data)} bytes, limit is {MAX_BYTES}")
    doc = json.loads(data.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("PREDICTED.json must be a JSON object")
    handle = doc.get("handle")
    order = doc.get("order")
    receipt = doc.get("receipt")
    if not (isinstance(handle, str) and handle):
        raise ValueError("PREDICTED.json missing handle")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise ValueError("PREDICTED.json missing order/receipt objects")
    nonce = order.get("client_order_id", "")
    if not NONCE_RE.match(str(nonce)):
        raise ValueError(f"bind nonce has wrong shape: {nonce!r}")
    if order.get("asset_class") != "crypto":
        raise ValueError("bind order asset_class must be crypto")
    if not receipt.get("signature"):
        raise ValueError("receipt missing signature")
    if not (receipt.get("agent_id") or handle):
        raise ValueError("receipt missing agent_id and no handle fallback")
    return doc


def source_path() -> Path:
    here = Path(__file__).resolve().parent / "PREDICTED.json"
    if here.is_file():
        return here
    return Path("/bot/PREDICTED.json")


def main() -> int:
    src = source_path()
    data = src.read_bytes()
    doc = validate(data)
    print(f"validated bind for handle={doc['handle']} nonce={doc['order']['client_order_id']}")
    out_dir = Path(os.environ.get("OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / "PREDICTED.json"
    tmp = out_dir / ".PREDICTED.json.tmp"
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    shutil.move(str(tmp), str(dst))
    print(f"copied {len(data)} bytes to {dst}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - surface any failure plainly
        print(f"main.py failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
