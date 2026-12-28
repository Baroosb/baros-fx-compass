"""Baros FX Compass - conservative trend bot for predicted-forex-week-01.

One invocation = one decision cycle (run it hourly from cron). The bot
reads hourly closes from Kraken's public API, scores each major pair with
an EMA(12/48) trend filter scaled by realised volatility, and nudges
predicted.gg positions toward small volatility-sized targets.

Why so small: the score is MPPM(gamma=10), which punishes variance about
five times harder than it rewards mean return. A steady +0.05%/day at
tiny volatility beats a heroic +1% day followed by a -1% day. So gross
exposure is capped near 20% of equity, each pair near 4%, and a -3%
equity drawdown brake flattens everything and stops new opens.

Safety rails:
- forex only (asset_class="fx"), Kraken-venue pairs only
- every order tagged client_order_id "mf1.<commit8>.<n>", counter kept
  in a state file outside the repo so ids never repeat across restarts
- at most MAX_ORDERS orders per run, minimum $500 notional delta
- no orders in the 16:55-17:15 New York rollover pause, none while the
  market is closed (Dec 31 17:00 NY to Jan 3 17:00 NY, weekends)
- no new opens in the thin 16:30-19:00 NY window (closes still allowed)
- dry-run unless --live is passed; COMMIT8 env required for live orders

Environment:
  CT_API_KEY   predicted.gg agent key (never commit it)
  COMMIT8      first 8 hex chars of the submitted commit SHA
  STATE_FILE   counter/state path (default ~/.predicted/fx_state.json)
  PREDICTED_API_URL  override API base (default https://api.predicted.gg)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PAIRS = {
    # predicted.gg symbol -> Kraken public pair name
    "EUR-USD.KRAKEN": "EURUSD",
    "GBP-USD.KRAKEN": "GBPUSD",
    "AUD-USD.KRAKEN": "AUDUSD",
    "USD-CAD.KRAKEN": "USDCAD",
    "USD-CHF.KRAKEN": "USDCHF",
}
MAX_ORDERS = 5
MIN_DELTA_USD = 500.0
MAX_PAIR_FRAC = 0.04       # per-pair target notional cap, share of equity
MAX_GROSS_FRAC = 0.20      # total gross exposure cap
DRAWDOWN_BRAKE = 0.97      # flatten + stop opens below 97% of start cash
START_CASH = 100_000.0
NY = ZoneInfo("America/New_York")
USER_AGENT = "baros-fx-compass/1.0"


def log(event: str, **fields) -> None:
    row = {"ts": datetime.now(timezone.utc).isoformat(), "event": event}
    row.update(fields)
    print(json.dumps(row), flush=True)


def http_json(url: str, api_key: str | None = None, payload: dict | None = None):
    """GET/POST JSON via curl (the API drops some Python TLS clients)."""
    cmd = ["curl", "-s", "--max-time", "30", "-H", f"User-Agent: {USER_AGENT}"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"request failed: {url} rc={out.returncode}")
    return json.loads(out.stdout)


def kraken_closes(pair: str, interval_min: int = 60) -> list[float]:
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval={interval_min}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    if data.get("error"):
        raise RuntimeError(f"kraken {pair}: {data['error']}")
    series = next(v for k, v in data["result"].items() if k != "last")
    return [float(candle[4]) for candle in series]  # close prices


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    acc = values[0]
    for v in values[1:]:
        acc = alpha * v + (1.0 - alpha) * acc
    return acc


def realised_vol(closes: list[float], lookback: int = 48) -> float:
    """Hourly log-return stdev over the lookback, as a fraction."""
    window = closes[-(lookback + 1):]
    rets = [math.log(b / a) for a, b in zip(window, window[1:]) if a > 0 and b > 0]
    if len(rets) < 8:
        return 0.001
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 1e-5)


def trend_signal(closes: list[float]) -> tuple[float, float]:
    """Return (signal in [-1, 1], hourly vol). Flat inside the deadband."""
    if len(closes) < 60:
        return 0.0, realised_vol(closes)
    fast = ema(closes[-72:], 12)
    slow = ema(closes[-120:], 48)
    vol = realised_vol(closes)
    # Trend strength in units of hourly volatility, squashed to [-1, 1].
    z = (fast - slow) / (closes[-1] * vol * 6.0)
    signal = math.tanh(z)
    if abs(signal) < 0.25:      # deadband: no edge, stay flat
        signal = 0.0
    return signal, vol


def market_state(now_ny: datetime) -> str:
    """'closed', 'rollover', 'thin' (no new opens) or 'open'."""
    # New Year closure: Thu Dec 31 17:00 NY -> Sun Jan 3 17:00 NY.
    close_start = datetime(2026, 12, 31, 17, 0, tzinfo=NY)
    close_end = datetime(2027, 1, 3, 17, 0, tzinfo=NY)
    if close_start <= now_ny < close_end:
        return "closed"
    if now_ny.weekday() == 5:                       # Saturday
        return "closed"
    if now_ny.weekday() == 6 and now_ny.time() < time(17, 0):   # Sunday
        return "closed"
    if now_ny.weekday() == 4 and now_ny.time() >= time(17, 0):  # Friday eve
        return "closed"
    if time(16, 55) <= now_ny.time() < time(17, 15):
        return "rollover"
    if time(16, 30) <= now_ny.time() < time(19, 0):
        return "thin"
    return "open"


def load_state(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text())
        except (ValueError, OSError):
            pass
    return {"counter": 0, "brake_tripped": False}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def unit_usd(symbol: str, price: float) -> float:
    """USD value of one unit of base currency at the pair price."""
    base, quote = symbol.split(".")[0].split("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise RuntimeError(f"unsupported pair {symbol}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="actually place orders")
    ap.add_argument("--dry-run", action="store_true", help="print plan only")
    args = ap.parse_args()
    live = args.live and not args.dry_run

    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("COMMIT8", "").strip().lower()
    base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    state_path = Path(os.environ.get(
        "STATE_FILE", str(Path.home() / ".predicted" / "fx_state.json")))
    state = load_state(state_path)

    if live and (not api_key or len(commit8) != 8):
        log("abort", reason="live needs CT_API_KEY and 8-char COMMIT8")
        return 2

    now_ny = datetime.now(NY)
    mkt = market_state(now_ny)
    log("cycle_start", market=mkt, ny_time=now_ny.isoformat(), live=live)
    if mkt in ("closed", "rollover"):
        log("skip", reason=f"market {mkt}")
        return 0

    equity = START_CASH
    positions: dict[str, float] = {}
    if api_key:
        account = http_json(f"{base_url}/v1/account", api_key)
        equity = float(account.get("equity") or START_CASH)
        book = http_json(f"{base_url}/v1/positions", api_key)
        for item in book.get("items", []):
            if item.get("asset_class") in (None, "fx"):
                positions[item["symbol"]] = float(item.get("qty") or 0)
    log("account", equity=equity, positions=positions)

    brake = equity < START_CASH * DRAWDOWN_BRAKE or state.get("brake_tripped")
    if brake and not state.get("brake_tripped"):
        state["brake_tripped"] = True
        save_state(state_path, state)
        log("brake_tripped", equity=equity)

    # Build targets: signal * vol-scaled size, capped per pair and gross.
    targets: dict[str, float] = {}
    for symbol, kraken_pair in PAIRS.items():
        try:
            closes = kraken_closes(kraken_pair)
        except Exception as exc:  # feed hiccup: hold, never guess
            log("feed_error", symbol=symbol, error=str(exc))
            targets[symbol] = None
            continue
        signal, vol = trend_signal(closes)
        price = closes[-1]
        # Calmer pair -> larger size; reference hourly vol 0.06%.
        vol_scale = min(1.5, max(0.4, 0.0006 / vol))
        frac = MAX_PAIR_FRAC * abs(signal) * vol_scale
        target = math.copysign(equity * frac, signal) if signal else 0.0
        targets[symbol] = target
        log("signal", symbol=symbol, price=price, signal=round(signal, 3),
            vol=round(vol, 6), target_usd=round(target, 2))

    gross = sum(abs(t) for t in targets.values() if t)
    cap = equity * MAX_GROSS_FRAC
    if gross > cap:
        scale = cap / gross
        targets = {s: (t * scale if t else t) for s, t in targets.items()}
        log("gross_scaled", gross=round(gross, 2), cap=round(cap, 2))

    orders = 0
    for symbol, kraken_pair in PAIRS.items():
        if orders >= MAX_ORDERS:
            break
        target = targets.get(symbol)
        if target is None:
            continue
        closes_price = None
        current_qty = positions.get(symbol, 0.0)
        # Current USD exposure needs a price; reuse the feed's last close.
        try:
            closes_price = kraken_closes(kraken_pair)[-1]
        except Exception:
            continue
        unit = unit_usd(symbol, closes_price)
        current_usd = current_qty * unit
        if brake:
            target = 0.0
        elif mkt == "thin" and abs(target) > abs(current_usd):
            target = current_usd  # thin hours: may reduce, never add
        delta = target - current_usd
        if abs(delta) < MIN_DELTA_USD:
            log("hold", symbol=symbol, current_usd=round(current_usd, 2),
                target_usd=round(target, 2))
            continue

        state["counter"] = int(state.get("counter", 0)) + 1
        client_id = f"mf1.{commit8 or 'dryrun00'}.{state['counter']}"
        if delta > 0:
            payload = {
                "client_order_id": client_id,
                "symbol": symbol,
                "asset_class": "fx",
                "side": "buy",
                "type": "market",
                "notional": f"{delta:.2f}",
                "time_in_force": "gtc",
            }
        else:
            sell_qty = min(abs(current_qty), abs(delta) / unit) \
                if current_qty > 0 else abs(delta) / unit
            payload = {
                "client_order_id": client_id,
                "symbol": symbol,
                "asset_class": "fx",
                "side": "sell",
                "type": "market",
                "qty": f"{sell_qty:.6f}",
                "time_in_force": "gtc",
            }
        if not live:
            log("dry_run_order", **payload)
            orders += 1
            continue
        save_state(state_path, state)  # counter persisted before sending
        try:
            resp = http_json(f"{base_url}/v1/orders", api_key, payload)
            log("order", **payload, response=str(resp)[:300])
        except Exception as exc:
            log("order_error", **payload, error=str(exc))
        orders += 1

    save_state(state_path, state)
    log("cycle_done", orders=orders, counter=state["counter"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
