#!/usr/bin/env python3
"""
social-feed-cache.py — Build a cached social feed JSON for the homepage.

Two-layer cache:
  1. POOL (social-feed-pool.json): All fetched tweets per handle, refreshed
     from X API only when stale (>12h). One API call per handle returns 5 tweets.
  2. DISPLAY (social-feed.json): 1 tweet per handle, rotated each cron run
     so the homepage shows variety over time without extra API cost.
     Freshness-gated: only tweets <= VVIP_TWEET_HOURS old and free of ad
     markers are emitted; a category with nothing fresh emits [].

Person handles only — company/org handles excluded.
"""

import os, sys, json, re, hashlib, requests, subprocess, urllib.parse
from datetime import datetime, timezone, timedelta

# ─── Load envs ────────────────────────────────────────────────────────────────

def load_env(path):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip())

load_env(os.path.expanduser("~/workspace/.env.supabase"))
load_env(os.path.expanduser("~/workspace/.env.twitter"))

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
DB_HEADERS = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}

# ─── Config ───────────────────────────────────────────────────────────────────

STRIP_CATEGORIES = ["technology", "sports", "news", "immigration", "world-leaders", "spirituality"]
TWEETS_PER_CATEGORY = 999     # no cap — show every handle we have
POOL_TWEETS_PER_HANDLE = 5    # tweets to cache per handle
POOL_MAX_AGE_HOURS = 12       # re-fetch from TwitterAPI.io when pool is older (was 120h/5d with X API)
VVIP_TWEET_HOURS = 336        # freshness window: tweets older than 14 days NEVER display
LOOKBACK_DAYS = 14            # article harvest lookback

PIPELINE_DIR = os.path.expanduser("~/workspace/the-videshi-news/pipeline")
POOL_PATH = os.path.join(PIPELINE_DIR, "social-feed-pool.json")
OUTPUT_PATH = os.path.expanduser("~/workspace/the-videshi-news/public/data/social-feed.json")

# VVIP person handles and company handles — loaded from Supabase social_accounts table
sys.path.insert(0, PIPELINE_DIR)
from social_registry import load_vvip_handles, load_company_handles
VVIP_HANDLES = load_vvip_handles()
COMPANY_HANDLES = load_company_handles()

# ─── Freshness gate + promo filter ────────────────────────────────────────────
# The rail is "what people are saying" — present tense. Two defenses:
#   1. Freshness: a tweet older than VVIP_TWEET_HOURS (14d) never displays,
#      no matter how it entered the pool. A category with no fresh tweets
#      emits an empty list and the frontend hides it — honest empty beats stale.
#   2. Promo filter: explicit sponsored / sales posts never display, even
#      when fresh. Conservative by design — the freshness gate is primary.

# Brand-collab / ad markers, mirrored from celeb_social_watch.py (same
# lowercased-substring matching), plus explicit sales cues.
AD_MARKERS = ["#ad", "#sponsored", "#collab", "#paidpartnership", "#gifted",
              "paid partnership", "in collaboration with", "sponsored post",
              "use code", "use my code", "promo code", "discount code",
              "% off", "shop now", "buy now", "order now", "shop the",
              "link in bio", "on sale now", "sale ends"]

# Product-launch promos without explicit ad markers (e.g. a brand "tribe"
# launch): a launch phrase counts as a promo ONLY alongside a commerce cue
# in the same tweet, so genuine announcements ("trailer is now live") pass.
LAUNCH_PHRASES = ["now live", "just launched", "introducing", "unveiling",
                  "new drop", "has dropped", "have dropped"]
COMMERCE_CUES = ["shop", "store", "collection", "merch", "buy", "order",
                 "price", "₹", "grab yours"]

# App-install / endorsement constructions ("Download the <brand> app
# today", "With the <brand> app, I have an alternative way to pay",
# "scan and pay", "shop online"). \bapp\b deliberately does not match
# "application".
APP_PROMO_RE = re.compile(
    r"(download|get|try|install)[^.]{0,40}?\bapp\b"
    r"|with the \w+ app\b"
    r"|scan and pay|shop online")

# Accounts the registry knows as people. A post whose payload is a link
# plus a mention of an account OUTSIDE this set (typically the brand's
# own handle) is a link-drop promo, not commentary.
PERSON_HANDLES = set()
for _handles in VVIP_HANDLES.values():
    PERSON_HANDLES.update(h.lower() for h in _handles)

_URL_RE = re.compile(r"https?://\S+")
_MENTION_RE = re.compile(r"@(\w+)")

TWITTER_EPOCH_MS = 1288834974657  # snowflake epoch (2010-11-04)


def ad_marker_in(text, author=None):
    """Return the matched ad marker, or None for a clean post.
    Mirrors celeb_social_watch.ad_marker_in: lowercased substring match,
    extended with app-promo and brand-mention link-drop patterns."""
    low = (text or "").lower()
    for marker in AD_MARKERS:
        if marker in low:
            return marker
    if APP_PROMO_RE.search(low):
        return "app-promo"
    if any(p in low for p in LAUNCH_PHRASES) and \
            any(c in low for c in COMMERCE_CUES):
        return "launch+commerce"
    # Brand-launch link-drops: a launch phrase plus a URL plus an
    # @mention of a non-registry account (typically the brand's own
    # handle). The launch-phrase requirement keeps genuine short posts
    # that tag orgs/people (official remarks, birthday wishes, political
    # reactions) safe — measured false positives without it.
    if _URL_RE.search(low):
        outsiders = {m.lower() for m in _MENTION_RE.findall(low)} \
            - PERSON_HANDLES
        if author:
            outsiders.discard(author.lower().lstrip("@"))
        if outsiders and any(p in low for p in LAUNCH_PHRASES):
            return "brand-mention-launch"
    return None


def _substance(text):
    """The tweet's actual words: URLs and @mentions removed,
    whitespace collapsed, lowercased."""
    stripped = _MENTION_RE.sub("", _URL_RE.sub("", (text or "").lower()))
    return re.sub(r"\s+", " ", stripped).strip()


def promoted_accounts(texts, author=None):
    """Outsider accounts @mentioned in >=2 of the given texts. An author
    repeatedly linking the same outside account across their recent
    posts is running a promotion for it (e.g. their brand's handle)."""
    counts = {}
    for text in texts:
        for acct in {m.lower() for m in
                     _MENTION_RE.findall((text or "").lower())}:
            counts[acct] = counts.get(acct, 0) + 1
    author_l = (author or "").lower().lstrip("@")
    return {a for a, n in counts.items()
            if n >= 2 and a not in PERSON_HANDLES and a != author_l}


def is_teaser_promo(text, promoted):
    """Content-free brand link-drop: URL + @mention of a promoted
    account + <=45 chars of substance ('You wouldn't want to miss
    this. @Brand <link>'). A single such post, or one with real
    substance, is left alone."""
    if not promoted or not _URL_RE.search((text or "").lower()):
        return False
    mentions = {m.lower() for m in _MENTION_RE.findall((text or "").lower())}
    if not (mentions & promoted):
        return False
    return len(_substance(text)) <= 45


def _parse_ts(value):
    """Parse an ISO timestamp into an aware datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def tweet_time(entry):
    """Best available creation time for a tweet entry.

    Prefers the Twitter snowflake ID — it embeds the creation time and
    cannot be made stale by cached metadata (article-harvested entries
    carry the ARTICLE's published_at in that field, not the tweet's).
    Falls back to the published_at field."""
    tid = str(entry.get("tweet_id", "") or "")
    if tid.isdigit():
        ms = (int(tid) >> 22) + TWITTER_EPOCH_MS
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return _parse_ts(entry.get("published_at"))


def is_fresh(entry, now=None):
    """True only if the tweet is inside the VVIP_TWEET_HOURS window.
    Undated entries fail closed — they never display."""
    ts = tweet_time(entry)
    if ts is None:
        return False
    now = now or datetime.now(timezone.utc)
    age_hours = (now - ts).total_seconds() / 3600
    return -1 <= age_hours <= VVIP_TWEET_HOURS

# ─── Pool management ─────────────────────────────────────────────────────────

def load_pool():
    if os.path.exists(POOL_PATH):
        with open(POOL_PATH) as f:
            return json.load(f)
    return {"_refreshed_at": None, "_rotation_index": 0, "handles": {}}

def save_pool(pool):
    with open(POOL_PATH, "w") as f:
        json.dump(pool, f, indent=2)

def pool_is_fresh(pool):
    ts = pool.get("_refreshed_at")
    if not ts:
        return False
    refreshed = datetime.fromisoformat(ts)
    return (datetime.now(timezone.utc) - refreshed).total_seconds() < POOL_MAX_AGE_HOURS * 3600

def refresh_pool(pool):
    """Fetch tweets from TwitterAPI.io for all VVIP handles, update pool."""
    try:
        from fetch_tweets import fetch_recent_tweets_twitterapiio
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location("fetch_tweets",
            os.path.join(PIPELINE_DIR, "fetch-tweets.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fetch_recent_tweets_twitterapiio = mod.fetch_recent_tweets_twitterapiio

    handles_data = pool.get("handles", {})

    for cat, handles in VVIP_HANDLES.items():
        for handle in handles:
            key = f"{cat}:{handle.lower()}"
            try:
                tweets = fetch_recent_tweets_twitterapiio(handle, max_results=POOL_TWEETS_PER_HANDLE)
                promoted = promoted_accounts(
                    [t.get("text", "") for t in tweets], author=handle)
                good = []
                for t in tweets:
                    text = t.get("text", "")
                    if text.startswith("@") or text.startswith("RT @") or len(text) < 20:
                        continue
                    if ad_marker_in(text, author=handle) \
                            or is_teaser_promo(text, promoted):
                        continue  # sponsored / sales post — never enters the pool
                    good.append({
                        "tweet_url": t["url"],
                        "handle": handle,
                        "tweet_id": t["id"],
                        "category": cat,
                        "text": text[:300],
                        "published_at": t.get("created_at", ""),
                        "photos": t.get("photos", []),
                    })
                if good:
                    handles_data[key] = good
                    print(f"    {handle} ({cat}): {len(good)} tweets cached")
            except Exception as e:
                print(f"    ⚠ {handle}: {e}", file=sys.stderr)

    # Pool aging: drop tweets older than the freshness window from EVERY
    # handle — including handles whose fetch just failed or returned
    # nothing (their cached entries are NOT refreshed above). Without
    # this, a dead upstream leaves ancient tweets in the pool forever
    # and the rotation in build_display can resurrect them.
    pruned = 0
    for key in list(handles_data):
        kept = [t for t in handles_data[key] if is_fresh(t)]
        pruned += len(handles_data[key]) - len(kept)
        if kept:
            handles_data[key] = kept
        else:
            del handles_data[key]
    if pruned:
        print(f"    🧹 Pool aging: dropped {pruned} tweets older than {VVIP_TWEET_HOURS}h")

    pool["handles"] = handles_data
    pool["_refreshed_at"] = datetime.now(timezone.utc).isoformat()
    return pool


# ─── Article-harvested tweets (zero cost fallback) ────────────────────────────

def harvest_article_tweets():
    """Get person tweets embedded in articles (for categories with no VVIP handles).
    Uses curl subprocess to avoid Python requests proxy issues."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    params = urllib.parse.urlencode({
        "select": "id,headline,slug,category,body,published_at",
        "body": "like.*x.com/*/status/*",
        "status": "eq.published",
        "published_at": f"gte.{cutoff}",
        "order": "published_at.desc",
        "limit": "200",
    })
    url = f"{SUPABASE_URL}/rest/v1/p2_articles?{params}"
    result = subprocess.run(
        ["curl", "-s", "-w", "\n%{http_code}", url,
         "-H", f"apikey: {SUPABASE_KEY}",
         "-H", f"Authorization: Bearer {SUPABASE_KEY}"],
        capture_output=True, text=True, timeout=30,
    )
    parts = result.stdout.rsplit("\n", 1)
    if len(parts) < 2 or parts[-1].strip() != "200":
        print(f"  ⚠ Supabase article harvest failed: HTTP {parts[-1].strip() if len(parts) >= 2 else 'unknown'}", file=sys.stderr)
        return {}
    try:
        articles = json.loads(parts[0])
    except json.JSONDecodeError:
        print("  ⚠ Supabase article harvest: invalid JSON response", file=sys.stderr)
        return {}

    tweet_pattern = re.compile(r'https://(?:x\.com|twitter\.com)/(\w+)/status/(\d+)')
    by_category = {}
    seen = set()

    for article in articles:
        body = article.get("body", "") or ""
        cat = article.get("category", "")
        if cat not in STRIP_CATEGORIES:
            continue

        for handle, tweet_id in tweet_pattern.findall(body):
            h_lower = handle.lower()
            if tweet_id in seen or h_lower in COMPANY_HANDLES or h_lower in ("thevideshi", "the_videshi"):
                continue
            seen.add(tweet_id)
            by_category.setdefault(cat, []).append({
                "tweet_url": f"https://x.com/{handle}/status/{tweet_id}",
                "handle": handle,
                "tweet_id": tweet_id,
                "category": cat,
                "text": article.get("headline", ""),
                "published_at": article.get("published_at", ""),
            })

    return by_category


# ─── Display selection: 1 tweet per handle, rotated ──────────────────────────

def build_display(pool, article_tweets):
    """Pick 1 tweet per handle, rotating which one is shown each run."""
    rotation = pool.get("_rotation_index", 0)
    final = {}

    for cat in STRIP_CATEGORIES:
        display = []
        seen_handles = set()

        # VVIP handles first
        for handle in VVIP_HANDLES.get(cat, []):
            if len(display) >= TWEETS_PER_CATEGORY:
                break
            key = f"{cat}:{handle.lower()}"
            tweets = pool.get("handles", {}).get(key, [])
            # Freshness gate + promo filter: only tweets inside the
            # VVIP_TWEET_HOURS window with no ad markers may display.
            # A handle with no fresh, clean tweet is skipped entirely.
            fresh = [t for t in tweets if is_fresh(t)]
            promoted = promoted_accounts(
                [t.get("text", "") for t in fresh], author=handle)
            tweets = [t for t in fresh
                      if not ad_marker_in(t.get("text", ""), author=handle)
                      and not is_teaser_promo(t.get("text", ""), promoted)]
            if not tweets:
                continue

            # Rotate: pick a different tweet each run, prefer tweets with photos
            idx = rotation % len(tweets)
            pick = tweets[idx]
            # If this pick has no photo, check if any tweet for this handle does
            if not pick.get("photos"):
                photo_tweets = [t for t in tweets if t.get("photos")]
                if photo_tweets:
                    pick = photo_tweets[rotation % len(photo_tweets)]
            display.append({
                "tweet_url": pick["tweet_url"],
                "handle": pick["handle"],
                "tweet_id": pick["tweet_id"],
                "category": cat,
                "article_slug": "",
                "article_headline": pick.get("text", ""),
                "published_at": pick.get("published_at", ""),
                "photos": pick.get("photos", []),
            })
            seen_handles.add(handle.lower())

        # Fill remaining slots from article-harvested (1 per handle, no dupes)
        for t in article_tweets.get(cat, []):
            if len(display) >= TWEETS_PER_CATEGORY:
                break
            # Freshness gate: the entry's published_at is the ARTICLE's
            # date — is_fresh() dates the tweet itself via its snowflake
            # ID, so an old tweet embedded in a new article is excluded.
            # (No promo filter here: the entry's text is the article
            # headline, not the tweet's own text.)
            if not is_fresh(t):
                continue
            if t["handle"].lower() in seen_handles:
                continue
            seen_handles.add(t["handle"].lower())
            display.append(t)

        final[cat] = display

    return final


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    print("📡 Building social feed cache...")

    pool = load_pool()

    # Refresh pool from X API only if stale
    if pool_is_fresh(pool):
        print(f"  Pool is fresh (last refreshed: {pool['_refreshed_at']}), skipping API calls")
    else:
        print("  Pool stale or missing — fetching from X API...")
        pool = refresh_pool(pool)

    # Bump rotation index
    pool["_rotation_index"] = pool.get("_rotation_index", 0) + 1
    save_pool(pool)

    # Article-harvested fallback
    print("  Harvesting from article embeds (zero cost)...")
    article_tweets = harvest_article_tweets()

    # Build display: 1 tweet per handle, rotated
    display = build_display(pool, article_tweets)

    total = sum(len(v) for v in display.values())
    print(f"\n  Display: {total} tweets across {sum(1 for v in display.values() if v)} categories (1 per handle):")
    for cat, tweets in sorted(display.items()):
        if tweets:
            handles = [t["handle"] for t in tweets]
            print(f"    {cat}: {handles}")

    output = {
        "_generated": datetime.now(timezone.utc).isoformat(),
        "_description": "1 tweet per person, rotated each cron run. Pool refreshed every 12h. Only tweets <=14 days old, promos excluded; empty category = nothing fresh.",
        "_rotation": pool["_rotation_index"],
        "categories": display,
    }

    registry_ok = any(VVIP_HANDLES.get(cat) for cat in STRIP_CATEGORIES)
    if total == 0 and not registry_ok and os.path.exists(OUTPUT_PATH):
        # The handle registry itself failed to load (upstream outage) — an
        # empty display here is a failure artifact, not a freshness result.
        # Keep the previous output and let the next run retry.
        print(f"\n  ⚠️ Display is empty AND the handle registry failed to load — keeping previous output, not overwriting.")
        return
    # Otherwise an all-empty display is legitimate: the freshness gate
    # found no tweets inside the window (e.g. upstream X data is dead).
    # It MUST be written — keeping the old file would pin stale posts to
    # the homepage forever. The frontend hides empty categories.

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        json.dump(output, f, indent=2)

    print(f"\n  ✅ Written to {OUTPUT_PATH}")
    pool_handles = len(pool.get("handles", {}))
    pool_tweets = sum(len(v) for v in pool.get("handles", {}).values())
    print(f"  📦 Pool: {pool_tweets} tweets across {pool_handles} handles (rotates each run)")


if __name__ == "__main__":
    main()
