"""Regression tests: Threads enrichment via the Meta connector.

Covers the 2026-12-28 Threads embed build:
  - profile-threads rows are normalized only when the author exactly
    matches the requested handle, the post is public, and the URL
    canonicalizes to threads.com (threads.net breaks embeds);
  - user_id resolution is cached in the cache entry, repeat fetches
    pass --since, and a 429 is a hard stop for the rest of the refresh;
  - the cache refresh rotates through the registry with the same
    org-priority share as the IG lane, merges --since results, and
    never lets an empty full fetch erase an entry that holds posts;
  - an embed requires topical caption evidence AND a provable date
    inside the shared embed-rules freshness window — a handle's
    unrelated or stale latest post is never used as a fallback;
  - headline matching uses the registry Threads handles, and the
    body-scan fallback finds governing-body accounts (the FIDE /
    Pranav pattern) that the headline never names.

Run: python3 test_threads_enrichment.py  (exit 0 = all pass)
"""
import importlib.util
import json
import os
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


enr = load("enrich_on_publish_threads", "enrich-on-publish.py")
ref = load("refresh_embed_cache_threads", "refresh-embed-cache.py")
reg = load("social_registry_threads", "social_registry.py")

NOW = datetime.now(timezone.utc)
FRESH = (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
STALE = (NOW - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")


def th_post(pid, url, text, created_at, handle="fide_chess", likes=5):
    return {"id": pid, "url": url, "text": text, "created_at": created_at,
            "likes": likes, "reposts": 0, "media_type": "TEXT_ONLY",
            "handle": handle, "ownerUsername": handle}


# ── URL canonicalization ────────────────────────────────────────────────
check("canonical: threads.net → threads.com",
      ref.canonical_threads_url(
          "https://www.threads.net/@fide_chess/post/DhgaxeYEZh4")
      == "https://www.threads.com/@fide_chess/post/DhgaxeYEZh4")
check("canonical: threads.com kept",
      ref.canonical_threads_url(
          "https://www.threads.com/@nasa/post/DhgKO2SJcyi")
      == "https://www.threads.com/@nasa/post/DhgKO2SJcyi")
check("canonical: profile URL rejected",
      ref.canonical_threads_url("https://www.threads.com/@nasa") == "")
check("canonical: foreign URL rejected",
      ref.canonical_threads_url("https://example.com/@nasa/post/ABC") == "")

# ── Normalization: exact owner, public, parseable URL ───────────────────
item = {
    "author_info": {"username": "FIDE_chess"},
    "media_id": "18146157004711906",
    "url": "https://www.threads.net/@fide_chess/post/DhgaxeYEZh4",
    "post_caption_text": "Pranav V is the new World Rapid champion",
    "post_creation_time": "2026-12-28 13:00:21",
    "like_count": 4,
    "repost_count": 1,
    "media_type": "TEXT_ONLY",
    "is_private": False,
}
norm = ref._normalize_threads_post(item, "fide_chess")
check("normalize keeps exact-owner public post, canonicalizes URL",
      norm and norm["url"] == "https://www.threads.com/@fide_chess/post/DhgaxeYEZh4"
      and norm["created_at"] == "2026-12-28T13:00:21Z"
      and norm["ownerUsername"] == "fide_chess" and norm["id"] == "18146157004711906")
check("normalize rejects a different author (repost)",
      ref._normalize_threads_post(
          {**item, "author_info": {"username": "someoneelse"}},
          "fide_chess") is None)
check("normalize rejects private post",
      ref._normalize_threads_post({**item, "is_private": True},
                                  "fide_chess") is None)
check("normalize rejects URL without a post code",
      ref._normalize_threads_post(
          {**item, "url": "https://www.threads.com/@fide_chess"},
          "fide_chess") is None)

# ── Connector fetch: profile resolution + posts + 429 hard stop ─────────
class FakeResult:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


orig_ref_subprocess = ref.subprocess
calls = []


def fake_run_ok(cmd, capture_output=True, text=True, timeout=None):
    calls.append(cmd)
    if "user-profile" in cmd:
        return FakeResult(json.dumps(
            {"error": None, "profiles": [{"user_id": "4242"}]}))
    if "profile-threads" in cmd:
        return FakeResult(json.dumps({"errors": None, "posts": [item]}))
    raise AssertionError(f"unexpected command: {cmd}")


ref.subprocess = SimpleNamespace(run=fake_run_ok)
posts, uid = ref.fetch_threads_posts("fide_chess")
check("fetch resolves user_id then reads timeline",
      uid == "4242" and len(posts) == 1
      and posts[0]["url"].endswith("/post/DhgaxeYEZh4"))
check("fetch passes --account-id on every call",
      all("--account-id" in c for c in calls))
calls.clear()
posts2, uid2 = ref.fetch_threads_posts("fide_chess", user_id="4242",
                                       since_ts=1760000000)
check("fetch with cached user_id skips the profile lookup",
      uid2 == "4242" and len(posts2) == 1
      and not any("user-profile" in c for c in calls))
check("fetch passes --since through",
      any("--since" in c and "1760000000" in c for c in calls))


def fake_run_429(cmd, capture_output=True, text=True, timeout=None):
    return FakeResult(json.dumps(
        {"error": "Threads Request Rate Limit Reached"}))


ref.THREADS_RATE_LIMITED = False
ref.subprocess = SimpleNamespace(run=fake_run_429)
posts3, _ = ref.fetch_threads_posts("fide_chess", user_id="4242")
check("429 is an error (None), never an empty result",
      posts3 is None and ref.THREADS_RATE_LIMITED is True)
ref.subprocess = orig_ref_subprocess
ref.THREADS_RATE_LIMITED = False

# ── Cache refresh: rotation, org priority, merge, guards ────────────────
def stub_fetch_factory(post_map):
    def _fetch(handle, user_id=None, since_ts=None, limit=10):
        return list(post_map.get(handle, [])), user_id or "uid-" + handle
    return _fetch


org_handles = {"org_a", "org_b", "org_c", "org_d", "org_e", "org_f"}
all_handles = sorted(org_handles) + [f"person_{c}" for c in "abcdef"]
post_map = {h: [th_post(f"id-{h}", f"https://www.threads.com/@{h}/post/XYZ1",
                        "hello world", FRESH, handle=h)]
            for h in all_handles}
orig_fetch = ref.fetch_threads_posts
ref.fetch_threads_posts = stub_fetch_factory(post_map)
rotated = ref.refresh_threads_cache(
    all_handles, {"threads": {}}, max_handles=4, org_handles=org_handles)
ref.fetch_threads_posts = orig_fetch
fetched_handles = {h for h, e in rotated.items() if e.get("posts")}
check("rotation caps the slice", len(fetched_handles) == 4,
      f"got {len(fetched_handles)}")
check("rotation gives orgs their priority share",
      len(fetched_handles & org_handles) >= 2,
      f"orgs fetched: {sorted(fetched_handles & org_handles)}")
check("rotation caches the resolved user_id",
      all(e.get("user_id") == "uid-" + h
          for h, e in rotated.items() if e.get("posts")))

existing = {"threads": {"fide_chess": {
    "posts": [th_post("old-1", "https://www.threads.com/@fide_chess/post/OLD1",
                      "earlier post", FRESH)],
    "fetched_at": "2026-12-28T00:00:00Z", "user_id": "1784"}}}
new_post = th_post("new-1", "https://www.threads.com/@fide_chess/post/NEW1",
                   "brand new post", FRESH)
ref.fetch_threads_posts = stub_fetch_factory({"fide_chess": [new_post]})
merged_cache = ref.refresh_threads_cache(
    ["fide_chess"], existing, max_handles=5, org_handles=set())
ref.fetch_threads_posts = orig_fetch
merged_ids = [p["id"] for p in merged_cache["fide_chess"]["posts"]]
check("--since merge keeps old posts and adds new ones",
      set(merged_ids) == {"old-1", "new-1"}, f"got {merged_ids}")
check("merge preserves the cached user_id",
      merged_cache["fide_chess"]["user_id"] == "1784")

ref.fetch_threads_posts = stub_fetch_factory({"fide_chess": []})
guarded = ref.refresh_threads_cache(
    ["fide_chess"],
    {"threads": {"fide_chess": {
        "posts": [th_post("keep-1", "https://www.threads.com/@fide_chess/post/KEEP1",
                          "still here", FRESH)],
        "fetched_at": "", "user_id": None}}},
    max_handles=5, org_handles=set())
ref.fetch_threads_posts = orig_fetch
check("empty full fetch never erases an entry that holds posts",
      [p["id"] for p in guarded["fide_chess"]["posts"]] == ["keep-1"])

# ── Registry helpers (rows stubbed at the fetch layer) ──────────────────
reg._RAW_CACHE = [
    {"handle": "fide_chess", "platform": "threads", "name": "FIDE Chess",
     "category": "sports", "priority": "normal", "notes": "org"},
    {"handle": "FIDE_chess", "platform": "twitter", "name": "FIDE Chess",
     "category": "sports", "priority": "normal", "notes": "org"},
    {"handle": "satyanadella", "platform": "threads", "name": "Satya Nadella",
     "category": "technology", "priority": "normal", "notes": None},
]
check("collect_threads_handles returns threads handles only, lowercased",
      reg.collect_threads_handles() == ["fide_chess", "satyanadella"])
check("load_org_threads_handles returns org threads handles only",
      reg.load_org_threads_handles() == {"fide_chess"})
reg._RAW_CACHE = None

# ── Freshness gate ──────────────────────────────────────────────────────
check("freshness: 3h-old post is fresh",
      enr._threads_post_fresh({"created_at": FRESH}, "sports") is True)
check("freshness: 20d-old post is stale for a news category",
      enr._threads_post_fresh({"created_at": STALE}, "sports") is False)
check("freshness: 20d-old post is fresh for a feature category",
      enr._threads_post_fresh({"created_at": STALE}, "travel") is True)
check("freshness: undatable post fails closed",
      enr._threads_post_fresh({"created_at": ""}, "sports") is False)

# ── Enrich: headline match, body fallback, gates ────────────────────────
registry_person = {"technology": {
    "persons": [{"name": "Satya Nadella", "threads": "satyanadella",
                 "x": None, "instagram": None}],
    "organizations": []}}
nadella_post = th_post(
    "n1", "https://www.threads.com/@satyanadella/post/ABC123",
    "Our datacenter in Hyderabad is now open", FRESH, handle="satyanadella")
cache_person = {"threads": {"satyanadella": {
    "posts": [nadella_post], "fetched_at": FRESH, "user_id": "1"}}}
article_person = {
    "headline": "Satya Nadella Unveils New AI Datacenter in Hyderabad",
    "body": "<p>Microsoft announced the facility on Monday.</p>",
    "category": "technology",
}
url, info = enr.enrich_threads_from_cache(
    article_person, cache_person, registry_person)
check("headline match selects the topical fresh post",
      url == "https://www.threads.com/@satyanadella/post/ABC123"
      and info["handle"] == "satyanadella"
      and info["match_source"] == "headline",
      f"got {url} {info}")

registry_org = {"sports": {
    "persons": [],
    "organizations": [{"name": "FIDE Chess", "threads": "fide_chess",
                       "x": None, "instagram": None}]}}
fide_post = th_post(
    "18146157004711906", "https://www.threads.com/@fide_chess/post/DhgaxeYEZh4",
    "FIDE World Rapid Championship 2026 Day 3: Pranav V and Lei Tingjie, "
    "new FIDE World Rapid champions", FRESH)
fide_carousel = th_post(
    "18367181629281070", "https://www.threads.com/@fide_chess/post/DhgaydSkc9A",
    "This afternoon in Istanbul, twenty-year-old Pranav Venkatesh completed "
    "a remarkable fairy-tale journey, capturing the 2026 FIDE World Rapid "
    "Championship.", FRESH)
cache_org = {"threads": {"fide_chess": {
    "posts": [fide_post, fide_carousel], "fetched_at": FRESH,
    "user_id": "1784"}}}
article_org = {
    "headline": "Pranav V Beats Praggnanandhaa, Outlasts Carlsen to Win "
                "World Rapid Title",
    "body": "<p>Pranav V won the 2026 FIDE World Rapid Championship in "
            "Istanbul, a landmark chess title for India.</p>",
    "category": "sports",
}
url2, info2 = enr.enrich_threads_from_cache(article_org, cache_org, registry_org)
check("body-scan fallback finds the governing body (FIDE pattern)",
      url2 == "https://www.threads.com/@fide_chess/post/DhgaydSkc9A"
      and info2["match_source"] == "body",
      f"got {url2} {info2}")

# The real co-champion announcement post alone is vetoed by the shared
# foreign-subject gate: its caption leads with Lei Tingjie, who the
# article never mentions. That is the IG gate working as designed —
# the Pranav-focused carousel post above is the correct winner.
cache_veto = {"threads": {"fide_chess": {
    "posts": [fide_post], "fetched_at": FRESH, "user_id": "1784"}}}
url2b, _ = enr.enrich_threads_from_cache(article_org, cache_veto, registry_org)
check("foreign-subject veto rejects the co-champion post on its own",
      url2b is None)

stale_post = th_post(
    "s1", "https://www.threads.com/@fide_chess/post/STALE1",
    "FIDE World Rapid Championship: Pranav V wins the rapid title", STALE)
cache_stale = {"threads": {"fide_chess": {
    "posts": [stale_post], "fetched_at": FRESH, "user_id": "1784"}}}
url3, _ = enr.enrich_threads_from_cache(article_org, cache_stale, registry_org)
check("stale post is rejected even when topical", url3 is None)

offtopic_post = th_post(
    "o1", "https://www.threads.com/@fide_chess/post/OFFTOP1",
    "Happy holidays from everyone at our office!", FRESH)
cache_off = {"threads": {"fide_chess": {
    "posts": [offtopic_post], "fetched_at": FRESH, "user_id": "1784"}}}
url4, _ = enr.enrich_threads_from_cache(article_org, cache_off, registry_org)
check("off-topic latest post is never a fallback", url4 is None)

wrong_owner = th_post(
    "w1", "https://www.threads.com/@fide_chess/post/WRONG1",
    "FIDE World Rapid Championship: Pranav V wins the rapid title", FRESH,
    handle="other_account")
cache_wrong = {"threads": {"fide_chess": {
    "posts": [wrong_owner], "fetched_at": FRESH, "user_id": "1784"}}}
url5, _ = enr.enrich_threads_from_cache(article_org, cache_wrong, registry_org)
check("post cached under the wrong owner is rejected", url5 is None)

# ── has_embed ───────────────────────────────────────────────────────────
check("has_embed detects a threads.com post URL",
      enr.has_embed("<p>x</p>\nhttps://www.threads.com/@fide_chess/post/DhgaxeYEZh4\n",
                    "threads") is True)
check("has_embed detects a threads.net post URL",
      enr.has_embed("https://www.threads.net/@fide_chess/post/DhgaxeYEZh4",
                    "threads") is True)
check("has_embed is False for a profile URL",
      enr.has_embed("https://www.threads.com/@fide_chess", "threads") is False)
check("has_embed is False on an empty body",
      enr.has_embed("", "threads") is False)

print(f"\n{total - fails}/{total} checks passed")
sys.exit(1 if fails else 0)
