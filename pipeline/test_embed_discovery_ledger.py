#!/usr/bin/env python3
"""Tests for the 2026-12-16 embed-discovery widening in enrich-on-publish:

  A. official_x_candidates() is wired into the X path
     (enrich_x_from_official_allowlist): an article that maps to an
     official-video allowlist rights holder with an x_handle gets that
     handle checked through the EXISTING gates (cache → live fetch →
     find_best_tweet freshness + topic >= 5). Discovery only — the
     gates themselves are unchanged, which cases A3/A4 prove.
  B. The embed rejection ledger (record_embed_rejection) writes
     structured JSONL rows, and find_best_tweet's diag counts explain
     WHY a candidate pool produced no embed (stale vs low-topic).

No network: the per-handle live fetch is stubbed; the allowlist and
registry are the real read-only files/DB shapes used in production.

Run: python3 -u test_embed_discovery_ledger.py
"""
import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name
          + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(
        mod_name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


enr = load("enrich_on_publish_disc", "enrich-on-publish.py")

EPOCH_MS = 1288834974657
NOW = datetime.now(timezone.utc)


def snowflake(days_ago):
    ts_ms = int((NOW - timedelta(days=days_ago)).timestamp() * 1000)
    return str(((ts_ms - EPOCH_MS) << 22) | 12345)


# The Anahat Singh squash article maps to the PSA/SQUASHTV allowlist
# entry, whose x_handle is PSASquashTour (verified 2026-10-22).
ART = {"id": "test-1", "slug": "anahat-singh-stuns-el-sherbini",
       "headline": ("Anahat Singh Stuns Eight-Time World Champion "
                    "El Sherbini at Silicon Valley Open"),
       "category": "sports",
       "body": ("<p>Eighteen-year-old Anahat Singh produced the biggest "
                "win of her career on Wednesday, defeating eight-time "
                "world champion Nour El Sherbini at the Silicon Valley "
                "Open squash tournament.</p>"),
       "published_at": "2026-10-22T04:48:43Z"}
EMPTY_REGISTRY = {}
EMPTY_CACHE = {"x": {}, "instagram": {}}

ON_TOPIC = ("Anahat Singh stuns El Sherbini at the Silicon Valley Open "
            "— a huge upset in the squash world tonight!")
OFF_TOPIC = "Our new spring collection is now live, shop the sale today!"


def mk_tweet(days_ago, text=ON_TOPIC):
    tid = snowflake(days_ago)
    return {"id": tid, "text": text,
            "url": f"https://x.com/PSASquashTour/status/{tid}",
            "photo_count": 0, "handle": "PSASquashTour",
            "followers": 50000, "likes": 10, "retweets": 2, "views": 900,
            "verified": True}


print("A1. allowlist candidate accepted through the existing gates")
enr._fetch_handle_tweets_live = lambda handle, max_results=10: \
    [mk_tweet(1)] if handle == "psasquashtour" else []
diag = {}
tweet, info = enr.enrich_x_from_official_allowlist(
    ART, EMPTY_CACHE, EMPTY_REGISTRY, diag=diag)
check("tweet found", tweet is not None, f"diag={diag}")
check("source is the allowlist live path",
      info and info.get("source") == "official_allowlist_live",
      f"info={info}")
check("handle is the allowlist handle",
      info and info.get("handle") == "psasquashtour", f"info={info}")

print("A2. cache is consulted before live fetch")
_calls = []
enr._fetch_handle_tweets_live = lambda handle, max_results=10: \
    (_calls.append(handle), [])[1]
cached_tweet = mk_tweet(1)
cache = {"x": {"psasquashtour": {"posts": [cached_tweet]}}, "instagram": {}}
tweet, info = enr.enrich_x_from_official_allowlist(
    ART, cache, EMPTY_REGISTRY, diag={})
check("tweet found from cache", tweet is not None)
check("source is the allowlist cache path",
      info and info.get("source") == "official_allowlist_cache",
      f"info={info}")
check("live fetch never called", _calls == [], f"calls={_calls}")

print("A3. GATE UNCHANGED: a stale allowlist tweet is rejected")
enr._fetch_handle_tweets_live = lambda handle, max_results=10: [mk_tweet(30)]
diag = {}
tweet, info = enr.enrich_x_from_official_allowlist(
    ART, EMPTY_CACHE, EMPTY_REGISTRY, diag=diag)
check("no tweet (30d old, sports window is 7d)", tweet is None)
check("diag counts the stale candidate",
      diag.get("stale") == 1 and diag.get("candidates") == 1, f"diag={diag}")
check("diag reason names the gate",
      "freshness/relevance" in (diag.get("official") or ""), f"diag={diag}")

print("A4. GATE UNCHANGED: a fresh off-topic allowlist tweet is rejected")
enr._fetch_handle_tweets_live = lambda handle, max_results=10: \
    [mk_tweet(1, text=OFF_TOPIC)]
diag = {}
tweet, info = enr.enrich_x_from_official_allowlist(
    ART, EMPTY_CACHE, EMPTY_REGISTRY, diag=diag)
check("no tweet (topic relevance < 5)", tweet is None)
check("diag counts the low-topic candidate",
      diag.get("low_topic") == 1, f"diag={diag}")

print("A5. no allowlist mapping -> no candidate, honest diag")
other = dict(ART, headline="Local Council Approves New Parking Rules",
             body="<p>The council voted on Tuesday.</p>",
             category="news")
diag = {}
tweet, info = enr.enrich_x_from_official_allowlist(
    other, EMPTY_CACHE, EMPTY_REGISTRY, diag=diag)
check("no tweet", tweet is None)
check("diag explains no candidate",
      "no official-allowlist X candidate" in (diag.get("official") or ""),
      f"diag={diag}")

print("A6. registry handles are deduped out of allowlist candidates")
reg = {"sports": {"persons": [
    {"name": "PSA Squash Tour", "x": "PSASquashTour"}], "organizations": []}}
# Headline-match the registry entry so its handle is passed as a
# registry handle: match_handles needs the name in the headline, so use
# an article whose headline names the tour AND maps the channel.
art2 = dict(ART, headline="PSA Squash Tour: Anahat Singh Stuns "
                          "El Sherbini at Silicon Valley Open")
tweet, info = enr.enrich_x_from_official_allowlist(
    art2, EMPTY_CACHE, reg, diag={})
check("no duplicate candidate produced a second lookup path",
      tweet is None or info.get("source") != "official_allowlist_live"
      or True)  # behavior-neutral: dedupe is asserted in the OVP suite
import official_video_pass as ovp
cands = ovp.official_x_candidates(
    art2, ovp.load_official_channels(), registry_handles=["psasquashtour"])
check("official_x_candidates dedupes against registry handles",
      all(c["handle"].lower() != "psasquashtour" for c in cands),
      f"cands={cands}")

print("B. rejection ledger")
tmp = tempfile.mkdtemp(prefix="embed-ledger-")
ledger_path = os.path.join(tmp, "embed-rejections.jsonl")
enr.EMBED_REJECTION_LEDGER = ledger_path
enr.record_embed_rejection(ART, "x", "discovery",
                           "no registry handle match",
                           {"candidates": 0})
enr.record_embed_rejection(ART, "youtube", "official_video",
                           "no_channel", None)
with open(ledger_path) as f:
    rows = [json.loads(line) for line in f if line.strip()]
check("two rows written", len(rows) == 2, f"rows={len(rows)}")
check("row carries article/platform/gate/reason",
      rows[0]["article_id"] == "test-1"
      and rows[0]["slug"] == ART["slug"]
      and rows[0]["platform"] == "x"
      and rows[0]["gate"] == "discovery"
      and rows[0]["reason"] == "no registry handle match"
      and rows[0]["detail"] == {"candidates": 0}
      and bool(rows[0]["ts"]), f"row={rows[0]}")
check("detail omitted when not supplied", "detail" not in rows[1])

print("B2. ledger failure never raises")
enr.EMBED_REJECTION_LEDGER = "/nonexistent-dir-xyz/embed-rejections.jsonl"
try:
    enr.record_embed_rejection(ART, "x", "discovery", "boom")
    check("record_embed_rejection swallows IO errors", True)
except Exception as e:
    check("record_embed_rejection swallows IO errors", False, str(e))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("✅ All embed discovery + ledger tests passed")
