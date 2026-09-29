#!/usr/bin/env python3
"""
Accumulation Radar v1 — detect whale sideways accumulation + OI anomalies

Core logic (from Patrick):
1. Whales must accumulate before pumping → long sideways + low volume = accumulating
2. OI surge = smart money entering = pump imminent
3. Both signals together = strongest signal

Two modules:
A. Sideways accumulation pool (scan daily) → find coins whales are accumulating
B. OI anomaly monitor (scan hourly) → alert immediately when watchlist coins show OI anomalies

Data source: Binance futures API (free public, zero cost)
"""

import json
import os
import sys
import time
import requests
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

# === Load .env ===
env_file = Path(__file__).parent / ".env.oi"
if env_file.exists():
    with open(env_file) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

# === Config ===
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "")
FAPI = "https://fapi.binance.com"
DB_PATH = Path(__file__).parent / "accumulation.db"

# Accumulation pool parameters
MIN_SIDEWAYS_DAYS = 45        # At least 45 days sideways
MAX_RANGE_PCT = 80            # Price range within sideways period <80% (loose; whale ranges can be wide)
MAX_AVG_VOL_USD = 20_000_000  # Daily avg volume <$20M (low volume is the accumulation signature)
MIN_DATA_DAYS = 50            # At least 50 days of history

# OI anomaly parameters
MIN_OI_DELTA_PCT = 3.0        # OI change at least 3%
MIN_OI_USD = 2_000_000        # Minimum OI threshold $2M

# Volume breakout parameters
VOL_BREAKOUT_MULT = 3.0       # Daily vol > 3x average = volume breakout


def api_get(endpoint, params=None):
    """Binance API request with retries and 429 backoff."""
    url = f"{FAPI}{endpoint}"
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, timeout=10)
            if resp.status_code == 200:
                return resp.json()
            elif resp.status_code == 429:
                time.sleep(2)
            else:
                return None
        except:
            time.sleep(1)
    return None


def init_db():
    """Initialize SQLite database."""
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS watchlist (
        symbol TEXT PRIMARY KEY,
        coin TEXT,
        added_date TEXT,
        sideways_days INT,
        range_pct REAL,
        avg_vol REAL,
        low_price REAL,
        high_price REAL,
        current_price REAL,
        score REAL,
        status TEXT DEFAULT 'watching',
        last_oi_alert TEXT,
        notes TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT,
        alert_type TEXT,
        alert_time TEXT,
        price REAL,
        oi_delta_pct REAL,
        vol_ratio REAL,
        details TEXT
    )""")
    conn.commit()
    return conn


def get_all_perp_symbols():
    """Fetch all USDT perpetual contracts."""
    info = api_get("/fapi/v1/exchangeInfo")
    if not info:
        return []
    return [s["symbol"] for s in info["symbols"]
            if s["quoteAsset"] == "USDT"
            and s["contractType"] == "PERPETUAL"
            and s["status"] == "TRADING"]


def analyze_accumulation(symbol, klines):
    """Analyze a single coin for accumulation characteristics."""
    if len(klines) < MIN_DATA_DAYS:
        return None

    data = []
    for k in klines:
        data.append({
            "ts": k[0],
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "vol": float(k[7]),  # quote volume (USDT)
        })

    coin = symbol.replace("USDT", "")

    # === Exclude stablecoins and indices ===
    EXCLUDE = {"USDC", "USDP", "TUSD", "FDUSD", "BTCDOM", "DEFI", "USDM"}
    if coin in EXCLUDE:
        return None

    # === Exclude coins that already pumped and crashed ===
    # Compare last 7 days vs prior avg price; skip if already up >300% (too late)
    recent_7d = data[-7:]
    prior = data[:-7]
    if not prior:
        return None

    recent_avg_px = sum(d["close"] for d in recent_7d) / len(recent_7d)
    prior_avg_px = sum(d["close"] for d in prior) / len(prior)

    if prior_avg_px > 0 and ((recent_avg_px - prior_avg_px) / prior_avg_px) > 3.0:
        return None  # Already +300%, too late

    # === Find the sideways range ===
    # Walk backwards from now; find the longest sideways window (price range <MAX_RANGE_PCT%)
    # Key: must be a TRUE sideways (slope near zero); slow decline doesn't count!
    best_sideways = 0
    best_range = 0
    best_low = 0
    best_high = 0
    best_avg_vol = 0
    best_slope_pct = 0

    # Sliding window from 60 days to all data
    for window in range(MIN_SIDEWAYS_DAYS, len(prior) + 1):
        window_data = prior[-window:]
        lows = [d["low"] for d in window_data]
        highs = [d["high"] for d in window_data]

        w_low = min(lows)
        w_high = max(highs)

        if w_low <= 0:
            continue

        range_pct = ((w_high - w_low) / w_low) * 100

        if range_pct <= MAX_RANGE_PCT:
            avg_vol = sum(d["vol"] for d in window_data) / len(window_data)
            if avg_vol <= MAX_AVG_VOL_USD:
                # Linear regression for slope: slow decline / sharp pump doesn't count as sideways
                closes = [d["close"] for d in window_data]
                n = len(closes)
                x_mean = (n - 1) / 2.0
                y_mean = sum(closes) / n
                num = sum((i - x_mean) * (c - y_mean) for i, c in enumerate(closes))
                den = sum((i - x_mean) ** 2 for i in range(n))
                slope = num / den if den > 0 else 0
                # Cumulative change as a percentage of the starting price
                slope_pct = (slope * n / closes[0] * 100) if closes[0] > 0 else 0

                # Slope filter: cumulative move must stay within ±20% to count as sideways
                if abs(slope_pct) > 20:
                    continue

                if window > best_sideways:
                    best_sideways = window
                    best_range = range_pct
                    best_low = w_low
                    best_high = w_high
                    best_avg_vol = avg_vol
                    best_slope_pct = slope_pct

    if best_sideways < MIN_SIDEWAYS_DAYS:
        return None

    # === Compute accumulation score ===
    # Longer sideways is better (whales need time to accumulate)
    days_score = min(best_sideways / 90, 1.0) * 25  # 25 pts max @ 90 days

    # Tighter range is better (tight control)
    range_score = max(0, (1 - best_range / MAX_RANGE_PCT)) * 20  # tighter = higher, 20 pts max

    # Lower volume is better (dead water = chips concentrated)
    vol_score = max(0, (1 - best_avg_vol / MAX_AVG_VOL_USD)) * 20  # lower = higher, 20 pts max

    # Recent volume breakout? (breakout is the ignition signal)
    recent_vol = sum(d["vol"] for d in recent_7d) / len(recent_7d)
    vol_breakout = recent_vol / best_avg_vol if best_avg_vol > 0 else 0
    breakout_score = min(vol_breakout / VOL_BREAKOUT_MULT, 1.0) * 15  # breakout bonus, 15 pts max

    # Lower market cap = more room (core! Patrick: low mcap = big upside)
    # Rough rank estimate: current price * daily avg volume / turnover
    # Real market cap is filled in later at push time from CoinGecko/Binance marketing
    est_mcap = data[-1]["close"] * best_avg_vol * 30  # rough estimate
    if est_mcap > 0 and est_mcap < 50_000_000:
        mcap_score = 20  # <$50M full marks
    elif est_mcap < 100_000_000:
        mcap_score = 15
    elif est_mcap < 200_000_000:
        mcap_score = 10
    elif est_mcap < 500_000_000:
        mcap_score = 5
    else:
        mcap_score = 0

    total_score = days_score + range_score + vol_score + breakout_score + mcap_score

    # Sideways quality bonus: slope closer to zero = truer sideways (+5 pts max)
    flatness_bonus = max(0, (1 - abs(best_slope_pct) / 20)) * 5
    total_score += flatness_bonus

    # Status classification
    if vol_breakout >= VOL_BREAKOUT_MULT:
        status = "🔥Breakout"
    elif vol_breakout >= 1.5:
        status = "⚡Warming"
    else:
        status = "💤Accumulating"

    return {
        "symbol": symbol,
        "coin": coin,
        "sideways_days": best_sideways,
        "range_pct": best_range,
        "slope_pct": best_slope_pct,
        "low_price": best_low,
        "high_price": best_high,
        "avg_vol": best_avg_vol,
        "current_price": data[-1]["close"],
        "recent_vol": recent_vol,
        "vol_breakout": vol_breakout,
        "score": total_score,
        "status": status,
        "data_days": len(data),
    }


def scan_accumulation_pool():
    """Scan the entire market for coins under whale accumulation."""
    print("📊 Scanning market for accumulation targets...")

    symbols = get_all_perp_symbols()
    print(f"  Total contracts: {len(symbols)}")

    results = []

    for i, sym in enumerate(symbols):
        klines = api_get("/fapi/v1/klines", {
            "symbol": sym, "interval": "1d", "limit": 180
        })

        if klines and isinstance(klines, list):
            r = analyze_accumulation(sym, klines)
            if r:
                results.append(r)

        if (i + 1) % 10 == 0:
            time.sleep(0.5)
        if (i + 1) % 100 == 0:
            print(f"  Progress: {i+1}/{len(symbols)}... found {len(results)} so far")

    results.sort(key=lambda x: x["score"], reverse=True)
    print(f"  ✅ Found {len(results)} accumulation targets")
    return results


def scan_oi_changes(watchlist_symbols):
    """Scan OI anomalies for coins in the watchlist."""
    print(f"📊 Scanning OI anomalies ({len(watchlist_symbols)} targets)...")

    alerts = []

    for sym in watchlist_symbols:
        # OI history
        oi_hist = api_get("/futures/data/openInterestHist", {
            "symbol": sym, "period": "1h", "limit": 3
        })

        if not oi_hist or len(oi_hist) < 2:
            continue

        prev_oi = float(oi_hist[-2]["sumOpenInterestValue"])
        curr_oi = float(oi_hist[-1]["sumOpenInterestValue"])

        if prev_oi <= 0 or curr_oi < MIN_OI_USD:
            continue

        delta_pct = ((curr_oi - prev_oi) / prev_oi) * 100

        if abs(delta_pct) >= MIN_OI_DELTA_PCT:
            # Fetch current price
            ticker = api_get("/fapi/v1/ticker/24hr", {"symbol": sym})
            if not ticker:
                continue

            price = float(ticker["lastPrice"])
            vol_24h = float(ticker["quoteVolume"])
            px_chg = float(ticker["priceChangePercent"])

            # Fetch funding rate
            funding = api_get("/fapi/v1/fundingRate", {"symbol": sym, "limit": 1})
            fr = float(funding[0]["fundingRate"]) if funding else 0

            coin = sym.replace("USDT", "")

            alerts.append({
                "symbol": sym,
                "coin": coin,
                "price": price,
                "oi_usd": curr_oi,
                "oi_delta_pct": delta_pct,
                "oi_delta_usd": curr_oi - prev_oi,
                "vol_24h": vol_24h,
                "px_chg_pct": px_chg,
                "funding_rate": fr,
            })

        time.sleep(0.3)

    alerts.sort(key=lambda x: abs(x["oi_delta_pct"]), reverse=True)
    print(f"  ✅ Found {len(alerts)} OI anomalies")
    return alerts


def format_usd(v):
    if v >= 1e9: return f"${v/1e9:.1f}B"
    if v >= 1e6: return f"${v/1e6:.1f}M"
    if v >= 1e3: return f"${v/1e3:.0f}K"
    return f"${v:.0f}"


def build_pool_report(results, top_n=25):
    """Build accumulation pool report."""
    if not results:
        return ""

    now = datetime.now(timezone(timedelta(hours=8)))

    lines = [
        f"🏦 **Accumulation Radar** — pool update",
        f"⏰ {now.strftime('%Y-%m-%d %H:%M')} CST",
        f"━━━━━━━━━━━━━━━━━━",
        f"Scanned {len(results)} contracts; targets found:",
        "",
    ]

    # Groups: Breakout > Warming > Accumulating
    firing = [r for r in results if "Breakout" in r["status"]]
    warming = [r for r in results if "Warming" in r["status"]]
    sleeping = [r for r in results if "Accumulating" in r["status"]]

    if firing:
        lines.append(f"🔥 **Breakout** ({len(firing)}) — top priority!")
        for r in firing[:10]:
            lines.append(
                f"  🔥 **{r['coin']}** | score:{r['score']:.0f} | "
                f"sideways {r['sideways_days']}d | range {r['range_pct']:.0f}% | "
                f"Vol {r['vol_breakout']:.1f}x"
            )
            lines.append(
                f"     ${r['current_price']:.6f} | "
                f"range: ${r['low_price']:.6f}~${r['high_price']:.6f} | "
                f"avg vol: {format_usd(r['avg_vol'])}"
            )
        lines.append("")

    if warming:
        lines.append(f"⚡ **Warming** ({len(warming)}) — watching")
        for r in warming[:10]:
            lines.append(
                f"  ⚡ {r['coin']} | score:{r['score']:.0f} | "
                f"sideways {r['sideways_days']}d | range {r['range_pct']:.0f}% | "
                f"Vol {r['vol_breakout']:.1f}x"
            )
        lines.append("")

    if sleeping:
        lines.append(f"💤 **Accumulating** ({len(sleeping)}) — monitoring")
        for r in sleeping[:15]:
            lines.append(
                f"  💤 {r['coin']} | score:{r['score']:.0f} | "
                f"sideways {r['sideways_days']}d | range {r['range_pct']:.0f}% | "
                f"avg vol {format_usd(r['avg_vol'])}"
            )

    return "\n".join(lines)


def build_oi_alert_report(alerts, watchlist_coins):
    """Build OI anomaly report (in-pool alerts get highlighted)."""
    if not alerts:
        return ""

    now = datetime.now(timezone(timedelta(hours=8)))

    # Split: in-pool vs out-of-pool
    in_pool = [a for a in alerts if a["symbol"] in watchlist_coins]
    out_pool = [a for a in alerts if a["symbol"] not in watchlist_coins]

    lines = [
        f"📊 **OI anomaly scan** [accumulation pool]",
        f"⏰ {now.strftime('%Y-%m-%d %H:%M')} CST",
        f"━━━━━━━━━━━━━━━━━━",
        "",
    ]

    if in_pool:
        lines.append(f"🎯 **In-pool anomalies** ({len(in_pool)}) ⚠️ high priority!")
        for a in in_pool[:10]:
            emoji = "🟢" if a["oi_delta_pct"] > 0 else "🔴"
            lines.append(
                f"  {emoji} **{a['coin']}** | OI: {a['oi_delta_pct']:+.1f}% "
                f"({format_usd(a['oi_usd'])}) | price: {a['px_chg_pct']:+.1f}%"
            )
            # Signal interpretation
            if a["oi_delta_pct"] > 0 and abs(a["px_chg_pct"]) < 3:
                lines.append(f"     ⚡ Dark Flow! OI up but price flat = whale building position")
            elif a["oi_delta_pct"] > 0 and a["px_chg_pct"] > 3:
                lines.append(f"     🚀 Breakout! OI + price both up = ignition")
        lines.append("")

    if out_pool:
        lines.append(f"📋 Out-of-pool anomalies ({len(out_pool)})")
        for a in out_pool[:8]:
            emoji = "🟢" if a["oi_delta_pct"] > 0 else "🔴"
            lines.append(
                f"  {emoji} {a['coin']} | OI: {a['oi_delta_pct']:+.1f}% | "
                f"price: {a['px_chg_pct']:+.1f}%"
            )

    return "\n".join(lines)


def send_telegram(text):
    """Send a Telegram message (or print to stdout when no token)."""
    if not TG_BOT_TOKEN:
        print("\n[TG] No token, stdout:\n")
        print(text)
        return

    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"

    # Chunk to stay under TG's 4096-char limit
    chunks = []
    current = ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > 3800:
            chunks.append(current)
            current = line
        else:
            current += "\n" + line if current else line
    if current:
        chunks.append(current)

    for chunk in chunks:
        try:
            resp = requests.post(url, json={
                "chat_id": TG_CHAT_ID,
                "text": chunk,
                "parse_mode": "Markdown"
            }, timeout=10)
            if resp.status_code == 200:
                print(f"[TG] Sent ✓ ({len(chunk)} chars)")
            else:
                # Markdown failed → fall back to plain text
                resp2 = requests.post(url, json={
                    "chat_id": TG_CHAT_ID,
                    "text": chunk.replace("*", "").replace("_", ""),
                }, timeout=10)
                print(f"[TG] Sent plain ({'✓' if resp2.status_code == 200 else '✗'})")
        except Exception as e:
            print(f"[TG] Error: {e}")
        time.sleep(0.5)


def save_watchlist(conn, results):
    """Persist the accumulation pool to the DB."""
    c = conn.cursor()
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

    for r in results:
        c.execute("""INSERT OR REPLACE INTO watchlist
            (symbol, coin, added_date, sideways_days, range_pct, avg_vol,
             low_price, high_price, current_price, score, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r["symbol"], r["coin"], now, r["sideways_days"], r["range_pct"],
             r["avg_vol"], r["low_price"], r["high_price"], r["current_price"],
             r["score"], r["status"]))

    conn.commit()
    print(f"  💾 Saved {len(results)} targets to DB")


def load_watchlist_symbols(conn):
    """Load the accumulation pool from the DB."""
    c = conn.cursor()
    c.execute("SELECT symbol FROM watchlist WHERE status != 'removed'")
    return [row[0] for row in c.fetchall()]


def scan_short_fuel():
    """Strategy 2: short fuel — price up + negative funding + big OI = whales blowing up shorts."""
    print("📊 Scanning short fuel (negative funding + rising coins)...")

    tickers = api_get("/fapi/v1/ticker/24hr")
    premiums = api_get("/fapi/v1/premiumIndex")

    if not tickers or not premiums:
        return [], []

    funding_map = {p["symbol"]: float(p["lastFundingRate"])
                   for p in premiums if p["symbol"].endswith("USDT")}

    fuel_targets = []     # already rising + negative funding = active squeeze
    squeeze_targets = []  # very negative funding + hasn't run yet = potential squeeze

    for t in tickers:
        sym = t["symbol"]
        if not sym.endswith("USDT"):
            continue

        px_chg = float(t["priceChangePercent"])
        vol = float(t["quoteVolume"])
        fr = funding_map.get(sym, 0)
        coin = sym.replace("USDT", "")
        price = float(t["lastPrice"])

        item = {
            "coin": coin, "symbol": sym,
            "px_chg": px_chg, "funding": fr,
            "vol": vol, "price": price,
        }

        # Active squeeze: up >5% + negative funding + vol >$5M
        if px_chg > 5 and fr < -0.0003 and vol > 5_000_000:
            item["fuel_score"] = abs(fr) * 10000 * px_chg
            fuel_targets.append(item)

        # Potential squeeze: very negative funding + hasn't run (<10%) + vol >$2M
        elif fr < -0.0005 and px_chg < 10 and vol > 2_000_000:
            item["fuel_score"] = abs(fr) * 10000
            squeeze_targets.append(item)

    fuel_targets.sort(key=lambda x: x["fuel_score"], reverse=True)
    squeeze_targets.sort(key=lambda x: x["fuel_score"], reverse=True)

    print(f"  ✅ Active squeeze: {len(fuel_targets)}, Potential squeeze: {len(squeeze_targets)}")
    return fuel_targets, squeeze_targets


def build_fuel_report(fuel_targets, squeeze_targets):
    """Build the short-fuel report."""
    if not fuel_targets and not squeeze_targets:
        return ""

    now = datetime.now(timezone(timedelta(hours=8)))
    lines = [
        f"🔥 **Short-fuel scan**",
        f"⏰ {now.strftime('%Y-%m-%d %H:%M')} CST",
        f"━━━━━━━━━━━━━━━━━━",
        f"Logic: negative funding = many shorts; whales pump to blow them out and collect funding.",
        "",
    ]

    if fuel_targets:
        lines.append(f"🚀 **Active Squeeze** ({len(fuel_targets)}) — up + shorts still holding")
        for t in fuel_targets[:8]:
            fr_pct = t["funding"] * 100
            flag = "🎯Extreme!" if fr_pct < -0.1 else "⚠️"
            lines.append(
                f"  {flag} **{t['coin']}** | up {t['px_chg']:+.1f}% | "
                f"funding 🧊{fr_pct:.4f}% | Vol {format_usd(t['vol'])}"
            )
        lines.append("")

    if squeeze_targets:
        lines.append(f"🎯 **Potential Squeeze** ({len(squeeze_targets)}) — very negative funding, no big move yet")
        for t in squeeze_targets[:8]:
            fr_pct = t["funding"] * 100
            lines.append(
                f"  🧊 {t['coin']} | price {t['px_chg']:+.1f}% | "
                f"funding {fr_pct:.4f}% | Vol {format_usd(t['vol'])}"
            )

    return "\n".join(lines)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "full"

    print(f"🏦 Accumulation Radar v1 — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"   Mode: {mode}\n")

    conn = init_db()

    if mode in ("full", "pool"):
        # === Module A: refresh the accumulation pool ===
        results = scan_accumulation_pool()

        if results:
            save_watchlist(conn, results)
            report = build_pool_report(results)
            if report:
                send_telegram(report)

    if mode in ("full", "oi"):
        # === Combined scan: OI + funding + accumulation, three dimensions in one ===
        watchlist = load_watchlist_symbols(conn)
        watchlist_set = set(watchlist)

        if not watchlist:
            print("⚠️ Pool is empty; run `pool` mode first")
            conn.close()
            return

        # 1. Pull market-wide funding + tickers
        tickers_raw = api_get("/fapi/v1/ticker/24hr")
        premiums_raw = api_get("/fapi/v1/premiumIndex")

        if not tickers_raw or not premiums_raw:
            print("❌ API failed")
            conn.close()
            return

        ticker_map = {}
        for t in tickers_raw:
            if t["symbol"].endswith("USDT"):
                ticker_map[t["symbol"]] = {
                    "px_chg": float(t["priceChangePercent"]),
                    "vol": float(t["quoteVolume"]),
                    "price": float(t["lastPrice"]),
                }

        funding_map = {}
        for p in premiums_raw:
            if p["symbol"].endswith("USDT"):
                funding_map[p["symbol"]] = float(p["lastFundingRate"])

        # 1.5 Pull real circulating market caps (Binance spot API, single request)
        mcap_map = {}  # coin name -> marketCap
        try:
            import requests as _req
            _r = _req.get("https://www.binance.com/bapi/composite/v1/public/marketing/symbol/list", timeout=10)
            if _r.status_code == 200:
                for item in _r.json().get("data", []):
                    name = item.get("name", "")
                    mc = item.get("marketCap", 0)
                    if name and mc:
                        mcap_map[name] = float(mc)
                print(f"✅ Fetched real market caps for {len(mcap_map)} coins")
        except Exception as e:
            print(f"⚠️ Market-cap API failed, falling back: {e}")

        # 2. Pull heat data (CoinGecko Trending + volume surge)
        heat_map = {}  # coin name -> heat_score (0-100)
        cg_trending = set()
        try:
            import requests as _req
            _r = _req.get("https://api.coingecko.com/api/v3/search/trending", timeout=10)
            if _r.status_code == 200:
                for item in _r.json().get("coins", []):
                    sym = item["item"]["symbol"].upper()
                    rank = item["item"].get("score", 99)
                    cg_trending.add(sym)
                    heat_map[sym] = heat_map.get(sym, 0) + max(50 - rank * 3, 10)  # top1=50 pts, top10=20 pts
                print(f"🔥 CoinGecko Trending: {len(cg_trending)} coins")
        except Exception as e:
            print(f"⚠️ CG Trending failed: {e}")

        # Volume-surge detection (24h vol vs 5-day avg vol)
        vol_surge_coins = set()
        for sym, tk in ticker_map.items():
            coin = sym.replace("USDT", "")
            vol_24h = tk["vol"]
            # Rough 5-day avg from klines; only bother if 24h vol > $20M
            if vol_24h > 20_000_000:
                kl = api_get("/fapi/v1/klines", {"symbol": sym, "interval": "1d", "limit": 6})
                if kl and len(kl) >= 5:
                    avg_5d = sum(float(k[7]) for k in kl[:-1]) / (len(kl)-1)
                    if avg_5d > 0:
                        ratio = vol_24h / avg_5d
                        if ratio >= 2.5:  # volume up 2.5x or more
                            vol_surge_coins.add(coin)
                            heat_map[coin] = heat_map.get(coin, 0) + min(ratio * 10, 50)  # max 50 pts
                    import time; time.sleep(0.05)

        print(f"📈 Volume surge (≥2.5x): {len(vol_surge_coins)} coins")
        # Dual heat
        dual_heat = cg_trending & vol_surge_coins
        if dual_heat:
            for coin in dual_heat:
                heat_map[coin] = heat_map.get(coin, 0) + 20  # dual-signal bonus
            print(f"🔥🔥 Dual heat: {dual_heat}")

        # 3. Load accumulation data from DB
        c2 = conn.cursor()
        c2.execute("SELECT symbol, score, sideways_days, range_pct, avg_vol, status FROM watchlist")
        pool_map = {}
        for row in c2.fetchall():
            pool_map[row[0]] = {"pool_score": row[1], "sideways_days": row[2], "range_pct": row[3], "avg_vol": row[4], "status": row[5]}

        # 3. Scan OI (Breakout/Warming pool members + Top100 by vol)
        scan_syms = set()
        for sym, pd in pool_map.items():
            if "Breakout" in pd.get("status", "") or "Warming" in pd.get("status", ""):
                scan_syms.add(sym)
        top_by_vol = sorted(ticker_map.items(), key=lambda x: x[1]["vol"], reverse=True)[:100]
        for sym, _ in top_by_vol:
            scan_syms.add(sym)

        oi_map = {}
        for i, sym in enumerate(scan_syms):
            oi_hist = api_get("/futures/data/openInterestHist", {"symbol": sym, "period": "1h", "limit": 6})
            if oi_hist and len(oi_hist) >= 2:
                curr = float(oi_hist[-1]["sumOpenInterestValue"])
                prev_1h = float(oi_hist[-2]["sumOpenInterestValue"])
                prev_6h = float(oi_hist[0]["sumOpenInterestValue"])
                d1h = ((curr - prev_1h) / prev_1h * 100) if prev_1h > 0 else 0
                d6h = ((curr - prev_6h) / prev_6h * 100) if prev_6h > 0 else 0
                circ_supply = float(oi_hist[-1].get("CMCCirculatingSupply", 0))
                oi_map[sym] = {"oi_usd": curr, "d1h": d1h, "d6h": d6h, "circ_supply": circ_supply}
            if (i+1) % 10 == 0:
                import time; time.sleep(0.5)

        # 4. Three-strategy independent scoring

        # Shared data preprocessing
        all_syms = set(list(pool_map.keys()) + list(oi_map.keys()))
        coin_data = {}
        for sym in all_syms:
            tk = ticker_map.get(sym, {})
            if not tk: continue
            pool = pool_map.get(sym, {})
            oi = oi_map.get(sym, {})
            fr = funding_map.get(sym, 0)
            coin = sym.replace("USDT", "")

            d6h = oi.get("d6h", 0)
            fr_pct = fr * 100
            oi_usd = oi.get("oi_usd", 0)
            # Real circulating mcap: spot API first, then CMC field on OI endpoint, then rough estimate
            if coin in mcap_map:
                est_mcap = mcap_map[coin]
            else:
                circ_supply = oi.get("circ_supply", 0)
                price = tk.get("price", 0) if isinstance(tk, dict) else 0
                if circ_supply > 0 and price > 0:
                    est_mcap = circ_supply * price
                else:
                    est_mcap = max(tk["vol"] * 0.3, oi_usd * 2) if oi_usd > 0 else tk["vol"] * 0.3
            sw_days = pool.get("sideways_days", 0) if pool else 0
            pool_sc = pool.get("pool_score", 0) if pool else 0

            heat = heat_map.get(coin, 0)

            coin_data[sym] = {
                "coin": coin, "sym": sym,
                "px_chg": tk["px_chg"], "vol": tk["vol"],
                "fr_pct": fr_pct, "d6h": d6h,
                "oi_usd": oi_usd, "est_mcap": est_mcap,
                "sw_days": sw_days, "pool_sc": pool_sc,
                "in_pool": bool(pool), "heat": heat,
                "in_cg": coin in cg_trending,
                "vol_surge": coin in vol_surge_coins,
            }

        # ═══════════════════════════════════════
        # Strategy 1: Chase — pure funding-rate ranking
        # ═══════════════════════════════════════
        chase = []
        for sym, d in coin_data.items():
            if d["px_chg"] > 3 and d["fr_pct"] < -0.005 and d["vol"] > 1_000_000:
                # Funding-rate trend
                fr_hist = api_get("/fapi/v1/fundingRate", {"symbol": sym, "limit": 5})
                fr_rates = [float(f["fundingRate"]) * 100 for f in fr_hist] if fr_hist else [d["fr_pct"]]
                fr_prev = fr_rates[-2] if len(fr_rates) >= 2 else d["fr_pct"]
                fr_delta = d["fr_pct"] - fr_prev

                trend = "🔥Accel" if fr_delta < -0.05 else "⬇️TurnNeg" if fr_delta < -0.01 else "➡️" if abs(fr_delta) < 0.01 else "⬆️Rising"

                chase.append({**d, "fr_delta": fr_delta, "trend": trend,
                              "rates": " → ".join([f"{x:.3f}" for x in fr_rates[-3:]])})
                import time; time.sleep(0.2)

        # Pure sort by funding-rate (more negative = higher rank)
        chase.sort(key=lambda x: x["fr_pct"])

        # ═══════════════════════════════════════
        # Strategy 2: Combined — balanced dimensions (25 pts each)
        # ═══════════════════════════════════════
        combined = []
        for sym, d in coin_data.items():
            # Funding score (25) — more negative = better
            fr = d["fr_pct"]
            if fr < -0.5: f_sc = 25
            elif fr < -0.1: f_sc = 22
            elif fr < -0.05: f_sc = 18
            elif fr < -0.03: f_sc = 14
            elif fr < -0.01: f_sc = 10
            elif fr < 0: f_sc = 5
            else: f_sc = 0

            # Market-cap score (25) — using real circulating mcap
            mc = d["est_mcap"]
            if mc > 0 and mc < 50e6: m_sc = 25
            elif mc < 100e6: m_sc = 22
            elif mc < 200e6: m_sc = 20
            elif mc < 300e6: m_sc = 17
            elif mc < 500e6: m_sc = 12
            elif mc < 1e9: m_sc = 7
            else: m_sc = 0

            # Sideways score (25)
            sw = d["sw_days"]
            if sw >= 120: s_sc = 25
            elif sw >= 90: s_sc = 22
            elif sw >= 75: s_sc = 18
            elif sw >= 60: s_sc = 14
            elif sw >= 45: s_sc = 10
            else: s_sc = 0

            # OI score (25)
            abs6 = abs(d["d6h"])
            if abs6 >= 15: o_sc = 25
            elif abs6 >= 8: o_sc = 22
            elif abs6 >= 5: o_sc = 18
            elif abs6 >= 3: o_sc = 14
            elif abs6 >= 2: o_sc = 10
            else: o_sc = 0

            total = f_sc + m_sc + s_sc + o_sc
            if total < 25: continue

            combined.append({**d, "total": total,
                            "f_sc": f_sc, "m_sc": m_sc, "s_sc": s_sc, "o_sc": o_sc})

        combined.sort(key=lambda x: x["total"], reverse=True)

        # ═══════════════════════════════════════
        # Strategy 3: Ambush — mcap > OI > sideways > funding
        # ═══════════════════════════════════════
        ambush = []
        for sym, d in coin_data.items():
            if not d["in_pool"]: continue  # must be in the accumulation pool
            if d["px_chg"] > 50: continue  # exclude coins already up big

            # 1. Market cap (35 pts) — core! lower = better (real circulating mcap)
            mc = d["est_mcap"]
            if mc > 0 and mc < 50e6: m_sc = 35
            elif mc < 100e6: m_sc = 32
            elif mc < 150e6: m_sc = 28
            elif mc < 200e6: m_sc = 25
            elif mc < 300e6: m_sc = 20
            elif mc < 500e6: m_sc = 12
            elif mc < 1e9: m_sc = 5
            else: m_sc = 0

            # 2. OI move (30 pts) — OI rising + low mcap = ideal
            abs6 = abs(d["d6h"])
            if abs6 >= 10: o_sc = 30
            elif abs6 >= 5: o_sc = 25
            elif abs6 >= 3: o_sc = 20
            elif abs6 >= 2: o_sc = 14
            elif abs6 >= 1: o_sc = 8
            else: o_sc = 0
            # Dark-flow bonus: OI up but price flat
            if d["d6h"] > 2 and abs(d["px_chg"]) < 5:
                o_sc = min(o_sc + 5, 30)

            # 3. Sideways (20 pts)
            sw = d["sw_days"]
            if sw >= 120: s_sc = 20
            elif sw >= 90: s_sc = 17
            elif sw >= 75: s_sc = 14
            elif sw >= 60: s_sc = 10
            elif sw >= 45: s_sc = 6
            else: s_sc = 0

            # 4. Negative funding (15 pts) — bonus when funding is negative
            fr = d["fr_pct"]
            if fr < -0.1: f_sc = 15
            elif fr < -0.05: f_sc = 12
            elif fr < -0.03: f_sc = 9
            elif fr < -0.01: f_sc = 6
            elif fr < 0: f_sc = 3
            else: f_sc = 0

            total = m_sc + o_sc + s_sc + f_sc
            if total < 20: continue

            ambush.append({**d, "total": total,
                          "m_sc": m_sc, "o_sc": o_sc, "s_sc": s_sc, "f_sc": f_sc})

        ambush.sort(key=lambda x: x["total"], reverse=True)

        # ═══════════════════════════════════════
        # 5. Build the push + Notable highlights
        # ═══════════════════════════════════════
        def mcap_str(v):
            if v >= 1e6: return f"${v/1e6:.0f}M"
            if v >= 1e3: return f"${v/1e3:.0f}K"
            return f"${v:.0f}"

        now = datetime.now(timezone(timedelta(hours=8)))
        lines = [
            f"🏦 **Accumulation Radar** — 3 strategies + heat",
            f"⏰ {now.strftime('%Y-%m-%d %H:%M')} CST",
        ]

        # Table 0: Heat board (most important — put first, heat leads OI)
        hot_coins = sorted(
            [d for d in coin_data.values() if d["heat"] > 0],
            key=lambda x: x["heat"], reverse=True
        )
        if hot_coins:
            lines.append(f"\n🔥 **Heat board** (CG trending + volume surge)")
            for s in hot_coins[:8]:
                tags = []
                if s["in_cg"]: tags.append("🌐CG trend")
                if s["vol_surge"]: tags.append("📈Vol surge")
                oi_tag = f"OI{s['d6h']:+.0f}%" if abs(s["d6h"]) >= 3 else ""
                if oi_tag: tags.append(f"⚡{oi_tag}")
                if s["in_pool"]: tags.append(f"💤pool {s['sw_days']}d")
                fr_tag = f"🧊{s['fr_pct']:.2f}%" if s["fr_pct"] < -0.03 else ""
                if fr_tag: tags.append(fr_tag)
                lines.append(
                    f"  {s['coin']:<8} ~{mcap_str(s['est_mcap'])} up{s['px_chg']:+.0f}% | {' '.join(tags)}"
                )

        # Table 1: Chase
        lines.append(f"\n🔥 **Chase** (by funding rate)")
        if chase:
            for s in chase[:8]:
                lines.append(
                    f"  {s['coin']:<7} funding {s['fr_pct']:+.3f}% {s['trend']}"
                    f" | up {s['px_chg']:+.0f}% | ~{mcap_str(s['est_mcap'])}"
                )
        else:
            lines.append("  none (need up >3% + negative funding)")

        # Table 2: Combined
        lines.append(f"\n📊 **Combined** (funding + mcap + sideways + OI, 25 each)")
        for s in combined[:8]:
            dims = []
            if s["f_sc"] >= 10: dims.append(f"🧊{s['fr_pct']:.2f}%")
            if s["m_sc"] >= 12: dims.append(f"💎{mcap_str(s['est_mcap'])}")
            if s["s_sc"] >= 10: dims.append(f"💤{s['sw_days']}d")
            if s["o_sc"] >= 10: dims.append(f"⚡OI{s['d6h']:+.0f}%")
            lines.append(
                f"  {s['coin']:<7} {s['total']} pts | {' '.join(dims)}"
            )

        # Table 3: Ambush
        lines.append(f"\n🎯 **Ambush** (mcap 35 + OI 30 + sideways 20 + funding 15)")
        for s in ambush[:8]:
            tags = [f"~{mcap_str(s['est_mcap'])}"]
            if abs(s["d6h"]) >= 2: tags.append(f"OI{s['d6h']:+.0f}%")
            if s["d6h"] > 2 and abs(s["px_chg"]) < 5: tags.append("🎯Dark Flow")
            if s["sw_days"] >= 45: tags.append(f"sideways {s['sw_days']}d")
            if s["fr_pct"] < -0.01: tags.append(f"funding {s['fr_pct']:.2f}%")
            lines.append(
                f"  {s['coin']:<7} {s['total']} pts | {' '.join(tags)}"
            )

        # ═══ Notable highlights ═══
        highlights = []

        # Heat + accumulation pool overlap = strongest signal (put first; heat leads OI)
        hot_pool = [d for d in coin_data.values() if d["heat"] > 0 and d["in_pool"]]
        for s in sorted(hot_pool, key=lambda x: x["heat"], reverse=True)[:2]:
            tags = []
            if s["in_cg"]: tags.append("CG trend")
            if s["vol_surge"]: tags.append("vol surge")
            highlights.append(f"🔥💤 {s['coin']} heat({'+'.join(tags)}) + sideways {s['sw_days']}d = OI about to move")

        # Heat + OI already moving = happening now
        hot_oi = [d for d in coin_data.values() if d["heat"] > 0 and d["d6h"] > 5]
        for s in sorted(hot_oi, key=lambda x: x["d6h"], reverse=True)[:2]:
            if s["coin"] not in " ".join(highlights):
                highlights.append(f"🔥⚡ {s['coin']} heat + OI{s['d6h']:+.0f}% both up!")

        # Chase entries whose funding is worsening fast (top 2)
        chase_fire = [s for s in chase[:5] if "Accel" in s.get("trend", "")]
        for s in chase_fire[:2]:
            highlights.append(f"🔥 {s['coin']} funding {s['fr_pct']:.3f}% accelerating, shorts piling in")

        # Coins that appear on multiple boards
        chase_coins = set(s["coin"] for s in chase[:10])
        combined_coins = set(s["coin"] for s in combined[:10])
        ambush_coins = set(s["coin"] for s in ambush[:10])

        # Chase + Combined overlap
        overlap_2 = chase_coins & combined_coins
        if overlap_2:
            for c in list(overlap_2)[:2]:
                highlights.append(f"⭐ {c} on Chase + Combined boards")

        # Ambush entries with Dark Flow
        ambush_dark = [s for s in ambush[:10] if s["d6h"] > 2 and abs(s["px_chg"]) < 5]
        for s in ambush_dark[:2]:
            highlights.append(f"🎯 {s['coin']} Dark Flow! OI{s['d6h']:+.0f}% but price flat, mcap only {mcap_str(s['est_mcap'])}")

        # Ambush entries with ultra-low mcap + OI anomaly
        ambush_gem = [s for s in ambush[:10] if s["est_mcap"] < 100e6 and abs(s["d6h"]) >= 3]
        for s in ambush_gem[:2]:
            if s["coin"] not in [h.split(" ")[1] for h in highlights]:
                highlights.append(f"💎 {s['coin']} low mcap {mcap_str(s['est_mcap'])} + OI{s['d6h']:+.0f}%, prime ambush pick")

        if highlights:
            lines.append(f"\n💡 **Notable**")
            for h in highlights[:7]:
                lines.append(f"  {h}")

        # Legend
        lines.append(f"\n📖 **Legend**")
        lines.append("  🔥 Heat = CG trending + volume surge (leads OI)")
        lines.append("  negative funding = short fuel | 💎 mcap | 💤 sideways (accumulation)")
        lines.append("  🔥💤 heat + accumulation = strongest forecast | 🔥⚡ heat + OI = happening now")

        report = "\n".join(lines)
        send_telegram(report)

    conn.close()
    print("\n✅ Done")


if __name__ == "__main__":
    main()
