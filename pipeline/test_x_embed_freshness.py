"""Regression tests: X embed freshness + promotion gates.

Real failure (found 2026-12-15): enrich-on-publish embedded stale, off-topic
tweets — e.g. an @Olympics hockey tweet inside an athletics article, a cricket
tweet inside a boxing article. Two holes:
  - find_best_tweet() / the cache path never checked a tweet's DATE, although
    X-EMBED-RULES.md rule 4 and SOCIAL-EMBED-RULES.md rule 6 allow only
    ≤7-day-old posts for news and ≤30 days for features.
  - promote_inline_social_urls() promoted ANY x.com URL found in a body into
    social_embeds with no existence, relevance, or freshness check.

These tests pin the enforcement: snowflake-derived dates, the per-category
windows, fail-closed undatable tweets, and the promotion gate (verify +
relevance + freshness). Tweet IDs are generated at runtime — no fixtures.

Run: python3 test_x_embed_freshness.py  (exit 0 = all pass)
"""
import importlib.util
import os
import sys
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
fails = 0
total = 0


def check(name, cond, extra=""):
    global fails, total
    total += 1
    if cond:
        print(f"ok   {name}")
    else:
        fails += 1
        print(f"FAIL {name} {extra}")


def load(name, fn):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, fn))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


enr = load("enrich_on_publish", "enrich-on-publish.py")

EPOCH_MS = 1288834974657
NOW = datetime.now(timezone.utc)


def snowflake(days_ago):
    ts_ms = int((NOW - timedelta(days=days_ago)).timestamp() * 1000)
    return str(((ts_ms - EPOCH_MS) << 22) | 12345)


HEADLINE = "India Wins Hockey Gold Medal in Asian Games Final Thriller"
RELEVANT = ("India wins hockey gold medal at the Asian Games final — "
            "a historic night for Indian hockey!")
IRRELEVANT = "Our new spring collection is now live, shop the sale today!"


def mk_tweet(days_ago, text=RELEVANT, created_at=None):
    tid = snowflake(days_ago)
    t = {"id": tid, "text": text,
         "url": f"https://x.com/SomeHandle/status/{tid}",
         "photo_count": 0, "handle": "SomeHandle", "followers": 0}
    if created_at is not None:
        t["created_at"] = created_at
    return t


# ── find_best_tweet: freshness window ──────────────────────────────────────
best, _ = enr.find_best_tweet([mk_tweet(1)], HEADLINE, "", min_score=5,
                              category="news")
check("fresh relevant tweet accepted (news)", best is not None)

best, _ = enr.find_best_tweet([mk_tweet(60)], HEADLINE, "", min_score=5,
                              category="news")
check("60d-old relevant tweet rejected (news)", best is None)

best, _ = enr.find_best_tweet([mk_tweet(20)], HEADLINE, "", min_score=5,
                              category="news")
check("20d-old relevant tweet rejected (news, 7d window)", best is None)

best, _ = enr.find_best_tweet([mk_tweet(20)], HEADLINE, "", min_score=5,
                              category="travel")
check("20d-old relevant tweet accepted (travel, 30d feature window)",
      best is not None)

best, _ = enr.find_best_tweet([mk_tweet(60)], HEADLINE, "", min_score=5,
                              category="food")
check("60d-old relevant tweet rejected (food, 30d window)", best is None)

# created_at (cached/API) takes precedence when present
recent_str = (NOW - timedelta(days=2)).strftime("%a %b %d %H:%M:%S %z %Y")
best, _ = enr.find_best_tweet([mk_tweet(90, created_at=recent_str)],
                              HEADLINE, "", min_score=5, category="news")
check("cached created_at honoured over snowflake", best is not None)

# Undatable tweet fails closed
ghost = {"id": "", "text": RELEVANT, "url": "", "photo_count": 0}
best, _ = enr.find_best_tweet([ghost], HEADLINE, "", min_score=5,
                              category="news")
check("undatable tweet rejected (fail closed)", best is None)

# Mixed pool: stale high-authority tweet must not beat a fresh one
pool = [mk_tweet(60), mk_tweet(2)]
best, _ = enr.find_best_tweet(pool, HEADLINE, "", min_score=5, category="sports")
check("fresh tweet wins over stale one in same pool",
      best is not None and best["id"] == pool[1]["id"])

# ── promote_inline_social_urls: gate ───────────────────────────────────────
_orig_verify = enr.verify_tweet_details
try:
    enr.verify_tweet_details = lambda tid: (RELEVANT, "SomeHandle")

    fresh_url = f"https://x.com/SomeHandle/status/{snowflake(1)}"
    body = f"<p>Story text.</p>\n\n{fresh_url}\n\n<p>More text.</p>"
    embeds, n = enr.promote_inline_social_urls(
        body, [], headline=HEADLINE, category="news", body_text=body[:500])
    check("promotion: fresh + verified + relevant URL promoted", n == 1
          and embeds and embeds[0]["url"] == fresh_url)

    old_url = f"https://x.com/SomeHandle/status/{snowflake(45)}"
    body_old = f"<p>Story text.</p>\n\n{old_url}\n\n<p>More text.</p>"
    embeds, n = enr.promote_inline_social_urls(
        body_old, [], headline=HEADLINE, category="news",
        body_text=body_old[:500])
    check("promotion: stale URL NOT promoted", n == 0 and embeds == [])

    enr.verify_tweet_details = lambda tid: (None, None)
    embeds, n = enr.promote_inline_social_urls(
        body, [], headline=HEADLINE, category="news", body_text=body[:500])
    check("promotion: unverifiable tweet NOT promoted", n == 0)

    enr.verify_tweet_details = lambda tid: (IRRELEVANT, "SomeHandle")
    embeds, n = enr.promote_inline_social_urls(
        body, [], headline=HEADLINE, category="news", body_text=body[:500])
    check("promotion: verified but irrelevant tweet NOT promoted", n == 0)
finally:
    enr.verify_tweet_details = _orig_verify

print(f"\n{total - fails}/{total} passed")
sys.exit(1 if fails else 0)
