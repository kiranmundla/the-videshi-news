#!/usr/bin/env python3
"""
test_social_feed_cache.py — Regression tests for the "What People Are
Saying" rail builder (social-feed-cache.py).

Covers the 2026-12-15 fix:
  1. Freshness gate in build_display (tweets > VVIP_TWEET_HOURS never emit;
     article-harvested entries are dated by snowflake ID, not article date).
  2. Promo/brand filter (explicit ad markers + launch-phrase/commerce-cue
     combos; genuine announcements like "trailer is now live" pass).
  3. Pool aging in refresh_pool (stale entries pruned even when the
     upstream fetch returns nothing — a dead API cannot resurrect them).

Run: python3 test_social_feed_cache.py   (exit 0 = all pass)
"""

import importlib.util
import json
import os
import sys
import types
from datetime import datetime, timezone, timedelta

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PIPELINE_DIR)

spec = importlib.util.spec_from_file_location(
    "social_feed_cache", os.path.join(PIPELINE_DIR, "social-feed-cache.py"))
sfc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sfc)

NOW = datetime.now(timezone.utc)
FAILURES = []


def check(name, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILURES.append(name)


def snowflake(dt):
    ms = int(dt.timestamp() * 1000)
    return str((ms - sfc.TWITTER_EPOCH_MS) << 22)


def entry(handle, dt, text, photos=None, published_at=None):
    return {
        "tweet_url": f"https://x.com/{handle}/status/{snowflake(dt)}",
        "handle": handle,
        "tweet_id": snowflake(dt),
        "category": "sports",
        "text": text,
        "published_at": published_at if published_at is not None
                        else dt.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "photos": photos or [],
    }


FRESH = NOW - timedelta(days=2)
STALE = NOW - timedelta(days=40)

# Distinct minutes per entry: snowflake IDs derive from the timestamp,
# so same-instant entries would collide on tweet_id.
fresh_clean = entry("testhandle", FRESH,
                    "What a match that was — proud of this team and "
                    "everything they have built together.",
                    photos=["https://pbs.twimg.com/media/x.jpg"])
stale_clean = entry("testhandle", STALE,
                    "An old post that must never resurface on the rail.")
fresh_ad = entry("testhandle", FRESH + timedelta(minutes=1),
                 "Excited to partner with the brand! Use code TEST20 "
                 "for 20% off. #ad")
legit_launch = entry("launchhandle", FRESH + timedelta(minutes=2),
                     "The official trailer is now live — watch it here "
                     "and tell us what you think.")
brand_launch = entry("adhandle", FRESH + timedelta(minutes=3),
                     "The tribe is now live. Come be a part of it — "
                     "shop the new collection today.")

# Live-derived fixtures (Dec 2026): a cricketer's fresh tweets were ALL
# brand posts. Texts paraphrase the real shapes; the rules under test
# are generic — no handle or brand is hardcoded in the filter.
PAY10_TRUNCATED = ("I keep things sharp and simple, on and off the field. "
                   "From coffee runs to team dinners, payments should never "
                   "slow you down.  With the Pay10 app, I have an alternative "
                   "way to pay. I can shop online, simply scan and pay a")
PAY10_FULL = (PAY10_TRUNCATED + "t retail stores, or send money to friends "
              "and family. All in one payments app. Keep it simple. Make "
              "it Pay10. Download the Pay10 app today. #Pay10 "
              "@pay10UAE @Pay10India")
WROGN_FESTIVAL = ("Wrogn Throwaway Festival Now Live.\n"
                  "Link: https://t.co/0ofBYXay26\n\n@StayWrogn "
                  "https://t.co/EIJLq514VV")
WROGN_TEASER_1 = ("You wouldn't want to miss this.\n"
                  "https://t.co/DAhM5cVIVw \n\n@StayWrogn "
                  "https://t.co/SQgvAIGRLY")
WROGN_TEASER_2 = ("Some quick thinking required for this one!\n\n"
                  "@StayWrogn https://t.co/5k1NlNcMHV")
# Genuine posts that MUST pass (measured false positives of broader rules):
KAIF_BIRTHDAY = ("One of India's Greatest Match Winners!\n#Happy_Birthday\n\n"
                 "@YUVSTRONG12 https://t.co/EdG5nIcEAH")
MODI_REMARKS = ("Sharing my remarks during G20 Session on 'Energy "
                "Abundance'.  @g20org https://t.co/FK3i51dLBZ")
HARBHAJAN_POST = ("Thank you @BJP4India @narendramodi ji @NitinNabin ji "
                  "Looking forward to work under leadership "
                  "https://t.co/Ee7Ey2UBpP")
undated = {"tweet_url": "https://x.com/testhandle/status/0",
           "handle": "testhandle", "tweet_id": "", "category": "sports",
           "text": "No date at all — must fail closed.", "published_at": "",
           "photos": []}

# ─── 1. Unit checks: is_fresh / ad_marker_in ─────────────────────────────────

print("Unit: freshness + promo filter")
check("fresh tweet is fresh", sfc.is_fresh(fresh_clean, now=NOW))
check("40-day-old tweet is stale", not sfc.is_fresh(stale_clean, now=NOW))
check("undated entry fails closed", not sfc.is_fresh(undated, now=NOW))
check("snowflake date wins over a fresh published_at",
      not sfc.is_fresh(entry("h", STALE, "x" * 25,
                             published_at=NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z")),
                       now=NOW))
check("#ad / use code caught", sfc.ad_marker_in(fresh_ad["text"]) is not None)
check("launch phrase + commerce cue caught",
      sfc.ad_marker_in(brand_launch["text"]) is not None)
check("genuine launch announcement passes",
      sfc.ad_marker_in(legit_launch["text"]) is None)
check("plain opinion passes",
      sfc.ad_marker_in(fresh_clean["text"]) is None)
check("payments-app endorsement caught (stored 300-char text)",
      sfc.ad_marker_in(PAY10_TRUNCATED, author="imVkohli") is not None)
check("payments-app endorsement caught (full text)",
      sfc.ad_marker_in(PAY10_FULL, author="imVkohli") is not None)
check("brand festival launch link-drop caught",
      sfc.ad_marker_in(WROGN_FESTIVAL, author="imVkohli") is not None)
check("birthday wish to a fellow player passes",
      sfc.ad_marker_in(KAIF_BIRTHDAY, author="MohammadKaif") is None)
check("official remarks share passes",
      sfc.ad_marker_in(MODI_REMARKS, author="narendramodi") is None)
check("political thank-you post passes",
      sfc.ad_marker_in(HARBHAJAN_POST, author="harbhajan_singh") is None)

# Teaser rule: repeated brand mentions + near-zero substance.
kohli_texts = [PAY10_FULL, WROGN_FESTIVAL, WROGN_TEASER_1, WROGN_TEASER_2]
promoted = sfc.promoted_accounts(kohli_texts, author="imVkohli")
check("repeatedly-mentioned brand account is 'promoted'",
      promoted == {"staywrogn"})
check("brand teaser 1 caught by teaser rule",
      sfc.is_teaser_promo(WROGN_TEASER_1, promoted))
check("brand teaser 2 caught by teaser rule",
      sfc.is_teaser_promo(WROGN_TEASER_2, promoted))
check("single mention is not a promotion",
      sfc.promoted_accounts([WROGN_TEASER_1], author="imVkohli") == set())
check("substantive post mentioning a promoted account passes",
      not sfc.is_teaser_promo(
          "A long and substantive reflection on the season, the work "
          "behind it, and what comes next for this team. @StayWrogn "
          "https://t.co/xxxx", promoted))

# ─── 2. build_display: gate + filter end to end ──────────────────────────────

print("build_display:")
sfc.VVIP_HANDLES = {cat: [] for cat in sfc.STRIP_CATEGORIES}
sfc.VVIP_HANDLES["sports"] = ["testhandle", "launchhandle", "adhandle",
                              "teaserhandle", "singlehandle"]

teaser_1 = entry("teaserhandle", FRESH + timedelta(minutes=5),
                 WROGN_TEASER_1)
teaser_2 = entry("teaserhandle", FRESH + timedelta(minutes=6),
                 WROGN_TEASER_2)
single_teaser = entry("singlehandle", FRESH + timedelta(minutes=7),
                      WROGN_TEASER_1)

pool = {"_rotation_index": 0, "handles": {
    "sports:testhandle": [stale_clean, fresh_ad, undated, fresh_clean],
    "sports:launchhandle": [legit_launch],
    "sports:adhandle": [brand_launch],
    "sports:teaserhandle": [teaser_1, teaser_2],
    "sports:singlehandle": [single_teaser],
}}

harvested = {"sports": [
    # Old tweet embedded in a brand-new article: published_at is the
    # ARTICLE's date (fresh) but the snowflake is 40 days old -> excluded.
    dict(entry("harvestold", STALE, "headline text"),
         published_at=NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z")),
    # Genuinely fresh harvested tweet -> included.
    entry("harvestnew", FRESH + timedelta(minutes=4), "headline text"),
]}

display = sfc.build_display(pool, harvested)
shown_ids = {t["tweet_id"] for t in display["sports"]}
check("fresh clean pool tweet shown", fresh_clean["tweet_id"] in shown_ids)
check("legit launch tweet shown", legit_launch["tweet_id"] in shown_ids)
check("fresh harvested tweet shown",
      harvested["sports"][1]["tweet_id"] in shown_ids)
check("stale pool tweet hidden", stale_clean["tweet_id"] not in shown_ids)
check("fresh #ad tweet hidden", fresh_ad["tweet_id"] not in shown_ids)
check("brand launch promo hidden", brand_launch["tweet_id"] not in shown_ids)
check("old harvested tweet hidden",
      harvested["sports"][0]["tweet_id"] not in shown_ids)
check("repeated brand teasers hidden (handle drops off the rail)",
      teaser_1["tweet_id"] not in shown_ids
      and teaser_2["tweet_id"] not in shown_ids)
check("a single teaser-style post is left alone",
      single_teaser["tweet_id"] in shown_ids)
check("exactly 4 sports entries", len(display["sports"]) == 4)
check("other categories are empty lists",
      all(display[c] == [] for c in sfc.STRIP_CATEGORIES if c != "sports"))

# ─── 3. refresh_pool: aging with a dead upstream ─────────────────────────────

print("refresh_pool aging (fetch returns nothing):")
fake = types.ModuleType("fetch_tweets")
fake.fetch_recent_tweets_twitterapiio = lambda handle, max_results=5: []
sys.modules["fetch_tweets"] = fake

pool2 = {"_refreshed_at": None, "_rotation_index": 0, "handles": {
    "sports:testhandle": [stale_clean, fresh_clean],
    "sports:gonehandle": [stale_clean],
}}
out = sfc.refresh_pool(pool2)
kept = out["handles"].get("sports:testhandle", [])
check("fresh entry survives a failed refresh",
      [t["tweet_id"] for t in kept] == [fresh_clean["tweet_id"]])
check("all-stale handle is dropped from the pool",
      "sports:gonehandle" not in out["handles"])

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ All social-feed-cache checks passed")
