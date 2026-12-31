#!/usr/bin/env python3
"""
enrich-on-publish.py — Enrich articles with social embeds + hero image upgrade at publish time.

Uses the cached handle posts (from refresh-embed-cache.py) for instant
handle-based enrichment, plus live TwitterAPI.io search for articles
without registry matches.

This script handles:
  - X (Twitter) embed enrichment (cache + live search)
  - Instagram embed enrichment (cache + Meta connector live)
  - YouTube embed enrichment (Data API)
  - Hero image upgrade: replaces Pexels/stock heroes with real photos from
    authoritative tweets (with entity gate + graphic card filter)

Usage:
  python3 -u enrich-on-publish.py --hours 3              # dry run, last 3h
  python3 -u enrich-on-publish.py --hours 3 --apply      # apply changes
  python3 -u enrich-on-publish.py --article-ids ID1,ID2 --apply

Env: ~/workspace/.env.supabase, ~/workspace/.env.twitterapi-io,
     ~/workspace/.env.youtube
"""

import os
import sys
import json
import re
import time
import subprocess
import argparse
import html as html_mod
from datetime import datetime, timezone, timedelta

_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _dir)
from social_registry import load_registry  # DB-backed social accounts
CACHE_PATH = os.path.join(_dir, "cache", "embed_cache.json")
VERIFY_SCRIPT = os.path.join(_dir, "verify-tweet.sh")

# ─── Env ──────────────────────────────────────────────────────────────────────

def load_env(path):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip())

load_env(os.path.expanduser("~/workspace/.env.supabase"))
load_env(os.path.expanduser("~/workspace/.env.twitterapi-io"))
load_env(os.path.expanduser("~/workspace/.env.youtube"))
load_env(os.path.expanduser("~/workspace/.env.openai"))

SB_URL = os.environ.get("SUPABASE_URL", "")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
TWITTERAPI_IO_KEY = os.environ.get("TWITTERAPI_IO_KEY", "")
TWITTERAPI_IO_BASE = os.environ.get("TWITTERAPI_IO_BASE", "https://api.twitterapi.io")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")

# Instagram connector (Meta Accounts Center-backed CLI). The account ID is
# the brand Instagram account's FBID, not a developer-app token.
INSTAGRAM_CLI = "/opt/hatch/bin/instagram-cli"
INSTAGRAM_ACCOUNT_ID = os.environ.get(
    "VIDESHI_INSTAGRAM_ACCOUNT_ID", "17841426005310230")
try:
    IG_CACHE_TTL_HOURS = float(os.environ.get("VIDESHI_IG_CACHE_TTL_HOURS", "6"))
except ValueError:
    IG_CACHE_TTL_HOURS = 6.0
try:
    IG_MAX_LIVE_HANDLES_PER_RUN = max(
        0, int(os.environ.get("VIDESHI_IG_MAX_LIVE_HANDLES_PER_RUN", "10")))
except ValueError:
    IG_MAX_LIVE_HANDLES_PER_RUN = 10
IG_RATE_LIMITED = False

# Categories eligible for social embeds
EMBED_CATEGORIES = {
    "news", "sports", "entertainment", "technology",
    "nri-world", "immigration", "markets-finance", "travel", "food",
    "lifestyle-health",
}


# ─── Key Takeaways generation ────────────────────────────────────────────────

def generate_key_takeaways(headline, body):
    """Generate 3-4 key takeaway bullet points from article headline + body using GPT-4o-mini."""
    if not OPENAI_KEY:
        return None
    # Strip HTML tags for a clean text input
    text = re.sub(r'<[^>]+>', ' ', body)
    text = re.sub(r'\s+', ' ', text).strip()
    # Limit to first ~2000 chars to save tokens
    text = text[:2000]

    prompt = f"""Given this news article headline and body, write 3-4 concise key takeaway bullet points.
Each bullet should be a single sentence capturing an essential fact. Write so a busy reader gets the full picture in 10 seconds.
Do NOT start bullets with "Key Takeaway:" or similar labels. Just the fact.

Headline: {headline}

Body: {text}

Return ONLY a JSON array of strings, e.g. ["First takeaway.", "Second takeaway.", "Third takeaway."]"""

    import tempfile
    payload = json.dumps({
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "max_tokens": 300,
        "temperature": 0,
    })
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        tmp.write(payload)
        tmp_path = tmp.name

    try:
        cmd = [
            "curl", "-sS", "--max-time", "30",
            "-X", "POST", "https://api.openai.com/v1/chat/completions",
            "-H", f"Authorization: Bearer {OPENAI_KEY}",
            "-H", "Content-Type: application/json",
            "-d", f"@{tmp_path}",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        if r.returncode != 0:
            return None

        data = json.loads(r.stdout)
        if "error" in data:
            print(f"     ⚠ Key takeaways LLM error: {data['error'].get('message', '')}")
            return None

        content_str = data["choices"][0]["message"]["content"]
        content = json.loads(content_str)
        # Handle both {"takeaways": [...]} and direct [...]
        if isinstance(content, list):
            items = content
        elif isinstance(content, dict):
            # Try common keys
            items = content.get("takeaways") or content.get("key_takeaways") or content.get("bullets") or content.get("items") or []
            if not items:
                # Take the first list value found
                for v in content.values():
                    if isinstance(v, list):
                        items = v
                        break
        else:
            return None

        if not items or not isinstance(items, list):
            return None

        # Build HTML
        li_items = "\n".join(f"<li>{item}</li>" for item in items if isinstance(item, str) and item.strip())
        if not li_items:
            return None
        return f'<div class="key-takeaways"><ul>\n{li_items}\n</ul></div>'
    except Exception as e:
        print(f"     ⚠ Key takeaways error: {e}")
        return None
    finally:
        os.unlink(tmp_path)

# ─── Supabase helpers (curl-based) ────────────────────────────────────────────

def sb_get(endpoint, params=None):
    """GET from Supabase REST API via curl."""
    url = f"{SB_URL}/rest/v1/{endpoint}"
    cmd = ["curl", "-sS", url,
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}"]
    if params:
        for k, v in params.items():
            cmd += ["-G", "--data-urlencode", f"{k}={v}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout)
    except Exception as e:
        print(f"  ⚠ Supabase GET error: {e}")
        return []


def sb_patch(article_id, updates):
    """PATCH article in Supabase via curl."""
    url = f"{SB_URL}/rest/v1/p2_articles?id=eq.{article_id}"
    payload = json.dumps(updates)
    try:
        r = subprocess.run(
            ["curl", "-sS", "-X", "PATCH", url,
             "-H", f"apikey: {SB_KEY}",
             "-H", f"Authorization: Bearer {SB_KEY}",
             "-H", "Content-Type: application/json",
             "-H", "Prefer: return=minimal",
             "-d", payload],
            capture_output=True, text=True, timeout=15,
        )
        return r.returncode == 0
    except Exception as e:
        print(f"  ⚠ Supabase PATCH error: {e}")
        return False


# ─── Cache ────────────────────────────────────────────────────────────────────

def load_cache():
    """Load embed cache from disk."""
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH) as f:
                cache = json.load(f)
            age = "unknown"
            if cache.get("refreshed_at"):
                try:
                    refreshed = datetime.fromisoformat(cache["refreshed_at"].replace("Z", "+00:00"))
                    age_min = (datetime.now(timezone.utc) - refreshed).total_seconds() / 60
                    age = f"{age_min:.0f}m ago"
                except:
                    pass
            print(f"  Cache loaded ({age}): {sum(len(v.get('posts',[])) for v in cache.get('x',{}).values())} X posts, "
                  f"{sum(len(v.get('posts',[])) for v in cache.get('ig',{}).values())} IG posts, "
                  f"{sum(len(v.get('posts',[])) for v in cache.get('threads',{}).values())} Threads posts")
            return cache
        except (json.JSONDecodeError, IOError) as e:
            print(f"  ⚠ Cache load failed: {e}")
    else:
        print("  ⚠ No cache file found — handle-based enrichment will be skipped")
    return {"x": {}, "ig": {}, "threads": {}, "refreshed_at": None}


def save_cache(cache):
    """Persist embed cache atomically, preserving X and IG entries."""
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        tmp_path = CACHE_PATH + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(cache, f)
        os.replace(tmp_path, CACHE_PATH)
        return True
    except (IOError, OSError) as e:
        print(f"  ⚠ Cache save failed: {e}")
        return False


# ─── Registry ────────────────────────────────────────────────────────────────

def load_registry():
    """Load the social embed registry from Supabase."""
    from social_registry import load_registry as _lr
    return _lr()


# Generic geographic words that must never surname-match on their own. Registry
# rows like "Hockey India" / "PMO India" sit under the "persons" group, and
# surname-only matching on "india" matched every headline mentioning India.
GEO_GENERIC_WORDS = {
    "india", "indian", "indias", "bharat", "bharata", "usa", "america", "american",
    "uk", "britain", "british", "england", "uae", "dubai", "qatar",
    "delhi", "mumbai", "bengaluru", "bangalore", "chennai", "kolkata",
    "hyderabad", "pune", "ahmedabad", "jaipur", "lucknow",
}


def match_handles(headline, registry, platform):
    """Match article headline to registry handles for a platform.
    Returns list of {name, handle, category, platform}.

    For persons: matches if the last name (last significant word) appears in the
    headline as a word. This handles headlines like "Modi Plans..." matching
    "Narendra Modi". Tweet relevance scoring (min_score=5) filters false positives.

    Guard: entries whose name ends in a generic geographic word ("Hockey India",
    "Sunrisers Hyderabad") require ALL significant name parts to match, even when
    stored under the "persons" group — otherwise every India headline matches them.

    For organizations: requires ALL significant name parts to match (stricter)."""
    headline_lower = headline.lower()
    matches = []

    for category, data in registry.items():
        if category.startswith("_") or not isinstance(data, dict):
            continue
        for group in ("persons", "organizations"):
            for entry in data.get(group, []):
                name = entry.get("name", "")
                handle = entry.get(platform, entry.get(f"{platform}_handle", ""))
                if not handle:
                    continue

                name_parts = name.lower().split()
                stopwords = {"the", "of", "in", "and", "for", "a", "an", "is", "at", "on", "to"}
                significant = [p for p in name_parts if p not in stopwords and len(p) > 2]
                if not significant:
                    continue

                if group == "persons":
                    # For persons: match if the last significant name part (surname) is
                    # found as a whole word in the headline. This handles "Modi", "Kohli",
                    # "Pichai" etc. Relevance scoring filters false positives downstream.
                    surname = significant[-1]
                    if len(significant) > 1 and surname in GEO_GENERIC_WORDS:
                        # Org-style name stored under persons ("Hockey India"): surname
                        # alone is not distinctive — require the full name to match.
                        if all(re.search(r'\b' + re.escape(w) + r'\b', headline_lower) for w in significant):
                            matches.append({
                                "name": name,
                                "handle": handle.lower(),
                                "category": category,
                                "platform": platform,
                                "group": group,
                            })
                    elif len(surname) >= 4 and re.search(r'\b' + re.escape(surname) + r'\b', headline_lower):
                        matches.append({
                            "name": name,
                            "handle": handle.lower(),
                            "category": category,
                            "platform": platform,
                            "group": group,
                        })
                    elif all(re.search(r'\b' + re.escape(w) + r'\b', headline_lower) for w in significant):
                        matches.append({
                            "name": name,
                            "handle": handle.lower(),
                            "category": category,
                            "platform": platform,
                            "group": group,
                        })
                else:
                    # Organizations: all parts must match (stricter to avoid false hits)
                    if all(re.search(r'\b' + re.escape(w) + r'\b', headline_lower) for w in significant):
                        matches.append({
                            "name": name,
                            "handle": handle.lower(),
                            "category": category,
                            "platform": platform,
                            "group": group,
                        })

    return matches


def _article_lead_text(article, limit=2500):
    """Plain text of the article's takeaways + lede: the first `limit`
    chars of the body with HTML stripped. The body's opening carries
    the key-takeaways block and the lede paragraph, which name the
    governing bodies / organizations the headline often omits."""
    body = article.get("body") or ""
    text = re.sub(r"<[^>]+>", " ", body[:limit])
    return re.sub(r"\s+", " ", text).strip()


def match_handles_for_article(article, registry, platform):
    """Headline-first registry handle matching with a body-scan
    fallback (2026-12-28 embed audit, fix #2).

    Returns (matches, source) with source in {"headline", "body",
    "none"}. The fallback fires ONLY when headline matching returns
    zero matches — articles whose headline already matches behave
    exactly as before. It retries match_handles() against headline +
    takeaways/lead text, which catches governing-body stories whose
    headlines name only people: the Pranav chess headline never says
    "FIDE" or "chess", so FIDE's accounts were never checked (53% of
    all embed rejections in the audit were "no registry handle
    match"). All downstream topical gates are unchanged."""
    headline = article.get("headline") or ""
    matches = match_handles(headline, registry, platform)
    if matches:
        return matches, "headline"
    lead = _article_lead_text(article)
    if lead:
        matches = match_handles(headline + "\n" + lead, registry, platform)
        if matches:
            return matches, "body"
    return [], "none"


# ─── Embed rejection ledger (2026-12-16) ──────────────────────────────────────
# Structured per-article rejection reasons, appended as JSONL. Until now
# every gate's verdict existed only as stdout lines in run logs, so
# embed yield could not be analyzed per gate over time — the Dec 16
# enrichment audit had to parse 45 run logs by hand to learn that the
# Step 0.5 pass added 0 embeds in 45/45 runs. One row per article per
# platform outcome: {ts, article_id, slug, category, platform, gate,
# reason, detail}. Best-effort: a ledger failure never breaks
# enrichment, and recording never changes any gate's decision.
EMBED_REJECTION_LEDGER = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".state",
    "embed-rejections.jsonl")


def record_embed_rejection(article, platform, gate, reason, detail=None):
    """Append one rejection row to the embed ledger. Never raises."""
    try:
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "article_id": article.get("id"),
            "slug": article.get("slug"),
            "category": article.get("category"),
            "platform": platform,
            "gate": gate,
            "reason": reason,
        }
        if detail:
            row["detail"] = detail
        os.makedirs(os.path.dirname(EMBED_REJECTION_LEDGER), exist_ok=True)
        with open(EMBED_REJECTION_LEDGER, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


# ─── X enrichment ─────────────────────────────────────────────────────────────

def score_tweet_relevance(tweet_text, headline, body_500):
    """Score how relevant a tweet is to an article (0-10)."""
    headline_words = set(
        w.lower() for w in re.findall(r'[a-zA-Z]{4,}', headline)
    ) - {"that", "this", "with", "from", "have", "been", "will", "just", "says",
         "about", "their", "after", "what", "when", "more", "than", "also"}

    tweet_lower = tweet_text.lower()
    matches = sum(1 for w in headline_words if w in tweet_lower)

    if any(w in tweet_lower for w in headline_words if len(w) > 5):
        matches += 2

    return min(matches, 10)


def source_authority(tweet):
    """Score source authority: 0=low, 1=mid, 2=credible, 3=official."""
    followers = tweet.get("followers", 0) or 0
    verified = tweet.get("verified", False)
    handle = (tweet.get("handle", "") or "").lower()

    OFFICIAL_HANDLES = {
        "ndtv", "httweets", "timesofindia", "indiatoday", "ani",
        "reuters", "ap", "bbcnews", "cnn", "nytimes", "washingtonpost",
        "cnbc", "bloomberg", "forbes", "wsj", "bcci", "icc",
        "techcrunch", "wired", "theverge",
    }

    if handle in OFFICIAL_HANDLES:
        return 3
    if verified and followers >= 100_000:
        return 3
    if verified and followers >= 10_000:
        return 2
    if followers >= 50_000:
        return 2
    if (verified and followers >= 5_000) or followers >= 25_000:
        return 1
    return 0


def build_topic_query(headline):
    """Extract 3-5 distinctive keywords from headline for topic search."""
    stopwords = {"the","a","an","in","on","at","to","for","of","and","or","is","are",
                 "was","were","has","had","have","been","be","will","can","may","with",
                 "its","it","by","from","that","this","says","said","after","over",
                 "new","set","how","why","what","who","but","not","all","into","up"}
    words = re.findall(r'[A-Za-z]{3,}', headline)
    keywords = [w for w in words if w.lower() not in stopwords]
    return " ".join(keywords[:5])


def live_search_x(query, max_results=10, hours=48):
    """Live search TwitterAPI.io (for topic-based search, not cached)."""
    if not TWITTERAPI_IO_KEY:
        return []
    try:
        result = subprocess.run(
            ["curl", "-sS",
             f"{TWITTERAPI_IO_BASE}/twitter/tweet/advanced_search",
             "-H", f"X-API-Key: {TWITTERAPI_IO_KEY}",
             "-G",
             "--data-urlencode", f"query={query}",
             "-d", "queryType=Latest"],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode != 0:
            return []
        data = json.loads(result.stdout)
    except Exception:
        return []

    raw_tweets = data.get("tweets", [])
    if not raw_tweets:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    results = []
    for t in raw_tweets[:max_results]:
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
        handle_actual = author.get("userName", "")

        results.append({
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

    # Filter self-citations
    results = [t for t in results if (t.get("handle", "") or "").lower() != "thevideshi"]
    return results


def verify_tweet(tweet_id):
    """Verify tweet renders via react-tweet API."""
    try:
        result = subprocess.run(
            ["bash", VERIFY_SCRIPT, str(tweet_id)],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0 and result.stdout.strip().startswith("VALID")
    except Exception:
        return False


def verify_tweet_details(tweet_id):
    """Verify a tweet exists and return (text, handle) from verify-tweet.sh.

    Output format: VALID|@handle|photos=N|videos=N|<tweet text, ~100 chars>.
    Returns (None, None) when the tweet cannot be verified.
    """
    try:
        result = subprocess.run(
            ["bash", VERIFY_SCRIPT, str(tweet_id)],
            capture_output=True, text=True, timeout=20,
        )
        out = result.stdout.strip()
        if result.returncode != 0 or not out.startswith("VALID"):
            return None, None
        parts = out.split("|", 4)
        handle = parts[1].lstrip("@") if len(parts) > 1 else ""
        text = parts[4] if len(parts) > 4 else ""
        return text, handle
    except Exception:
        return None, None


# ─── X embed freshness (X-EMBED-RULES.md rule 4 / SOCIAL-EMBED-RULES.md rule 6) ──
# "Recent posts only — within the last 7 days for news, 30 days for features."
# The rules name food / travel / lifestyle as the feature desks; every other
# embed-eligible category is news-paced and uses the 7-day window.
NEWS_EMBED_MAX_AGE_DAYS = 7
FEATURE_EMBED_MAX_AGE_DAYS = 30
FEATURE_CATEGORIES = {"travel", "food", "lifestyle-health"}

_TWITTER_EPOCH_MS = 1288834974657  # 2010-11-04T01:42:54.657Z


def embed_max_age_days(category):
    """Freshness window (days) the embed rules allow for an article category."""
    if (category or "").lower() in FEATURE_CATEGORIES:
        return FEATURE_EMBED_MAX_AGE_DAYS
    return NEWS_EMBED_MAX_AGE_DAYS


def tweet_created_at(tweet):
    """Best-effort creation datetime for a tweet dict.

    Uses the cached/API created_at when parseable; otherwise derives the
    timestamp from the snowflake ID (valid for any real tweet ID, including
    one recovered from the tweet URL). Returns an aware datetime, or None
    when no date can be established.
    """
    tweet = tweet or {}
    created_str = str(tweet.get("created_at") or "").strip()
    if created_str:
        try:
            return datetime.strptime(created_str, "%a %b %d %H:%M:%S %z %Y")
        except (ValueError, TypeError):
            pass
        try:
            dt = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except (ValueError, TypeError):
            pass
    tid = str(tweet.get("id") or "")
    if not tid.isdigit():
        m = re.search(r'status/(\d+)', str(tweet.get("url") or ""))
        tid = m.group(1) if m else ""
    if tid.isdigit():
        ts_ms = (int(tid) >> 22) + _TWITTER_EPOCH_MS
        return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    return None


def tweet_is_fresh(tweet, category=None, now=None):
    """True only if the tweet's age is provably within the rules window.

    Undatable tweets fail closed — the embed rules prefer no embed over an
    unverifiable one.
    """
    created = tweet_created_at(tweet)
    if created is None:
        return False
    now = now or datetime.now(timezone.utc)
    return (now - created) <= timedelta(days=embed_max_age_days(category))


def find_best_tweet(tweets, headline, body_500, min_score=5, category=None,
                    diag=None):
    """Score tweets and return the best one above min_score, or None.

    `diag` (optional dict) is diagnostics ONLY — it never influences
    scoring or gating. When supplied it is filled with per-gate counts
    (candidates / stale / low_topic) so callers can record WHY a pool
    produced no embed in the rejection ledger (2026-12-16)."""
    best_tweet = None
    best_score = 0
    if diag is not None:
        diag["candidates"] = diag.get("candidates", 0) + len(tweets)

    for tweet in tweets:
        # Freshness gate (X-EMBED-RULES.md rule 4 / SOCIAL-EMBED-RULES.md
        # rule 6): news embeds must be ≤7 days old, features ≤30 days. The
        # cache path historically never checked the tweet's date, so weeks-old
        # posts from matched handles shipped as embeds.
        if not tweet_is_fresh(tweet, category):
            if diag is not None:
                diag["stale"] = diag.get("stale", 0) + 1
            continue
        topic_score = score_tweet_relevance(tweet["text"], headline, body_500)
        # Require minimum topic relevance of 5 before considering authority/photo bonuses.
        # Scoring: entity name match (~1) + long-word bonus (+2) = ~3-4 baseline.
        # Entity name + one coincidental verb (e.g. "build") = 4, NOT enough.
        # A genuinely on-topic tweet has 3+ real keyword overlaps → score 5+.
        # This prevents high-authority accounts (NVIDIA, Google) from embedding
        # any random tweet just because they're verified with many followers.
        if topic_score < 5:
            if diag is not None:
                diag["low_topic"] = diag.get("low_topic", 0) + 1
            continue
        score = topic_score
        if tweet.get("photo_count", 0) > 0:
            score += 3
        authority = source_authority(tweet)
        score += authority
        if score < min_score:
            continue
        if score > best_score:
            best_score = score
            best_tweet = tweet

    return best_tweet, best_score


def enrich_x_from_cache(article, cache, registry, diag=None):
    """Try handle-based X enrichment from cache. Returns (tweet, source_info) or (None, None).

    `diag` (optional) collects rejection diagnostics for the embed
    ledger — see find_best_tweet. It never affects gating."""
    headline = article["headline"]
    body_500 = (article.get("body") or "")[:500]

    x_matches, match_source = match_handles_for_article(
        article, registry, "x")
    if diag is not None:
        diag["match_source"] = match_source
    if not x_matches:
        if diag is not None:
            diag["cache"] = "no registry handle match"
        return None, None
    if match_source == "body":
        print(f"     X cache: handles matched via body-scan fallback "
              f"({', '.join('@' + m['handle'] for m in x_matches[:3])})")

    x_cache = cache.get("x", {})
    saw_posts = False

    for m in x_matches[:3]:
        handle = m["handle"]
        cached = x_cache.get(handle)
        if not cached or not cached.get("posts"):
            continue
        saw_posts = True

        tweets = cached["posts"]
        best, score = find_best_tweet(tweets, headline, body_500, min_score=5,
                                      category=article.get("category"),
                                      diag=diag)
        if best:
            return best, {"source": "cache", "handle": handle, "name": m["name"], "score": score}

    if diag is not None:
        diag["cache"] = ("candidates rejected by freshness/relevance gates"
                         if saw_posts else
                         "matched handles have no cached posts")
    return None, None



def _fetch_handle_tweets_live(handle, max_results=10):
    """Fetch recent tweets from a specific handle via cheap /user/last_tweets endpoint (~15 credits).
    Returns list of tweet dicts compatible with find_best_tweet()."""
    if not TWITTERAPI_IO_KEY:
        return []
    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", "15",
             f"{TWITTERAPI_IO_BASE}/twitter/user/last_tweets",
             "-H", f"X-API-Key: {TWITTERAPI_IO_KEY}",
             "-G",
             "--data-urlencode", f"userName={handle}"],
            capture_output=True, text=True, timeout=20,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return []
        data = json.loads(result.stdout)
    except Exception:
        return []

    raw_tweets = data.get("data", {}).get("tweets", []) or data.get("tweets", [])
    if not raw_tweets:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
    results = []
    for t in raw_tweets[:max_results]:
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

        results.append({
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

    return results


def enrich_x_from_handle_live(article, registry, diag=None):
    """Try per-handle X enrichment via cheap live API (~15 credits per handle).
    Called when cache misses but article has matched handles.
    Returns (tweet, source_info) or (None, None).

    `diag` (optional) collects rejection diagnostics for the embed
    ledger. It never affects gating."""
    headline = article["headline"]
    body_500 = (article.get("body") or "")[:500]

    x_matches = match_handles(headline, registry, "x")
    if not x_matches:
        if diag is not None:
            diag["live"] = "no registry handle match"
        return None, None

    saw_tweets = False
    for m in x_matches[:3]:
        handle = m["handle"]
        tweets = _fetch_handle_tweets_live(handle, max_results=10)
        if not tweets:
            continue
        saw_tweets = True

        best, score = find_best_tweet(tweets, headline, body_500, min_score=5,
                                      category=article.get("category"),
                                      diag=diag)
        if best:
            return best, {"source": "handle_live", "handle": handle, "name": m["name"], "score": score}

    if diag is not None:
        diag["live"] = ("candidates rejected by freshness/relevance gates"
                        if saw_tweets else
                        "live lookup returned no tweets for matched handles")
    return None, None


def enrich_x_from_official_allowlist(article, cache, registry, diag=None):
    """Try X enrichment via official-video allowlist handles (2026-12-16).

    Discovery widening ONLY. official_video_pass.official_x_candidates()
    was built and unit-tested on 2026-10-22 for exactly this purpose
    (see the allowlist's _x_handle_rule and the OVP module docstring),
    but it was never wired into this flow — only the OVP module's own
    dry-run CLI consumed it, for reporting. When an article maps to an
    allowlist rights holder that carries an official X handle, that
    handle becomes an additional candidate here, checked with the SAME
    machinery and gates as registry handles: embed cache first, then
    the per-handle live lookup, find_best_tweet (freshness fail-closed,
    topic relevance >= 5 before any bonus), and verify_tweet in main().
    No gate is added, removed, or loosened.

    Returns (tweet, source_info) or (None, None). `diag` (optional)
    collects rejection diagnostics for the embed ledger."""
    headline = article["headline"]
    body_500 = (article.get("body") or "")[:500]

    try:
        import official_video_pass as ovp
        channels = ovp.load_official_channels()
        registry_handles = [m["handle"] for m in
                            match_handles(headline, registry, "x")]
        candidates = ovp.official_x_candidates(
            article, channels, registry_handles=registry_handles)
    except Exception as e:
        if diag is not None:
            diag["official"] = f"candidate lookup error: {e}"
        return None, None

    if not candidates:
        if diag is not None:
            diag["official"] = ("no official-allowlist X candidate "
                                "(no allowlist channel mapped, or the "
                                "mapped channel carries no x_handle)")
        return None, None

    x_cache = cache.get("x", {})
    saw_tweets = False
    for cand in candidates[:3]:
        handle = (cand.get("handle") or "").lower()
        if not handle:
            continue
        tweets = []
        source = None
        cached = x_cache.get(handle)
        if cached and cached.get("posts"):
            tweets = cached["posts"]
            source = "official_allowlist_cache"
        else:
            tweets = _fetch_handle_tweets_live(handle, max_results=10)
            source = "official_allowlist_live"
        if not tweets:
            continue
        saw_tweets = True

        best, score = find_best_tweet(tweets, headline, body_500, min_score=5,
                                      category=article.get("category"),
                                      diag=diag)
        if best:
            return best, {"source": source, "handle": handle,
                          "name": cand.get("name") or handle,
                          "score": score}

    if diag is not None:
        diag["official"] = ("candidates rejected by freshness/relevance "
                            "gates" if saw_tweets else
                            "no tweets found for allowlist candidate "
                            "handles (cache empty, live returned none)")
    return None, None


def enrich_x_from_search(article):
    """Try topic-search X enrichment (live API call). Returns (tweet, source_info) or (None, None)."""
    headline = article["headline"]
    body_500 = (article.get("body") or "")[:500]

    topic_q = build_topic_query(headline)
    if not topic_q:
        return None, None

    tweets = live_search_x(topic_q, max_results=10, hours=48)
    if not tweets:
        return None, None

    # Sort by authority then views
    tweets.sort(key=lambda t: (source_authority(t), t.get("views", 0) or 0), reverse=True)

    # Filter low-authority
    tweets = [t for t in tweets if source_authority(t) >= 1]

    best, score = find_best_tweet(tweets, headline, body_500, min_score=5,
                                  category=article.get("category"))
    if best:
        return best, {"source": "search", "handle": best.get("handle", "?"), "score": score}

    return None, None


# ─── IG enrichment from cache ────────────────────────────────────────────────

def _ig_shortcode_from_url(url):
    m = re.search(r"instagram\.com/(?:p|reel|tv)/([^/?#]+)", url or "")
    return m.group(1) if m else ""


def _is_ig_rate_limit_text(text):
    low = (text or "").lower()
    return "429" in low or "too many requests" in low or "rate limit" in low


def _normalize_ig_post(item, requested_handle):
    """Normalize one connector post and reject anything not provably owned
    by the requested public handle. Returns the cache post shape or None."""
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


def fetch_ig_posts_live(handles, results_limit=12):
    """Live-fetch recent public posts via the Instagram connector.

    The connector has no batch endpoint, so handles are read one at a time
    and the caller caps how many may be refreshed in a run. A 429 is a hard
    stop for every remaining Instagram call in the process, per Meta's
    connector policy. Returns {handle: [normalized posts]} for handles that
    were actually queried (including a successful empty result).
    """
    global IG_RATE_LIMITED
    by_handle = {}
    if not handles or IG_RATE_LIMITED:
        return by_handle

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
            print(f"     ⚠ Instagram connector call failed for @{handle}: {e}")
            continue

        # Rate-limit detection is STRUCTURAL, never a substring scan of the
        # payload: post IDs and counts are long digit strings that can
        # legitimately contain "429" (a payload scan false-positived on the
        # first live dry run, 2026-10-24). Trust the parsed provider_error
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
                print("     ⚠ Instagram rate limit (429) — stopping all IG lookups this run")
                break
            print(f"     ⚠ Instagram connector returned non-JSON for @{handle}")
            continue

        provider_error = data.get("provider_error") or data.get("error")
        if provider_error:
            err_text = json.dumps(provider_error)
            if _is_ig_rate_limit_text(err_text):
                IG_RATE_LIMITED = True
                print(f"     ⚠ Instagram rate limit (429) — stopping all IG lookups this run: {err_text[:160]}")
                break
            print(f"     ⚠ Instagram connector error for @{handle}: {err_text[:160]}")
            continue
        if result.returncode != 0:
            print(f"     ⚠ Instagram connector exited {result.returncode} for @{handle}")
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
            # callers never overwrite its cache entry with an empty list.
            print(f"     ⚠ IG shape guard: @{handle} returned {len(raw_posts)} rows, "
                  f"0 normalized — keeping existing cache entry")
            continue
        by_handle[handle] = posts
    return by_handle


def _ig_cache_entry_fresh(entry, ttl_hours=IG_CACHE_TTL_HOURS):
    if not isinstance(entry, dict) or not entry.get("posts"):
        return False
    fetched_at = entry.get("fetched_at")
    if not fetched_at:
        return False
    try:
        fetched = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return False
    return (datetime.now(timezone.utc) - fetched).total_seconds() < ttl_hours * 3600


def prefetch_ig_for_articles(articles, registry, cache=None, persist=False):
    """Collect matched IG handles, reuse fresh cache entries, and refresh
    only stale/missing handles through the connector.

    Live refreshes are capped per run; fresh cache hits do not consume the
    cap. Returns newly fetched entries in the cache shape. Existing cache
    entries remain available to enrich_ig_from_cache() either way.
    """
    ordered_handles = []
    fallback_handles = []
    seen = set()
    for article in articles:
        headline = article.get("headline", "")
        body = article.get("body", "")
        if has_embed(body, "instagram"):
            continue  # already has an IG embed
        matches, match_source = match_handles_for_article(
            article, registry, "instagram")
        for m in matches[:3]:
            handle = m["handle"].lower().lstrip("@")
            if handle not in seen:
                seen.add(handle)
                ordered_handles.append(handle)
                if match_source == "body":
                    fallback_handles.append(handle)

    if not ordered_handles:
        return {}
    if fallback_handles:
        print(f"  IG pre-fetch: {len(fallback_handles)} handle(s) matched "
              f"via body-scan fallback "
              f"({', '.join(fallback_handles[:5])})")

    cache_ig = (cache or {}).get("ig", {}) if isinstance(cache, dict) else {}
    stale_handles = [h for h in ordered_handles
                     if not _ig_cache_entry_fresh(cache_ig.get(h))]
    live_handles = stale_handles[:IG_MAX_LIVE_HANDLES_PER_RUN]
    capped = stale_handles[len(live_handles):]

    print(f"\n  IG pre-fetch: {len(ordered_handles)} matched handles; "
          f"{len(ordered_handles) - len(stale_handles)} fresh in cache, "
          f"{len(live_handles)} via Instagram connector"
          f" ({', '.join(live_handles[:5])}{'...' if len(live_handles) > 5 else ''})")
    if capped:
        print(f"  IG pre-fetch: per-run cap reached; {len(capped)} stale handles deferred")

    if not live_handles:
        print("")
        return {}

    results = fetch_ig_posts_live(live_handles, results_limit=12)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    ig_live = {}
    total = 0
    for h, posts in results.items():
        if not posts and isinstance(cache, dict):
            # Empty-overwrite guard: never replace a cache entry that
            # still holds posts with a new empty entry.
            existing_entry = (cache.get("ig", {}) or {}).get(h)
            if isinstance(existing_entry, dict) and existing_entry.get("posts"):
                print(f"     ⚠ IG shape guard: @{h} live fetch returned 0 posts — "
                      f"keeping existing cache entry")
                continue
        entry = {"posts": posts, "fetched_at": now_iso}
        ig_live[h] = entry
        total += len(posts)
        if isinstance(cache, dict):
            cache.setdefault("ig", {})[h] = entry
    if persist and ig_live:
        save_cache(cache)
    print(f"  IG pre-fetch: {total} posts from {len([h for h in ig_live if ig_live[h]['posts']])} handles\n")
    return ig_live


def enrich_ig_from_cache(article, cache, registry, live_ig=None):
    """Try handle-based IG enrichment from cache or live fetch.

    Returns (embed_url, evidence) or (None, None). A post is eligible only
    when its owner matches the registry handle and its caption materially
    matches the article headline. The personality's unrelated latest post
    is never used as a fallback: an embed is evidence for this story, not
    decoration.
    """
    headline = article["headline"]
    ig_matches, match_source = match_handles_for_article(
        article, registry, "instagram")
    if not ig_matches:
        return None, None
    if match_source == "body":
        print(f"     IG: handles matched via body-scan fallback "
              f"({', '.join('@' + m['handle'] for m in ig_matches[:3])})")

    # Merge cache and live data — live takes precedence
    ig_cache = cache.get("ig", {})
    if live_ig:
        merged = {**ig_cache, **live_ig}
    else:
        merged = ig_cache

    # Build topic keywords from headline — the shared set the
    # derivation path uses (see _IG_TOPIC_STOPWORDS below; it is
    # resolved at call time). One set, both paths, so a generic-word
    # fix lands everywhere at once.
    stopwords = _IG_TOPIC_STOPWORDS

    for m in ig_matches[:3]:
        handle = m["handle"].lower().lstrip("@")
        cached = merged.get(handle)
        if not cached or not cached.get("posts"):
            continue

        # Exclude entity name words and stopwords from keywords
        name_words = {w.lower().strip(".,!?:;-'\"") for w in m["name"].split()}
        exclude = stopwords | name_words
        topic_kw = [
            w for w in headline.split()
            if len(w) > 2 and w.lower().strip(".,!?:;-'\"") not in exclude
        ]

        posts = cached["posts"]

        # Caption relevance is mandatory. Match whole words so a topic term
        # cannot fire merely because it is a substring of another word.
        keywords = []
        seen_kw = set()
        for w in topic_kw:
            kw = w.lower().strip(".,!?:;-\"'“”‘’")
            if (len(kw) > 2 and kw not in seen_kw
                    and any(c.isalpha() for c in kw)):
                seen_kw.add(kw)
                keywords.append(kw)

        scored = []
        for post in posts:
            owner = (post.get("ownerUsername") or "").lower().lstrip("@")
            if owner and owner != handle:
                continue
            caption = (post.get("caption", "") or "").lower()
            if not caption:
                continue
            matched = [kw for kw in keywords
                       if re.search(r"\b" + re.escape(kw) + r"\b", caption)]
            hits = len(matched)
            if _ig_hits_qualify(matched, keywords):
                foreign = _ig_caption_foreign_subjects(
                    post.get("caption", ""), article)
                if foreign:
                    print(f"     IG cache: @{handle} post vetoed — "
                          f"caption subject not in article: "
                          f"{', '.join(foreign)}")
                    continue
                url = post.get("url") or ""
                sc = post.get("shortCode") or _ig_shortcode_from_url(url)
                url_sc = _ig_shortcode_from_url(url)
                if not sc or (url_sc and url_sc != sc):
                    continue
                if not url:
                    url = f"https://www.instagram.com/p/{sc}/"
                scored.append((hits, post.get("timestamp", ""), url, post, matched))

        if scored:
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            hits, _ts, url, post, matched = scored[0]
            return url, {
                "handle": handle,
                "name": m["name"],
                "match_source": match_source,
                "score": min(10, 5 + hits),
                "matched_keywords": matched,
                "caption": post.get("caption", ""),
                "timestamp": post.get("timestamp", ""),
                "post_id": post.get("post_id", ""),
            }

    return None, None


# ─── Threads enrichment (2026-12-28) ──────────────────────────────────────
# Threads discovery mirrors the IG cache path: registry handles matched
# headline-first with the body-scan fallback (match_handles_for_article),
# posts served from the embed cache (refresh-embed-cache.py's Threads
# lane, fed by threads-cli profile reads), and the same topical gate —
# a handle's unrelated latest post is never used as a fallback. The one
# gate Threads states explicitly that the IG cache path leaves to cache
# recency is freshness: a Threads post must sit inside the shared embed
# rules window (embed_max_age_days — 7 days news / 30 days features),
# the same window the X path enforces via tweet_is_fresh. Undatable
# posts fail closed.

def _threads_post_fresh(post, category=None, now=None):
    """True only if the Threads post's age is provably within the
    embed rules window. Threads media IDs are FBIDs, not snowflakes,
    so there is no ID-derived fallback date — an unparseable
    created_at means not fresh."""
    created_raw = str((post or {}).get("created_at") or "").strip()
    if not created_raw:
        return False
    try:
        created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return False
    now = now or datetime.now(timezone.utc)
    return (now - created) <= timedelta(days=embed_max_age_days(category))


def enrich_threads_from_cache(article, cache, registry):
    """Try handle-based Threads enrichment from the embed cache.

    Returns (embed_url, evidence) or (None, None) — the same contract
    as enrich_ig_from_cache. The winning post's canonical threads.com
    URL is inserted as a bare URL line in the body, where the frontend
    renderer turns it into a real Threads embed."""
    headline = article["headline"]
    th_matches, match_source = match_handles_for_article(
        article, registry, "threads")
    if not th_matches:
        return None, None
    if match_source == "body":
        print(f"     Threads: handles matched via body-scan fallback "
              f"({', '.join('@' + m['handle'] for m in th_matches[:3])})")

    threads_cache = cache.get("threads", {})
    stopwords = _IG_TOPIC_STOPWORDS

    for m in th_matches[:3]:
        handle = m["handle"].lower().lstrip("@")
        cached = threads_cache.get(handle)
        if not cached or not cached.get("posts"):
            continue

        name_words = {w.lower().strip(".,!?:;-'\"") for w in m["name"].split()}
        exclude = stopwords | name_words
        topic_kw = [
            w for w in headline.split()
            if len(w) > 2 and w.lower().strip(".,!?:;-'\"") not in exclude
        ]

        posts = cached["posts"]

        keywords = []
        seen_kw = set()
        for w in topic_kw:
            kw = w.lower().strip(".,!?:;-\"'“”‘’")
            if (len(kw) > 2 and kw not in seen_kw
                    and any(c.isalpha() for c in kw)):
                seen_kw.add(kw)
                keywords.append(kw)

        scored = []
        for post in posts:
            owner = (post.get("ownerUsername") or "").lower().lstrip("@")
            if owner and owner != handle:
                continue
            if not _threads_post_fresh(post, article.get("category")):
                continue
            caption = (post.get("text", "") or "").lower()
            if not caption:
                continue
            matched = [kw for kw in keywords
                       if re.search(r"\b" + re.escape(kw) + r"\b", caption)]
            hits = len(matched)
            if hits >= 2 or (hits >= 1 and len(keywords) <= 2):
                foreign = _ig_caption_foreign_subjects(
                    post.get("text", ""), article)
                if foreign:
                    print(f"     Threads cache: @{handle} post vetoed — "
                          f"caption subject not in article: "
                          f"{', '.join(foreign)}")
                    continue
                url = post.get("url") or ""
                if not url:
                    continue
                scored.append((hits, post.get("created_at", ""), url,
                               post, matched))

        if scored:
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            hits, _ts, url, post, matched = scored[0]
            return url, {
                "handle": handle,
                "name": m["name"],
                "match_source": match_source,
                "score": min(10, 5 + hits),
                "matched_keywords": matched,
                "caption": post.get("text", ""),
                "timestamp": post.get("created_at", ""),
                "post_id": post.get("id", ""),
            }

    return None, None


# ─── IG handle derivation (2026-11-11) ─────────────────────────────────────
# When registry-based IG enrichment finds nothing — the Tyra Banks case:
# the article's subject is not in the social registry, so match_handles
# never fires even when the subject's own Instagram post IS the story —
# derive the subject's handle from the article itself, verify it via the
# connector, and look for their own topical post.
#
# Authorship route: the connector's posts response currently returns
# bare URLs only (no username/caption — see the shape guard above), so
# a post's author and caption are proven from its public embed page
# (instagram.com/p/<shortcode>/embed/captioned/ via curl with an iPhone
# UA — the same route celeb_social_watch.py uses). The embed page has
# no timestamp; recency is bounded by only checking the top-ranked
# URLs from the posts call.

IG_EMBED_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
               "AppleWebKit/605.1.15 (KHTML, like Gecko) "
               "Version/17.0 Mobile/15E148 Safari/604.1")
try:
    IG_MAX_DERIVED_PER_RUN = max(
        0, int(os.environ.get("VIDESHI_IG_MAX_DERIVED_PER_RUN", "5")))
except ValueError:
    IG_MAX_DERIVED_PER_RUN = 5
_IG_DERIVED_ATTEMPTS = 0

# The stopword set for IG headline keywords, shared by
# enrich_ig_from_cache and the derivation path (_ig_headline_keywords).
# Beyond function words it carries GENERIC headline words that carry
# no topical specificity — "more", "first", "they", "hours", "time"…
# (2026-11-13: a fresh-cache audit caught the gate passing on pairs
# of these alone — an Air India Osaka-route post matched the Air
# India LOSSES story on "more"+"plan", a UK Home Office crime post
# matched the Dal Lake post-office story on "post"+"hours", a
# Diwali-party reel matched a gold-savings explainer on
# "they"+"diwali". Two generic coincidences are not evidence.)
_IG_TOPIC_STOPWORDS = {
    "the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or",
    "is", "are", "was", "were", "has", "had", "have", "been", "be",
    "will", "can", "may", "with", "by", "from", "as", "its", "it",
    "his", "her", "their", "new", "says", "said", "after", "over",
    "how", "why", "what", "who", "than", "amid", "that", "this",
    "they", "them", "then", "more", "most", "first", "one", "two",
    "three", "get", "gets", "got", "make", "makes", "made", "take",
    "takes", "took", "back", "now", "just", "also", "still", "even",
    "every", "many", "much", "hours", "hour", "years", "year",
    "days", "day", "week", "weeks", "time", "times", "per", "via",
    "out", "off", "into", "about", "against", "between", "during",
    "before", "when", "while", "being", "other",
}

# instagram.com/<segment> values that are site paths, not handles.
_IG_NON_HANDLE_SEGMENTS = {
    "p", "reel", "reels", "tv", "stories", "explore", "accounts",
    "direct", "about", "developer", "legal", "privacy", "terms",
}

_HEADLINE_LEAD_FILLERS = {
    "The", "A", "An", "In", "On", "At", "For", "To", "As", "By",
    "With", "From", "After", "Before", "Over", "Under", "Amid",
}


def _normalize_name_key(text):
    """Case/punct/space-insensitive name key: 'T Y R A • B A N K S' and
    'Tyra Banks' both reduce to 'tyrabanks'."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _ig_cli_json(subcommand, extra_args, timeout=90):
    """Run one instagram-cli command and return its parsed JSON dict,
    or None on any failure. 429 handling is structural and identical
    to fetch_ig_posts_live: a rate limit sets IG_RATE_LIMITED and
    stops every further IG call in the run."""
    global IG_RATE_LIMITED
    if IG_RATE_LIMITED:
        return None
    cmd = [INSTAGRAM_CLI, subcommand,
           "--account-id", INSTAGRAM_ACCOUNT_ID] + list(extra_args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout)
    except Exception as e:
        print(f"     ⚠ Instagram connector call failed ({subcommand}): {e}")
        return None

    # Rate-limit detection is STRUCTURAL, never a substring scan of
    # the payload (see fetch_ig_posts_live for why).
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
            print("     ⚠ Instagram rate limit (429) — stopping all IG lookups this run")
        else:
            print(f"     ⚠ Instagram connector returned non-JSON ({subcommand})")
        return None

    provider_error = data.get("provider_error") or data.get("error")
    if provider_error:
        err_text = json.dumps(provider_error)
        if _is_ig_rate_limit_text(err_text):
            IG_RATE_LIMITED = True
            print(f"     ⚠ Instagram rate limit (429) — stopping all IG lookups this run: {err_text[:160]}")
        else:
            print(f"     ⚠ Instagram connector error ({subcommand}): {err_text[:160]}")
        return None
    if result.returncode != 0:
        print(f"     ⚠ Instagram connector exited {result.returncode} ({subcommand})")
        return None
    return data


def _article_sources_text(article):
    """Flatten an article's sources (list of dicts/strings, when the
    caller supplied them) into searchable text."""
    parts = []
    sources = article.get("sources") or []
    if isinstance(sources, str):
        parts.append(sources)
    elif isinstance(sources, list):
        for s in sources:
            if isinstance(s, str):
                parts.append(s)
            elif isinstance(s, dict):
                parts.append(" ".join(str(s.get(k) or "")
                                      for k in ("url", "name", "title")))
    return "\n".join(parts)


def extract_ig_handle_hints(article):
    """Handles literally present in the article body or its sources:
    instagram.com/<handle> profile URLs and @handles appearing in
    Instagram-mentioning sentences. Returns lowercase handles in
    first-seen order."""
    text = "\n".join([article.get("body") or "",
                      _article_sources_text(article)])
    found = []
    seen = set()

    def _add(raw):
        h = (raw or "").lower().lstrip("@")
        if (h and h not in _IG_NON_HANDLE_SEGMENTS and h not in seen
                and re.fullmatch(r"[a-z0-9._]+", h)):
            seen.add(h)
            found.append(h)

    for m in re.finditer(r"instagram\.com/([A-Za-z0-9._]+)", text):
        _add(m.group(1))
    plain = re.sub(r"<[^>]+>", " ", text)
    for sentence in re.split(r"(?<=[.!?])\s+", plain):
        if "instagram" in sentence.lower():
            for m in re.finditer(r"@([A-Za-z0-9._]{2,30})\b", sentence):
                _add(m.group(1))
    return found


# Words that appear inside capitalized headline runs but are never
# part of a person's name — headline verbs and junk nouns observed
# burning derivation account-searches (2026-11-13 dry run: "House
# Arrest", "Captaincy Debut", "Picks Dharmapuri", "Indian
# Nationals Among…" each spawned searches and verified-profile
# checks for nonsense candidates before failing closed).
_HEADLINE_NON_NAME_WORDS = {
    "claims", "claim", "makes", "make", "says", "said", "wins",
    "win", "holds", "hold", "picks", "pick", "among", "arrest",
    "arrested", "arrests", "debut", "captaincy", "nationals",
    "announces", "announced", "unveils", "unveiled", "launches",
    "launched", "joins", "joined", "leaves", "left", "dies",
    "died", "dead", "grows", "grew", "wears", "wore", "stuns",
    "stunned", "takes", "take", "gets", "get", "goes", "went",
    "comes", "came", "beats", "beat", "faces", "faced", "signs",
    "signed", "opens", "opened", "extends", "extended", "cuts",
    "cut", "surges", "surged", "rallies", "rally", "seeks",
    "sought", "lands", "landed", "hits", "hit",
}


def extract_headline_names(headline):
    """Capitalized multi-word phrases (2+ consecutive capitalized
    words) from the headline, e.g. 'Tyra Banks', 'Maneesh Goyal'.
    Runs longer than two words also contribute their first-two and
    last-two word pairs, so a title-case verb stuck to a name does
    not sink the whole phrase.

    Two plausibility filters (2026-11-13): a run longer than three
    words is a sentence fragment, not a name, so only its pairs are
    offered; and any candidate containing a headline verb / junk
    noun (_HEADLINE_NON_NAME_WORDS) is dropped — the derivation
    downstream fails closed on junk anyway, but each junk candidate
    costs an account-search plus verified-profile checks."""
    names = []

    def _add(name):
        if name and name not in names and not any(
                w.lower() in _HEADLINE_NON_NAME_WORDS
                for w in name.split()):
            names.append(name)

    run = []

    def _flush():
        if len(run) >= 2:
            if len(run) <= 3:
                _add(" ".join(run))
            if len(run) > 2:
                _add(" ".join(run[:2]))
                _add(" ".join(run[-2:]))
        run.clear()

    for tok in (headline or "").split():
        word = tok.strip("“”\"'‘’.,!?:;()[]")
        word = re.sub(r"['’]s$", "", word)
        if word and word[0].isupper() and re.search(r"[A-Za-z]", word):
            if not run and word in _HEADLINE_LEAD_FILLERS:
                continue
            run.append(word)
        else:
            _flush()
    _flush()
    return names


def pick_account_search_candidates(users, name):
    """Order account-search results that plausibly ARE `name`: exact
    full_name matches first (normalized case/punct/space-insensitive),
    then username == name with spaces removed. Connector rank order
    is preserved within each tier. Returns [username, ...]."""
    target_key = _normalize_name_key(name)
    target_user = re.sub(r"\s+", "", (name or "").lower())
    exact, concat = [], []
    for u in users or []:
        if not isinstance(u, dict):
            continue
        uname = (u.get("username") or "").lower().lstrip("@")
        if not uname:
            continue
        full = u.get("full_name") or u.get("name") or ""
        if target_key and _normalize_name_key(full) == target_key:
            exact.append(uname)
        elif uname == target_user:
            concat.append(uname)
    out = []
    for uname in exact + concat:
        if uname not in out:
            out.append(uname)
    return out


def _fetch_ig_profile(handle):
    """Return the connector's profile dict for @handle when a profile
    comes back whose username matches the requested handle; None
    otherwise. No identity bar here — callers decide what evidence
    they require (badge, exact name match, corroborating posts)."""
    data = _ig_cli_json("user-profile", ["--username", handle])
    if not data:
        return None
    profiles = data.get("profiles") or []
    if not profiles or not isinstance(profiles[0], dict):
        print(f"     ⚠ IG derived: no profile returned for @{handle}")
        return None
    prof = profiles[0]
    uname = (prof.get("username") or "").lower().lstrip("@")
    if uname != handle:
        print(f"     ⚠ IG derived: profile username @{uname} != @{handle} — rejected")
        return None
    return prof


def _profile_is_badge_verified(prof):
    return prof.get("is_verified") is True or prof.get("verified") is True


def _profile_name_matches(prof, candidate_name):
    pname = prof.get("name") or prof.get("full_name") or ""
    return _normalize_name_key(pname) == _normalize_name_key(candidate_name)


def _verify_ig_profile(handle, candidate_name=None):
    """Return the profile dict when the handle exists, its profile
    username matches, it is verified, and — when the candidate came
    from a name — the profile name agrees with that name. Fail closed
    on any mismatch or error."""
    prof = _fetch_ig_profile(handle)
    if not prof:
        return None
    if not _profile_is_badge_verified(prof):
        print(f"     ⚠ IG derived: @{handle} is not verified — rejected")
        return None
    if candidate_name and not _profile_name_matches(prof, candidate_name):
        pname = prof.get("name") or prof.get("full_name") or ""
        print(f"     ⚠ IG derived: profile name {pname!r} != candidate "
              f"{candidate_name!r} — rejected")
        return None
    return prof


def fetch_ig_embed_page(shortcode):
    """Fetch a post's public embed page via curl (iPhone UA — the
    route celeb_social_watch.py uses). Returns HTML or ''."""
    url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"
    try:
        r = subprocess.run(
            ["curl", "-sSL", "-A", IG_EMBED_UA, "--max-time", "30", url],
            capture_output=True, text=True, timeout=45)
    except Exception as e:
        print(f"     ⚠ IG derived: embed page fetch failed for {shortcode}: {e}")
        return ""
    if r.returncode != 0:
        print(f"     ⚠ IG derived: curl exit {r.returncode} for embed {shortcode}")
        return ""
    return r.stdout or ""


def parse_ig_embed_page(page_html):
    """Extract (owner_handle, caption) from an embed/captioned page.
    Owner comes from the Username anchor (caption header as fallback);
    caption is the Caption block's text with tags stripped, entities
    unescaped and whitespace collapsed. Returns (None, '') when the
    page carries no provable owner."""
    if not page_html:
        return None, ""
    owner = None
    m = re.search(r'class="Username"\s+href="https://www\.instagram\.com/([^/"?]+)/',
                  page_html)
    if not m:
        m = re.search(r'class="CaptionUsername"\s+href="https://www\.instagram\.com/([^/"?]+)/',
                      page_html)
    if m:
        owner = m.group(1).lower()
    caption = ""
    cm = re.search(r'<div class="Caption">(.*?)(?:<div class="CaptionComments"'
                   r'|<div class="Footer"|</div>\s*</div>)',
                   page_html, re.S)
    if cm:
        frag = cm.group(1)
        frag = re.sub(r'<a class="CaptionUsername".*?</a>', " ", frag, flags=re.S)
        frag = re.sub(r"<br\s*/?>", "\n", frag)
        frag = re.sub(r"<[^>]+>", " ", frag)
        caption = re.sub(r"\s+", " ", html_mod.unescape(frag)).strip()
    return owner, caption


def _ig_headline_keywords(headline, name):
    """Headline topic keywords for the caption gate — identical rule
    to enrich_ig_from_cache: headline words minus stopwords minus the
    person's own name words, deduped, length > 2."""
    name_words = {w.lower().strip(".,!?:;-'\"") for w in (name or "").split()}
    exclude = _IG_TOPIC_STOPWORDS | name_words
    keywords = []
    seen_kw = set()
    for w in (headline or "").split():
        kw = w.lower().strip(".,!?:;-\"'“”‘’")
        if (len(kw) > 2 and kw not in exclude and kw not in seen_kw
                and any(c.isalpha() for c in kw)):
            seen_kw.add(kw)
            keywords.append(kw)
    return keywords


def _ig_caption_hits(caption, keywords):
    """Whole-word keyword matches of a caption, as in
    enrich_ig_from_cache."""
    low = (caption or "").lower()
    return [kw for kw in keywords
            if re.search(r"\b" + re.escape(kw) + r"\b", low)]


# Geographic/generic words that carry no topical specificity on
# their own — GEO_GENERIC_WORDS (the handle-matching set) plus
# directionals. Two of these coinciding is not evidence.
_IG_GENERIC_HIT_WORDS = GEO_GENERIC_WORDS | {
    "south", "north", "east", "west", "central",
}


def _ig_hits_qualify(matched, keywords):
    """The shared IG topical bar: >=2 whole-word caption hits (or
    >=1 when the headline yields <=2 keywords) AND at least one
    DISTINCTIVE hit — a matched keyword outside the
    geographic/generic set. The distinctive-hit clause is
    2026-12-31: a Jr NTR shopping-mall brand reel ("Only with South
    India Shopping Mall") scored 'south'+'india' against the
    Dhurandhar 2 / Ramayana box-office analysis and passed the
    numeric gate; generic coincidences are the exact failure class
    the Nov 2026 stopword gate was built against, one layer up."""
    hits = len(matched)
    if not (hits >= 2 or (hits >= 1 and len(keywords) <= 2)):
        return False
    return any(kw not in _IG_GENERIC_HIT_WORDS for kw in matched)


# ─── IG subject-announcement match (2026-12-31, entertainment) ─────
# The Amreen Bhui case: a debutant's own post announcing her role —
# caption "KING. Big screen debut 💣" on the King article — scores
# exactly ONE hit under the generic keyword gate (the film's name)
# and fails it, because the gate counts topic words and her caption
# is an announcement, not a synopsis. But an announcement carries its
# own evidence: it names the work the story is about (a capitalized
# headline title word) AND marks the poster's involvement in it
# (debut / big screen / trailer / my / our …). Title word +
# involvement marker, in the subject's own post, is a stronger
# topical signal than two generic keyword coincidences — and it
# doubles as the second identity signal for an unbadged account
# (see enrich_ig_from_derived_handles).

_IG_INVOLVEMENT_MARKERS = {
    "debut", "my", "our", "starring", "featuring", "introducing",
    "trailer", "teaser", "poster", "releasing", "releases",
    "released", "grateful", "honoured", "honored", "excited",
    "announce", "announcing", "announcement", "premiere",
    "premieres", "shooting", "wrapped",
    "big screen", "first look", "in cinemas", "in theatres",
    "in theaters", "on set",
}


def _ig_caption_involvement(caption):
    """Involvement markers present in a caption (whole-word for
    single words, substring for phrases)."""
    low = (caption or "").lower()
    found = []
    for marker in _IG_INVOLVEMENT_MARKERS:
        if " " in marker:
            if marker in low:
                found.append(marker)
        elif re.search(r"\b" + re.escape(marker) + r"\b", low):
            found.append(marker)
    return found


def _ig_title_keywords(headline, name):
    """The headline's capitalized title words: candidate names for
    the work / event the story is about ('King', 'Burqa', 'Scene').
    Excludes the person's own name words, stopwords, common words,
    headline verbs and lead fillers — what remains is distinctive
    enough that a caption naming one is naming the story's subject."""
    name_words = {w.lower().strip(".,!?:;-'\"") for w in (name or "").split()}
    fillers = {f.lower() for f in _HEADLINE_LEAD_FILLERS}
    exclude = (_IG_TOPIC_STOPWORDS | _IG_SUBJECT_COMMON_WORDS
               | name_words | fillers | _HEADLINE_NON_NAME_WORDS)
    out = []
    for tok in (headline or "").split():
        word = tok.strip("“”\"'‘’.,!?:;()[]")
        if not word or not word[0].isupper():
            continue
        kw = re.sub(r"['’]s$", "", word).lower()
        if (len(kw) > 2 and kw not in exclude and kw not in out
                and any(c.isalpha() for c in kw)):
            out.append(kw)
    return out


def _ig_title_post_match(caption, headline, name, article):
    """Judge one of the subject's own posts as a subject
    announcement: returns (title_hits, involvement_markers) when the
    caption names a headline title word AND carries an involvement
    marker AND survives the (Title-Case) foreign-subject veto;
    (None, None) otherwise."""
    title_kw = _ig_title_keywords(headline, name)
    if not title_kw:
        return None, None
    hits = _ig_caption_hits(caption, title_kw)
    if not hits:
        return None, None
    markers = _ig_caption_involvement(caption)
    if not markers:
        return None, None
    foreign = _ig_caption_foreign_subjects(caption, article,
                                           include_allcaps=False)
    if foreign:
        print(f"     IG derived: announcement post vetoed — caption "
              f"subject not in article: {', '.join(foreign)}")
        return None, None
    return hits, markers


# ─── IG caption subject veto (2026-11-15) ────────────────────────────
# The keyword-hit gate alone passes captions that share the article's
# vocabulary but are about a DIFFERENT subject — the Air India case:
# an @airindia reel promoting Seoul flights ("...daily non-stop
# flights from Delhi...") was embedded in the New York non-stop
# restoration article because "non-stop", "flights", "new" and
# "delhi" all hit, while the caption's actual subject (Seoul) appears
# nowhere in the article. Rule (the stork test, applied to embeds):
# a caption that names a proper-noun subject — place, person, org —
# absent from the article is about something else; veto it. A missing
# embed is cheap; a wrong-subject embed is a reader-facing error.

_IG_SUBJECT_COMMON_WORDS = {
    # Everyday words that are capitalized only positionally, plus
    # social/marketing/travel vocabulary that is never itself the
    # story subject. A capitalized phrase made ONLY of these is not
    # a subject candidate.
    "about", "above", "after", "again", "against", "all", "also", "an",
    "and", "another", "any", "are", "around", "as", "at", "back", "be",
    "because", "been", "before", "behind", "being", "below", "best",
    "better", "between", "big", "biggest", "book", "both", "but", "by",
    "can", "celebrate", "celebrating", "city", "class", "come",
    "coming", "congratulations", "could", "daily", "day", "days",
    "dear", "did", "discover", "do", "does", "down", "during", "each",
    "early", "economy", "enjoy", "even", "every", "excited",
    "exclusive", "experience", "explore", "fall", "favourite",
    "favorites", "feel", "first", "flight", "flights", "fly", "follow",
    "for", "from", "get", "go", "going", "good", "great", "had",
    "happy", "has", "have", "here", "home", "how", "if", "in",
    "instagram", "into", "introducing", "is", "it", "its", "join",
    "just", "keep", "know", "largest", "last", "later", "latest",
    "let", "life", "like", "link", "little", "live", "long", "look",
    "love", "made", "make", "many", "may", "meet", "more", "morning",
    "most", "much", "namaste", "new", "next", "night", "no", "non",
    "not", "now", "of", "off", "official", "on", "once", "one", "only",
    "or", "our", "out", "over", "own", "part", "people", "post",
    "premium", "presenting", "proud", "ready", "really", "reel",
    "reels", "said", "same", "say", "see", "share", "she", "should",
    "so", "some", "soon", "special", "still", "stop", "stories",
    "story", "such", "summer", "swipe", "take", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "thing",
    "things", "think", "this", "those", "through", "time", "to",
    "today", "together", "too", "travel", "two", "under", "up", "us",
    "very", "visit", "want", "was", "watch", "way", "we", "week",
    "welcome", "well", "were", "what", "when", "where", "which",
    "while", "who", "whole", "will", "winter", "with", "world",
    "would", "year", "years", "you", "your",
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday", "january", "february", "march", "april",
    "june", "july", "august", "september", "october", "november",
    "december",
    # pronouns and colours — capitalized positionally or as
    # descriptors, never story subjects on their own
    "my", "me", "he", "him", "his", "her", "hers", "green", "gold",
    "golden", "red", "blue", "white", "black", "pink", "silver",
    "yellow", "orange", "purple", "brown", "grey", "gray",
}


def _ig_caption_foreign_subjects(caption, article, include_allcaps=True):
    """Proper-noun subjects named in `caption` that appear nowhere in
    the article (headline + body + key entities). Returns the list of
    foreign subject phrases; non-empty means the caption is about a
    different subject and the embed must be vetoed.

    include_allcaps=False restricts the scan to Title-Case phrases:
    the subject-announcement path (see _ig_title_post_match) runs it
    that way because an all-caps emphasis string in a caption
    ("MY MAIN GOAL IS TO BLOW UP") is shouting, not a subject — every
    word of it would otherwise read as an acronym-subject and veto
    the subject's own post. Title-Case phrases ("PVR Cinemas") are
    still caught."""
    if not caption:
        return []
    text = " ".join([
        article.get("headline") or "",
        re.sub(r"<[^>]+>", " ", article.get("body") or ""),
    ])
    entities = article.get("key_entities") or []
    if isinstance(entities, list):
        for e in entities:
            if isinstance(e, str):
                text += " " + e
            elif isinstance(e, dict):
                text += " " + str(e.get("name") or e.get("entity") or "")
    vocab = set(re.findall(r"[a-z0-9]+", text.lower()))

    def _split_tag(m):
        parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+",
                           m.group(1))
        return " " + " ".join(parts) + " "

    scan = re.sub(r"#(\w+)", _split_tag, caption)
    foreign = []
    _subject_re = (r"[A-Z][a-z]+(?:[ '-][A-Z][a-z]+)*|[A-Z]{2,}"
                   if include_allcaps else
                   r"[A-Z][a-z]+(?:[ '-][A-Z][a-z]+)*")
    for m in re.finditer(_subject_re, scan):
        phrase = m.group(0)
        words = [w.lower() for w in re.split(r"[ '-]+", phrase) if w]
        if not words:
            continue
        if all(w in _IG_SUBJECT_COMMON_WORDS for w in words):
            continue
        if any(w in vocab for w in words):
            continue
        if phrase not in foreign:
            foreign.append(phrase)
    return foreign


# ─── Derived-lane persistence + audit (2026-12-31) ──────────────────
# A subject handle is resolved ONCE. On --apply runs
# (IG_PERSIST_VERIFIED, set by main) a newly verified handle is
# appended to the maintained entertainment list with provenance and
# mirrored into the social_accounts registry, so later articles
# match it through the registry lanes directly. Every resolution
# outcome — verified, rejected, no account — is written to the
# resolution audit log (ent_ig_handles.record_resolution).
IG_PERSIST_VERIFIED = False
_IG_PENDING_VERIFIED = []


def _record_ig_resolution(article, name, handle, outcome, signals=None,
                          post_url=None, reason=None):
    try:
        import ent_ig_handles
        ent_ig_handles.record_resolution({
            "slug": article.get("slug"),
            "category": article.get("category"),
            "name": name, "handle": handle, "outcome": outcome,
            "signals": signals or [], "post_url": post_url,
            "reason": reason})
    except Exception:
        pass


def _persist_verified_handle(handle, name, signals):
    """Queue + (on apply runs) persist a newly verified subject
    handle: maintained list entry with provenance, then the registry
    mirror. Best-effort — persistence never changes the embed
    decision already made."""
    _IG_PENDING_VERIFIED.append(
        {"handle": handle, "name": name, "signals": list(signals or [])})
    if not IG_PERSIST_VERIFIED:
        return
    try:
        import ent_ig_handles
        via = ("subject-resolution " +
               datetime.now(timezone.utc).strftime("%Y-%m-%d") +
               " — identity signals: " + "+".join(signals or []))
        added = ent_ig_handles.add_verified_handle(handle, name, via)
        mirrored = ent_ig_handles.insert_registry_row(handle, name)
        print(f"     IG derived: @{handle} recorded "
              f"(list: {'added' if added else 'already present'}, "
              f"registry: {'mirrored' if mirrored else 'already present'})")
    except Exception as e:
        print(f"     ⚠ IG derived: persist for @{handle} failed: {e}")


def enrich_ig_from_derived_handles(article, cache=None):
    """Try IG enrichment by deriving the subject's handle from the
    article (see the section header). Returns the same (url, info)
    shape as enrich_ig_from_cache, with info['source'] == 'derived',
    or (None, None).

    Identity bar (2026-12-31): a candidate handle is used only when
    the account is proven to BE the subject —
      * badge route (any category, the original rule): profile name
        matches the candidate name AND the account is badge-verified;
      * multi-signal route (ENTERTAINMENT ONLY): profile name matches
        exactly AND one of the account's own posts is a subject
        announcement for this story (headline title word + involvement
        marker — _ig_title_post_match). The announcement post is both
        the corroborating identity signal and the embed.
    An exact name match alone is NOT enough (namesakes and fan
    accounts carry the name too); an unbadged account outside
    entertainment keeps the old badge-only rule. Fail closed on any
    doubt, exactly as before."""
    global _IG_DERIVED_ATTEMPTS
    if IG_RATE_LIMITED:
        return None, None
    if _IG_DERIVED_ATTEMPTS >= IG_MAX_DERIVED_PER_RUN:
        print(f"     IG derived: per-run cap ({IG_MAX_DERIVED_PER_RUN}) reached — skipping")
        return None, None
    _IG_DERIVED_ATTEMPTS += 1

    headline = article.get("headline", "")
    category = (article.get("category") or "").lower()

    # Candidate (name, handle_hint) pairs in priority order:
    # literal handles from the text first, then headline names.
    candidates = []
    for h in extract_ig_handle_hints(article):
        candidates.append((None, h))
    for name in extract_headline_names(headline):
        candidates.append((name, None))
    candidates = candidates[:3]
    if not candidates:
        return None, None

    for cand_name, cand_hint in candidates:
        if IG_RATE_LIMITED:
            break
        handles_to_try = []
        if cand_hint:
            handles_to_try = [cand_hint]
        else:
            data = _ig_cli_json("account-search",
                                ["--query", cand_name, "--count", "10"])
            if not data:
                continue
            handles_to_try = pick_account_search_candidates(
                data.get("users") or [], cand_name)
            if not handles_to_try:
                print(f"     IG derived: account-search found no plausible "
                      f"handle for {cand_name!r}")
                _record_ig_resolution(
                    article, cand_name, None, "no_account",
                    reason="account-search found no plausible handle")
                continue

        for handle in handles_to_try:
            if IG_RATE_LIMITED:
                break
            raw = _fetch_ig_profile(handle)
            if not raw:
                continue
            badge = _profile_is_badge_verified(raw)
            if cand_name and not _profile_name_matches(raw, cand_name):
                pname = raw.get("name") or raw.get("full_name") or ""
                print(f"     ⚠ IG derived: profile name {pname!r} != "
                      f"candidate {cand_name!r} — rejected")
                _record_ig_resolution(
                    article, cand_name, handle, "rejected",
                    reason=f"profile name {pname!r} != {cand_name!r}")
                continue
            display_name = cand_name or raw.get("name") or handle
            # The multi-signal route exists only for name candidates
            # in entertainment; everything else keeps the badge rule.
            multi_signal = bool(cand_name) and category == "entertainment"
            if not badge and not multi_signal:
                print(f"     ⚠ IG derived: @{handle} is not verified "
                      f"— rejected")
                _record_ig_resolution(
                    article, cand_name, handle, "rejected",
                    reason="unbadged account; multi-signal lane is "
                           "entertainment-only")
                continue

            data = _ig_cli_json("posts",
                                ["--username", handle, "--limit", "8"])
            if not data:
                continue
            urls = []
            for item in data.get("posts", []):
                u = item.get("url") if isinstance(item, dict) else None
                if u and _ig_shortcode_from_url(u) and u not in urls:
                    urls.append(u)
            if not urls:
                print(f"     IG derived: @{handle} verified but posts "
                      f"returned no usable URLs")
                continue

            keywords = _ig_headline_keywords(headline, display_name)
            verified_posts = []
            scored = []
            title_scored = []
            for rank, url in enumerate(urls[:5]):
                if rank:
                    time.sleep(0.5)
                shortcode = _ig_shortcode_from_url(url)
                page = fetch_ig_embed_page(shortcode)
                owner, caption = parse_ig_embed_page(page)
                if owner != handle:
                    print(f"     IG derived: embed owner @{owner} != "
                          f"@{handle} for {shortcode} — rejected")
                    continue
                if not caption:
                    continue
                verified_posts.append({
                    "shortCode": shortcode,
                    "caption": caption,
                    "timestamp": "",
                    "likesCount": 0,
                    "commentsCount": 0,
                    "type": "",
                    "url": url,
                    "displayUrl": "",
                    "ownerUsername": handle,
                    "post_id": "",
                })
                matched = _ig_caption_hits(caption, keywords)
                hits = len(matched)
                if _ig_hits_qualify(matched, keywords):
                    foreign = _ig_caption_foreign_subjects(
                        caption, article)
                    if foreign:
                        print(f"     IG derived: @{handle} post vetoed "
                              f"— caption subject not in article: "
                              f"{', '.join(foreign)}")
                    else:
                        scored.append((hits, -rank, url, caption,
                                       matched))
                if multi_signal and not badge:
                    t_hits, t_markers = _ig_title_post_match(
                        caption, headline, display_name, article)
                    if t_hits:
                        title_scored.append(
                            (len(t_hits), -rank, url, caption,
                             t_hits, t_markers))

            # Identity decision + embed choice.
            chosen = None
            identity_signals = None
            if badge:
                identity_signals = (["name_match", "badge"] if cand_name
                                    else ["badge"])
                if scored:
                    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
                    hits, _nr, url, caption, matched = scored[0]
                    chosen = (url, {
                        "handle": handle,
                        "name": display_name,
                        "score": min(10, 5 + hits),
                        "matched_keywords": matched,
                        "caption": caption,
                        "timestamp": "",
                        "post_id": "",
                        "source": "derived",
                        "identity_signals": identity_signals,
                    })
            elif title_scored:
                identity_signals = ["name_match", "topical_self_post"]
                title_scored.sort(key=lambda x: (x[0], x[1]),
                                  reverse=True)
                t_hits_n, _nr, url, caption, t_hits, t_markers = \
                    title_scored[0]
                chosen = (url, {
                    "handle": handle,
                    "name": display_name,
                    "score": min(10, 5 + t_hits_n),
                    "matched_keywords": t_hits,
                    "involvement": t_markers,
                    "caption": caption,
                    "timestamp": "",
                    "post_id": "",
                    "source": "derived",
                    "identity_signals": identity_signals,
                })

            if verified_posts and isinstance(cache, dict) \
                    and (badge or chosen):
                # Reuse the shared cache shape so later articles (and
                # later runs) can hit these posts via the cache path.
                # enrich_ig_from_cache re-checks owner + caption
                # relevance per article, so caching all verified-own
                # posts is safe.
                cache.setdefault("ig", {})[handle] = {
                    "posts": verified_posts,
                    "fetched_at": datetime.now(timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"),
                }

            if chosen:
                _record_ig_resolution(
                    article, display_name, handle, "verified",
                    signals=identity_signals, post_url=chosen[0])
                _persist_verified_handle(handle, display_name,
                                         identity_signals)
                return chosen
            if not badge:
                print(f"     IG derived: @{handle} name matches but no "
                      f"corroborating announcement post — rejected")
                _record_ig_resolution(
                    article, cand_name, handle, "rejected",
                    signals=["name_match"],
                    reason="no corroborating announcement post")
            else:
                print(f"     IG derived: @{handle} verified, but no "
                      f"topical post in its top {min(5, len(urls))} "
                      f"(keywords: {', '.join(keywords[:6])})")
                _record_ig_resolution(
                    article, display_name, handle, "no_topical_post",
                    signals=identity_signals)

    return None, None


# ─── IG maintained-list lane (2026-12-31, entertainment only) ───────
# The registry lane only checks handles whose NAME matches the
# article, so an on-topic post from a maintained entertainment
# handle (an outlet like @pinkvilla posting the story's first look,
# a co-star, a production house) is invisible unless the handle's
# owner is named in the text. This lane scans the embed cache for
# EVERY handle on the maintained entertainment list
# (entertainment-ig-handles.json, see ent_ig_handles.py) against the
# headline, under the cache lane's exact gates: owner must match the
# handle, caption must clear the same keyword bar, foreign-subject
# veto applies. Cache-only — live fetching stays with the registry
# prefetch and the derivation lane, so this costs no connector calls.

def enrich_ig_from_ent_list(article, cache=None):
    """Scan maintained entertainment handles' cached posts for a
    topical match. Returns (url, info) with info['source'] ==
    'ent-list', or (None, None). Entertainment only."""
    if (article.get("category") or "").lower() != "entertainment":
        return None, None
    if not isinstance(cache, dict):
        return None, None
    try:
        import ent_ig_handles
        entries = ent_ig_handles.load_ent_ig_handles()
    except Exception:
        return None, None
    if not entries:
        return None, None

    headline = article.get("headline", "")
    keywords = _ig_headline_keywords(headline, "")
    if not keywords:
        return None, None
    ig_cache = cache.get("ig", {}) or {}

    scored = []
    for entry in entries:
        handle = (entry.get("handle") or "").lower().lstrip("@")
        if not handle:
            continue
        cached = ig_cache.get(handle)
        if not cached or not cached.get("posts"):
            continue
        for post in cached["posts"]:
            owner = (post.get("ownerUsername") or "").lower().lstrip("@")
            if owner and owner != handle:
                continue
            caption = post.get("caption", "") or ""
            if not caption:
                continue
            matched = _ig_caption_hits(caption, keywords)
            hits = len(matched)
            if not _ig_hits_qualify(matched, keywords):
                continue
            foreign = _ig_caption_foreign_subjects(caption, article)
            if foreign:
                print(f"     IG ent-list: @{handle} post vetoed — "
                      f"caption subject not in article: "
                      f"{', '.join(foreign)}")
                continue
            url = post.get("url") or ""
            sc = post.get("shortCode") or _ig_shortcode_from_url(url)
            url_sc = _ig_shortcode_from_url(url)
            if not sc or (url_sc and url_sc != sc):
                continue
            if not url:
                url = f"https://www.instagram.com/p/{sc}/"
            scored.append((hits, post.get("timestamp", ""), url,
                           handle, entry.get("name") or handle,
                           caption, matched))

    if not scored:
        return None, None
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    hits, _ts, url, handle, name, caption, matched = scored[0]
    return url, {
        "handle": handle,
        "name": name,
        "score": min(10, 5 + hits),
        "matched_keywords": matched,
        "caption": caption,
        "timestamp": _ts,
        "post_id": "",
        "source": "ent-list",
    }


# ─── YouTube enrichment ──────────────────────────────────────────────────────

_YT_ENV = None
_YT_ACCESS_TOKEN = None
_YT_TOKEN_EXPIRY = 0
_YT_QUOTA_USED = 0
_YT_QUOTA_LIMIT = 9500


def _load_yt_env():
    global _YT_ENV
    if _YT_ENV is None:
        _YT_ENV = {}
        path = os.path.expanduser("~/workspace/.env.youtube")
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        _YT_ENV[k.strip()] = v.strip()
    return _YT_ENV


def _get_youtube_access_token():
    global _YT_ACCESS_TOKEN, _YT_TOKEN_EXPIRY
    if _YT_ACCESS_TOKEN and time.time() < _YT_TOKEN_EXPIRY:
        return _YT_ACCESS_TOKEN
    env = _load_yt_env()
    cid = env.get("YOUTUBE_CLIENT_ID", "")
    csec = env.get("YOUTUBE_CLIENT_SECRET", "")
    rtok = env.get("YOUTUBE_REFRESH_TOKEN", "")
    if not (cid and csec and rtok):
        return None
    try:
        payload = json.dumps({
            "client_id": cid, "client_secret": csec,
            "refresh_token": rtok, "grant_type": "refresh_token",
        })
        r = subprocess.run(
            ["curl", "-sS", "-X", "POST", "https://oauth2.googleapis.com/token",
             "-H", "Content-Type: application/json", "-d", payload],
            capture_output=True, text=True, timeout=10,
        )
        data = json.loads(r.stdout)
        _YT_ACCESS_TOKEN = data.get("access_token")
        _YT_TOKEN_EXPIRY = time.time() + data.get("expires_in", 3600) - 120
        return _YT_ACCESS_TOKEN
    except Exception as e:
        print(f"  ⚠ YouTube token error: {e}")
        return None


def search_youtube(query, max_results=5, published_after_days=60):
    """Search YouTube Data API v3 via curl."""
    global _YT_QUOTA_USED
    if _YT_QUOTA_USED >= _YT_QUOTA_LIMIT:
        return []
    token = _get_youtube_access_token()
    if not token:
        return []

    after = (datetime.now(timezone.utc) - timedelta(days=published_after_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        r = subprocess.run(
            ["curl", "-sS",
             "https://www.googleapis.com/youtube/v3/search",
             "-H", f"Authorization: Bearer {token}",
             "-G",
             "--data-urlencode", f"q={query}",
             "-d", "part=snippet",
             "-d", "type=video",
             "-d", f"maxResults={max_results}",
             "-d", "order=relevance",
             "-d", "relevanceLanguage=en",
             "--data-urlencode", f"publishedAfter={after}"],
            capture_output=True, text=True, timeout=15,
        )
        _YT_QUOTA_USED += 100
        data = json.loads(r.stdout)
        if "error" in data:
            print(f"  ⚠ YouTube API error: {json.dumps(data['error'])[:200]}")
            return []
        results = []
        for item in data.get("items", []):
            results.append({
                "videoId": item["id"]["videoId"],
                "title": item["snippet"]["title"],
                "channelTitle": item["snippet"]["channelTitle"],
                "channelId": item["snippet"].get("channelId", ""),
                "publishedAt": item["snippet"]["publishedAt"],
            })
        return results
    except Exception as e:
        print(f"  ⚠ YouTube search error: {e}")
        return []


# Canonical YouTube gate + scorer live in embed_placement.py, shared with
# enrich-articles.py (2026-10-15 unification — the forked copies here had
# diverged, and the weaker fork let junk embeds through). Do NOT re-fork.
from embed_placement import is_non_english_title as _is_non_english_title


def _fetch_yt_video_meta(video_ids: list) -> dict:
    """Batch metadata for video IDs via videos.list (one call):
    {id: {"lang": str, "region": regionRestriction-or-None,
    "channel_id": str}}. An id ABSENT from the result means the lookup
    did not verify it — callers treat absence as fail-closed for the
    US region gate (2026-10-31)."""
    if not video_ids:
        return {}
    global _YT_QUOTA_USED
    if _YT_QUOTA_USED >= _YT_QUOTA_LIMIT:
        return {}
    token = _get_youtube_access_token()
    if not token:
        return {}
    try:
        r = subprocess.run(
            ["curl", "-sS",
             "https://www.googleapis.com/youtube/v3/videos",
             "-H", f"Authorization: Bearer {token}",
             "-G",
             "-d", "part=snippet,contentDetails",
             "-d", f"id={','.join(video_ids[:10])}"],
            capture_output=True, text=True, timeout=15,
        )
        _YT_QUOTA_USED += 1
        data = json.loads(r.stdout)
        result = {}
        for item in data.get("items", []):
            snip = item.get("snippet", {})
            lang = snip.get("defaultAudioLanguage") or snip.get("defaultLanguage") or ""
            result[item["id"]] = {
                "lang": lang.lower(),
                "region": (item.get("contentDetails") or {}).get(
                    "regionRestriction"),
                "channel_id": snip.get("channelId") or "",
            }
        return result
    except Exception:
        return {}


def _check_yt_video_language(video_ids: list) -> dict:
    """Check defaultAudioLanguage for a batch of video IDs. Returns {id: lang_code}."""
    return {vid: m["lang"] for vid, m in
            _fetch_yt_video_meta(video_ids).items()}


# score_youtube_result: canonical version lives in embed_placement.py
# (imported at call sites below). Removed the forked copy 2026-10-15.


def enrich_youtube(article, registry):
    """Try YouTube enrichment. Returns (url, info) or (None, None)."""
    headline = article["headline"]
    headline_lower = headline.lower()

    # Find matching entities in registry
    entity_matches = []
    for category, data in registry.items():
        if category.startswith("_") or not isinstance(data, dict):
            continue
        for group in ("persons", "organizations"):
            for entry in data.get(group, []):
                name = entry.get("name", "")
                name_parts = name.lower().split()
                stopwords = {"the", "of", "in", "and", "for", "a", "an", "is", "at", "on", "to"}
                significant = [p for p in name_parts if p not in stopwords and len(p) > 2]
                if not significant:
                    continue
                if all(re.search(r'\b' + re.escape(w) + r'\b', headline_lower) for w in significant):
                    entity_matches.append({"name": name, "category": category})

    if not entity_matches:
        # Reason surfaced for the embed rejection ledger (2026-12-16);
        # callers that only use info on success are unaffected.
        return None, {"reason": "no registry entity in headline",
                      "entities": []}

    best_yt = None
    for entity in entity_matches[:2]:
        name = entity["name"]
        # Extract search keywords from headline minus entity name
        clean = re.sub(re.escape(name), "", headline, flags=re.IGNORECASE).strip()
        clean = re.sub(r"[^\w\s]", " ", clean)
        words = clean.lower().split()
        yt_stopwords = {
            "the", "of", "in", "and", "for", "a", "an", "is", "at", "on", "to",
            "with", "by", "from", "as", "its", "it", "that", "this", "but", "or",
            "has", "had", "was", "were", "are", "be", "been", "being", "have",
            "new", "says", "said", "could", "would", "will", "can", "may", "more",
        }
        keywords = [w for w in words if w not in yt_stopwords and len(w) > 2][:4]
        query = f"{name} {' '.join(keywords[:3])}"

        results = search_youtube(query, max_results=5, published_after_days=60)
        if not results:
            continue

        # ── Shared embed gate (2026-10-12; hardened 2026-10-15) ──
        # Reject pirate-bait titles outright, require trailer/teaser
        # videos to come from an official channel (trailer-channels.json),
        # reject first-person/review/vlog rants, and require topical
        # overlap with the article headline.
        from embed_placement import youtube_embed_reject_reason
        gated = []
        for r in results:
            reason = youtube_embed_reject_reason(r["title"], r["channelTitle"],
                                                 headline=headline)
            if reason:
                print(f"     YT rejected: \"{r['title'][:60]}\" — {reason}")
            else:
                gated.append(r)
        results = gated
        if not results:
            continue

        # ── English language filter ──
        # Step 1: Drop results with non-Latin titles (Telugu, Hindi, etc.)
        results = [r for r in results if not _is_non_english_title(r["title"])]
        if not results:
            continue

        # Step 2: Batch metadata via API — drop confirmed non-English
        # audio, and enforce the US region gate FAIL-CLOSED
        # (2026-10-31): a candidate whose metadata could not be
        # verified, or whose regionRestriction blocks US viewers, is
        # not embeddable. An embed that renders is not an embed that
        # plays.
        video_ids = [r["videoId"] for r in results]
        meta_map = _fetch_yt_video_meta(video_ids)
        from embed_placement import region_allows_us
        english_results = []
        for r in results:
            m = meta_map.get(r["videoId"])
            if not m:
                print(f"     YT rejected: \"{r['title'][:60]}\" — metadata unverified (fail-closed)")
                continue
            if m["lang"] and not m["lang"].startswith("en"):
                continue  # skip confirmed non-English
            if not region_allows_us(m["region"]):
                print(f"     YT rejected: \"{r['title'][:60]}\" — region-blocked for US audience: {m['region']}")
                continue
            if m.get("channel_id") and not r.get("channelId"):
                r["channelId"] = m["channel_id"]
            english_results.append(r)
        results = english_results
        if not results:
            continue

        # Canonical acceptance: shared gate + score >= 6 (>= 8 for
        # single-word entity names) AND >= 2 keyword matches in title.
        from embed_placement import youtube_embed_accept
        for r in results:
            s, reason = youtube_embed_accept(r, name, keywords, headline=headline)
            if reason:
                print(f"     YT rejected: \"{r['title'][:60]}\" — {reason}")
                continue
            if best_yt is None or s > best_yt["score"]:
                best_yt = {
                    "url": f"https://youtube.com/watch?v={r['videoId']}",
                    "title": r["title"],
                    "channel": r["channelTitle"],
                    "score": s,
                    "entity": name,
                }

    if best_yt:
        return best_yt["url"], best_yt

    return None, {"reason": "candidates rejected by embed gates "
                            "(authority/topicality/region/language — "
                            "see run log)",
                  "entities": [e["name"] for e in entity_matches[:2]]}


# ─── Body insertion ──────────────────────────────────────────────────────────

def _count_media_in_text(text):
    """Count media elements (embeds, figures, YouTube tags) in a chunk of HTML."""
    MEDIA_PATS = [
        r'<figure[^>]*>',
        r'<youtube>',
        r'https?://(?:x|twitter)\.com/\w+/status/',
        r'https?://(?:www\.)?instagram\.com/(?:p|reel|tv)/',
        r'https?://(?:www\.)?threads\.(?:com|net)/@[\w.]+/post/',
    ]
    return sum(len(re.findall(p, text, re.IGNORECASE)) for p in MEDIA_PATS)


def insert_embed_in_body(body, embed_url, platform="x"):
    """Insert an embed as high as possible without clustering with existing media."""
    from embed_placement import insert_embed_high
    if platform == "youtube":
        embed_line = f"\n\n<youtube>{embed_url}</youtube>\n"
    else:
        embed_line = f"\n\n{embed_url}\n"
    return insert_embed_high(body, embed_line)


def has_embed(body, platform):
    """Check if article body already has an embed of this type."""
    if platform in ("x", "twitter"):
        return bool(re.search(r'(?:twitter|x)\.com/\w+/status/', body or ""))
    elif platform == "instagram":
        return bool(re.search(r'instagram\.com/(?:p|reel|tv)/', body or ""))
    elif platform == "threads":
        return bool(re.search(r'threads\.(?:com|net)/@[\w.]+/post/[\w-]+', body or ""))
    elif platform == "youtube":
        return bool(re.search(r'<youtube>.*?</youtube>', body or ""))
    return False


def promote_inline_social_urls(body, existing_embeds, headline="", category=None,
                               body_text=""):
    """Fix 2 (2026-10-11): Promote bare social URLs pasted inline in the body
    to structured social_embeds.

    The writer often pastes x.com/youtube.com URLs as dead text links instead of
    structured embeds. This scans the body HTML for:
      - x.com/<user>/status/<id> and twitter.com/<user>/status/<id>
      - youtube.com/watch?v=<id> and youtu.be/<id>
      - <youtube>VIDEO_ID</youtube> tags
    and registers them in social_embeds so the frontend can render them.

    X URLs are gated (2026-12-15): a body URL is promoted only if it passes
    the same checks as the automated embed path — the freshness window from
    the embed rules (snowflake-derived date), existence via verify-tweet.sh,
    and headline relevance at the find_best_tweet topic threshold. A URL that
    fails stays as plain body text; the body itself is never edited here.
    (Ungated promotion is how stale, off-topic tweets shipped as embeds.)

    Returns (new_embeds_list, count_added).
    """
    embeds = list(existing_embeds or [])
    # Normalize existing URLs for dedup
    seen = set()
    for e in embeds:
        u = e.get("url", "") if isinstance(e, dict) else str(e)
        # Extract canonical ID for comparison
        m = re.search(r'status/(\d+)', u)
        if m:
            seen.add(f"x:{m.group(1)}")
        m = re.search(r'(?:v=|youtu\.be/|youtube>|/embed/)([A-Za-z0-9_-]{11})', u)
        if m:
            seen.add(f"yt:{m.group(1)}")
        seen.add(u)

    added = 0

    # YouTube scans run on a copy with <youtube>...</youtube> tags stripped:
    # a URL-form tag (<youtube>https://youtube.com/watch?v=…</youtube>)
    # already renders inline, and the watch-URL scan below would otherwise
    # promote its URL into social_embeds — rendering the video twice
    # (Sacramento ICE/murder article, 2026-10-22).
    yt_scan_body = re.sub(r'<youtube>.*?</youtube>', '', body or "", flags=re.S)

    # X / Twitter status URLs
    for m in re.finditer(r'https?://(?:www\.)?(?:twitter|x)\.com/(\w+)/status/(\d+)', body or ""):
        user, tid = m.group(1), m.group(2)
        if f"x:{tid}" in seen:
            continue
        url = f"https://x.com/{user}/status/{tid}"
        # Gate (2026-12-15): freshness → existence → relevance, same as the
        # automated path. Any failure leaves the URL as plain body text.
        if not tweet_is_fresh({"id": tid, "url": url}, category):
            continue
        vtext, _vhandle = verify_tweet_details(tid)
        if vtext is None:
            continue
        if score_tweet_relevance(vtext, headline, body_text) < 5:
            continue
        embeds.append({"type": "x", "url": url, "author": user})
        seen.add(f"x:{tid}")
        seen.add(url)
        added += 1

    # YouTube watch URLs
    for m in re.finditer(r'https?://(?:www\.)?youtube\.com/watch\?[^"\s<>]*v=([A-Za-z0-9_-]{11})', yt_scan_body):
        vid = m.group(1)
        if f"yt:{vid}" in seen:
            continue
        url = f"https://www.youtube.com/watch?v={vid}"
        embeds.append({"type": "youtube", "url": url, "video_id": vid})
        seen.add(f"yt:{vid}")
        seen.add(url)
        added += 1

    # YouTube short URLs
    for m in re.finditer(r'https?://youtu\.be/([A-Za-z0-9_-]{11})', yt_scan_body):
        vid = m.group(1)
        if f"yt:{vid}" in seen:
            continue
        url = f"https://www.youtube.com/watch?v={vid}"
        embeds.append({"type": "youtube", "url": url, "video_id": vid})
        seen.add(f"yt:{vid}")
        seen.add(url)
        added += 1

    # <youtube>VIDEO_ID</youtube> tags — NOT promoted (2026-10-11): these already
    # render inline via MarkdownWithEmbeds, so adding them to social_embeds
    # would render a second copy at the bottom of the article.
    #
    # (previously promoted here; removed after reviewer found duplicates)

    return embeds, added


# ─── Hero image upgrade ──────────────────────────────────────────────────────

STOCK_DOMAINS = {"images.pexels.com", "images.unsplash.com", "pixabay.com",
                 "cdn.pixabay.com", "media.istockphoto.com", "thumbs.dreamstime.com"}

def _is_stock_hero(image_url):
    """Check if an image URL is from a stock photo provider."""
    if not image_url:
        return False
    url_lower = image_url.lower()
    return any(d in url_lower for d in STOCK_DOMAINS)


def _extract_distinctive_entities(headline):
    """Extract distinctive proper nouns from a headline for strict matching.
    Returns lowercase set of words specific enough to confirm same-story."""
    GENERIC = {
        "dead", "killed", "trapped", "injured", "dies", "death", "deaths",
        "seven", "eight", "nine", "ten", "dozen", "dozens", "hundreds",
        "two", "three", "four", "five", "six", "many", "several", "multiple",
        "landslide", "earthquake", "flood", "fire", "crash", "blast", "attack",
        "breaking", "news", "update", "report", "latest", "major", "massive",
        "india", "us", "uk", "china",
        "government", "minister", "president", "official", "police", "army",
        "workers", "people", "victims", "rescue", "relief", "tunnel",
        "construction", "under", "gas", "leak", "devastate",
        "new", "old", "first", "last", "top", "best", "worst",
        "says", "said", "announces", "launches", "wins", "loses",
        "scores", "century", "final", "match", "game", "cup",
        "million", "billion", "deal", "stake", "sells", "buys",
        "changes", "cap", "visa", "ban", "rule", "rules", "plan",
        "against", "after", "over", "into", "from", "with",
        # Common words that are not same-story evidence (2026-10-06: a tweet
        # mentioning "behind"/"stage" was enough to pass the entity gate)
        "behind", "ahead", "across", "along", "among", "between", "during",
        "stage", "stages", "travel", "market", "markets", "fair",
        "south", "north", "east", "west", "central",
        "takes", "take", "turns", "turn", "makes", "make", "gets", "get", "set",
        "trio", "ancient", "modern", "story", "stories", "life", "lives",
        "time", "times", "world", "year", "years", "day", "days", "week", "today",
        "indian", "indias", "country", "countries", "state", "states",
        "city", "cities", "team", "teams", "group", "groups", "show", "shows",
        "film", "films", "movie", "movies", "series", "trailer", "teaser",
        "song", "songs", "album", "book", "books", "centre", "center",
        # Capitalized sentence-start words the extractor picks up; useless as
        # same-story evidence (2026-10-06: "the" passed the gate on its own)
        "the", "and", "for", "are", "was", "were", "has", "had", "have",
        "his", "her", "its", "their", "our", "your", "who", "what", "when",
        "where", "which", "how", "why", "not", "but", "out", "all", "now",
    }
    # Capitalized words (likely proper nouns)
    words = re.findall(r'\b[A-Z][a-z]{2,}\b', headline)
    # Acronyms (2+ uppercase letters) like USCIS, CRED, NASA
    acronyms = re.findall(r'\b[A-Z]{2,}\b', headline)
    entities = set()
    for w in words:
        if w.lower() not in GENERIC:
            entities.add(w.lower())
    for a in acronyms:
        if a.lower() not in GENERIC:
            entities.add(a.lower())
    return entities


def _download_and_upload_photo(photo_url, slug):
    """Download a tweet photo, verify it's a real photograph (not a graphic card),
    and upload to Supabase storage. Returns public URL or None."""
    import hashlib
    try:
        dl = subprocess.run(
            ["curl", "-sS", "--max-time", "10", "-o", "/tmp/_tweet_hero.jpg", photo_url],
            capture_output=True, timeout=15,
        )
        if dl.returncode != 0:
            return None

        with open("/tmp/_tweet_hero.jpg", "rb") as f:
            img_bytes = f.read()

        if len(img_bytes) < 5000:
            return None

        # ── Graphic card detection ──
        # Text cards on solid backgrounds have mostly near-black/near-white pixels.
        try:
            from PIL import Image
            import io
            img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
            w, h = img.size
            cx, cy = w // 2, h // 2
            crop = img.crop((max(0, cx-100), max(0, cy-100), min(w, cx+100), min(h, cy+100)))
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                pixels = list(crop.getdata())
            total = len(pixels)
            near_black = sum(1 for r, g, b in pixels if (r + g + b) / 3 < 30)
            near_white = sum(1 for r, g, b in pixels if (r + g + b) / 3 > 225)
            solid_pct = (near_black + near_white) / total
            if solid_pct > 0.6:  # >60% solid = graphic card, not a photo
                return None
        except Exception:
            pass

        # Upload to Supabase storage
        h_hash = hashlib.md5(img_bytes).hexdigest()[:8]
        filename = f"tweet-hero-{slug[:40]}-{h_hash}.jpg"
        url = f"{SB_URL}/storage/v1/object/article-images/{filename}"
        result = subprocess.run(
            ["curl", "-sS", "--max-time", "15", "-X", "POST", url,
             "-H", f"apikey: {SB_KEY}",
             "-H", f"Authorization: Bearer {SB_KEY}",
             "-H", "Content-Type: image/jpeg",
             "-H", "x-upsert: true",
             "--data-binary", "@-"],
            input=img_bytes, capture_output=True, timeout=20,
        )
        stdout = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else result.stdout
        if result.returncode == 0:
            try:
                resp_json = json.loads(stdout)
                if "Key" in resp_json or "Id" in resp_json:
                    return f"{SB_URL}/storage/v1/object/public/article-images/{filename}"
            except Exception:
                pass
            if not stdout.strip():
                return f"{SB_URL}/storage/v1/object/public/article-images/{filename}"
        return None
    except Exception as e:
        print(f"     ⚠ Hero upload failed: {e}")
        return None


def try_hero_upgrade(article, all_tweets):
    """If article has a stock hero, try to replace it with a real photo from tweets.

    all_tweets: list of tweet dicts (already scored/filtered).
    Returns dict with upgrade info, or None.

    Uses two gates:
      1. Entity gate: tweet text must mention a distinctive entity from headline
      2. Graphic card filter: rejects text-on-solid-color images
    """
    image_url = article.get("image_url", "") or ""
    if not _is_stock_hero(image_url):
        return None

    headline = article.get("headline", "")
    slug = article.get("slug", "unknown")
    entities = _extract_distinctive_entities(headline)
    # Strong entities: all-caps acronyms from the headline (NRI, WISER, NASA...).
    # 2026-10-10 fix: the old any-entity gate let a tweet mentioning only a weak
    # common noun (e.g. "challenge") pass, promoting a subject-wrong photo
    # (a Microsoft building as hero for an NRI-student win story). When the
    # headline has acronyms, the tweet must mention at least one of them;
    # otherwise it must match at least two distinct entities.
    strong_entities = {a.lower() for a in re.findall(r'\b[A-Z]{2,}\b', headline)
                       if len(a) >= 2}

    # Find best photo tweet by authority + followers, with entity match
    photo_candidates = []
    for tweet in all_tweets:
        photos = tweet.get("photos", [])
        if not photos:
            continue
        auth = source_authority(tweet)
        if auth < 2:
            continue
        # Entity gate: tweet must mention a subject-specific entity.
        # Headlines with acronyms require an acronym match (kills weak
        # common-noun matches like "challenge" on a building photo); otherwise
        # require at least two distinct entity matches.
        if entities:
            tweet_lower = tweet.get("text", "").lower()
            if strong_entities:
                if not any(e in tweet_lower for e in strong_entities):
                    continue
            else:
                hits = {e for e in entities if e in tweet_lower}
                if len(hits) < 2:
                    continue
        photo_candidates.append((auth, tweet.get("followers", 0) or 0, photos[0], tweet))

    if not photo_candidates:
        return None

    # Pick highest authority, then most followers
    photo_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best_auth, best_followers, best_photo_url, best_tweet = photo_candidates[0]

    new_hero_url = _download_and_upload_photo(best_photo_url, slug)
    if not new_hero_url:
        return None

    handle = best_tweet.get("handle", "")
    caption = f"Image: @{handle} via X" if handle else "Image via X"

    return {
        "old_hero": image_url,
        "new_hero": new_hero_url,
        "caption": caption,
        "source_handle": f"@{handle}",
        "source_photo": best_photo_url,
    }


# ─── Main ─────────────────────────────────────────────────────────────────────

_BASE_SELECT = "id,headline,slug,category,body,social_embeds,enriched_at,published_at,image_url"


def _visual_story_supported():
    """True once Kiran has run add-is-visual-story.sql in the Supabase SQL editor.

    Probes with a limit=1 select on the column. Column present → PostgREST
    returns a list; column missing → PostgREST returns an error object (dict).
    Network failure also returns [] (a list), which only risks one failed main
    query — harmless, the next cycle retries.
    """
    try:
        probe = sb_get("p2_articles", {"select": "is_visual_story", "limit": "1"})
        return isinstance(probe, list)
    except Exception:
        return False


def fetch_articles(article_ids=None, hours=3):
    """Fetch articles to enrich — either by IDs or recent window."""
    if article_ids:
        # Fetch specific articles
        params = {
            "select": "id,headline,slug,category,body,social_embeds,enriched_at,published_at,image_url",
            "id": f"in.({','.join(article_ids)})",
            "status": "eq.published",
        }
        return sb_get("p2_articles", params)
    else:
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        # NOTE: do NOT filter on enriched_at — article-polish.py sets enriched_at at
        # write time, so that filter would exclude every polished article and make
        # this step a permanent no-op. Per-article logic already skips existing embeds.
        select = _BASE_SELECT
        if _visual_story_supported():
            # add-is-visual-story.sql has been applied — select the flag so the
            # priority sort below actually engages.
            select += ",is_visual_story"
        params = {
            "select": select,
            "status": "eq.published",
            "published_at": f"gte.{since}",
            "order": "published_at.desc",
            "limit": "50",
        }
        articles = sb_get("p2_articles", params)

        # Visual-story priority: if the column exists, sort visual stories first —
        # a visual story without a picture is incomplete.
        if articles and isinstance(articles, list) and "is_visual_story" in articles[0]:
            articles.sort(key=lambda a: (not a.get("is_visual_story"),
                                          a.get("published_at", "")),
                          reverse=False)

        return articles


def main():
    parser = argparse.ArgumentParser(description="Enrich articles with social embeds at publish time")
    parser.add_argument("--article-ids", type=str, help="Comma-separated article UUIDs")
    parser.add_argument("--hours", type=int, default=3, help="Look back N hours (default 3)")
    parser.add_argument("--apply", action="store_true", help="Apply changes to Supabase")
    parser.add_argument("--max", type=int, default=20, help="Max articles to process")
    args = parser.parse_args()

    # Derived-lane persistence (verified subject handles → maintained
    # list + registry) happens only on --apply runs; dry runs stay
    # read-only.
    global IG_PERSIST_VERIFIED
    IG_PERSIST_VERIFIED = bool(args.apply)

    print("═══ Enrich on Publish ═══")
    start = time.time()

    # Load resources
    cache = load_cache()
    try:
        registry = load_registry()
    except Exception as e:
        # Fail loud (2026-12-28 embed audit, fix #7): a dead registry
        # must abort enrichment with a clear line — never let articles
        # be "enriched" against an empty registry and recorded as
        # misleading 'no registry handle match' rejections.
        import social_registry
        if isinstance(e, social_registry.RegistryFetchError):
            print(f"\n  ✖✖ REGISTRY LOAD FAILED — embed enrichment "
                  f"aborted, no articles processed: {e}")
            return
        raise

    # Fetch articles
    article_ids = args.article_ids.split(",") if args.article_ids else None
    articles = fetch_articles(article_ids=article_ids, hours=args.hours)

    if not isinstance(articles, list):
        print(f"  ⚠ Failed to fetch articles: {str(articles)[:200]}")
        return

    # Filter to eligible categories
    eligible = [a for a in articles if a.get("category") in EMBED_CATEGORIES]
    print(f"\nArticles: {len(articles)} total, {len(eligible)} in eligible categories")

    # Pre-fetch IG posts for matched handles: fresh cache first, then a
    # capped connector refresh for stale/missing handles. Cache writes are
    # persisted only on --apply runs so dry runs remain read-only.
    live_ig = prefetch_ig_for_articles(
        eligible[:args.max], registry, cache=cache, persist=args.apply)

    report = {"processed": 0, "x_embeds": 0, "ig_embeds": 0, "yt_embeds": 0, "threads_embeds": 0, "hero_upgrades": 0, "skipped": 0}

    for article in eligible[:args.max]:
        headline = article["headline"]
        body = article.get("body") or ""
        category = article.get("category", "")
        social_embeds = article.get("social_embeds") or []
        # Parse if string (DB may return JSONB as string); guard against corrupted data
        if isinstance(social_embeds, str):
            try:
                social_embeds = json.loads(social_embeds)
                if not isinstance(social_embeds, list):
                    social_embeds = []
            except (json.JSONDecodeError, TypeError):
                social_embeds = []

        print(f"\n  📰 {headline[:75]}")
        print(f"     [{category}] embeds: {len(social_embeds)}")

        new_body = body
        new_embeds = list(social_embeds)
        changes = []

        # ── Dedup pull quotes (LLM sometimes generates identical ones) ──
        pq_pat = re.compile(r'<blockquote class="pull-quote">.*?</blockquote>', re.DOTALL)
        _seen_pqs = set()
        _pq_count = [0]  # mutable counter for closure
        def _dedup_pq(m):
            key = re.sub(r'\s+', ' ', m.group(0)).strip()
            if key in _seen_pqs:
                return ''
            _seen_pqs.add(key)
            _pq_count[0] += 1
            if _pq_count[0] > 2:
                return ''  # cap at 2 pull quotes
            return m.group(0)
        deduped_body = pq_pat.sub(_dedup_pq, new_body)
        if deduped_body != new_body:
            orig_count = len(pq_pat.findall(new_body))
            final_count = len(pq_pat.findall(deduped_body))
            removed_count = orig_count - final_count
            new_body = re.sub(r'\n{3,}', '\n\n', deduped_body)
            changes.append(f"dedup {removed_count} pull quote(s) ({orig_count}→{final_count})")
            print(f"     🔄 Removed {removed_count} pull quote(s) ({orig_count}→{final_count})")

        # ── Fix 2 (2026-10-11): Promote inline social URLs to social_embeds ──
        # The writer pastes bare x.com/youtube.com URLs as dead text. Extract
        # them into structured embeds so the frontend can render them.
        promoted_embeds, n_promoted = promote_inline_social_urls(
            new_body, new_embeds, headline=headline, category=category,
            body_text=(new_body or "")[:500])
        if n_promoted > 0:
            new_embeds = promoted_embeds
            changes.append(f"promoted {n_promoted} inline URL(s) to embeds")
            print(f"     🔗 Promoted {n_promoted} inline social URL(s) to social_embeds")

        # ── Key Takeaways — skip, handled by article-polish.py at write time ──
        # Legacy: generate_key_takeaways() was a separate GPT call here.
        # Now article-polish.py does takeaways + data cards + proofread in one call.

        # Collect all available embeds first, then insert in relevance order
        # so the best match gets the highest placement. Video gets a small
        # boost (+2) since it's inherently more engaging, but a high-relevance
        # tweet or IG post can still outrank a mediocre video.
        pending_embeds = []  # [(score, platform, embed_url, change_label)]

        # ── Roster trailer (2026-10-31) ──
        # A movie review's official trailer comes from the film's
        # now-in-theaters roster entry, gated by review_trailer.py
        # (allowlisted channel + trailer title naming the film + US
        # region). Neither route below can substitute: the registry
        # search only finds videos for registered people/orgs (a film
        # title is never one), and the official-video pass maps
        # channels by studio names in the body, which a review
        # synthesis may never mention. This runs at production time —
        # both producers (movie-reviews.py, v3 writer) call this
        # script on publish — so reviews ship with their trailer
        # instead of waiting on a catch-up lottery.
        roster_trailer_done = False
        roster_film_blocked = False
        if not has_embed(body, "youtube") \
                and (article.get("category") or "").lower() == "entertainment":
            try:
                import review_trailer
                rt = review_trailer.review_trailer_for_article(article)
                if rt.get("status") == "accepted":
                    print(f"     YT-trailer: {rt['url']} — "
                          f"\"{rt['title'][:50]}\" via {rt['channel']} "
                          f"(roster film: {rt['film_title']})")
                    pending_embeds.append(
                        (12, "youtube", rt["url"],
                         f"YT-trailer({rt['film_title'][:20]})"))
                    report["yt_embeds"] += 1
                    roster_trailer_done = True
                elif rt.get("status") == "rejected":
                    # The article IS about a roster film and its
                    # official trailer failed the gate (or its metadata
                    # could not be verified). The search route must NOT
                    # substitute a lottery video for it — that
                    # fall-through embedded a Narayanatv box-office
                    # video as a film "trailer" on 2026-10-31.
                    roster_film_blocked = True
                    print(f"     YT-trailer: roster trailer rejected — "
                          f"{rt.get('reason')} (search route blocked "
                          f"for this roster-film article)")
                    record_embed_rejection(
                        article, "youtube", "roster_trailer",
                        rt.get("reason") or "roster trailer rejected",
                        {"film_title": rt.get("film_title")})
            except Exception as e:
                print(f"     YT-trailer: pass error (non-fatal): {e}")

        # ── YouTube enrichment ──
        if not has_embed(body, "youtube") and not roster_trailer_done \
                and not roster_film_blocked:
            has_x = has_embed(body, "x")
            has_ig = has_embed(body, "instagram")
            if not (has_x and has_ig):
                yt_url, info = enrich_youtube(article, registry)
                if yt_url:
                    yt_score = info.get("score", 5) + 2  # video engagement bonus
                    print(f"     YT: {yt_url} — \"{info['title'][:50]}\" [score:{info['score']}→{yt_score}]")
                    pending_embeds.append((yt_score, "youtube", yt_url, f"YT({info['entity'][:20]})"))
                    report["yt_embeds"] += 1
                else:
                    _yt_info = info or {}
                    record_embed_rejection(
                        article, "youtube", "discovery/gates",
                        _yt_info.get("reason",
                                     "no YouTube embed produced"),
                        {"entities": _yt_info.get("entities")})
        elif roster_trailer_done:
            print(f"     YT: roster trailer selected above")
        elif roster_film_blocked:
            print(f"     YT: search route blocked (roster film, trailer rejected)")
        else:
            print(f"     YT: already has embed")

        # ── Official-video pass (2026-10-22) — OPT-IN, default OFF ──
        # Channel-scoped official highlights (the SQUASHTV pattern) for
        # sports/entertainment: search ONLY the rights holder's allowlisted
        # channel, then gate hard (see official_video_pass.py). Built and
        # dry-run tested 2026-10-22; NOT enabled for the cron yet — runs
        # only when VIDESHI_OFFICIAL_VIDEO_PASS=1 is set in the job env.
        if (os.environ.get("VIDESHI_OFFICIAL_VIDEO_PASS") == "1"
                and not has_embed(body, "youtube")
                and not roster_trailer_done):
            try:
                from official_video_pass import official_video_for_article
                ov = official_video_for_article(article)
                if ov.get("status") == "accepted":
                    ov_url = f"https://youtube.com/watch?v={ov['video_id']}"
                    print(f"     YT-official: {ov_url} — \"{ov['title'][:50]}\" "
                          f"via {ov['channel']} [score:{ov['score']}]")
                    pending_embeds.append(
                        (ov["score"] + 2, "youtube", ov_url,
                         f"YT-official({ov['channel'][:20]})"))
                    report["yt_embeds"] += 1
                else:
                    print(f"     YT-official: {ov.get('status')}")
                    record_embed_rejection(
                        article, "youtube", "official_video",
                        ov.get("status") or "not accepted",
                        {"decisions": [
                            {"channel": d.get("channel"),
                             "reason": d.get("reason")}
                            for d in (ov.get("decisions") or [])[:5]]})
            except Exception as e:
                print(f"     YT-official: pass error (non-fatal): {e}")

        # ── X enrichment ──
        # Priority: 1) cache (free) → 2) per-handle live lookup (cheap, ~15 credits)
        # → 3) official-allowlist handles (2026-12-16: official_x_candidates
        # wired in — discovery widening only, identical gates).
        # Expensive topic search removed — cost/hit ratio was near zero.
        if not has_embed(body, "x"):
            x_diag = {}
            tweet, info = enrich_x_from_cache(article, cache, registry,
                                              diag=x_diag)
            if tweet:
                print(f"     X (cache): @{info['handle']} → {tweet['url'][:60]} [score:{info['score']}]")
            else:
                tweet, info = enrich_x_from_handle_live(article, registry,
                                                        diag=x_diag)
                if tweet:
                    print(f"     X (handle): @{info['handle']} → {tweet['url'][:60]} [score:{info['score']}]")
                else:
                    tweet, info = enrich_x_from_official_allowlist(
                        article, cache, registry, diag=x_diag)
                    if tweet:
                        print(f"     X (official): @{info['handle']} → {tweet['url'][:60]} [score:{info['score']}]")
                    else:
                        print(f"     X: no embed — cache/live/official-allowlist paths exhausted (topic search disabled to save credits)")

            if tweet:
                if verify_tweet(tweet["id"]):
                    x_score = info.get("score", 5)
                    pending_embeds.append((x_score, "x", tweet["url"], f"X(@{info.get('handle','?')})"))
                    report["x_embeds"] += 1
                else:
                    print(f"     ⚠ Tweet verify failed")
                    record_embed_rejection(
                        article, "x", "verify",
                        "verify_tweet failed (react-tweet render check)",
                        {"handle": info.get("handle"),
                         "tweet_id": tweet.get("id"),
                         "source": info.get("source")})
            else:
                record_embed_rejection(
                    article, "x",
                    "freshness/relevance" if x_diag.get("candidates")
                    else "discovery",
                    "; ".join(f"{stage}: {x_diag[stage]}"
                              for stage in ("cache", "live", "official")
                              if x_diag.get(stage))
                    or "no X embed produced",
                    {"candidates": x_diag.get("candidates", 0),
                     "stale": x_diag.get("stale", 0),
                     "low_topic": x_diag.get("low_topic", 0),
                     "match_source": x_diag.get("match_source")})
        else:
            print(f"     X: already has embed")

        # ── IG enrichment (cache + Meta connector) ──
        if not has_embed(body, "instagram"):
            ig_url, info = enrich_ig_from_cache(
                article, cache, registry, live_ig=live_ig)
            if not ig_url:
                # Registry miss: derive + verify the subject's own
                # handle from the article (2026-11-11, Tyra Banks gap).
                ig_url, info = enrich_ig_from_derived_handles(
                    article, cache=cache)
                if ig_url and args.apply:
                    save_cache(cache)
            if not ig_url:
                # Maintained-list miss: scan every entertainment
                # handle's cached posts (2026-12-31) — catches the
                # on-topic outlet / co-star post whose owner the
                # article never names.
                ig_url, info = enrich_ig_from_ent_list(
                    article, cache=cache)
            if ig_url:
                source = (info.get("source")
                          if info.get("source") in ("derived", "ent-list")
                          else "live" if info["handle"] in live_ig
                          else "cache")
                ig_score = info.get("score", 5)
                matched = ",".join(info.get("matched_keywords", []))
                print(f"     IG ({source}): @{info['handle']} → {ig_url} "
                      f"[score:{ig_score}; matched:{matched}]")
                pending_embeds.append(
                    (ig_score, "instagram", ig_url, f"IG(@{info['handle']})"))
                report["ig_embeds"] += 1
            else:
                print("     IG: no verified, topical post found")
                _ig_matches, _ig_src = match_handles_for_article(
                    article, registry, "instagram")
                record_embed_rejection(
                    article, "instagram", "discovery/gates",
                    "no registry handle match (derived + ent-list "
                    "paths also found no verified topical post)"
                    if not _ig_matches else
                    "no verified, topical post found (registry + "
                    "derived + ent-list paths)",
                    {"handles_matched": [m["handle"]
                                         for m in _ig_matches[:3]],
                     "match_source": _ig_src})
        else:
            print("     IG: already has embed")

        # ── Threads enrichment (cache, via threads-cli lane) ──
        if not has_embed(body, "threads"):
            th_url, info = enrich_threads_from_cache(
                article, cache, registry)
            if th_url:
                th_score = info.get("score", 5)
                matched = ",".join(info.get("matched_keywords", []))
                print(f"     Threads (cache): @{info['handle']} → {th_url} "
                      f"[score:{th_score}; matched:{matched}]")
                pending_embeds.append(
                    (th_score, "threads", th_url, f"TH(@{info['handle']})"))
                report["threads_embeds"] += 1
            else:
                print("     Threads: no verified, topical post found")
                _th_matches, _th_src = match_handles_for_article(
                    article, registry, "threads")
                record_embed_rejection(
                    article, "threads", "discovery/gates",
                    "no registry handle match" if not _th_matches else
                    "no verified, topical post found (cache path)",
                    {"handles_matched": [m["handle"]
                                         for m in _th_matches[:3]],
                     "match_source": _th_src})
        else:
            print("     Threads: already has embed")

        # Sort by relevance score descending — best match gets highest placement
        pending_embeds.sort(key=lambda x: x[0], reverse=True)
        for _score, platform, embed_url, change_label in pending_embeds:
            new_body = insert_embed_in_body(new_body, embed_url, platform)
            changes.append(change_label)
            # Keep social_embeds in sync with body inserts (was silently dropped)
            if embed_url not in new_embeds:
                new_embeds.append(embed_url)

        # ── Hero image upgrade ──
        # Try per-handle photos first (cheap), then topic search (expensive, last resort)
        hero_upgrade = None
        image_url = article.get("image_url", "") or ""
        if _is_stock_hero(image_url):
            hero_tweets = []
            # Try matched handles (cheap, ~15 credits per handle)
            x_matches = match_handles(headline, registry, "x")
            for m in (x_matches or [])[:2]:
                handle_tweets = _fetch_handle_tweets_live(m["handle"], max_results=10)
                hero_tweets.extend(handle_tweets)
            # Expensive topic search removed — cost/hit ratio was near zero.
            if hero_tweets:
                hero_upgrade = try_hero_upgrade(article, hero_tweets)
                if hero_upgrade:
                    changes.append(f"Hero({hero_upgrade['source_handle']})")
                    report["hero_upgrades"] += 1
                    print(f"     🖼 Hero upgrade: {hero_upgrade['source_handle']} → {hero_upgrade['new_hero'][:60]}")
                else:
                    print(f"     🖼 Hero: stock, but no valid photo tweet found")
            else:
                print(f"     🖼 Hero: stock, but no tweets found")

        # ── Film hero resolution backstop (2026-10-31, film_hero.py) ──
        # A film article's hero can arrive below the 800px floor from
        # routes this script does not control (the roster poster via
        # movie-reviews — now fixed at that producer — or a legacy
        # Wikipedia-summary fetch in enrich-articles/v3-batch-insert
        # that placed e.g. the 278px Jailer 2 poster on box-office
        # pieces). One rule, all paths: a roster-film article whose
        # hero measures <800px gets the film's gated trailer still,
        # or no hero — never the blurry original. Runs only when the
        # stock hero upgrade did not already replace the hero.
        film_hero_fix = None
        if not hero_upgrade and image_url:
            try:
                import film_hero
                film_hero_fix = film_hero.fix_article_hero(article)
                if film_hero_fix:
                    changes.append("FilmHero(trailer-still)"
                                   if film_hero_fix["image_url"]
                                   else "FilmHero(cleared)")
                    print(f"     🎞 Film hero fix applied: "
                          f"{film_hero_fix['image_url']}")
            except Exception as e:
                print(f"     🎞 Film hero pass error (non-fatal): {e}")

        # ── Fix 3 (2026-10-11): Drop social_embeds whose URL already renders inline
        # in the body — the frontend renders inline embeds AND the social_embeds
        # block at the bottom, so a URL in both places shows twice on the page.
        # This catches writer-set duplicates, promote_inline_social_urls output,
        # and the "keep social_embeds in sync" body inserts above.
        # IMPORTANT: only drop when the inline copy actually renders — a bare
        # URL on its own line (detectSocialUrl) or a <youtube>ID</youtube> tag.
        # A URL buried inside an <a href> or blockquote is dead text, NOT a
        # rendered embed, so its social_embeds copy must stay.
        # <youtube> tags hold a bare ID *or* a full watch URL (frontend
        # extractYouTubeId accepts both) — extract the ID from either form.
        # The bare-ID-only regex missed URL-form tags (2026-10-22).
        body_yt_ids = set()
        for _c in re.findall(r'<youtube>(.*?)</youtube>', new_body or "", re.S):
            _c = _c.strip()
            _m = (re.search(r'(?:v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})', _c)
                  or re.match(r'^([A-Za-z0-9_-]{11})$', _c))
            if _m:
                body_yt_ids.add(_m.group(1))
        deduped_embeds = []
        n_deduped = 0
        for e in new_embeds:
            eurl = e.get("url", "") if isinstance(e, dict) else str(e)
            bare_line = bool(re.search(r'(?m)^\s*' + re.escape(eurl) + r'\s*$', new_body or "")) if eurl else False
            m = re.search(r'(?:v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})', eurl or "")
            if bare_line or (m and m.group(1) in body_yt_ids):
                n_deduped += 1
                continue
            deduped_embeds.append(e)
        if n_deduped > 0:
            new_embeds = deduped_embeds
            changes.append(f"deduped {n_deduped} embed(s) from social_embeds (already inline)")
            print(f"     🔄 Removed {n_deduped} duplicate embed(s) from social_embeds (already inline in body)")

        # ── Trailer placement normalization (2026-10-12) ──
        # reposition_bottom_trailer() has existed in embed_placement.py since
        # the 2026-10-11 Blade Runner fix, but nothing ever called it — the
        # Blade Runner instance was fixed by hand and bottom-placed trailers
        # kept shipping (e.g. The Vvaan, tag at 99.5% past Related Coverage).
        # Run it on every enriched body so the fix is systemic, not per-article.
        from embed_placement import reposition_bottom_trailer
        new_body, _trailer_moved = reposition_bottom_trailer(new_body)
        if _trailer_moved:
            changes.append("trailer repositioned to after 2nd paragraph")
            print(f"     🎬 Moved bottom-placed trailer to mid-article")

        # ── Apply changes ──
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if changes:
            change_desc = " + ".join(changes)
            if args.apply:
                updates = {"body": new_body, "social_embeds": new_embeds, "enriched_at": now_utc}
                if hero_upgrade:
                    updates["image_url"] = hero_upgrade["new_hero"]
                    updates["image_caption"] = hero_upgrade["caption"]
                if film_hero_fix:
                    updates["image_url"] = film_hero_fix["image_url"]
                    updates["image_caption"] = film_hero_fix["image_caption"]
                if sb_patch(article["id"], updates):
                    print(f"     ✅ Applied: {change_desc}")
                    # Rung 0 provenance (records only — see
                    # image_ledger.py): the X-photo hero upgrade is
                    # a placement; the stock hero it replaced gets
                    # a removal event so its history is preserved.
                    if hero_upgrade:
                        try:
                            import image_ledger
                            image_ledger.record_removal(
                                article_id=article["id"],
                                slug=article.get("slug"),
                                surface="hero",
                                removed_url=hero_upgrade.get("old_hero"),
                                producer="enrich-on-publish",
                                reason="replaced by X-photo hero upgrade")
                            image_ledger.record_provenance(
                                article_id=article["id"],
                                slug=article.get("slug"),
                                surface="hero",
                                producer="enrich-on-publish",
                                source_route="other",
                                image_url=hero_upgrade["new_hero"],
                                original_file_url=hero_upgrade.get(
                                    "source_photo"),
                                attribution=hero_upgrade.get("caption"),
                                extra={"detail": "x_photo",
                                       "source_handle": hero_upgrade.get(
                                           "source_handle")})
                        except Exception:
                            pass
                    if film_hero_fix:
                        try:
                            import image_ledger
                            image_ledger.record_removal(
                                article_id=article["id"],
                                slug=article.get("slug"),
                                surface="hero",
                                removed_url=image_url,
                                producer="enrich-on-publish",
                                reason="sub-floor film hero replaced by "
                                       "gated trailer still / cleared "
                                       "(film_hero rule)")
                            if film_hero_fix["image_url"]:
                                image_ledger.record_provenance(
                                    article_id=article["id"],
                                    slug=article.get("slug"),
                                    surface="hero",
                                    producer="enrich-on-publish",
                                    source_route="other",
                                    image_url=film_hero_fix["image_url"],
                                    attribution=film_hero_fix.get(
                                        "image_caption"),
                                    extra={"detail": "trailer_still"})
                        except Exception:
                            pass
                else:
                    print(f"     ❌ Patch failed")
            else:
                print(f"     [DRY RUN] Would apply: {change_desc}")
            report["processed"] += 1
        else:
            # No embeds found, but still mark as enriched so we don't re-search
            if args.apply:
                sb_patch(article["id"], {"enriched_at": now_utc})
            report["skipped"] += 1

    elapsed = time.time() - start
    print(f"\n═══ Done in {elapsed:.1f}s ═══")
    print(f"Processed: {report['processed']}, Skipped: {report['skipped']}, Hero upgrades: {report['hero_upgrades']}")
    print(f"Embeds: {report['x_embeds']} X + {report['ig_embeds']} IG + {report['yt_embeds']} YT + {report['threads_embeds']} Threads = {report['x_embeds']+report['ig_embeds']+report['yt_embeds']+report['threads_embeds']} total")
    print(f"YouTube API units used: {_YT_QUOTA_USED}")


if __name__ == "__main__":
    main()
