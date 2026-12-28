"""Bind the predicted.gg agent to this make.fun entry (bind-by-receipt).

Computes the deterministic nonce, places one far-below-touch resting
BTC-USD limit buy carrying it (never fills, adds no fill), and writes
PREDICTED.json at the repo root from the signed receipt.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
     PREDICTED_AGENT_HANDLE. Optional: PREDICTED_API_URL, PREDICTED_OUT.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SLUG = "predicted-forex-week-01"
NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    encoded = base64.b32encode(digest).decode().rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def post_order(base_url: str, api_key: str, payload: dict) -> dict:
    cmd = [
        "curl", "-s", "--max-time", "30",
        "-H", "User-Agent: baros-fx-compass/1.0",
        "-H", f"Authorization: Bearer {api_key}",
        "-H", "Content-Type: application/json",
        "-d", json.dumps(payload),
        f"{base_url}/v1/orders",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"bind order request failed rc={out.returncode}")
    return json.loads(out.stdout)


def main() -> int:
    def need(name: str) -> str:
        value = os.environ.get(name, "").strip()
        if not value:
            raise SystemExit(f"missing env {name}")
        return value

    api_key = need("CT_API_KEY")
    account_id = need("MAKEFUN_ACCOUNT_ID")
    agent_id = need("PREDICTED_AGENT_ID")
    handle = need("PREDICTED_AGENT_HANDLE")
    base_url = os.environ.get(
        "PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    out_path = Path(os.environ.get(
        "PREDICTED_OUT",
        str(Path(__file__).resolve().parent.parent / "PREDICTED.json")))

    nonce = bind_nonce(SLUG, account_id, agent_id)
    assert NONCE_RE.match(nonce), nonce
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    resp = post_order(base_url, api_key, payload)
    order = resp.get("order") or resp
    receipt = resp.get("receipt")
    if not receipt or not receipt.get("signature"):
        print(f"no signed receipt in response: {str(resp)[:400]}", file=sys.stderr)
        return 1
    doc = {"handle": handle, "order": order, "receipt": receipt}
    out_path.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"bound {handle} nonce={nonce} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
