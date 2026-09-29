# 🏦 Accumulation Radar

Fully automated scanner for whale accumulation signals in crypto perp markets — sideways-consolidation detection + OI-anomaly monitoring + three-strategy independent scoring. Pure Python, zero AI cost, Telegram push.

## Core thesis

> Whales must accumulate before pumping → long sideways + low volume = accumulating → OI surge = big money entering = pump imminent

- **10x+ counts as a pump.** We're hunting whale-driven runners (RAVE 138x, STO 38x), not slow fundamental grinds.
- Whale accumulation lasts 3–4 months; the sideways range can be as wide as 124%.
- Short-fuel is critical: after a pump, plenty of people have to be short — no shorts, no fuel to keep pushing up.

## Three independent strategies

### 🔥 Chase — pure funding-rate ranking (short-term squeeze)
| Signal | Meaning |
|---|---|
| Very negative funding | More shorts → more squeeze fuel |
| 🔥Accel | Funding more negative than last period, shorts still piling in |
| ⬇️TurnNeg | Funding just crossed from positive to negative — shorts just started |
| ⬆️Rising | Shorts are unwinding, fuel is draining |

Filters: price change > +3% AND funding < 0 AND 24h vol > $1M.

### 📊 Combined — four dimensions balanced (25 pts each = 100)
| Icon | Dimension | Max |
|---|---|---|
| 🧊 | Funding rate (more negative = better) | 25 |
| 💎 | Market cap (lower = better) | 25 |
| 💤 | Sideways days (longer = better) | 25 |
| ⚡ | OI change (bigger = better) | 25 |

### 🎯 Ambush — pre-positioning (medium/long term)
| Dimension | Weight | Reason |
|---|---|---|
| 💎 Market cap | **35** | <$50M = full marks; low mcap = big room |
| ⚡ OI | 30 | OI anomaly = big money entering |
| 💤 Sideways | 20 | ≥120 days = full marks; time to accumulate |
| 🧊 Funding | 15 | Negative funding is a bonus |

Filters: must be in the accumulation pool AND price change < 50%.

### 💡 Notable (automatic highlights)
- 🔥 Funding accelerating negative — shorts flooding in
- ⭐ On multiple boards — cross-dimension resonance
- 🎯 Dark Flow — OI moving but price isn't (the classic whale-accumulation signal)
- 💎 Low mcap + OI anomaly — prime Ambush pick

## Data sources

All free public APIs, no keys required:

| Data | Endpoint | Notes |
|---|---|---|
| Real circulating mcap | Binance spot `bapi/composite/v1/public/marketing/symbol/list` | ~434 coins in one request |
| Klines / tickers | Binance futures `/fapi/v1/klines`, `/fapi/v1/ticker/24hr` | Historical + 24h |
| OI history | Binance futures `/futures/data/openInterestHist` | Also carries CMC circulating supply (fallback) |
| Funding rates | Binance futures `/fapi/v1/premiumIndex` | Whole market in one request |

**Market-cap fallback (3 tiers):** Binance spot marketing → OI-endpoint `CMCCirculatingSupply × price` → rough formula from volume/OI.

## Install & configure

```bash
git clone https://github.com/connectfarm1/accumulation-radar.git
cd accumulation-radar

# Python 3.8+; only dependency is `requests`
pip install requests

# Configure Telegram push (optional)
cp .env.example .env.oi
# Edit .env.oi and set TG_BOT_TOKEN and TG_CHAT_ID
```

### Create a Telegram bot
1. Talk to [@BotFather](https://t.me/BotFather) and send `/newbot`
2. Save the bot token
3. Send your bot a message, then hit `https://api.telegram.org/bot<TOKEN>/getUpdates` to get your chat ID

## Usage

```bash
# Once a day: scan the whole market (~535 perps) and rebuild the accumulation pool
python3 accumulation_radar.py pool

# Once an hour: three-strategy scoring + OI-anomaly monitoring
python3 accumulation_radar.py oi

# Both
python3 accumulation_radar.py full
```

### Suggested crontab

```crontab
# Refresh the accumulation pool daily at 10:00
0 10 * * *  cd /path/to/accumulation-radar && python3 accumulation_radar.py pool >> accumulation.log 2>&1

# Hourly scan for OI anomalies + three-strategy scoring at :30
30 * * * *  cd /path/to/accumulation-radar && python3 accumulation_radar.py oi >> accumulation_oi.log 2>&1
```

## Sample push

```
🏦 Accumulation Radar — 3 strategies
⏰ 2026-04-24 09:51 CST

🔥 Chase (by funding rate)
  RED     funding -1.003% 🔥Accel | up +17% | ~$57M
  KAT     funding -0.627% 🔥Accel | up +45% | ~$36M
  MOVR    funding -0.146% 🔥Accel | up +56% | ~$30M

📊 Combined (funding + mcap + sideways + OI, 25 each)
  MOVR    86 pts | 🧊-0.15% 💎$30M 💤71d ⚡OI-22%
  KAT     75 pts | 🧊-0.63% 💎$36M ⚡OI+33%

🎯 Ambush (mcap 35 + OI 30 + sideways 20 + funding 15)
  RARE    82 pts | ~$18M OI-24% sideways 75d
  SAGA    74 pts | ~$15M OI+4% 🎯Dark Flow sideways 77d

💡 Notable
  🔥 RED funding -1.003% accelerating, shorts piling in
  🎯 SAGA Dark Flow! OI+4% but price flat, mcap only $15M

📖 Legend
  negative funding = shorts (fuel) | 🔥Accel/⬇️TurnNeg/⬆️Rising = funding trend
  💎 mcap | 💤 sideways days (accumulation length) | ⚡ OI change (money flow)
  🎯 Dark Flow = OI moving but price isn't (accumulation signal)
```

## OI-anomaly signal cheat sheet

| OI | Price | Signal | Meaning |
|---|---|---|---|
| ↑ | ↑ | 🟢 Aggressive long build | Trend confirmed |
| ↑ | ↓ | 🔴 Aggressive short build | Shorts adding |
| ↑ | flat | ⚡ Dark Flow | **Best ambush setup** |
| ↓ | ↑ | 💪 Squeeze | Shorts liquidated |
| ↓ | ↓ | 💨 Longs flushed | Long stops hitting |

## Cost

- **$0/month** — pure Python + public APIs
- No AI calls, no paid API keys
- Binance APIs are free and rate limits are loose

## License

MIT
