# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

A single-file Python tool (`accumulation_radar.py`, ~1060 lines) that scans Binance USDT-perpetual futures for accumulation/squeeze setups and pushes ranked reports to Telegram. No paid APIs, no AI calls — just `requests` + free public endpoints.

The user-facing language (README, comments, Telegram output, log lines) is **Chinese**. Preserve Chinese strings when editing reports/logs unless explicitly asked to translate.

## Commands

```bash
# Dependency (only one)
pip install requests

# Daily: full-market scan, write watchlist to SQLite, push pool report
python3 accumulation_radar.py pool

# Hourly: load watchlist, fetch tickers/funding/OI/heat, score 3 strategies, push report
python3 accumulation_radar.py oi

# Both back-to-back
python3 accumulation_radar.py full
```

`oi` requires that `pool` has populated `accumulation.db` at least once — it exits early with `⚠️ 标的池为空` otherwise.

There is **no test suite, no linter config, no requirements.txt, no build step**. Don't invent one. Validate changes by running the script (`pool` is slow — ~500 symbols × klines call; `oi` is faster).

## Configuration

Config is loaded from `.env.oi` (note the `.oi` suffix — **not** `.env`) sitting next to the script. Only two keys are read:

```
TG_BOT_TOKEN=...
TG_CHAT_ID=...
```

If `TG_BOT_TOKEN` is empty, `send_telegram()` falls back to printing the report to stdout — useful for local dev. `.env.example` is the template; `.env.oi` is gitignored.

## Architecture

### Two-phase scan, single SQLite store

The script is split into two scans that share state via `accumulation.db` (SQLite, two tables: `watchlist`, `alerts`):

1. **Pool scan (`pool` mode)** — `scan_accumulation_pool()` pulls every USDT perp, fetches 180d daily klines per symbol, and runs `analyze_accumulation()` to find the longest sliding window (≥45d) where price range ≤80%, daily volume ≤$20M, and linear-regression slope is near zero (excludes downtrends/uptrends masquerading as ranges). Survivors are scored on days/range/volume/breakout/mcap and written to `watchlist`.
2. **Strategy scan (`oi` mode)** — loads symbols from `watchlist`, then layers in: bulk 24h tickers, bulk funding rates (`/fapi/v1/premiumIndex`), per-symbol 1h OI history, real circulating market cap (Binance spot composite API → CMC supply fallback → rough estimate), and heat signals (CoinGecko trending + 24h-vs-5d volume surge ≥2.5×).

The pool table is the persistent join key — `oi` mode reads `sideways_days`, `range_pct`, `status` etc. back out and joins them with live data into a single `coin_data` dict before scoring.

### Three independent strategy scorers

`oi` mode produces three separately-ranked tables from the same `coin_data` dict. Each has its own gating + weight scheme — they are **not** variants of one formula, so changing thresholds in one doesn't affect the others:

- **追多 / chase** — pure funding-rate ranking. Gate: `px_chg > 3% AND funding < -0.005% AND vol > $1M`. Sorted by funding ascending. Trend tag (`🔥加速 / ⬇️变负 / ⬆️回升`) comes from comparing latest funding to previous-period funding via `/fapi/v1/fundingRate?limit=5`.
- **综合 / combined** — 4 dimensions × 25pts (funding, mcap, sideways days, |OI 6h Δ|). Bucket thresholds are inline in `main()`.
- **埋伏 / ambush** — weighted: mcap 35 + OI 30 + sideways 20 + funding 15. Gate: must be in pool AND `px_chg < 50%`. "Dark current" bonus when `d6h > 2% AND |px_chg| < 5%` (OI moving without price = textbook accumulation).

After ranking, a "值得关注 / highlights" section computes cross-table overlaps (heat∩pool, heat∩OI, chase∩combined, ambush dark current, low-mcap gems) and emits 1–2 lines each, capped at 7 total.

### API layer

All Binance calls go through `api_get(endpoint, params)` which retries 3× with 2s backoff on HTTP 429 and 1s on exception. For full-market scans the script paces itself with `time.sleep(0.5)` every 10 symbols; the OI loop sleeps every 10 iterations and 0.05s inside the volume-surge inner loop. Don't remove these — losing rate-limit headroom causes cascading failures partway through a scan.

CoinGecko trending and the Binance spot market-cap composite (`bapi/composite/v1/public/marketing/symbol/list`) are called directly with raw `requests` (not via `api_get`) and are wrapped in try/except — they're best-effort enrichment, never fatal.

### Telegram delivery

`send_telegram()` chunks the report at 3800 chars (TG limit is 4096), sends each chunk as Markdown, and on any non-200 retries the same chunk as plain text with `*`/`_` stripped. The script uses `**bold**` and emoji extensively in reports — keep both because the plain-text fallback strips markdown but emoji renders fine.

### Tunables

All thresholds live as module-level constants at the top of `accumulation_radar.py` (lines ~42-53): `MIN_SIDEWAYS_DAYS`, `MAX_RANGE_PCT`, `MAX_AVG_VOL_USD`, `MIN_OI_DELTA_PCT`, `MIN_OI_USD`, `VOL_BREAKOUT_MULT`. The 3-strategy bucket thresholds are **not** here — they are inline if/elif ladders inside `main()`. When tweaking scoring, search inside `main()` for `f_sc =`, `m_sc =`, `s_sc =`, `o_sc =`.

### Excluded symbols

`analyze_accumulation()` hardcodes `EXCLUDE = {"USDC", "USDP", "TUSD", "FDUSD", "BTCDOM", "DEFI", "USDM"}` and also drops anything that's pumped >300% recent-vs-prior. Add to this set rather than filtering callers.

## Conventions

- **All timestamps are CST** (`timezone(timedelta(hours=8))`) for both DB writes and Telegram output. Don't switch to UTC.
- Money formatting: use the existing `format_usd()` (B/M/K) for amounts, `mcap_str()` (M/K only) for market caps inside `main()`. They're not interchangeable.
- The `oi` mode `main()` is one long procedural function (~440 lines) with section banners (`# ═══...`). It's intentional — the data dependencies are linear and refactoring into smaller functions tends to obscure the sequencing of API calls and rate-limit pacing. Add new logic as another labeled section rather than splitting the function.
