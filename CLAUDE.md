# CLAUDE.md

Guide for AI assistants working on this repository.

## Project overview

**Accumulation Radar** — a Binance USDT-perp scanner that detects whale-accumulation patterns (long sideways + low volume + OI anomalies + negative funding) and pushes three-strategy scored reports to Telegram.

Core thesis:
- Long sideways + low volume = whales accumulating.
- OI surge = smart money entering → pump imminent.
- Negative funding rate = shorts piling in → squeeze fuel.

**Everything lives in a single file: `accumulation_radar.py` (~1056 lines).** Treat this as a deliberate constraint — don't split into modules, don't add a package layout, unless the user explicitly asks.

## Repo layout

```
accumulation_radar.py   # all logic, ~1056 lines
README.md               # user-facing docs
.env.example            # TG_BOT_TOKEN, TG_CHAT_ID template
.env.oi                 # actual secrets (gitignored) — note the .oi suffix
accumulation.db         # SQLite state (gitignored, created at runtime)
LICENSE                 # MIT
```

## How to run

```bash
pip install requests                        # only runtime dep; Python 3.8+
python3 accumulation_radar.py pool          # daily: scan ~500 perps, rebuild watchlist
python3 accumulation_radar.py oi            # hourly: 3-strategy scoring → Telegram
python3 accumulation_radar.py full          # default: pool then oi
```

`oi` mode exits early if the watchlist is empty. Run `pool` first.

Typical deploy is `git clone` + crontab; there is no build step, no package install, no test suite.

## File map (line ranges)

Use these to land edits in the right region:

| Lines | Section |
|---|---|
| 1–24 | module docstring + imports (stdlib + `requests` only) |
| 26–34 | `.env.oi` loader (not `.env`) |
| 36–53 | config constants |
| 56–70 | `api_get()` — 3 retries + 429 backoff |
| 73–103 | `init_db()` — SQLite schema (`watchlist`, `alerts`) |
| 106–114 | `get_all_perp_symbols()` |
| 117–265 | `analyze_accumulation()` — core scoring |
| 268–294 | `scan_accumulation_pool()` — full-market sweep |
| 297–352 | `scan_oi_changes()` — OI delta detection |
| 355–416 | `format_usd()`, `build_pool_report()` |
| 419–461 | `build_oi_alert_report()` |
| 464–503 | `send_telegram()` — chunks at 3800 chars, markdown→plain fallback |
| 506–528 | `save_watchlist()`, `load_watchlist_symbols()` |
| 531–615 | short-squeeze fuel scanner + report |
| 618–1056 | `main()` CLI + 3-strategy engine (scoring core: 798–1050) |

## Config knobs (lines 42–53)

Don't treat these as arbitrary — they encode the trading thesis.

- `MIN_SIDEWAYS_DAYS = 45` — shorter window re-admits trending coins.
- `MAX_RANGE_PCT = 80` — wide to tolerate whale-driven volatility inside the range.
- `MAX_AVG_VOL_USD = 20_000_000` — low-volume is the accumulation signature.
- `MIN_DATA_DAYS = 50`
- `MIN_OI_DELTA_PCT = 3.0`, `MIN_OI_USD = 2_000_000`
- `VOL_BREAKOUT_MULT = 3.0`
- Exclusion set (stablecoins + index tickers) at line 136: `USDC / USDP / TUSD / FDUSD / BTCDOM / DEFI / USDM`.

## Three-strategy scoring (lines 798–1050)

Each strategy is scored independently; overlaps become "💡 Notable" highlights.

| Strategy | Weights | Filters |
|---|---|---|
| Chase | pure funding-rate ranking | price >+3%, funding <0, 24h vol >$1M |
| Combined | Funding 25 / Mcap 25 / Sideways 25 / OI 25 = 100 | — |
| Ambush | Mcap 35 / OI 30 / Sideways 20 / Funding 15 = 100 | pool-only, gain <50% |

Funding-trend icons (`🔥Accel / ⬇️TurnNeg / ⬆️Rising`) come from the last 5 funding rates at lines 805–813. The `"Accel" in trend` check at line 1014 drives the "shorts piling in" highlight — keep the label stable.

## Data sources (all free, no API key)

- **Binance Futures (FAPI)**: `/fapi/v1/exchangeInfo`, `/fapi/v1/klines`, `/fapi/v1/ticker/24hr`, `/fapi/v1/premiumIndex`, `/fapi/v1/fundingRate`, `/futures/data/openInterestHist`.
- **Binance spot marketing**: `bapi/composite/v1/public/marketing/symbol/list` — real circulating market caps for ~434 coins in one request.
- **CoinGecko**: `api.coingecko.com/api/v3/search/trending` for heat score.

**Market-cap fallback chain (lines 773–781)** — preserve this order, upstream reliability varies:
1. Binance marketing API.
2. `CMCCirculatingSupply × price` from the OI-hist endpoint.
3. Rough estimate from volume or OI.

## SQLite schema (`accumulation.db`)

- `watchlist(symbol PK, coin, added_date, sideways_days, range_pct, avg_vol, low_price, high_price, current_price, score, status, last_oi_alert, notes)` — status ∈ `watching / 🔥Breakout / ⚡Warming / 💤Accumulating / removed`. Note: `build_pool_report()` and the OI-scan candidate selection do substring checks on `"Breakout"`, `"Warming"`, `"Accumulating"` — if you rename a status, update those checks in lockstep.
- `alerts(id, symbol, alert_type, alert_time, price, oi_delta_pct, vol_ratio, details)`.

`INSERT OR REPLACE` on `watchlist` — re-running `pool` overwrites. **No historical trend tracking** despite the `alerts` table existing.

## Conventions

- **English throughout** — comments, prints, Telegram output. Keep the domain glossary consistent with the code and README: **Chase / Combined / Ambush** for the three strategies, **Dark Flow** for OI-up-price-flat, **Notable** for the highlights section, **Heat board** for the CG+volume-surge table.
- **Emojis are load-bearing**, not decoration: `🔥` breakout/hot, `⚡` OI surge, `💤` sideways, `🧊` negative funding, `💎` low mcap, `🎯` ambush/dark flow. Preserve them in output.
- **Timezone**: always `datetime.now(timezone(timedelta(hours=8)))` (Beijing, UTC+8). Don't introduce `datetime.utcnow()` or naive `datetime.now()`.
- **Rate-limit hygiene**: `api_get()` does retries; scan loops also sleep 0.3–0.5 s every 10 calls. Don't parallelize without explicit throttling — Binance 429s are common at full-market scan scale.
- **Telegram output**: split at 3800 chars; Markdown with plain-text fallback (lines 464–503).
- **Secrets file is `.env.oi`**, not `.env`. The `.env.example` template is correct; only the runtime filename is unusual. Both are gitignored.
- Never log `TG_BOT_TOKEN`.

## Gotchas

- **Don't add runtime dependencies.** `requests` + stdlib is the whole surface area.
- **Slope filter (line 192)**: cumulative move must stay within ±20% to qualify as sideways. Removing it re-admits trending coins into the accumulation pool.
- **Dark-flow detection (lines 898–899, 1030–1031)**: OI up + |price change| <5% over 6 h. Tweaks here change which coins surface as 🎯Dark Flow — the project's signature signal.
- **`oi` mode requires a populated watchlist.** Don't collapse the `pool` / `oi` separation into a single pass.
- The `alerts` table exists but reports are built from in-memory scans. Don't assume past data is queryable.

## Verification

No test suite. To smoke-test changes without spamming Telegram:

1. Unset `TG_BOT_TOKEN` and `TG_CHAT_ID` — `send_telegram()` prints the report to stdout instead of HTTP-posting.
2. `python3 accumulation_radar.py pool` — writes `accumulation.db`, prints pool report.
3. `python3 accumulation_radar.py oi` — runs the 3-strategy engine (after `pool` has populated).
4. Inspect DB: `sqlite3 accumulation.db "select symbol, score, status from watchlist order by score desc limit 20;"`
