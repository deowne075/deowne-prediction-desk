"""Bind-by-receipt for predicted-predictions-week-01 (Python 3, stdlib only).

Computes the deterministic 44-char bind nonce

    mf1: + first 40 chars of lowercase unpadded RFC 4648 base32(
             sha256("makefun predicted bind v1\\n"
                    + competition_slug + "\\n"
                    + makefun_account_id + "\\n"
                    + agent_id))

then places one resting far-below-touch limit BUY on BTC-USD
(asset_class "crypto", qty "0.0001", limit_price "1", time_in_force "gtc")
with client_order_id = that exact nonce, via POST /v1/orders on
https://api.predicted.gg, and writes PREDICTED.json at the repository root as

    {"handle": "...", "order": {...}, "receipt": {...}}

The BTC-USD bind order works around the clock and, at a $1 limit, never fills,
so out_of_class_fills stays 0. (Resting mf1: bind orders are excluded from the
venue's tagged-order ratio, so it does not count against the >=80% gate.)

The API key comes from the CT_API_KEY environment variable, or the
"CT_API_KEY=" line of ~/.predicted.env (a shell source-compatible file:
KEY=VALUE lines; the environment wins). The key is never printed.

This entry's fixed values (per the bounty):
  competition_slug   predicted-predictions-week-01
  makefun_account_id 01a2bc18-5851-76f7-804c-c90365ac21fa
  agent_id           agt_qzp4fsw76ogjqqjertpztlswl4
  handle             deowne-macro

Usage:  python3 bind.py        (writes PREDICTED.json next to this script)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# predicted.gg answers 403 to Python's own default user agent.
USER_AGENT = "predicted-predictions-week-01-bind"
DECIMAL_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")

# This entry's fixed bind identity.
COMPETITION_SLUG = "predicted-predictions-week-01"
MAKEFUN_ACCOUNT_ID = "01a2bc18-5851-76f7-804c-c90365ac21fa"
AGENT_ID = "agt_qzp4fsw76ogjqqjertpztlswl4"
HANDLE = "deowne-macro"

# 24/7 resting far-below-touch bind limit on BTC-USD; at $1 it never fills.
DEFAULT_BASE_URL = "https://api.predicted.gg"
BIND_SYMBOL = "BTC-USD"
BIND_ASSET_CLASS = "crypto"
BIND_TIME_IN_FORCE = "gtc"
BIND_QTY = "0.0001"
BIND_LIMIT_PRICE = "1"


def compute_bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """Return the 44-char bind nonce matching ^mf1:[a-z2-7]{40}$ (exactly the starter's recipe)."""
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}".encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def load_predicted_env() -> None:
    """Fill still-empty vars from ~/.predicted.env (KEY=VALUE lines). The environment wins."""
    path = Path.home() / ".predicted.env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = val.strip().strip('"').strip("'")


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(
        f"Missing required environment variable: {' or '.join(names)} "
        f"(set CT_API_KEY or put it in ~/.predicted.env; never commit it)"
    )


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    method = "GET" if payload is None else "POST"
    req = Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def main() -> int:
    load_predicted_env()
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or os.environ.get("CT_API_URL", "").strip() or DEFAULT_BASE_URL
    api_key = required_env("CT_API_KEY")

    # Optional overrides; the defaults are exactly the RULES.txt bind order.
    explicit_price = os.environ.get("BIND_LIMIT_PRICE", "").strip()
    limit_price = explicit_price or BIND_LIMIT_PRICE
    if not DECIMAL_RE.match(limit_price) or float(limit_price) <= 0.0:
        raise ValueError("limit price must be a positive decimal string")

    nonce = compute_bind_nonce(COMPETITION_SLUG, MAKEFUN_ACCOUNT_ID, AGENT_ID)
    if not re.fullmatch(r"mf1:[a-z2-7]{40}", nonce):
        raise RuntimeError("computed bind nonce does not match ^mf1:[a-z2-7]{40}$")

    order_request: dict[str, Any] = {
        "client_order_id": nonce,
        "symbol": BIND_SYMBOL,
        "asset_class": BIND_ASSET_CLASS,
        "side": "buy",
        "type": "limit",
        "qty": BIND_QTY,
        "limit_price": limit_price,
        "time_in_force": BIND_TIME_IN_FORCE,
    }
    accepted = api_json(base_url, api_key, "/v1/orders", payload=order_request)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("Unexpected POST /v1/orders response: expected OrderAccepted {order, receipt}")

    out_path = Path(os.environ.get("PREDICTED_OUT", str(Path(__file__).resolve().parent / "PREDICTED.json"))).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"handle": HANDLE, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    # The key itself is never printed; the nonce is public (a hash), so it is fine to show.
    print(f"Wrote bind receipt for @{HANDLE} ({nonce}, order {receipt.get('order_id')}) to {out_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
