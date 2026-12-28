#!/usr/bin/env python3
"""
refresh-embed-cache.py — Refresh the social embed handle cache.

Reads all X, IG and Threads handles from Supabase social_accounts table, fetches their
recent posts via TwitterAPI.io and the Meta Instagram/Threads connectors, and writes the results to
pipeline/cache/embed_cache.json so enrich-on-publish.py can do instant
handle-based enrichment without live API calls.

Usage:
  python3 -u refresh-embed-cache.py                # refresh everything
  python3 -u refresh-embed-cache.py --x-only       # only refresh X handles
  python3 -u refresh-embed-cache.py --ig-only      # only refresh IG handles
  python3 -u refresh-embed-cache.py --threads-only # only refresh Threads handles

Env: ~/workspace/.env.twitterapi-io, ~/workspace/.env.supabase
"""

import os
import sys
import json
import time
import subprocess
import re
from datetime import datetime, timezone, timedelta

_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _dir)
from social_registry import (collect_handles, collect_threads_handles,
                             load_org_ig_handles,
                             load_org_threads_handles)  # DB-backed
CACHE_DIR = os.path.join(_dir, "cache")
CACHE_PATH = os.path.join(CACHE_DIR, "embed_cache.json")

# ─── Env ──────────────────────────────────────────────────────────────────────

def load_env(path):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip())

load_env(os.path.expanduser("~/workspace/.env.twitterapi-io"))
load_env(os.path.expanduser("~/workspace/.env.supabase"))
load_env(os.path.expanduser("~/workspace/.env.twitter"))

TWITTERAPI_IO_KEY = os.environ.get("TWITTERAPI_IO_KEY", "")
TWITTERAPI_IO_BASE = os.environ.get("TWITTERAPI_IO_BASE", "https://api.twitterapi.io")

# X reader selection: "official" routes the source-panel handles through
# pipeline/x_official_reader.py (official X API v2, watermarked,
# spend-capped) instead of the discontinued TwitterAPI.io service.
# Default off until X read credits are confirmed on the account.
X_READER = os.environ.get("X_READER", "").strip().lower()

# Instagram reads use the Meta Accounts Center-backed connector, not a
# developer-app token or scraper. Refreshes rotate through the registry:
# a bounded number of handles per run, oldest cache entries first.
INSTAGRAM_CLI = "/opt/hatch/bin/instagram-cli"
INSTAGRAM_ACCOUNT_ID = os.environ.get(
    "VIDESHI_INSTAGRAM_ACCOUNT_ID", "17841426005310230")
try:
    IG_MAX_HANDLES_PER_REFRESH = max(
        0, int(os.environ.get("VIDESHI_IG_MAX_HANDLES_PER_REFRESH", "40")))
except ValueError:
    IG_MAX_HANDLES_PER_REFRESH = 40
IG_RATE_LIMITED = False

# Threads reads use the Meta Accounts Center-backed threads-cli, the
# same connector family as Instagram. Readability spike (2026-12-28):
# user-profile --username and profile-threads --user-id both return
# other accounts' public posts (our own account's reads are the blind
# ones), so discovery is handle-timeline based, mirroring the IG lane.
# The connector enforces strict scraping protection: refreshes rotate
# through the registry like IG, and repeat fetches pass --since so
# unchanged timelines are not re-read in full.
THREADS_CLI = "/opt/hatch/bin/threads-cli"
THREADS_ACCOUNT_ID = os.environ.get(
    "VIDESHI_THREADS_ACCOUNT_ID", "17841436385342619")
try:
    THREADS_MAX_HANDLES_PER_REFRESH = max(
        0, int(os.environ.get("VIDESHI_THREADS_MAX_HANDLES_PER_REFRESH", "15")))
except ValueError:
    THREADS_MAX_HANDLES_PER_REFRESH = 15
THREADS_RATE_LIMITED = False


# ─── Registry ────────────────────────────────────────────────────────────────
# collect_handles() is now imported from social_registry


# ─── X / TwitterAPI.io (cheap /user/last_tweets endpoint) ─────────────────────

def fetch_x_handle(handle, hours=48, max_results=20):
    """Fetch recent tweets from a handle via TwitterAPI.io /user/last_tweets (cheap endpoint).
    
    Uses /twitter/user/last_tweets (~15 credits) instead of /twitter/tweet/advanced_search
    (up to 300 credits). Same return format as before.

    Return contract: a list on success ([] = the fetch worked and the
    handle genuinely has no qualifying recent tweets), None on ANY error —
    missing API key, curl failure, unparseable response, or an API error
    payload. TwitterAPI.io credit exhaustion returns HTTP 402 with a JSON
    {"status": "error", ...} body, which curl reports as success, so the
    payload status is checked explicitly. Callers must treat None as
    "unknown": never advance empty_streak, never overwrite cached posts.
    (2026-12-15: the error paths used to return [], so ~37 consecutive
    credit-failure runs advanced the streak on nearly every handle —
    291/292 landed in the quiet tier and the first post-top-up refresh
    nearly skipped the whole registry.)
    """
    if not TWITTERAPI_IO_KEY:
        print("  \u26a0 TWITTERAPI_IO_KEY not set \u2014 X fetch is an error, not an empty result")
        return None

    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", "15",
             f"{TWITTERAPI_IO_BASE}/twitter/user/last_tweets",
             "-H", f"X-API-Key: {TWITTERAPI_IO_KEY}",
             "-G",
             "--data-urlencode", f"userName={handle}"],
            capture_output=True, text=True, timeout=20,
        )
        if result.returncode != 0:
            print(f"  \u26a0 curl error for @{handle}: {result.stderr[:120]}")
            return None
        data = json.loads(result.stdout)
    except Exception as e:
        print(f"  \u26a0 Error fetching @{handle}: {e}")
        return None

    # API-level error (e.g. 402 credit exhaustion): curl exits 0 and the
    # body parses as JSON, but it is an error payload, not a tweet list.
    # Treating it as "no tweets" is what poisoned the streaks in Nov\u2013Dec
    # 2026 \u2014 it must surface as an error (None), never as an empty list.
    if not isinstance(data, dict) or data.get("status") not in (None, "success"):
        print(f"  \u26a0 API error for @{handle}: {str(data)[:120]}")
        return None

    raw_tweets = (data.get("data") or {}).get("tweets", []) or data.get("tweets", [])
    if not raw_tweets:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    posts = []
    for t in raw_tweets[:max_results]:
        # Skip retweets and replies
        if t.get("retweeted_tweet") or (t.get("text", "")).startswith("RT @"):
            continue
        if t.get("isReply"):
            continue

        created_str = t.get("createdAt", "")
        try:
            created = datetime.strptime(created_str, "%a %b %d %H:%M:%S %z %Y")
            if created < cutoff:
                continue
        except (ValueError, TypeError):
            pass

        media_list = t.get("extendedEntities", {}).get("media", [])
        photos = [m.get("media_url_https", "") for m in media_list if m.get("type") == "photo"]
        has_video = any(m.get("type") in ("video", "animated_gif") for m in media_list)
        author = t.get("author", {})
        handle_actual = author.get("userName", handle)

        posts.append({
            "id": t.get("id", ""),
            "text": t.get("text", ""),
            "created_at": created_str,
            "photos": photos,
            "photo_count": len(photos),
            "has_video": has_video,
            "url": t.get("url", f"https://x.com/{handle_actual}/status/{t.get('id', '')}"),
            "likes": t.get("likeCount", 0) or 0,
            "retweets": t.get("retweetCount", 0) or 0,
            "views": t.get("viewCount", 0) or 0,
            "verified": author.get("isBlueVerified", False),
            "handle": handle_actual,
            "followers": author.get("followers", 0) or 0,
        })

    return posts


def refresh_x_cache(handles, existing_cache):
    """Fetch tweets for X handles with self-tuning tiers.

    Handles with 3+ consecutive empty fetches drop to a once-daily check;
    active handles stay on the normal cycle. Streaks persist in the cache
    itself, so no extra state file is needed. Errors don't advance the
    streak — only genuinely empty results do.
    """
    x_cache = existing_cache.get("x", {})
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    total_posts = 0
    fetched = 0
    skipped = 0
    errors = 0

    for i, handle in enumerate(handles):
        entry = x_cache.get(handle, {})
        streak = entry.get("empty_streak", 0)
        # Quiet tier: 3+ straight empty fetches → check once daily, not every run
        if streak >= 3:
            last = entry.get("fetched_at")
            try:
                last_dt = datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                if now - last_dt < timedelta(hours=23):
                    skipped += 1
                    continue
            except (TypeError, ValueError):
                pass  # unparseable timestamp → fetch normally

        print(f"  [{i+1}/{len(handles)}] @{handle} ... ", end="", flush=True)
        posts = fetch_x_handle(handle, hours=48, max_results=20)
        if posts is not None:
            new_streak = 0 if posts else streak + 1
            x_cache[handle] = {
                "posts": posts,
                "fetched_at": now_iso,
                "empty_streak": new_streak,
            }
            total_posts += len(posts)
            fetched += 1
            print(f"{len(posts)} tweets" + (f" (streak {new_streak})" if new_streak else ""))
        else:
            errors += 1
            print("error")

        # Small delay to avoid rate limiting
        if (i + 1) % 10 == 0 and i + 1 < len(handles):
            time.sleep(1)

    print(f"\n  X summary: {fetched} handles fetched ({skipped} quiet-tier skipped), "
          f"{total_posts} tweets cached, {errors} errors")
    return x_cache


# ─── Instagram / Meta connector ───────────────────────────────────────────────

def _ig_shortcode_from_url(url):
    m = re.search(r"instagram\.com/(?:p|reel|tv)/([^/?#]+)", url or "")
    return m.group(1) if m else ""


def _is_ig_rate_limit_text(text):
    low = (text or "").lower()
    return "429" in low or "too many requests" in low or "rate limit" in low


def _normalize_ig_post(item, requested_handle):
    if not isinstance(item, dict):
        return None
    owner = (item.get("username") or "").lower().lstrip("@")
    if owner != requested_handle:
        return None
    if item.get("visibility") and item.get("visibility") != "public":
        return None
    url = item.get("url") or ""
    shortcode = _ig_shortcode_from_url(url)
    if not shortcode:
        return None
    return {
        "shortCode": shortcode,
        "caption": item.get("post_caption") or item.get("caption") or "",
        "timestamp": item.get("created_at") or item.get("timestamp") or "",
        "likesCount": item.get("likes") or item.get("likesCount") or 0,
        "commentsCount": item.get("comments") or item.get("commentsCount") or 0,
        "type": item.get("media_type") or item.get("type") or "",
        "url": url,
        "displayUrl": item.get("displayUrl") or "",
        "ownerUsername": owner,
        "post_id": item.get("post_id") or item.get("id") or "",
    }


def fetch_ig_posts_batch(handles, results_limit=12):
    """Fetch recent public posts one handle at a time via the connector.

    The connector has no batch endpoint. A 429 stops the whole refresh;
    handles not reached keep their existing cache entries. Returns
    {handle: [posts]} only for handles actually queried successfully.
    """
    global IG_RATE_LIMITED
    by_handle = {}
    for raw_handle in handles:
        if IG_RATE_LIMITED:
            break
        handle = (raw_handle or "").lower().lstrip("@")
        if not handle:
            continue
        cmd = [INSTAGRAM_CLI, "posts",
               "--account-id", INSTAGRAM_ACCOUNT_ID,
               "--username", handle,
               "--limit", str(results_limit)]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        except Exception as e:
            print(f"  ⚠ Instagram connector call failed for @{handle}: {e}")
            continue

        # Rate-limit detection is STRUCTURAL, never a substring scan of the
        # payload: post IDs and counts are long digit strings that can
        # legitimately contain "429". Trust the parsed provider_error
        # object; scan raw text only when the output is not JSON at all.
        try:
            start = result.stdout.find("{")
            data = json.loads(result.stdout[start:]) if start >= 0 else {}
            if not isinstance(data, dict):
                data = {}
        except (json.JSONDecodeError, TypeError):
            data = {}
        if not data:
            combined = f"{result.stdout}\n{result.stderr}"
            if _is_ig_rate_limit_text(combined):
                IG_RATE_LIMITED = True
                print("  ⚠ Instagram rate limit (429) — stopping IG refresh")
                break
            print(f"  ⚠ Instagram connector returned non-JSON for @{handle}")
            continue

        provider_error = data.get("provider_error") or data.get("error")
        if provider_error:
            err_text = json.dumps(provider_error)
            if _is_ig_rate_limit_text(err_text):
                IG_RATE_LIMITED = True
                print(f"  ⚠ Instagram rate limit (429) — stopping IG refresh: {err_text[:160]}")
                break
            print(f"  ⚠ Instagram connector error for @{handle}: {err_text[:160]}")
            continue
        if result.returncode != 0:
            print(f"  ⚠ Instagram connector exited {result.returncode} for @{handle}")
            continue

        raw_posts = data.get("posts", [])
        posts = []
        for item in raw_posts:
            normalized = _normalize_ig_post(item, handle)
            if normalized:
                posts.append(normalized)
        if raw_posts and not posts:
            # Shape-regression guard (2026-11-11): the connector began
            # returning bare-URL rows (no username/caption/post_id), so
            # every row fails normalization. That is a FAILED fetch, not
            # an empty account — leave the handle out of the results so
            # no cache write happens for it.
            print(f"  ⚠ IG shape guard: @{handle} returned {len(raw_posts)} rows, "
                  f"0 normalized — keeping existing cache entry")
            continue
        by_handle[handle] = posts
    return by_handle


# Organization priority in the IG rotation (2026-12-28 embed audit,
# fix #5): governing-body / organization accounts (fide_chess, bcci,
# icc, uscis, …) are the highest-value embed sources — their same-day
# posts are exactly what article enrichment looks for — but the plain
# oldest-first rotation left every handle equally stale (~32h for a
# full cycle). Org handles now fill up to this share of every run's
# slice, oldest first; person handles take the rest, oldest first.
# There are ~131 org IG handles vs a 60-handle slice, so an uncapped
# orgs-first order would starve person handles entirely; the share
# keeps both classes moving while orgs stay strictly ahead.
ORG_PRIORITY_SHARE = 2 / 3


def refresh_ig_cache(handles, existing_cache, max_handles=IG_MAX_HANDLES_PER_REFRESH,
                     org_handles=None):
    """Refresh a bounded, rotating slice of the IG registry.

    Handles with no cache entry go first, then the oldest entries. This
    respects Meta's practical per-account lookup limits instead of trying
    to read the entire registry in one run. Unreached handles keep their
    existing cache entries untouched.

    Ordering (2026-12-28): organization handles refresh FIRST within
    their priority share of the slice (see ORG_PRIORITY_SHARE);
    person handles fill the remaining slots. Total volume per run is
    unchanged — this is ordering only.
    """
    ig_cache = dict(existing_cache.get("ig", {}))
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not handles:
        print("  No IG handles to fetch")
        return ig_cache

    def _fetched_at(handle):
        entry = ig_cache.get(handle)
        return entry.get("fetched_at", "") if isinstance(entry, dict) else ""

    org_set = {h.lower().lstrip("@") for h in (org_handles or set())}
    orgs = sorted((h for h in handles if h in org_set),
                  key=lambda h: (_fetched_at(h), h))
    persons = sorted((h for h in handles if h not in org_set),
                     key=lambda h: (_fetched_at(h), h))
    if max_handles:
        org_slots = int(max_handles * ORG_PRIORITY_SHARE)
        take_orgs = orgs[:org_slots]
        take_persons = persons[:max_handles - len(take_orgs)]
        # One class ran short — the other class takes the leftover slots.
        leftover = max_handles - len(take_orgs) - len(take_persons)
        if leftover > 0:
            take_orgs += orgs[len(take_orgs):len(take_orgs) + leftover]
            leftover = max_handles - len(take_orgs) - len(take_persons)
            if leftover > 0:
                take_persons += persons[len(take_persons):
                                        len(take_persons) + leftover]
        selected = take_orgs + take_persons
    else:
        selected = []
        take_orgs = []
    deferred_count = len(handles) - len(selected)
    print(f"  IG rotation: refreshing {len(selected)} of {len(handles)} handles "
          f"({len(take_orgs)} org-priority); "
          f"{deferred_count} deferred to a later refresh")

    results = fetch_ig_posts_batch(selected, results_limit=12)
    total_posts = 0
    for h, posts in results.items():
        existing_entry = ig_cache.get(h)
        if not posts and isinstance(existing_entry, dict) and existing_entry.get("posts"):
            # Empty-overwrite guard: a successful-but-empty fetch must
            # never erase a cache entry that still holds posts.
            print(f"  IG shape guard: @{h} fetch returned 0 posts — "
                  f"keeping existing cache entry ({len(existing_entry['posts'])} posts)")
            continue
        ig_cache[h] = {"posts": posts, "fetched_at": now_iso}
        total_posts += len(posts)

    print(f"\n  IG summary: {len(results)} handles fetched, {total_posts} posts cached")
    return ig_cache


# ─── Threads / Meta connector ─────────────────────────────────────────────

def _threads_post_code(url):
    m = re.search(r"threads\.(?:com|net)/@[^/]+/post/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else ""


def canonical_threads_url(url):
    """Canonicalize a Threads post URL to threads.com (AGENTS.md:
    threads.net BREAKS embeds; .com is the canonical domain)."""
    if not url:
        return ""
    code = _threads_post_code(url)
    m = re.search(r"threads\.(?:com|net)/@([^/]+)/post/", url)
    if not code or not m:
        return ""
    return f"https://www.threads.com/@{m.group(1)}/post/{code}"


def _is_threads_rate_limit_text(text):
    low = (text or "").lower()
    return ("429" in low or "rate limit" in low
            or "too many requests" in low)


def _threads_cli_json(args, timeout=60):
    """Run one threads-cli read and parse its JSON payload.

    Returns (data, None) on success or (None, error_text) on failure.
    Rate-limit detection is structural where possible — the parsed
    error/provider_error fields — mirroring the IG lane's rule."""
    cmd = [THREADS_CLI] + args + ["--account-id", THREADS_ACCOUNT_ID]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout)
    except Exception as e:
        return None, f"threads-cli call failed: {e}"
    try:
        start = result.stdout.find("{")
        data = json.loads(result.stdout[start:]) if start >= 0 else {}
        if not isinstance(data, dict):
            data = {}
    except (json.JSONDecodeError, TypeError):
        data = {}
    if not data:
        combined = f"{result.stdout}\n{result.stderr}"
        if _is_threads_rate_limit_text(combined):
            return None, "rate_limited"
        return None, f"non-JSON output (exit {result.returncode})"
    err = data.get("provider_error") or data.get("error")
    if err:
        err_text = err if isinstance(err, str) else json.dumps(err)
        if _is_threads_rate_limit_text(err_text):
            return None, "rate_limited"
        return None, f"connector error: {err_text[:160]}"
    if result.returncode != 0:
        return None, f"threads-cli exited {result.returncode}"
    return data, None


def _normalize_threads_post(item, requested_handle):
    """Normalize one profile-threads row. Exact-owner only, public
    only, and the URL must yield a post code — the same discipline as
    _normalize_ig_post. Timestamps arrive as 'YYYY-MM-DD HH:MM:SS'
    (no offset); they are treated as UTC, which is immaterial inside
    the 7/30-day embed freshness windows."""
    if not isinstance(item, dict):
        return None
    author = item.get("author_info") or {}
    owner = (author.get("username") or "").lower().lstrip("@")
    if owner != requested_handle:
        return None
    if item.get("is_private"):
        return None
    url = canonical_threads_url(item.get("url")
                                or item.get("media_permalink") or "")
    if not url:
        return None
    created_raw = (item.get("post_creation_time") or "").strip()
    created_iso = ""
    if created_raw:
        try:
            dt = datetime.strptime(created_raw, "%Y-%m-%d %H:%M:%S")
            created_iso = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            created_iso = ""
    return {
        "id": str(item.get("media_id") or ""),
        "url": url,
        "text": item.get("post_caption_text") or "",
        "created_at": created_iso,
        "likes": item.get("like_count", 0) or 0,
        "reposts": item.get("repost_count", 0) or 0,
        "media_type": item.get("media_type") or "",
        "handle": owner,
        "ownerUsername": owner,
    }


def fetch_threads_posts(handle, user_id=None, since_ts=None, limit=10):
    """Fetch a handle's recent top-level Threads posts.

    Resolves (and returns) the numeric user_id when not supplied, so
    callers can cache it and skip the profile lookup on later runs.
    When since_ts (unix seconds) is given it is passed as --since so
    the connector does not re-read an unchanged timeline.

    Return contract mirrors fetch_x_handle: (posts, user_id) on
    success — posts may be [] — or (None, user_id) on ANY error.
    Callers must treat None as "unknown": never overwrite the cache.
    """
    global THREADS_RATE_LIMITED
    handle = (handle or "").lower().lstrip("@")
    if not handle:
        return None, user_id
    if not user_id:
        data, err = _threads_cli_json(["user-profile", "--username", handle])
        if err == "rate_limited":
            THREADS_RATE_LIMITED = True
            return None, user_id
        if err:
            print(f"  ⚠ Threads profile lookup failed for @{handle}: {err}")
            return None, user_id
        profiles = data.get("profiles") or []
        if not profiles:
            # Handle does not resolve (not on Threads, or not visible
            # to this account) — a successful call with an empty
            # result, recorded by the caller as a checked handle.
            return [], None
        user_id = str(profiles[0].get("user_id") or "") or None
        if not user_id:
            return [], None
    args = ["profile-threads", "--user-id", str(user_id),
            "--first", str(limit)]
    if since_ts:
        args += ["--since", str(int(since_ts))]
    data, err = _threads_cli_json(args, timeout=90)
    if err == "rate_limited":
        THREADS_RATE_LIMITED = True
        return None, user_id
    if err:
        print(f"  ⚠ Threads fetch failed for @{handle}: {err}")
        return None, user_id
    posts = []
    for item in data.get("posts", []) or []:
        normalized = _normalize_threads_post(item, handle)
        if normalized:
            posts.append(normalized)
    return posts, user_id


def refresh_threads_cache(handles, existing_cache,
                          max_handles=THREADS_MAX_HANDLES_PER_REFRESH,
                          org_handles=None):
    """Refresh a bounded, rotating slice of the Threads registry.

    Mirrors refresh_ig_cache: no-entry handles first, then oldest;
    organization handles take the ORG_PRIORITY_SHARE of each slice.
    Repeat fetches pass --since (the entry's last fetched_at) and
    merge, so a quiet account costs one short read per cycle instead
    of a full timeline re-read. A 429 stops the whole refresh; handles
    not reached keep their existing entries.
    """
    global THREADS_RATE_LIMITED
    th_cache = dict(existing_cache.get("threads", {}))
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    if not handles:
        print("  No Threads handles to fetch")
        return th_cache

    def _fetched_at(handle):
        entry = th_cache.get(handle)
        return entry.get("fetched_at", "") if isinstance(entry, dict) else ""

    org_set = {h.lower().lstrip("@") for h in (org_handles or set())}
    orgs = sorted((h for h in handles if h in org_set),
                  key=lambda h: (_fetched_at(h), h))
    persons = sorted((h for h in handles if h not in org_set),
                     key=lambda h: (_fetched_at(h), h))
    if max_handles:
        org_slots = int(max_handles * ORG_PRIORITY_SHARE)
        take_orgs = orgs[:org_slots]
        take_persons = persons[:max_handles - len(take_orgs)]
        leftover = max_handles - len(take_orgs) - len(take_persons)
        if leftover > 0:
            take_orgs += orgs[len(take_orgs):len(take_orgs) + leftover]
            leftover = max_handles - len(take_orgs) - len(take_persons)
            if leftover > 0:
                take_persons += persons[len(take_persons):
                                        len(take_persons) + leftover]
        selected = take_orgs + take_persons
    else:
        selected = []
        take_orgs = []
    deferred_count = len(handles) - len(selected)
    print(f"  Threads rotation: refreshing {len(selected)} of {len(handles)} "
          f"handles ({len(take_orgs)} org-priority); "
          f"{deferred_count} deferred to a later refresh")

    total_posts = 0
    fetched = 0
    for handle in selected:
        if THREADS_RATE_LIMITED:
            print("  ⚠ Threads rate limit (429) — stopping Threads refresh")
            break
        entry = th_cache.get(handle)
        if not isinstance(entry, dict):
            entry = {}
        user_id = entry.get("user_id")
        since_ts = None
        if user_id and entry.get("posts") and entry.get("fetched_at"):
            try:
                last = datetime.strptime(
                    entry["fetched_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=timezone.utc)
                since_ts = int(last.timestamp())
            except (TypeError, ValueError):
                since_ts = None
        posts, resolved_uid = fetch_threads_posts(
            handle, user_id=user_id, since_ts=since_ts, limit=10)
        if posts is None:
            continue  # error — keep the existing entry untouched
        if resolved_uid:
            user_id = resolved_uid
        if not posts and since_ts is None and entry.get("posts"):
            # Shape-regression guard (mirrors IG): a full fetch that
            # suddenly returns nothing for an account that had posts
            # is a failed read, not an empty account.
            print(f"  Threads shape guard: @{handle} full fetch returned "
                  f"0 posts — keeping existing cache entry")
            continue
        merged = {p["id"]: p for p in entry.get("posts", []) if p.get("id")}
        for p in posts:
            if p.get("id"):
                merged[p["id"]] = p
        merged_posts = sorted(
            merged.values(),
            key=lambda p: p.get("created_at", ""), reverse=True)[:12]
        th_cache[handle] = {
            "posts": merged_posts,
            "fetched_at": now_iso,
            "user_id": user_id,
        }
        total_posts += len(posts)
        fetched += 1

    print(f"\n  Threads summary: {fetched} handles fetched, "
          f"{total_posts} new posts cached")
    return th_cache


# ─── Cache I/O ────────────────────────────────────────────────────────────────

def load_cache():
    """Load existing cache from disk, or return empty structure."""
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH) as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return {"x": {}, "ig": {}, "threads": {}, "refreshed_at": None}


def save_cache(cache):
    """Write cache to disk."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(CACHE_PATH, "w") as f:
        json.dump(cache, f, indent=2)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Refresh social embed handle cache")
    parser.add_argument("--x-only", action="store_true", help="Only refresh X handles")
    parser.add_argument("--ig-only", action="store_true", help="Only refresh IG handles")
    parser.add_argument("--threads-only", action="store_true", help="Only refresh Threads handles")
    parser.add_argument("--ig-limit", type=int, default=IG_MAX_HANDLES_PER_REFRESH,
                        help="Max IG handles to refresh this run (rotating, oldest first)")
    parser.add_argument("--threads-limit", type=int, default=THREADS_MAX_HANDLES_PER_REFRESH,
                        help="Max Threads handles to refresh this run (rotating, oldest first)")
    args = parser.parse_args()

    do_x = not args.ig_only and not args.threads_only
    do_ig = not args.x_only and not args.threads_only
    do_threads = not args.x_only and not args.ig_only

    print("═══ Social Embed Cache Refresh ═══")
    start = time.time()

    x_handles, ig_handles = collect_handles()
    threads_handles = collect_threads_handles()
    print(f"Registry: {len(x_handles)} X handles, {len(ig_handles)} IG handles, "
          f"{len(threads_handles)} Threads handles\n")

    cache = load_cache()

    if do_x:
        if X_READER == "official":
            print("── X / Official API (panel handles only) ──")
            import x_official_reader
            cache["x"], _summary = x_official_reader.refresh_panel_handles(
                cache.get("x", {}))
        else:
            print("── X / TwitterAPI.io ──")
            if not TWITTERAPI_IO_KEY:
                print("  ⚠ TWITTERAPI_IO_KEY not set — skipping X")
            else:
                cache["x"] = refresh_x_cache(x_handles, cache)

    if do_ig:
        print("\n── Instagram / Meta connector ──")
        cache["ig"] = refresh_ig_cache(
            ig_handles, cache, max_handles=max(0, args.ig_limit),
            org_handles=load_org_ig_handles())

    if do_threads:
        print("\n── Threads / Meta connector ──")
        cache["threads"] = refresh_threads_cache(
            threads_handles, cache,
            max_handles=max(0, args.threads_limit),
            org_handles=load_org_threads_handles())

    cache["refreshed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save_cache(cache)

    elapsed = time.time() - start
    x_total = sum(len(v.get("posts", [])) for v in cache.get("x", {}).values())
    ig_total = sum(len(v.get("posts", [])) for v in cache.get("ig", {}).values())
    th_total = sum(len(v.get("posts", [])) for v in cache.get("threads", {}).values())
    print(f"\n═══ Done in {elapsed:.1f}s ═══")
    print(f"Cache: {x_total} X posts + {ig_total} IG posts + {th_total} Threads posts → {CACHE_PATH}")


if __name__ == "__main__":
    main()
