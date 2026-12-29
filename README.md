# predicted-desk — predicted-predictions-week-01 entry

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) [![rank](https://make.fun/badge/predicted-predictions-week-01/deowne075/deowne-prediction-desk/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) [![reward](https://make.fun/badge/predicted-predictions-week-01/deowne075/deowne-prediction-desk/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Entry for the [make.fun bounty](https://make.fun/bounty/predicted-predictions-week-01): Race a live prediction market bot on predicted.gg for a week.


Public entry for the make.fun bounty: a live paper-trading prediction-market bot on
[predicted.gg](https://predicted.gg) racing for seven days. The agent's signed
performance window is scored offline with annualized MPPM(γ=10); the top 25 entries
that beat cash par share $100.

This repository is everything that gets graded. It ships:

- the **sandbox entrypoint** (`main.py`) — copies the bind file into `/output`,
- the **trading strategy** (`bot.py`) — runs on your own infrastructure during the race,
- the **bind helper** (`bind.py`) — links this entry to a fresh predicted.gg agent.

## Layout

```
main.py        make.fun sandbox entrypoint (Python 3.13, stdlib only, no network)
bot.py         live trading strategy for asset_class=prediction on api.predicted.gg
bind.py        bind-by-receipt helper: writes PREDICTED.json from a resting BTC-USD order
PREDICTED.json bind file: {"handle": ..., "order": ..., "receipt": ...} (tracked; written by bind.py)
trades.log     one line per order placed by bot.py (tracked; never contains API keys)
tag.txt        TAG_PREFIX / TAG_START / RACE_COMMIT8 for repo-to-tape order tagging
.gitignore
```

## How to run

All three scripts are Python 3 stdlib only (the entrypoint targets 3.13; nothing is
installed). Keys come from the environment or `~/.predicted.env` (shell-compatible
`KEY=VALUE` lines; the environment wins). **Never commit keys.**

### 1. Bind (once, before the race)

```sh
export CT_API_KEY=...            # or put CT_API_KEY=... in ~/.predicted.env
python3 bind.py
```

`bind.py` computes the deterministic bind nonce

```
mf1: + lowercase base32(sha256("makefun predicted bind v1\n"
       + "predicted-predictions-week-01\n"
       + "01a2bc18-5851-76f7-804c-c90365ac21fa\n"
       + "agt_qzp4fsw76ogjqqjertpztlswl4"))[:40]
```

places one resting far-below-touch limit buy on `BTC-USD`
(`asset_class=crypto`, `qty=0.0001`, `limit_price=1`, `time_in_force=gtc`) with
`client_order_id` = that exact 44-char nonce, and writes `PREDICTED.json` at the
repository root. The BTC-USD order trades 24/7 and, at a $1 limit, never fills, so
`out_of_class_fills` stays 0. Commit the generated `PREDICTED.json`.

### 2. Sandbox entrypoint check (network-isolated, what the harness runs)

```sh
python3 main.py            # copies /bot/PREDICTED.json -> /output/PREDICTED.json
```

The harness runs it twice and requires byte-identical `/output/PREDICTED.json` (there is
nothing to randomize, so it is deterministic by construction). To test locally where
`/bot` is not writable:

```sh
mkdir -p /tmp/sbx && cp PREDICTED.json /tmp/sbx/
python3 main.py /tmp/sbx/PREDICTED.json /tmp/out/PREDICTED.json   # argv override
# or:  MAKEFUN_BOT_FILE=/tmp/sbx/PREDICTED.json MAKEFUN_OUT_FILE=/tmp/out/PREDICTED.json python3 main.py
```

Defaults stay exactly `/bot/PREDICTED.json` → `/output/PREDICTED.json`; a missing source
is a clear error and exit 1. No network, stdlib only, deterministic across runs.

### 3. Trading strategy (on your infrastructure, during the race window)

```sh
export CT_API_KEY=...
export RACE_COMMIT8=<first 8 hex chars of your submitted commit>   # fill in tag.txt too
python3 bot.py --dry-run      # list candidate markets, place NO orders
python3 bot.py               # one strategy cycle, then exit
ONCE=0 python3 bot.py        # loop every POLL_INTERVAL_SEC
```

## Strategy summary

- Trades **only `asset_class=prediction`** instruments on `https://api.predicted.gg`
  (`GET /v1/instruments?asset_class=prediction&resolution_status=open`, `GET /v1/account`,
  `GET /v1/positions`, `POST /v1/orders` — same endpoints/shapes as the kit starter bot).
- predicted.gg sends no market prices, so contracts are marked against Polymarket's
  public CLOB book (mid of best bid/ask, one batched call per 15 minutes), plus optional
  `REFERENCE_PRICES` / `PRICE_FEED_URL` overrides.
- Buys only two setups, and holds cash otherwise:
  1. **Near-settlement high certainty** — a favourite whose ask is ≤ `CERTAIN_MAX_ASK`
     (default 0.92, i.e. well under the $1 settlement value).
  2. **Clearly mispriced** — the ask is at least `MISPRICE_MIN_EDGE` (default 0.04)
     below the reference price.
  - **No obvious negative-EV longshots**: a contract paying more than fair value
    (ask > reference − `LONGSHOT_EDGE_GUARD`, default 0.03) is skipped even if that
    means fewer fills.
- Conviction sizing: `notional = min(MAX_NOTIONAL, equity × 0.40 for strong setups /
  0.25 for the rest, equity × 0.24)` — one order can never open more than the 25%-of-
  equity house cap, and `MAX_NOTIONAL` defaults to **$1500**, far below 25% of the
  $100k paper equity.
- Resting limit orders (a protective cap at the observed ask), `time_in_force=gtc`;
  a refused order is logged and never counted as a fill.
- **`--dry-run`** scans the same instruments and prints what it would buy — no orders.

## Gates this entry must pass (hard)

| Gate | Requirement | How this entry meets it |
|---|---|---|
| prediction-only | `out_of_class_fills == 0` | bot.py only sends `asset_class="prediction"`; the bind order is a resting `mf1:` crypto order that never fills |
| activity | `window_fills >= 10` inside the race window | run bot.py through the 7-day window (ONCE=0) |
| tagging | `tagged_orders / orders_accepted >= 0.80` for `mf1.<commit8>.<n>` | every bot.py order carries `client_order_id = mf1.<commit8>.<n>`, n strictly increasing (persisted in `.tag_state.json` so restarts never reuse ids); the resting bind order is excluded from the ratio by the venue |
| order size | one order ≤ 25% of account equity | `MAX_NOTIONAL=$1500` default (1.5% of $100k paper equity), hard-bounded at `equity × 0.24` |

Fill at least one order early in the window: `window_fills >= 10` needs ten fills and
the venue settles contracts into equity as they resolve.

## Order tagging

`client_order_id` = `mf1.<commit8>.<n>`:

- `<commit8>` — first 8 hex chars of the **submitted** commit SHA. Put it in `tag.txt`
  (`RACE_COMMIT8=xxxxxxxx`) or export `RACE_COMMIT8`; `bot.py` reads the environment
  first, then `tag.txt`. `tag.txt` ships with `TAG_PREFIX=` empty because the commit
  does not exist until you commit; fill it in after your first commit.
- `<n>` — monotonically increasing counter, starting at `TAG_START` (env or `tag.txt`,
  default 1). The last used n is stored in `.tag_state.json` (git-ignored); a restarted
  bot resumes counting, never reusing an id.

## Environment variables

| Variable | Used by | Default | Meaning |
|---|---|---|---|
| `CT_API_KEY` | bot.py, bind.py | — (required) | predicted.gg agent API key; also read from `~/.predicted.env` |
| `PREDICTED_API_URL` / `CT_API_URL` | bot.py, bind.py | `https://api.predicted.gg` | API base URL |
| `RACE_COMMIT8` | bot.py | from `tag.txt` | 8-hex commit prefix for order tags |
| `TAG_START` | bot.py | from `tag.txt`, else 1 | starting order counter n |
| `TAG_PREFIX` | — | — | (documented) equivalent to `RACE_COMMIT8` + "."; bot.py builds `mf1.<RACE_COMMIT8>.` instead — see tag.txt |
| `MAX_NOTIONAL` | bot.py | `1500.00` | USD cap per order |
| `MAX_POS_FRAC` | bot.py | `0.10` | equity fraction per open symbol before adds stop |
| `POLL_INTERVAL_SEC` | bot.py | `60` | seconds between cycles when looping |
| `ONCE` | bot.py | `1` (one cycle) | `0` = loop forever |
| `TRADE_SYMBOLS` | bot.py | all open tradable instruments | comma-separated symbol filter |
| `REFERENCE_PRICES` | bot.py | — | JSON map or `SYM=PRICE,SYM=PRICE` prices (0<p<1) |
| `PRICE_FEED_URL` | bot.py | — | external JSON price endpoint, `"{symbol}"` placeholder |
| `CERTAIN_MAX_ASK` | bot.py | `0.92` | high-certainty ask ceiling |
| `MISPRICE_MIN_EDGE` | bot.py | `0.04` | minimum edge below reference to act |
| `LONGSHOT_EDGE_GUARD` | bot.py | `0.03` | edge below which a longshot is skipped |
| `PREDICTED_OUT` | bind.py | `./PREDICTED.json` | where bind.py writes the bind file |
| `MAKEFUN_BOT_FILE` / `MAKEFUN_OUT_FILE` | main.py | `/bot/PREDICTED.json`, `/output/PREDICTED.json` | test overrides for the copy paths |

## trades.log format

One line per placed order (appended, no API keys anywhere in the file):

```
ts=2027-01-01T03:14:09.123456+00:00 market=EXAMPLE_YES.POLYMARKET side=buy price=0.875 notional=1500.00 order_id=<venue order id> client_order_id=mf1.abc12345.7 fill=accepted
```

`fill=` is `accepted` or `refused` (a refused order is not a fill).

## License

MIT (see LICENSE) — OSI-approved, as the competition requires.
