#!/usr/bin/env python3
"""
x_official_reader.py — Read recent X posts via the OFFICIAL X API v2
(pay-per-use, $0.005/post read, $0.01/user lookup), scoped to the
source-panel pilot: only the X handles recorded in category-panels.json
for live-mode categories. This replaces the dead TwitterAPI.io path for
those handles; it does NOT revive the old 308-handle rotation.

Cost discipline (billed per post RETURNED, so the design goal is to
never pay for a post twice):
  - since_id watermark per handle: steady-state polls return only
    genuinely new posts. First-ever poll fetches one small page (<=10)
    to set the watermark.
  - Small pages only (max_results=10), never paginate past a watermark.
  - exclude=replies,retweets on the timeline request — panels want
    original posts, and excluded items are not billed.
  - handle -> user-ID resolutions are cached persistently; each handle
    is resolved once ever (profile lookups are billed too).
  - Hard caps: <=10 posts per handle per run; global guard of 4,000
    billed read-units per UTC day (~$20/day absolute ceiling; a profile
    lookup counts as 2 units at $0.01). Usage is tracked in
    pipeline/.state/x-read-usage.json.
  - --min-interval-hours N skips handles polled more recently than N
    hours ago (adaptive cadence is the caller's choice; per-handle
    last-poll time and new-post counts are kept in the state file).

HTTP 402 (CreditsDepleted) is an EXPECTED pre-top-up state: the reader
exits 0 with a clear "credits unavailable" message, never a traceback,
and never overwrites cached posts.

All HTTP goes through curl subprocesses (urllib/requests fail through
this proxy — house rule).

Usage:
  python3 -u x_official_reader.py --from-panels [--min-interval-hours 6]
  python3 -u x_official_reader.py --handles taran_adarsh,uscis
  python3 -u x_official_reader.py --handle taran_adarsh

Env: ~/workspace/.env.twitter (TWITTER_BEARER_TOKEN — app-only bearer).
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

_dir = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(_dir)
PANELS_PATH = os.path.join(_dir, "category-panels.json")
STATE_PATH = os.path.join(_dir, ".state", "x-read-usage.json")
CACHE_PATH = os.path.join(_dir, "cache", "embed_cache.json")
API_BASE = "https://api.x.com/2"

MAX_POSTS_PER_HANDLE = 10          # hard cap per run
DAILY_READ_UNIT_CAP = 4000         # ~$20/day absolute ceiling
POST_READ_USD = 0.005
PROFILE_READ_USD = 0.01
PROFILE_UNITS = 2                  # $0.01 lookup = 2 post-read units
LEGACY_TS_FMT = "%a %b %d %H:%M:%S %z %Y"   # format the embed cache uses


# ─── Env ──────────────────────────────────────────────────────────────────────

def load_env(path):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


load_env(os.path.expanduser("~/workspace/.env.twitter"))
BEARER = os.environ.get("TWITTER_BEARER_TOKEN", "")


# ─── State (watermarks, ID cache, daily spend guard) ─────────────────────────

def load_state():
    try:
        with open(STATE_PATH) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state.setdefault("handles", {})   # lower-handle -> {user_id, since_id, ...}
    state.setdefault("daily", {})     # UTC date -> {read_units, post_reads, profile_reads, est_cost_usd}
    state.setdefault("runs", [])      # last 50 run summaries
    return state


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    state["runs"] = state.get("runs", [])[-50:]
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


def today_key():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def daily_usage(state):
    return state["daily"].setdefault(
        today_key(), {"read_units": 0, "post_reads": 0,
                      "profile_reads": 0, "est_cost_usd": 0.0})


def charge(state, post_reads=0, profile_reads=0):
    d = daily_usage(state)
    d["post_reads"] += post_reads
    d["profile_reads"] += profile_reads
    d["read_units"] += post_reads + profile_reads * PROFILE_UNITS
    d["est_cost_usd"] = round(d["post_reads"] * POST_READ_USD
                              + d["profile_reads"] * PROFILE_READ_USD, 4)


def guard_exhausted(state):
    return daily_usage(state)["read_units"] >= DAILY_READ_UNIT_CAP


# ─── HTTP via curl ────────────────────────────────────────────────────────────

class CreditsUnavailable(Exception):
    """HTTP 402 — expected pre-top-up state, not a crash."""


class AuthError(Exception):
    pass


def api_get(path, params):
    """GET api.x.com/2<path>. Returns parsed JSON dict.
    Raises CreditsUnavailable on 402, AuthError on 401, RuntimeError else."""
    url = API_BASE + path
    cmd = ["curl", "-sS", "--max-time", "20", "-w", "\n%{http_code}",
           "-H", f"Authorization: Bearer {BEARER}", "-G", url]
    for k, v in params.items():
        cmd += ["--data-urlencode", f"{k}={v}"]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise RuntimeError(f"curl error: {result.stderr[:160]}")
    body, _, status = result.stdout.rpartition("\n")
    status = status.strip()
    if status == "402" or "CreditsDepleted" in body:
        raise CreditsUnavailable(body[:200])
    if status == "401":
        raise AuthError(body[:200])
    if status != "200":
        raise RuntimeError(f"HTTP {status}: {body[:200]}")
    return json.loads(body)


# ─── Panel handles ────────────────────────────────────────────────────────────

def panel_handles():
    """X handles from live-mode categories in category-panels.json.
    Returns list of (category, member_name, handle-as-recorded)."""
    with open(PANELS_PATH) as f:
        panels = json.load(f)
    out = []
    seen = set()
    for category, cfg in panels.items():
        if cfg.get("mode") != "live":
            continue
        for src in cfg.get("sources", []):
            handle = (src.get("channels") or {}).get("x")
            if handle and handle.lower() not in seen:
                seen.add(handle.lower())
                out.append((category, src.get("name", ""), handle))
    return out


# ─── Fetching ─────────────────────────────────────────────────────────────────

def resolve_user_id(handle, state):
    """Cached handle -> user ID. One billed lookup per handle, ever."""
    key = handle.lower()
    entry = state["handles"].setdefault(key, {})
    if entry.get("user_id"):
        return entry["user_id"]
    data = api_get(f"/users/by/username/{handle}", {})
    charge(state, profile_reads=1)
    user = data.get("data") or {}
    if not user.get("id"):
        raise RuntimeError(f"user not found: @{handle}")
    entry["user_id"] = user["id"]
    entry["username"] = user.get("username", handle)
    return user["id"]


def _legacy_ts(iso_str):
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime(LEGACY_TS_FMT)
    except (ValueError, TypeError):
        return iso_str


def fetch_new_posts(handle, state):
    """Fetch only posts newer than the handle's since_id watermark.

    Returns (posts, billed_count). posts are in embed-cache format.
    billed_count = posts actually returned by the API (what X charges
    for), counted before any local filtering. Raises on API errors."""
    key = handle.lower()
    entry = state["handles"].setdefault(key, {})
    user_id = resolve_user_id(handle, state)

    params = {
        "max_results": str(MAX_POSTS_PER_HANDLE),
        "exclude": "replies,retweets",
        "tweet.fields": "created_at,public_metrics,attachments",
        "expansions": "attachments.media_keys,author_id",
        "media.fields": "media_key,type,url,preview_image_url",
        "user.fields": "username,verified,public_metrics",
    }
    if entry.get("since_id"):
        params["since_id"] = entry["since_id"]

    data = api_get(f"/users/{user_id}/tweets", params)
    tweets = data.get("data") or []
    billed = len(tweets)
    charge(state, post_reads=billed)

    includes = data.get("includes") or {}
    media_by_key = {m["media_key"]: m for m in includes.get("media", [])}
    author = {}
    for u in includes.get("users", []):
        if u.get("id") == user_id:
            author = u
    author_metrics = author.get("public_metrics") or {}

    posts = []
    newest_id = entry.get("since_id")
    for t in tweets:
        tid = t.get("id", "")
        if tid and (newest_id is None or int(tid) > int(newest_id)):
            newest_id = tid
        photos, has_video = [], False
        for mk in (t.get("attachments") or {}).get("media_keys", []):
            m = media_by_key.get(mk, {})
            if m.get("type") == "photo" and m.get("url"):
                photos.append(m["url"])
            elif m.get("type") in ("video", "animated_gif"):
                has_video = True
        metrics = t.get("public_metrics") or {}
        posts.append({
            "id": tid,
            "text": t.get("text", ""),
            "created_at": _legacy_ts(t.get("created_at", "")),
            "photos": photos,
            "photo_count": len(photos),
            "has_video": has_video,
            "url": f"https://x.com/{author.get('username', handle)}/status/{tid}",
            "likes": metrics.get("like_count", 0) or 0,
            "retweets": metrics.get("retweet_count", 0) or 0,
            "views": metrics.get("impression_count", 0) or 0,
            "verified": bool(author.get("verified", False)),
            "handle": author.get("username", handle),
            "followers": author_metrics.get("followers_count", 0) or 0,
        })

    if newest_id:
        entry["since_id"] = newest_id
    entry["last_poll_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry["last_new_count"] = billed
    entry["polls"] = entry.get("polls", 0) + 1
    entry["total_post_reads"] = entry.get("total_post_reads", 0) + billed
    return posts, billed


# ─── Cache merge (same format as the old TwitterAPI.io path) ─────────────────

def merge_into_cache(x_section, handle, new_posts):
    """Merge new posts into cache['x'][handle]: dedupe by id, newest
    first, cap 20 — older cached posts survive a watermark poll."""
    key = handle.lower()
    entry = x_section.get(key, {})
    by_id = {p["id"]: p for p in entry.get("posts", []) if p.get("id")}
    for p in new_posts:
        if p.get("id"):
            by_id[p["id"]] = p
    merged = sorted(by_id.values(), key=lambda p: int(p["id"]), reverse=True)[:20]
    streak = 0 if new_posts else entry.get("empty_streak", 0) + 1
    x_section[key] = {
        "posts": merged,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "empty_streak": streak,
    }
    return len(merged)


def load_cache():
    try:
        with open(CACHE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"x": {}, "ig": {}}


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f, indent=2)
    os.replace(tmp, CACHE_PATH)


# ─── Core run (also imported by refresh-embed-cache.py) ──────────────────────

def run_reader(handles, min_interval_hours=0.0, write_cache=True):
    """Poll the given handles once each. Returns a summary dict.
    On 402, stops immediately: credits are a global account state, so
    retrying per handle would only add noise (reads aren't billed on
    a failed call, but there's nothing to gain)."""
    state = load_state()
    cache = load_cache() if write_cache else {"x": {}}
    x_section = cache.setdefault("x", {})
    now = datetime.now(timezone.utc)

    summary = {"status": "ok", "polled": 0, "skipped_interval": 0,
               "skipped_guard": 0, "errors": 0, "posts_billed": 0,
               "profiles_billed": 0, "new_posts_cached": 0,
               "handles": {}}
    start_units = daily_usage(state)["read_units"]
    start_posts = daily_usage(state)["post_reads"]
    start_profiles = daily_usage(state)["profile_reads"]

    for handle in handles:
        key = handle.lower()
        entry = state["handles"].get(key, {})
        if min_interval_hours > 0 and entry.get("last_poll_at"):
            try:
                last = datetime.strptime(
                    entry["last_poll_at"], "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=timezone.utc)
                if (now - last).total_seconds() < min_interval_hours * 3600:
                    summary["skipped_interval"] += 1
                    summary["handles"][key] = "skipped: polled recently"
                    continue
            except ValueError:
                pass
        if guard_exhausted(state):
            summary["skipped_guard"] += 1
            summary["handles"][key] = "skipped: daily read cap reached"
            continue
        try:
            posts, billed = fetch_new_posts(handle, state)
        except CreditsUnavailable:
            summary["status"] = "credits_unavailable"
            summary["handles"][key] = "402 CreditsDepleted"
            print(f"  ⛔ @{handle}: credits unavailable (402) — "
                  "official X API has no read credits yet. Stopping; "
                  "this is the expected pre-top-up state.")
            break
        except (AuthError, RuntimeError) as e:
            summary["errors"] += 1
            summary["handles"][key] = f"error: {e}"
            print(f"  ⚠ @{handle}: {e}")
            continue
        summary["polled"] += 1
        if write_cache:
            merge_into_cache(x_section, handle, posts)
        summary["new_posts_cached"] += len(posts)
        summary["handles"][key] = f"{billed} billed, {len(posts)} new"
        print(f"  @{handle}: {billed} posts billed, {len(posts)} new cached")

    d = daily_usage(state)
    summary["posts_billed"] = d["post_reads"] - start_posts
    summary["profiles_billed"] = d["profile_reads"] - start_profiles
    summary["read_units_today"] = d["read_units"]
    summary["est_cost_today_usd"] = d["est_cost_usd"]
    summary["est_cost_run_usd"] = round(
        summary["posts_billed"] * POST_READ_USD
        + summary["profiles_billed"] * PROFILE_READ_USD, 4)

    state["runs"].append({
        "at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": summary["status"],
        "polled": summary["polled"],
        "posts_billed": summary["posts_billed"],
        "profiles_billed": summary["profiles_billed"],
        "est_cost_usd": summary["est_cost_run_usd"],
        "skipped_interval": summary["skipped_interval"],
        "skipped_guard": summary["skipped_guard"],
        "errors": summary["errors"],
    })
    save_state(state)
    if write_cache and summary["polled"]:
        cache["x"] = x_section
        save_cache(cache)

    print(f"  Run: {summary['polled']} polled, "
          f"{summary['skipped_interval']} interval-skipped, "
          f"{summary['skipped_guard']} guard-skipped, "
          f"{summary['errors']} errors | billed {summary['posts_billed']} posts "
          f"+ {summary['profiles_billed']} profiles "
          f"≈ ${summary['est_cost_run_usd']:.4f} "
          f"(today: {summary['read_units_today']}/{DAILY_READ_UNIT_CAP} units, "
          f"≈ ${summary['est_cost_today_usd']:.2f})")
    return summary


def refresh_panel_handles(x_section, min_interval_hours=0.0):
    """Entry point for refresh-embed-cache.py (X_READER=official):
    poll panel handles and merge into the refresher's in-memory cache
    section. Returns (x_section, summary). Cache persistence is left
    to the refresher's normal save."""
    handles = [h for _, _, h in panel_handles()]
    state = load_state()
    summary = {"status": "ok", "polled": 0, "posts_billed": 0}
    for handle in handles:
        if guard_exhausted(state):
            break
        try:
            posts, billed = fetch_new_posts(handle, state)
        except CreditsUnavailable:
            summary["status"] = "credits_unavailable"
            print("  ⛔ Official X reader: credits unavailable (402) — "
                  "panel X fetch skipped, cached posts untouched.")
            break
        except (AuthError, RuntimeError) as e:
            print(f"  ⚠ @{handle}: {e}")
            continue
        merge_into_cache(x_section, handle, posts)
        summary["polled"] += 1
        summary["posts_billed"] += billed
    save_state(state)
    return x_section, summary


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Official X API reader for source-panel handles")
    parser.add_argument("--from-panels", action="store_true",
                        help="Poll all X handles in live panels (category-panels.json)")
    parser.add_argument("--handles", help="Comma-separated handles to poll")
    parser.add_argument("--handle", help="Single handle to poll (smoke test)")
    parser.add_argument("--min-interval-hours", type=float, default=0.0,
                        help="Skip handles polled more recently than this")
    args = parser.parse_args()

    if not BEARER:
        print("⛔ TWITTER_BEARER_TOKEN not set (~/workspace/.env.twitter) — "
              "cannot read via the official X API.")
        return 1

    if args.from_panels:
        handles = [h for _, _, h in panel_handles()]
        print(f"═══ Official X reader — {len(handles)} panel handles ═══")
    elif args.handles:
        handles = [h.strip().lstrip("@") for h in args.handles.split(",") if h.strip()]
    elif args.handle:
        handles = [args.handle.lstrip("@")]
    else:
        parser.error("one of --from-panels / --handles / --handle is required")

    summary = run_reader(handles, min_interval_hours=args.min_interval_hours)
    if summary["status"] == "credits_unavailable":
        print("Status: credits unavailable (402) — build is live; "
              "reads will flow as soon as the X developer account has credits.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
