"""Regression tests: embed-cache X refresh must never mistake an API
error for a genuinely empty handle.

Covers the 2026-12-15 defect: fetch_x_handle() returned [] on every
error path (curl failure, exception, and — worst — TwitterAPI.io credit
exhaustion, which returns HTTP 402 with a JSON {"status": "error"} body
that curl reports as success). refresh_x_cache() therefore advanced
empty_streak on ~37 consecutive failed runs, pushing 291/292 handles
into the quiet tier; the first post-top-up refresh nearly skipped the
whole registry until the streaks were reset by hand.

Contract under test:
  - fetch_x_handle() returns None on ANY error, a list on success
    ([] = fetch worked, handle genuinely has no qualifying tweets);
  - refresh_x_cache() advances empty_streak ONLY on a successful empty
    fetch, resets it on a successful fetch with posts, and leaves the
    cached entry (posts, streak, fetched_at) completely untouched on
    error.

Run: python3 test_refresh_embed_cache_streak.py  (exit 0 = all pass)
"""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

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


ref = load("refresh_embed_cache_streak", "refresh-embed-cache.py")

NOW = datetime.now(timezone.utc)
NOW_ISO = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
OLD_ISO = (NOW - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
FRESH_TWEET_AT = NOW.strftime("%a %b %d %H:%M:%S %z %Y")

_real_run = subprocess.run
_real_key = ref.TWITTERAPI_IO_KEY


def set_fake_run(stdout="", returncode=0, stderr="", exc=None):
    def _run(cmd, **kwargs):
        if exc is not None:
            raise exc
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    ref.subprocess.run = _run


def restore_run():
    ref.subprocess.run = _real_run


# ── fetch_x_handle: every error path returns None, never [] ─────────────
ref.TWITTERAPI_IO_KEY = "test-key"

set_fake_run(returncode=1, stderr="curl: (22) The requested URL returned error: 402")
check("curl failure -> None (error), not []",
      ref.fetch_x_handle("somehandle") is None)

set_fake_run(exc=subprocess.TimeoutExpired(cmd="curl", timeout=20))
check("curl timeout/exception -> None, not []",
      ref.fetch_x_handle("somehandle") is None)

# THE incident case: HTTP 402 credit exhaustion. curl exits 0, the body
# parses as JSON, but it is an error payload with no tweets in it.
set_fake_run(stdout=json.dumps(
    {"status": "error", "code": 402, "msg": "Insufficient credits"}))
check("API 402 error payload -> None, not []",
      ref.fetch_x_handle("somehandle") is None)

set_fake_run(stdout="<html><body>502 Bad Gateway</body></html>")
check("non-JSON response body -> None, not []",
      ref.fetch_x_handle("somehandle") is None)

ref.TWITTERAPI_IO_KEY = ""
set_fake_run(stdout=json.dumps({"status": "success", "data": {"tweets": []}}))
check("missing API key -> None, not []",
      ref.fetch_x_handle("somehandle") is None)
ref.TWITTERAPI_IO_KEY = "test-key"

# ── fetch_x_handle: success paths still return lists ────────────────────
set_fake_run(stdout=json.dumps({"status": "success", "code": 0,
                                "data": {"tweets": []}}))
res = ref.fetch_x_handle("somehandle")
check("successful fetch, zero tweets -> [] (and not None)",
      res == [] and res is not None)

tweet = {
    "id": "1999999999999999999",
    "text": "A fresh tweet about the match",
    "createdAt": FRESH_TWEET_AT,
    "author": {"userName": "somehandle", "isBlueVerified": True, "followers": 42},
    "extendedEntities": {"media": []},
    "likeCount": 3, "retweetCount": 1, "viewCount": 100,
    "url": "https://x.com/somehandle/status/1999999999999999999",
}
set_fake_run(stdout=json.dumps({"status": "success", "code": 0,
                                "data": {"tweets": [tweet]}}))
res = ref.fetch_x_handle("somehandle")
check("successful fetch with a fresh tweet -> 1 post",
      isinstance(res, list) and len(res) == 1 and res[0]["id"] == tweet["id"])

restore_run()

# ── refresh_x_cache: streak moves only on successful fetches ──────────
CACHED_POSTS = [{"id": "old1", "text": "previously cached tweet"}]
_real_fetch = ref.fetch_x_handle


def run_refresh(fetch_result, entry):
    ref.fetch_x_handle = lambda handle, hours=48, max_results=20: fetch_result
    try:
        cache = {"x": {"somehandle": dict(entry)}, "ig": {}, "refreshed_at": None}
        return ref.refresh_x_cache(["somehandle"], cache)["somehandle"]
    finally:
        ref.fetch_x_handle = _real_fetch


base_entry = {"posts": list(CACHED_POSTS), "fetched_at": NOW_ISO, "empty_streak": 2}

# (a) Simulated API error: posts, streak and fetched_at all untouched.
out = run_refresh(None, base_entry)
check("(a) API error leaves cached posts untouched",
      out["posts"] == CACHED_POSTS)
check("(a) API error does NOT advance empty_streak",
      out["empty_streak"] == 2)
check("(a) API error leaves fetched_at untouched",
      out["fetched_at"] == NOW_ISO)

# (b) Successful empty fetch: streak advances by exactly 1.
out = run_refresh([], base_entry)
check("(b) successful empty fetch advances empty_streak 2 -> 3",
      out["empty_streak"] == 3)

# (c) Successful fetch with posts: streak resets to 0, posts replaced.
new_posts = [{"id": "new1", "text": "fresh"}]
out = run_refresh(new_posts, base_entry)
check("(c) successful fetch with posts resets empty_streak to 0",
      out["empty_streak"] == 0)
check("(c) successful fetch with posts stores the new posts",
      out["posts"] == new_posts)

# Incident replay: a quiet-tier handle (streak 5, last fetched 48h ago)
# hit by another API error must not be pushed deeper or wiped.
quiet_entry = {"posts": list(CACHED_POSTS), "fetched_at": OLD_ISO, "empty_streak": 5}
out = run_refresh(None, quiet_entry)
check("incident replay: error on quiet-tier handle keeps streak at 5",
      out["empty_streak"] == 5)
check("incident replay: error on quiet-tier handle keeps cached posts",
      out["posts"] == CACHED_POSTS and out["fetched_at"] == OLD_ISO)

ref.TWITTERAPI_IO_KEY = _real_key

print(f"\n{total - fails}/{total} checks passed")
sys.exit(1 if fails else 0)
