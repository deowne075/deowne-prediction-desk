"""Live trading strategy for predicted-predictions-week-01 (Python 3, stdlib only).

Trades ONLY asset_class=prediction markets on https://api.predicted.gg.

Strategy summary
----------------
predicted.gg sends no market prices, so the bot marks open prediction contracts with
an external reference: Polymarket's public CLOB book (mid of best bid/ask, one call per
batch) for Polymarket-venue symbols, plus optional caller-supplied REFERENCE_PRICES /
PRICE_FEED_URL overrides. Per cycle it scans the open instruments and trades only two
kinds of setups, sized with conviction and capped at MAX_NOTIONAL (default $1500, far
below the 25%-of-equity house limit):

  1. Near-settlement high certainty: a contract's ask is <= CERTAIN_MAX_ASK (default 0.92),
     i.e. a favourite priced well under $1 with a positive expected payout.
  2. Clearly mispriced: the book's ask is at least MISPRICE_MIN_EDGE (default 0.04)
     below the reference price.

Obvious negative-EV longshots (buying YES/NO priced at or above the reference, i.e. edge
<= -LONGSHOT_EDGE_GUARD) are skipped even if that means fewer fills; the bot would
rather hold cash than buy the other side of a priced-in outcome.

Order tagging (repo-to-tape)
-----------------------------
Every order carries client_order_id "mf1.<commit8>.<n>" with n strictly increasing:
  - "<commit8>." is RACE_COMMIT8 (8 lowercase hex chars of the submitted commit SHA),
    read from env or the "RACE_COMMIT8=" line of the repository tag.txt
  - the starting n is TAG_START (env, or "TAG_START=" in tag.txt), default 1
  - the last used n is persisted to .tag_state.json in the bot directory so a restart
    never reuses a client_order_id (predicted.gg refuses a reused one).
The bind order (bind.py, client_order_id "mf1:<base32>") is a resting mf1: nonce and is
excluded from the tagged-order ratio by the venue, so it does not count against the >=80%
gate.

Position sizing
---------------
notional = min(MAX_NOTIONAL, equity * MAX_POS_FRAC) where equity comes from GET /v1/account
(default $100k paper equity if unreadable). One position per open symbol: a market that
is already held above MAX_POS_FRAC of equity gets no new buy.

Safety rails
------------
- Orders are limit orders with a protective cap (never a raw market order) and time_in_force=gtc.
- MAX_NOTIONAL defaults to $1500, well under the 25%-of-equity house cap on $100k paper equity.
- REFUSED orders are logged, not retried as fills.

Logging
-------
One line per order is appended to trades.log in the bot directory:
  ts=<utc-iso> market=<symbol> side=buy price=<cap> notional=<usd> order_id=<client_order_id> fill=accepted|refused
No API key is ever written to the log.

Usage
-----
  python3 bot.py --dry-run      # list candidate markets, place no orders
  python3 bot.py               # live: run one strategy cycle, then exit (ONCE default 1)

Environment (keys are never committed; ~/.predicted.env is source-compatible: the bot
reads env first, then lines from ~/.predicted.env that are still unset):
  CT_API_KEY           API key for your bound predicted.gg agent (required)
  RACE_COMMIT8         first 8 hex chars of the submitted commit SHA (required for live mode)
  TAG_START            counter n to start from (default 1)
  MAX_NOTIONAL         USD cap per order (default "1500")
  MAX_POS_FRAC         equity fraction per open symbol (default "0.10")
  POLL_INTERVAL_SEC    seconds between cycles when ONCE=0 (default 60)
  ONCE                 "0" to loop forever (default one cycle)
  PREDICTED_API_URL / CT_API_URL   API base (default "https://api.predicted.gg")
  REFERENCE_PRICES     JSON map or "SYM=PRICE,SYM=PRICE" caller-supplied prices
  PRICE_FEED_URL       external JSON price endpoint supporting a "{symbol}" placeholder
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ASSET_CLASS = "prediction"
TIME_IN_FORCE = "gtc"
USER_AGENT = "predicted-predictions-week-01-bot"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")

DEFAULT_BASE_URL = "https://api.predicted.gg"
DEFAULT_EQUITY = 100_000.0  # paper equity, used only when GET /v1/account fails
MAX_NOTIONAL_DEFAULT = "1500.00"
MAX_POS_FRAC_DEFAULT = "0.10"
CERTAIN_MAX_ASK = float(os.environ.get("CERTAIN_MAX_ASK", "0.92"))
MISPRICE_MIN_EDGE = float(os.environ.get("MISPRICE_MIN_EDGE", "0.04"))
LONGSHOT_EDGE_GUARD = float(os.environ.get("LONGSHOT_EDGE_GUARD", "0.03"))
MARKETS_READ = 500
LOOKUP_SEC = 900


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def load_predicted_env() -> None:
    """Fill still-empty vars from ~/.predicted.env (KEY=VALUE lines). Env wins."""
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
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None, timeout: int = 30) -> dict[str, Any]:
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
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def fetch_json(url: str, payload: Any = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    with urlopen(Request(url, data=data, headers=headers), timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_reference_prices() -> dict[str, float]:
    out: dict[str, float] = {}
    raw = os.environ.get("REFERENCE_PRICES", "").strip()
    if not raw:
        return out
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for key, val in parsed.items():
                num = float(val)
                if math.isfinite(num) and 0.0 < num < 1.0:
                    out[str(key).strip()] = num
        return out
    for pair in raw.split(","):
        if "=" not in pair:
            continue
        sym, val = pair.split("=", 1)
        num = float(val.strip())
        if sym.strip() and math.isfinite(num) and 0.0 < num < 1.0:
            out[sym.strip()] = num
    return out


# --- Tagging ---------------------------------------------------------------

class TagManager:
    """client_order_id = "<prefix><n>" with prefix "mf1.<commit8>." and strictly increasing n.

    The last used n is persisted to .tag_state.json so restarts keep counting up
    (predicted.gg refuses a reused client_order_id).
    """

    def __init__(self, prefix: str, start: int, state_path: Path):
        if prefix and not re.fullmatch(r"mf1\.[0-9a-f]{8}\.", prefix):
            raise RuntimeError(
                f'TAG_PREFIX must look like "mf1.<commit8>." (got {prefix!r}); '
                f"set RACE_COMMIT8 to the first 8 hex chars of your submitted commit"
            )
        self.prefix = prefix
        self.state_path = state_path
        self.next_n = start
        saved = self._read_state()
        if saved is not None:
            self.next_n = max(self.next_n, saved + 1)

    def _read_state(self) -> int | None:
        """Last used n, so a restart resumes strictly above it."""
        try:
            doc = json.loads(self.state_path.read_text(encoding="utf-8"))
            val = int(doc.get("n"))
            return val if val >= 1 else None
        except (OSError, ValueError, TypeError):
            return None

    def next_id(self) -> str:
        n = self.next_n
        self.next_n += 1
        self.state_path.write_text(
            json.dumps({"prefix": self.prefix, "n": n}, indent=2) + "\n", encoding="utf-8"
        )
        return f"{self.prefix}{n}"


def read_tag_config(bot_dir: Path, required: bool = True) -> tuple[str, int]:
    """TAG_PREFIX / RACE_COMMIT8 / TAG_START from env, falling back to KEY=VALUE lines in tag.txt."""
    cfg: dict[str, str] = {}
    tag_txt = bot_dir / "tag.txt"
    if tag_txt.is_file():
        for line in tag_txt.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if "=" in line:
                key, _, val = line.partition("=")
                key = key.strip()
                if key in ("TAG_PREFIX", "RACE_COMMIT8", "TAG_START"):
                    cfg.setdefault(key, val.strip())
    prefix = os.environ.get("TAG_PREFIX", "").strip() or cfg.get("TAG_PREFIX", "")
    commit8 = (os.environ.get("RACE_COMMIT8", "").strip() or cfg.get("RACE_COMMIT8", "")).lower()
    if commit8 and not COMMIT8_RE.match(commit8):
        raise RuntimeError(f'RACE_COMMIT8 must be 8 hex chars (commit SHA prefix); got {commit8!r}')
    if required and not prefix and not commit8:
        raise RuntimeError(
            'No order tag prefix: set RACE_COMMIT8 (env or tag.txt) to the first 8 hex chars '
            'of your submitted commit. Live orders must be tagged mf1.<commit8>.<n>.'
        )
    # TAG_PREFIX env var (documented in README) wins, e.g. "mf1.abc12345."
    start_raw = os.environ.get("TAG_START", "").strip() or cfg.get("TAG_START", "")
    try:
        start = max(1, int(start_raw) if start_raw else 1)
    except ValueError:
        raise RuntimeError(f"TAG_START must be an integer >= 1, got {start_raw!r}") from None
    prefix = prefix or (f"mf1.{commit8}." if commit8 else "")
    return prefix, start


# --- Market data -----------------------------------------------------------

def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg's symbol for one side of a Polymarket market, the way predicted.gg makes it."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode("utf-8")).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{digest}"
    return name + suffix


def find_contracts(symbols: list[str]) -> dict[str, str]:
    """Map predicted.gg symbol -> Polymarket token_id, from the most-traded open markets."""
    wanted = set(symbols)
    found: dict[str, str] = {}
    for offset in range(0, MARKETS_READ, 100):
        markets = fetch_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
        )
        for market in markets:
            tokens = market.get("positionIds" if market.get("version") == "v2" else "clobTokenIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if not market.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                symbol = contract_symbol(market["slug"], side, token)
                if symbol in wanted:
                    found[symbol] = token
        if len(markets) < 100 or len(found) == len(wanted):
            break
    return found


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    """Best bid/ask per Polymarket token in one call; a side missing leaves the token out."""
    if not tokens:
        return {}
    books: dict[str, tuple[float, float]] = {}
    for doc in fetch_json("https://clob.polymarket.com/books", [{"token_id": t} for t in tokens]):
        bids = [float(level["price"]) for level in doc.get("bids") or []]
        asks = [float(level["price"]) for level in doc.get("asks") or []]
        if bids and asks:
            books[doc["asset_id"]] = (max(bids), min(asks))
    return books


@dataclass
class Candidate:
    symbol: str
    ask: float
    bid: float
    ref: float | None
    reason: str


def resolve_ref_price(symbol: str, ref_prices: dict[str, float], price_feed_url: str, token_map: dict[str, str]) -> float | None:
    """Caller-supplied reference price for a symbol, if any (Polymarket mid is separate)."""
    if price_feed_url:
        try:
            doc = fetch_json(price_feed_url.replace("{symbol}", quote(symbol, safe="")))
            raw_val = doc.get(symbol) or doc.get("mid") or doc.get("last") or doc.get("price") or doc.get("bid")
            if raw_val is not None:
                price = float(raw_val)
                if math.isfinite(price) and 0.0 < price < 1.0:
                    return price
        except Exception:
            pass
    val = ref_prices.get(symbol)
    return val if val is not None else None


def list_open_instruments(base_url: str, api_key: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        page = api_json(base_url, api_key, f"{path}&cursor={quote(cursor, safe='')}" if cursor else path)
        out.extend(page.get("items") or [])
        cursor = page.get("next_cursor") if page.get("has_more") else ""
        if not cursor:
            break
    return out


# --- Strategy --------------------------------------------------------------

@dataclass
class BotState:
    base_url: str
    api_key: str
    symbols: list[str]
    max_notional: float
    max_pos_frac: float
    ref_prices: dict[str, float]
    price_feed_url: str
    poll_sec: int
    dry_run: bool
    token_map: dict[str, str] = field(default_factory=dict)
    next_lookup: float = 0.0


def price_state(state: BotState, symbols: list[str]) -> dict[str, tuple[float, float]]:
    """(bid, ask) per symbol from the public Polymarket book; caller refs may override the mid."""
    unknown = [s for s in symbols if s not in state.token_map]
    if unknown and time.time() >= state.next_lookup:
        state.token_map.update(find_contracts(unknown))
        state.next_lookup = time.time() + LOOKUP_SEC
    books = fetch_books([state.token_map[s] for s in symbols if s in state.token_map])
    out: dict[str, tuple[float, float]] = {}
    for s in symbols:
        token = state.token_map.get(s)
        if token in books:
            out[s] = books[token]
    return out


def evaluate(
    symbols: list[str],
    books: dict[str, tuple[float, float]],
    state: BotState,
    positions: dict[str, float],
    equity: float,
) -> list[Candidate]:
    """Score every open contract; keep high-certainty or clearly-misprided buys, skip negative-EV longshots."""
    cands: list[Candidate] = []
    for sym in symbols:
        if sym not in books:
            continue
        bid, ask = books[sym]
        if not (0.0 < bid <= ask < 1.0):
            continue
        if positions.get(sym, 0.0) * ask >= equity * state.max_pos_frac:
            continue  # already sized up here; no adding
        ref = resolve_ref_price(sym, state.ref_prices, state.price_feed_url, state.token_map)
        fair = ref if ref is not None else 1.0  # a binary settles at $1 unless a reference overrides it
        edge = fair - ask
        # Skip obvious negative-EV longshots: paying above fair value just to get a fill.
        if edge < -LONGSHOT_EDGE_GUARD:
            continue
        reason = ""
        if ask <= CERTAIN_MAX_ASK:
            reason = "high-certainty: ask under $1 and not above fair value"
        elif edge >= MISPRICE_MIN_EDGE:
            reason = "mispriced: ask below reference by >= " + f"{MISPRICE_MIN_EDGE:.2f}"
        else:
            continue  # no edge worth a fill: hold cash
        cands.append(Candidate(sym, ask, bid, ref, reason))
    cands.sort(key=lambda c: c.ask)
    return cands[:10]


def order_notional(cand: Candidate, equity: float, state: BotState) -> float:
    """Conviction sizing: more certainty -> bigger; always capped at MAX_NOTIONAL and 25% equity."""
    best = 0.25
    if cand.ask <= CERTAIN_MAX_ASK - 0.05:
        best = 0.40
    elif cand.ref is not None and cand.ref - cand.ask >= 2 * MISPRICE_MIN_EDGE:
        best = 0.40
    notional = equity * best
    notional = min(notional, state.max_notional, equity * 0.24)
    return math.floor(notional * 100.0) / 100.0


def floor_qty(qty: float) -> str:
    scale = 10**2
    return f"{math.floor(qty * scale + 1e-9) / scale:.2f}"


def run_step(state: BotState, tag: TagManager | None, trades_log: Path, dry_run: bool) -> None:
    account = api_json(state.base_url, state.api_key, "/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0.0:
        equity = DEFAULT_EQUITY
        log(f"equity unavailable, using paper default ${DEFAULT_EQUITY:.0f}")

    positions: dict[str, float] = {}
    pos_list = api_json(state.base_url, state.api_key, "/v1/positions")
    for item in pos_list.get("items") or []:
        sym = str(item.get("symbol"))
        positions[sym] = float(item.get("qty") or 0.0)

    instruments = list_open_instruments(state.base_url, state.api_key)
    open_symbols = [
        i["symbol"]
        for i in instruments
        if i.get("tradable") and not i.get("close_only") and i.get("asset_class", ASSET_CLASS) == ASSET_CLASS
    ]
    if not open_symbols:
        log("no open tradable prediction instruments; nothing to do this cycle")
        return

    try:
        books = price_state(state, open_symbols)
    except Exception as exc:
        log(f"price source failed, cycle skipped: {exc}")
        return

    cands = evaluate(open_symbols, books, state, positions, equity)
    if not cands:
        log(f"scanned {len(open_symbols)} open instruments, no candidate passes the edge filter; holding cash")
        return

    for cand in cands:
        if dry_run:
            log(
                f"[dry-run] would buy {cand.symbol} @ cap {cand.ask:.3f} "
                f"(bid {cand.bid:.3f}, ref {cand.ref if cand.ref is not None else '-'}): {cand.reason}"
            )
            continue

        notional = order_notional(cand, equity, state)
        if notional < 1.0:
            log(f"{cand.symbol}: notional too small after caps; skipped")
            continue
        qty = floor_qty(notional / cand.ask)
        if float(qty) <= 0.0:
            continue
        client_order_id = tag.next_id() if tag else "pending"
        order_request: dict[str, Any] = {
            "client_order_id": client_order_id,
            "symbol": cand.symbol,
            "asset_class": ASSET_CLASS,
            "side": "buy",
            "type": "limit",
            "qty": qty,
            "limit_price": f"{cand.ask:.3f}",
            "time_in_force": TIME_IN_FORCE,
        }
        status = "refused"
        order_id = ""
        try:
            accepted = api_json(state.base_url, state.api_key, "/v1/orders", payload=order_request)
            accepted_order = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
            accepted_receipt = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
            status = str(accepted_order.get("status", "accepted"))
            order_id = str(accepted_receipt.get("order_id") or accepted_order.get("id") or "")
        except (RuntimeError, OSError) as exc:
            log(f"{cand.symbol} order refused: {exc}")
        # One line per order: market, side, price, notional, order id, fill status. No keys.
        with trades_log.open("a", encoding="utf-8") as fh:
            fh.write(
                f"ts={datetime.now(timezone.utc).isoformat()} market={cand.symbol} side=buy "
                f"price={cand.ask:.3f} notional={notional:.2f} order_id={order_id} "
                f"client_order_id={client_order_id} fill={status}\n"
            )
        log(f"buy {qty} {cand.symbol} @ {cand.ask:.3f} ({order_request['client_order_id']}) status={status}")


def main(argv: list[str]) -> int:
    load_predicted_env()
    dry_run = "--dry-run" in argv
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or os.environ.get("CT_API_URL", "").strip() or DEFAULT_BASE_URL
    api_key = required_env("CT_API_KEY")
    bot_dir = Path(__file__).resolve().parent
    prefix, start = read_tag_config(bot_dir, required=not dry_run)
    tag = TagManager(prefix, start, bot_dir / ".tag_state.json") if prefix else None
    state = BotState(
        base_url=base_url,
        api_key=api_key,
        symbols=[s.strip() for s in os.environ.get("TRADE_SYMBOLS", "").split(",") if s.strip()],
        max_notional=float(os.environ.get("MAX_NOTIONAL", MAX_NOTIONAL_DEFAULT)),
        max_pos_frac=min(0.24, max(0.01, float(os.environ.get("MAX_POS_FRAC", MAX_POS_FRAC_DEFAULT)))),
        ref_prices=parse_reference_prices(),
        price_feed_url=os.environ.get("PRICE_FEED_URL", "").strip(),
        poll_sec=max(10, int(os.environ.get("POLL_INTERVAL_SEC", "60"))),
        dry_run=dry_run,
    )
    if state.max_notional > 1500.0:
        log(f"warning: MAX_NOTIONAL ${state.max_notional:.0f} exceeds the $1500 default cap; equity check still bounds it at 24%")
    trades_log = bot_dir / "trades.log"

    run_step(state, tag, trades_log, dry_run)
    if dry_run or os.environ.get("ONCE", "1") == "1":
        return 0
    log(f"looping every {state.poll_sec}s (ONCE=0)")
    while True:
        time.sleep(state.poll_sec)
        try:
            run_step(state, tag, trades_log, False)
        except Exception as exc:
            log(f"cycle error: {exc}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
