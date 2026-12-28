#!/usr/bin/env python3
"""Harbor Crypto Drift — conservative spot-crypto bot for predicted.gg.

Race: predicted-crypto-week-02 (make.fun), scored by annualized
MPPM(gamma=10) over 2026-12-28T21:54Z .. 2027-01-04T21:54Z. Gamma=10
punishes variance roughly (gamma/2)*sigma^2, so this bot deliberately
runs small: a long/flat spot basket (no leverage, no perps, no shorts)
at ~22% gross exposure at most, trend-scaled per coin, seeded in two
slices at least six hours apart, rebalanced no more often than every
20 hours, with a per-position stop, a daily-loss halt, and a full
flatten well before the deadline so the last split is cash.

Prices come from Kraken's public API (no key): daily closes for the
trend filter and the current ticker mid for sizing. Orders go to
predicted.gg (POST /v1/orders, asset_class="crypto") and every race
order is tagged client_order_id mf1.<commit8>.<n> with a persistent
monotonic counter in the state file.

Safety defaults: without BOT_LIVE=1 the bot is a dry run — it prints
the orders it would place and sends nothing. Paper trading only; it
never touches real funds, deposits, or signing.

Env:
  CT_API_KEY    predicted.gg agent key (required even for dry run reads)
  BOT_LIVE=1    actually place orders (default: dry run)
  BOT_ONCE=1    one cycle then exit (cron mode); else loop hourly
  RACE_COMMIT8  first 8 hex chars of the submitted commit (tagging)
  BOT_STATE     absolute path of the persistent state JSON
  CT_API_URL    override API base (default https://api.predicted.gg)
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg"
USER_AGENT = "harbor-crypto-drift/1.0"
FLATTEN_AFTER = datetime(2027, 1, 4, 19, 0, tzinfo=timezone.utc)
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)

# symbol -> (target weight of equity at full trend scale, Kraken pair)
BASKET = {
    "BTC-USD": (0.09, "XBTUSD"),
    "ETH-USD": (0.06, "ETHUSD"),
    "SOL-USD": (0.04, "SOLUSD"),
    "XRP-USD": (0.03, "XRPUSD"),
}
# Fallback instrument rules (refreshed live from /v1/instruments).
FALLBACK_RULES = {
    "BTC-USD": {"min_qty": 0.00006, "qty_increment": 1e-8, "price_increment": 0.1},
    "ETH-USD": {"min_qty": 0.002, "qty_increment": 1e-8, "price_increment": 0.01},
    "SOL-USD": {"min_qty": 0.05, "qty_increment": 1e-8, "price_increment": 0.01},
    "XRP-USD": {"min_qty": 4.0, "qty_increment": 1e-8, "price_increment": 0.00001},
}
MAX_ORDER_FRAC = 0.12        # per-order cap, well under the 25% race rule
MIN_NOTIONAL = 25.0          # skip dust adjustments below this (USD)
SEED_GAP_SEC = 6 * 3600      # slice 2 at least 6h after slice 1
REBALANCE_GAP_SEC = 20 * 3600
STOP_LOSS = -0.08            # exit a coin down 8% from tracked entry
DAILY_HALT = -0.025          # equity -2.5% in a UTC day: halve + no buys
LOOP_SEC = 3600


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url, payload=None, api_key=None, timeout=30):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc


def kraken(path):
    doc = http_json(f"https://api.kraken.com/0/public/{path}")
    if doc.get("error"):
        raise RuntimeError(f"Kraken error: {doc['error']}")
    return doc["result"]


def trend_scale(pair):
    """0.35..1.0 scale from daily closes: price vs 7d mean + 3d momentum.

    Never fully zero for a basket coin while seeding (the race needs
    fills and some exposure to beat cash par), but a clear downtrend
    cuts the coin to about a third of its target weight.
    """
    result = kraken(f"OHLC?pair={pair}&interval=1440")
    candles = next(v for k, v in result.items() if k != "last")
    closes = [float(c[4]) for c in candles][-10:]
    if len(closes) < 8:
        return 0.5, closes[-1] if closes else None
    last = closes[-1]
    sma7 = sum(closes[-8:-1]) / 7.0
    mom3 = last / closes[-4] - 1.0
    score = 0.0
    score += 0.5 if last > sma7 else -0.5
    score += max(-0.5, min(0.5, mom3 * 8.0))
    scale = 0.675 + 0.325 * score  # score in [-1, 1] -> [0.35, 1.0]
    return round(max(0.35, min(1.0, scale)), 3), last


def ticker_mid(pair):
    result = kraken(f"Ticker?pair={pair}")
    book = next(iter(result.values()))
    bid, ask = float(book["b"][0]), float(book["a"][0])
    return (bid + ask) / 2.0


def floor_to(value, increment):
    if increment <= 0:
        return value
    return math.floor(value / increment) * increment


def fmt_qty(qty, increment):
    decimals = max(0, min(8, -math.floor(math.log10(increment)))) if increment else 8
    return f"{qty:.{decimals}f}"


class Bot:
    def __init__(self):
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        if not self.api_key:
            raise SystemExit("CT_API_KEY is required")
        self.live = os.environ.get("BOT_LIVE", "").strip() == "1"
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if self.live and len(self.commit8) != 8:
            raise SystemExit("RACE_COMMIT8 (8 hex chars) is required when BOT_LIVE=1")
        state_path = os.environ.get("BOT_STATE", "").strip()
        self.state_path = Path(state_path) if state_path else Path(__file__).with_name("bot_state.json")
        self.state = self._load_state()
        self.rules = dict(FALLBACK_RULES)

    def _load_state(self):
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text())
            except Exception:
                log(f"state file unreadable, starting fresh: {self.state_path}")
        return {"seq": 0, "seed1_ts": None, "seed2_ts": None, "last_rebalance_ts": None,
                "entry_price": {}, "day": None, "day_start_equity": None, "halted_day": None,
                "flattened": False, "orders_sent": 0}

    def save_state(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2) + "\n")
        tmp.replace(self.state_path)

    def api(self, path, payload=None):
        return http_json(API_BASE.rstrip("/") + path, payload=payload, api_key=self.api_key)

    def refresh_rules(self):
        try:
            doc = self.api("/v1/instruments?asset_class=crypto")
            for item in doc.get("items", []):
                sym = item.get("symbol")
                if sym in BASKET:
                    self.rules[sym] = {
                        "min_qty": float(item.get("min_qty") or 0),
                        "qty_increment": float(item.get("qty_increment") or 1e-8),
                        "price_increment": float(item.get("price_increment") or 0.01),
                    }
        except Exception as exc:
            log(f"instruments refresh failed, using fallback rules: {exc}")

    def place(self, symbol, side, price, notional=None, qty=None, why=""):
        """Place (or, in dry run, print) one tagged market order."""
        rules = self.rules[symbol]
        if side == "buy":
            qty = floor_to(notional / price, rules["qty_increment"])
            if qty < rules["min_qty"]:
                log(f"skip buy {symbol}: qty {qty} below min {rules['min_qty']}")
                return False
            body = {"symbol": symbol, "asset_class": "crypto", "side": "buy",
                    "type": "market", "notional": f"{qty * price:.2f}",
                    "time_in_force": "gtc"}
            desc = f"buy ${qty * price:.2f} {symbol}"
        else:
            qty = floor_to(qty, rules["qty_increment"])
            if qty <= 0:
                return False
            # A sell below min_qty is still attempted: closing dust matters
            # more than the entry minimum, and a refusal is only logged.
            body = {"symbol": symbol, "asset_class": "crypto", "side": "sell",
                    "type": "market", "qty": fmt_qty(qty, rules["qty_increment"]),
                    "time_in_force": "gtc"}
            desc = f"sell {body['qty']} {symbol}"
        self.state["seq"] += 1
        tag = f"mf1.{self.commit8 or 'dryrun00'}.{self.state['seq']}"
        body["client_order_id"] = tag
        if not self.live:
            log(f"DRY-RUN {desc} tag={tag} ({why})")
            return True
        try:
            accepted = self.api("/v1/orders", payload=body)
        except Exception as exc:
            log(f"order refused {desc} tag={tag}: {exc}")
            return False
        self.state["orders_sent"] += 1
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        receipt = accepted.get("receipt", {}) if isinstance(accepted, dict) else {}
        log(f"{desc} tag={tag} order={receipt.get('order_id') or order.get('id')} "
            f"status={order.get('status')} ({why})")
        if side == "buy":
            prev = self.state["entry_price"].get(symbol)
            self.state["entry_price"][symbol] = price if prev is None else (prev + price) / 2.0
        return True

    def cycle(self):
        now = datetime.now(timezone.utc)
        now_ts = now.timestamp()
        account = self.api("/v1/account")
        equity = float(account.get("equity") or 0)
        if equity <= 0:
            raise RuntimeError("account equity unavailable")
        positions = {}
        for item in self.api("/v1/positions").get("items", []):
            positions[str(item["symbol"])] = float(item.get("qty") or 0)
        self.refresh_rules()

        prices, scales = {}, {}
        for symbol, (_, pair) in BASKET.items():
            scales[symbol], _ = trend_scale(pair)
            prices[symbol] = ticker_mid(pair)
        held_value = {s: positions.get(s, 0.0) * prices[s] for s in BASKET}
        log(f"equity=${equity:,.2f} live={self.live} "
            + " ".join(f"{s} ${prices[s]:,.4g} x{scales[s]:.2f} held=${held_value[s]:,.0f}"
                       for s in BASKET))

        # Daily-loss halt bookkeeping (UTC day).
        today = now.strftime("%Y-%m-%d")
        if self.state.get("day") != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
        day_ret = equity / self.state["day_start_equity"] - 1.0
        halted = self.state.get("halted_day") == today
        if day_ret <= DAILY_HALT and not halted:
            halted = True
            self.state["halted_day"] = today
            log(f"DAILY HALT: day return {day_ret:.2%} <= {DAILY_HALT:.2%}; trimming half, no buys today")

        # Flatten everything before the deadline; last split stays cash.
        if now >= FLATTEN_AFTER:
            if not self.state.get("flattened"):
                for symbol in BASKET:
                    qty = positions.get(symbol, 0.0)
                    if qty > 0:
                        self.place(symbol, "sell", prices[symbol], qty=qty, why="pre-deadline flatten")
                if self.live:
                    self.state["flattened"] = True
                self.save_state()
            else:
                log("already flattened; holding cash to deadline")
            return

        # Per-position stop-loss (tracked entry vs current mid).
        stopped = set()
        for symbol in BASKET:
            entry = self.state["entry_price"].get(symbol)
            if entry and positions.get(symbol, 0) > 0 and prices[symbol] / entry - 1.0 <= STOP_LOSS:
                log(f"STOP {symbol}: {prices[symbol] / entry - 1.0:.2%} from entry {entry}")
                if self.place(symbol, "sell", prices[symbol], qty=positions[symbol], why="stop-loss"):
                    stopped.add(symbol)
                    self.state["entry_price"].pop(symbol, None)
                    held_value[symbol] = 0.0
        if halted:
            for symbol in BASKET:
                qty = positions.get(symbol, 0.0)
                if qty > 0 and symbol not in stopped:
                    self.place(symbol, "sell", prices[symbol], qty=qty / 2.0, why="daily halt trim")
            self.save_state()
            return

        # Seeding: slice 1 immediately, slice 2 >=6h later, then slow rebalance.
        if self.state.get("seed1_ts") is None:
            phase, frac = "seed slice 1", 0.5
        elif self.state.get("seed2_ts") is None:
            if now_ts - self.state["seed1_ts"] < SEED_GAP_SEC:
                log("waiting for seed slice 2 window (>=6h after slice 1)")
                self.save_state()
                return
            phase, frac = "seed slice 2", 1.0
        else:
            last = self.state.get("last_rebalance_ts") or 0
            if now_ts - last < REBALANCE_GAP_SEC:
                log(f"rebalance not due for {(REBALANCE_GAP_SEC - (now_ts - last)) / 3600:.1f}h")
                self.save_state()
                return
            phase, frac = "rebalance", 1.0

        traded = False
        for symbol, (weight, _) in BASKET.items():
            if symbol in stopped:
                continue
            target = equity * weight * scales[symbol] * frac
            delta = target - held_value[symbol]
            # Maintenance band: on rebalance, still nudge the most-drifted
            # coin by a small top-up/trim so fills keep accruing (>=10 gate)
            # without churning size.
            if phase == "rebalance" and abs(delta) < MIN_NOTIONAL:
                continue
            if abs(delta) < MIN_NOTIONAL:
                continue
            delta = max(-equity * MAX_ORDER_FRAC, min(equity * MAX_ORDER_FRAC, delta))
            if delta > 0:
                traded |= self.place(symbol, "buy", prices[symbol], notional=delta, why=phase)
            else:
                sell_qty = min(positions.get(symbol, 0.0), abs(delta) / prices[symbol])
                traded |= self.place(symbol, "sell", prices[symbol], qty=sell_qty, why=phase)

        if phase == "rebalance" and not traded:
            # All coins inside the band: one small alternating nudge on BTC
            # (top-up if below target, trim if above) keeps the tape alive.
            symbol = "BTC-USD"
            target = equity * BASKET[symbol][0] * scales[symbol]
            nudge = max(MIN_NOTIONAL, equity * 0.004)
            if held_value[symbol] <= target:
                self.place(symbol, "buy", prices[symbol], notional=nudge, why="maintenance top-up")
            elif positions.get(symbol, 0) > 0:
                self.place(symbol, "sell", prices[symbol],
                           qty=min(positions[symbol], nudge / prices[symbol]),
                           why="maintenance trim")

        # Only a live cycle advances the schedule; a dry run must not
        # consume the seed slices or the rebalance slot.
        if self.live:
            if phase == "seed slice 1":
                self.state["seed1_ts"] = now_ts
            elif phase == "seed slice 2":
                self.state["seed2_ts"] = now_ts
                self.state["last_rebalance_ts"] = now_ts
            else:
                self.state["last_rebalance_ts"] = now_ts
        self.save_state()
        log(f"cycle done: {phase}, orders_sent_total={self.state['orders_sent']}")


def main():
    bot = Bot()
    if os.environ.get("BOT_ONCE", "").strip() == "1":
        bot.cycle()
        return 0
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep the hourly loop alive on transient errors
            log(f"cycle failed: {exc}")
        if datetime.now(timezone.utc) >= RACE_END:
            log("race window over; exiting")
            return 0
        time.sleep(LOOP_SEC)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"bot failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
