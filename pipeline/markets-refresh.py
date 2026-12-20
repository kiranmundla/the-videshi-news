#!/usr/bin/env python3
"""Refresh market-indices.json for The Videshi's MarketTicker component.

Reads Yahoo Finance free chart API (no key needed) and writes the file the
frontend actually reads: public/data/market-indices.json with schema
{last_updated, indices: [{symbol, name, flag, value, change, change_pct}]}.

Exception: USDINR is NOT fetched from Yahoo — it is single-sourced from the
canonical daily FX snapshot public/data/usdinr.json (fetch-usdinr.py,
open.er-api.com) so the ticker always matches Your Hub / remittance tracker.
"""
import json, subprocess, datetime
from pathlib import Path
from urllib.parse import quote

DATA_DIR = Path.home() / "workspace" / "the-videshi-news" / "public" / "data"

# (yahoo symbol, display symbol, display name, flag emoji)
INDICES = [
    # Diaspora-first order (2026-10-11, Kiran's call): gold, silver, USD/INR
    # lead — these drive real diaspora decisions. US indices follow for context.
    ("GC=F",   "GOLD",   "Gold",     "✨"),
    ("SI=F",   "SILVER", "Silver",   "\U0001FA99"),
    ("USDINR=X", "USDINR", "USD/INR","\U0001F4B1"),
    ("^BSESN", "SENSEX", "Sensex",   "\U0001F1EE\U0001F1F3"),
    ("^NSEI",  "NIFTY",  "Nifty 50", "\U0001F1EE\U0001F1F3"),
    ("^GSPC",  "SPX",    "S&P 500",  "\U0001F1FA\U0001F1F8"),
    ("^IXIC",  "NASDAQ", "Nasdaq",   "\U0001F1FA\U0001F1F8"),
    ("^DJI",   "DJI",    "Dow Jones","\U0001F1FA\U0001F1F8"),
    ("^FTSE",  "FTSE",   "FTSE 100", "\U0001F1EC\U0001F1E7"),
]

def fetch_json_curl(url):
    """Fetch JSON via curl subprocess (python http libs fail through this proxy)."""
    out = subprocess.run(
        ["curl", "-s", "-m", "15", "-A", "Mozilla/5.0", url],
        capture_output=True, text=True, timeout=30)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"curl failed rc={out.returncode}")
    return json.loads(out.stdout)

def load_usdinr_snapshot():
    """Canonical USD/INR snapshot written by fetch-usdinr.py (open.er-api.com).

    The ticker MUST show the same rate as Your Hub / the remittance tracker,
    which read usdinr.json. Yahoo's USDINR=X quote diverged (stuck at 92.31
    while the canonical rate was 92.67 on 2026-12-20 — a reader caught it),
    so USDINR is single-sourced from this snapshot, never from Yahoo.
    Returns None if the snapshot is missing/unreadable (caller falls back).
    """
    try:
        with open(DATA_DIR / "usdinr.json") as f:
            snap = json.load(f)
        rate = float(snap["rate"])
        if rate <= 0:
            return None
        return {
            "value": round(rate, 2),
            "change": round(float(snap.get("day_change", 0)), 2),
            "change_pct": round(float(snap.get("day_change_pct", 0)), 2),
        }
    except Exception as e:
        print(f"  ⚠️ usdinr.json snapshot unavailable ({e}); USDINR falls back to Yahoo")
        return None

def fetch_markets():
    results = []
    usdinr = load_usdinr_snapshot()
    for yahoo_sym, symbol, name, flag in INDICES:
        if symbol == "USDINR" and usdinr is not None:
            results.append({
                "symbol": symbol,
                "name": name,
                "flag": flag,
                **usdinr,
            })
            print(f"  ✅ {name}: {usdinr['value']:,.2f} ({usdinr['change_pct']:+.2f}%) [usdinr.json snapshot]")
            continue
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo_sym, safe='')}?range=5d&interval=1d"
            data = fetch_json_curl(url)
            meta = data["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice", 0)
            prev = meta.get("chartPreviousClose", meta.get("previousClose", 0))
            change = price - prev if prev else 0
            change_pct = (change / prev * 100) if prev else 0
            results.append({
                "symbol": symbol,
                "name": name,
                "flag": flag,
                "value": round(price, 2),
                "change": round(change, 2),
                "change_pct": round(change_pct, 2),
            })
            print(f"  ✅ {name}: {price:,.2f} ({change_pct:+.2f}%)")
        except Exception as e:
            print(f"  ❌ {name}: {e}")
    return results

print("📊 Fetching market data...")
markets = fetch_markets()

if markets:
    out_file = DATA_DIR / "market-indices.json"
    with open(out_file, "w") as f:
        json.dump({
            "last_updated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "indices": markets,
        }, f, indent=2)
    print(f"\n✅ Wrote {len(markets)} indices to {out_file}")
else:
    print("⚠️ No market data fetched")
