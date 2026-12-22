#!/usr/bin/env python3
"""pbshabd_source.py — PB-SHABD (@PBSHABD) social-media image/video
source for The Videshi (Phase 2, shadow-first).

PROVENANCE / RIGHTS DECISION (recorded 2026-12-22):
  Kiran (owner) decided on 2026-12-22 that downloading and using
  images/videos posted by PB-SHABD's official X account (@PBSHABD)
  is acceptable for The Videshi. PB-SHABD (Prasar Bharati's news
  wire) publishes its content logo-free with no credit required
  for media use; direct platform registration is closed to us
  (India-based publisher documents required), so the owner
  approved the social-post route instead. Every asset fetched
  through this module gets a rights record in image_rights.py
  with rights_status="permission_granted" and
  permission_evidence=OWNER_EVIDENCE below. reviewed_by stays
  null — the human-review gate in image_rights.is_publishable()
  is NOT bypassed by this module.

READ PATHS — what actually works from this server (live-tested
2026-12-22; discovery tries them in order and reports each):
  (a) X API v2 (bearer from ~/workspace/.env.twitter):
      FAILS — HTTP 402 "credits depleted". Posting credits are
      depleted account-wide and reads are billed from the same
      pool, so user lookup + timeline reads 402 too.
  (b) twitterapi.io (the pipeline's cached-handle infrastructure,
      fetch-tweets.fetch_recent_tweets_twitterapiio):
      DEAD — the service returned HTTP 410 "permanently
      discontinued effective December 19, 2026".
  (c) X syndication timeline-profile
      (syndication.twitter.com/srv/timeline-profile):
      STALE — returns a frozen widget cache whose newest
      @PBSHABD post is from 2022. discover_recent() parses it
      but REJECTS it when the newest post is older than
      STALE_DAYS (it is evidence the endpoint is frozen, not a
      feed). The per-post syndication endpoint
      (cdn.syndication.twimg.com/tweet-result, used by
      tweet_media.py) currently returns HTTP 403 from this
      server for every id, cached or new.
  (d) Per-post metadata for KNOWN post ids/URLs — WORKS:
      api.fxtwitter.com/status/<id> (primary) and
      api.vxtwitter.com/status/<id> (fallback) return full
      structured media (photo URLs at original size, video
      variants + poster thumbnails). Direct media download
      from pbs.twimg.com / video.twimg.com works.
  (e) Local seeds: posts already in the pipeline's
      tweet_media_cache.json authored by @PBSHABD, plus an
      editor seed file (.state/pbshabd-post-seeds.txt, one post
      URL or id per line, '#' comments).

  NET: there is NO working automated timeline discovery today.
  This module therefore runs in EDITOR-ASSISTED mode: editors
  (or other jobs) supply post URLs/ids via --fetch / the seed
  file / the tweet-media cache, and discovery reports exactly
  which paths were tried and what each returned. If X API
  credits are ever restored, path (a) lights up automatically.

Usage:
  python3 -u pbshabd_source.py --discover --limit 10
  python3 -u pbshabd_source.py --fetch https://x.com/PBSHABD/status/<id>
  python3 -u pbshabd_source.py --fetch <id> [--videos]
  python3 -u pbshabd_source.py --match "assam flood army rescue"
Env: ~/workspace/.env.twitter is loaded by this module itself
(for the X API attempt); SUPABASE env is not needed.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

HANDLE = "PBSHABD"
PROVIDER = "PB-SHABD (X)"
COPYRIGHT_OWNER = "Prasar Bharati / PB-SHABD"
ATTRIBUTION = "PB-SHABD"
LICENSE_TYPE = "PB-SHABD media-use grant via social post (owner-approved)"
OWNER_EVIDENCE = (
    "Owner decision 2026-12-22: PB-SHABD social posts approved for "
    "download+use; PB-SHABD content is published logo-free/no-credit "
    "for media use"
)
HERO_MIN_WIDTH = 800  # hero floor used across the pipeline
STALE_DAYS = 14       # syndication timeline older than this = frozen
DISCOVERY_CACHE = os.path.join(HERE, ".state", "pbshabd-discovery-cache.json")
DISCOVERY_TTL = 1800  # seconds; keeps shadow runs cheap
SEED_FILE = os.path.join(HERE, ".state", "pbshabd-post-seeds.txt")
DEFAULT_OUT = os.path.join(HERE, ".state", "pbshabd-assets")
_UA = "TheVideshi/1.0"

_POST_RE = re.compile(r"(?:x\.com|twitter\.com)/\w+/status/(\d+)")
_BARE_ID_RE = re.compile(r"^\d{10,}$")


# ── small helpers ────────────────────────────────────────────────

def _load_env_file(path):
    """Minimal KEY=VALUE loader (same pattern as fetch-tweets.py)."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(),
                                      v.strip().strip('"').strip("'"))
    except OSError:
        pass


def _curl(url, max_time=20):
    """GET via curl (urllib/requests fail through this proxy).
    Returns (http_status, body_text)."""
    try:
        r = subprocess.run(
            ["curl", "-sSL", "--max-time", str(max_time), "-A", _UA,
             url, "-w", "\n%{http_code}"],
            capture_output=True, text=True, timeout=max_time + 10)
    except Exception:
        return 0, ""
    body, _, code = (r.stdout or "").rpartition("\n")
    try:
        status = int(code.strip())
    except ValueError:
        status = 0
    return status, body


def _curl_json(url, max_time=20):
    status, body = _curl(url, max_time=max_time)
    if status != 200:
        return status, None
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return status, None
    return status, data if isinstance(data, dict) else None


def _curl_download(url, dest, max_time=60):
    """Download url → dest via curl. Returns bytes written (0=fail)."""
    try:
        r = subprocess.run(
            ["curl", "-sSL", "--max-time", str(max_time), "-A", _UA,
             "-o", dest, url],
            capture_output=True, text=True, timeout=max_time + 10)
        if r.returncode != 0:
            return 0
        return os.path.getsize(dest) if os.path.exists(dest) else 0
    except Exception:
        return 0


def parse_post_ref(ref):
    """Post URL / photo URL / bare id → tweet id string (or None)."""
    if ref is None:
        return None
    s = str(ref).strip()
    m = _POST_RE.search(s)
    if m:
        return m.group(1)
    if _BARE_ID_RE.match(s):
        return s
    return None


def post_url(tweet_id):
    return f"https://x.com/{HANDLE}/status/{tweet_id}"


def snowflake_date(tweet_id):
    """UTC datetime from a tweet id (X epoch 1288834974657 ms)."""
    try:
        ms = (int(tweet_id) >> 22) + 1288834974657
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except Exception:
        return None


def _parse_x_date(s):
    """'Tue Dec 08 11:33:31 +0000 2026' → aware datetime (or None)."""
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
    except Exception:
        return None


def orig_photo_url(url):
    """Original-resolution variant of a pbs.twimg.com photo URL:
    ?name=orig (largest served; falls back to the file itself)."""
    if not url:
        return url
    base = url.split("?")[0]
    if "pbs.twimg.com" not in base:
        return url
    fmt = "png" if base.lower().endswith(".png") else "jpg"
    if "/media/" in base or "/amplify_video_thumb/" in base \
            or "/ext_tw_video_thumb/" in base:
        return f"{base}?format={fmt}&name=orig"
    return url


# ── per-post metadata (the working read path) ────────────────────

def _normalize_fx(d):
    t = (d or {}).get("tweet") or {}
    if not t.get("id"):
        return None
    author = t.get("author") or {}
    if (author.get("screen_name") or "").lower() != HANDLE.lower():
        return None  # not a @PBSHABD post — never misattribute
    media = t.get("media") or {}
    photos, videos = [], []
    for p in media.get("photos") or []:
        if p.get("url"):
            photos.append({
                "media_id": str(p.get("id") or ""),
                "url": p["url"],
                "orig_url": orig_photo_url(p["url"]),
                "width": int(p.get("width") or 0),
                "height": int(p.get("height") or 0),
                "kind": "photo",
            })
    for v in media.get("videos") or []:
        variants = [f for f in (v.get("formats") or [])
                    if f.get("container") == "mp4" and f.get("url")]
        best = max(variants, key=lambda f: f.get("bitrate") or 0,
                   default=None)
        poster = v.get("thumbnail_url") or ""
        videos.append({
            "media_id": str(v.get("id") or ""),
            "url": (best or {}).get("url") or v.get("url") or "",
            "poster_url": poster,
            "poster_orig_url": orig_photo_url(poster) if poster else "",
            "width": int(v.get("width") or 0),
            "height": int(v.get("height") or 0),
            "duration_s": v.get("duration"),
            "kind": "video",
        })
    created = _parse_x_date(t.get("created_at") or "")
    return {
        "id": str(t["id"]),
        "url": t.get("url") or post_url(str(t["id"])),
        "text": t.get("text") or "",
        "created_at": created.isoformat() if created else None,
        "created_date": (created.date().isoformat() if created
                         else (snowflake_date(str(t["id"])).date().isoformat()
                               if snowflake_date(str(t["id"])) else None)),
        "author": HANDLE,
        "photos": photos,
        "videos": videos,
        "meta_source": "fxtwitter",
    }


def _normalize_vx(d):
    d = d or {}
    if not d.get("tweetID") and not d.get("conversationID"):
        return None
    user = (d.get("user_screen_name") or "")
    if user and user.lower() != HANDLE.lower():
        return None
    tid = str(d.get("tweetID") or d.get("conversationID"))
    photos, videos = [], []
    for m in d.get("media_extended") or []:
        mtype = m.get("type")
        size = m.get("size") or {}
        if mtype == "photo":
            u = m.get("url") or ""
            photos.append({
                "media_id": str(m.get("id_str") or ""),
                "url": u, "orig_url": orig_photo_url(u),
                "width": int(size.get("width") or 0),
                "height": int(size.get("height") or 0),
                "kind": "photo",
            })
        elif mtype in ("video", "animated_gif"):
            poster = m.get("thumbnail_url") or ""
            videos.append({
                "media_id": str(m.get("id_str") or ""),
                "url": m.get("url") or "",
                "poster_url": poster,
                "poster_orig_url": orig_photo_url(poster) if poster else "",
                "width": int(size.get("width") or 0),
                "height": int(size.get("height") or 0),
                "duration_s": (m.get("duration_millis") or 0) / 1000.0
                if m.get("duration_millis") else None,
                "kind": "video",
            })
    ts = d.get("date_epoch")
    created = (datetime.fromtimestamp(ts, tz=timezone.utc)
               if ts else snowflake_date(tid))
    return {
        "id": tid,
        "url": f"https://x.com/{HANDLE}/status/{tid}",
        "text": d.get("text") or "",
        "created_at": created.isoformat() if created else None,
        "created_date": created.date().isoformat() if created else None,
        "author": HANDLE,
        "photos": photos,
        "videos": videos,
        "meta_source": "vxtwitter",
    }


def fetch_post(ref):
    """Full metadata for one @PBSHABD post (URL or id).
    Tries fxtwitter → vxtwitter → syndication tweet-result.
    Returns (post_dict|None, attempts[list of (path, status)])."""
    tid = parse_post_ref(ref)
    attempts = []
    if not tid:
        return None, [("parse", "not a post URL/id")]
    status, data = _curl_json(f"https://api.fxtwitter.com/status/{tid}")
    attempts.append(("fxtwitter", status))
    post = _normalize_fx(data) if data else None
    if post:
        return post, attempts
    status, data = _curl_json(f"https://api.vxtwitter.com/status/{tid}")
    attempts.append(("vxtwitter", status))
    post = _normalize_vx(data) if data else None
    if post:
        return post, attempts
    try:
        import tweet_media
        status, payload = tweet_media.fetch_syndication(tid)
        attempts.append(("syndication_tweet_result", status))
        n = tweet_media.normalize_tweet(payload or {}, tid)
        if n and (n.get("user") or {}).get("screen_name", "").lower() \
                == HANDLE.lower():
            photos = [{"media_id": "", "url": p["url"],
                       "orig_url": orig_photo_url(p["url"]),
                       "width": p.get("width") or 0,
                       "height": p.get("height") or 0,
                       "kind": "photo"}
                      for p in n.get("photos") or []]
            videos = []
            if n.get("video"):
                v = n["video"]
                videos.append({
                    "media_id": "", "url": "",
                    "poster_url": v.get("poster") or "",
                    "poster_orig_url": orig_photo_url(v.get("poster") or ""),
                    "width": 0, "height": 0,
                    "duration_s": (v.get("duration_ms") or 0) / 1000.0,
                    "kind": "video"})
            created = _parse_x_date(n.get("created_at") or "")
            return {
                "id": tid, "url": n.get("url") or post_url(tid),
                "text": n.get("text") or "",
                "created_at": created.isoformat() if created else None,
                "created_date": created.date().isoformat() if created else None,
                "author": HANDLE, "photos": photos, "videos": videos,
                "meta_source": "syndication",
            }, attempts
    except Exception as e:
        attempts.append(("syndication_tweet_result", f"error:{e}"))
    return None, attempts


# ── discovery (tries every path, reports honestly) ───────────────

def _try_x_api(limit):
    """(a) X API v2 user timeline. Returns (ids, note)."""
    _load_env_file(os.path.expanduser("~/workspace/.env.twitter"))
    bearer = os.environ.get("TWITTER_BEARER_TOKEN")
    if not bearer:
        return [], "no TWITTER_BEARER_TOKEN in ~/workspace/.env.twitter"
    hdr = ["-H", f"Authorization: Bearer {bearer}"]
    try:
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "20", "-A", _UA] + hdr +
            [f"https://api.twitter.com/2/users/by/username/{HANDLE}",
             "-w", "\n%{http_code}"],
            capture_output=True, text=True, timeout=30)
        body, _, code = (r.stdout or "").rpartition("\n")
        if code.strip() != "200":
            detail = ""
            try:
                detail = (json.loads(body).get("detail")
                          or json.loads(body).get("title") or "")[:80]
            except Exception:
                pass
            return [], f"HTTP {code.strip()} ({detail})".strip()
        uid = (json.loads(body).get("data") or {}).get("id")
        if not uid:
            return [], "user lookup returned no id"
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "20", "-A", _UA] + hdr +
            [f"https://api.twitter.com/2/users/{uid}/tweets"
             f"?max_results={max(5, min(limit, 100))}"
             "&exclude=retweets,replies"
             "&tweet.fields=created_at,attachments"
             "&expansions=attachments.media_keys"
             "&media.fields=url,preview_image_url,width,height,type",
             "-w", "\n%{http_code}"],
            capture_output=True, text=True, timeout=30)
        body, _, code = (r.stdout or "").rpartition("\n")
        if code.strip() != "200":
            return [], f"timeline HTTP {code.strip()}"
        ids = [t["id"] for t in (json.loads(body).get("data") or [])
               if t.get("id")]
        return ids, f"{len(ids)} posts from X API v2"
    except Exception as e:
        return [], f"error: {e}"


def _try_twitterapi_io(limit):
    """(b) twitterapi.io via the pipeline's cached-handle infra."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "fetch_tweets", os.path.join(HERE, "fetch-tweets.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tweets = mod.fetch_recent_tweets_twitterapiio(
            HANDLE, max_results=limit)
        ids = [str(t["id"]) for t in tweets if t.get("id")]
        if ids:
            return ids, f"{len(ids)} posts via twitterapi.io"
        return [], ("no posts returned (service discontinued "
                    "2026-12-19 — HTTP 410 upstream)")
    except Exception as e:
        return [], f"error: {e}"


def _try_syndication_timeline(limit):
    """(c) syndication timeline-profile — frozen-cache guarded."""
    status, body = _curl(
        "https://syndication.twitter.com/srv/timeline-profile"
        f"/screen-name/{HANDLE}", max_time=25)
    if status != 200 or not body:
        return [], f"HTTP {status}"
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        body, re.S)
    if not m:
        return [], "no __NEXT_DATA__ payload"
    try:
        data = json.loads(m.group(1))
        entries = (data["props"]["pageProps"]["timeline"]
                   .get("entries") or [])
    except Exception:
        return [], "unparseable timeline payload"
    posts = []
    for e in entries:
        t = (e.get("content") or {}).get("tweet") or {}
        user = (t.get("user") or {}).get("screen_name") or ""
        if user.lower() != HANDLE.lower():
            continue
        created = _parse_x_date(t.get("created_at") or "")
        tid = str(t.get("id_str") or t.get("conversation_id_str") or "")
        if tid and created:
            posts.append((created, tid))
    if not posts:
        return [], "no own posts in timeline payload"
    posts.sort(reverse=True)
    newest = posts[0][0]
    age_days = (datetime.now(timezone.utc) - newest).days
    if age_days > STALE_DAYS:
        return [], (f"STALE frozen cache: newest post "
                    f"{newest.date().isoformat()} ({age_days}d old) — "
                    "rejected as a discovery source")
    return [tid for _, tid in posts[:limit]], \
        f"{len(posts)} posts via syndication timeline"


def _seed_ids():
    """(e) local seeds: editor seed file + tweet-media cache."""
    ids, notes = [], []
    if os.path.exists(SEED_FILE):
        try:
            with open(SEED_FILE) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        tid = parse_post_ref(line)
                        if tid:
                            ids.append(tid)
            if ids:
                notes.append(f"{len(ids)} from seed file")
        except OSError:
            pass
    cache_path = os.path.join(HERE, ".state", "tweet_media_cache.json")
    if os.path.exists(cache_path):
        try:
            with open(cache_path) as f:
                cache = json.load(f)
            n = 0
            for tid, entry in cache.items():
                if entry and (entry.get("user") or {}).get(
                        "screen_name", "").lower() == HANDLE.lower():
                    ids.append(str(tid))
                    n += 1
            if n:
                notes.append(f"{n} from tweet_media_cache")
        except Exception:
            pass
    # newest first (snowflake order ≈ chronological)
    ids = sorted(set(ids), key=lambda x: int(x), reverse=True)
    return ids, "; ".join(notes) or "no local seeds"


def discover_recent(limit=10, use_cache=True):
    """Try every read path in order; hydrate what is found via
    fetch_post(). Returns {"posts": [...], "attempts": [...],
    "mode": "live-discovery"|"editor-assisted"}.

    Results are file-cached for DISCOVERY_TTL seconds so repeated
    shadow runs don't re-hammer dead endpoints."""
    if use_cache and os.path.exists(DISCOVERY_CACHE):
        try:
            with open(DISCOVERY_CACHE) as f:
                cached = json.load(f)
            if time.time() - cached.get("_ts", 0) < DISCOVERY_TTL:
                cached["posts"] = cached["posts"][:limit]
                return cached
        except Exception:
            pass
    attempts = []
    ids, mode = [], "editor-assisted"
    for name, fn in (("x_api_v2", _try_x_api),
                     ("twitterapi_io", _try_twitterapi_io),
                     ("syndication_timeline", _try_syndication_timeline)):
        got, note = fn(limit)
        attempts.append({"path": name, "result": note})
        if got:
            ids, mode = got, "live-discovery"
            break
    if not ids:
        ids, note = _seed_ids()
        attempts.append({"path": "local_seeds", "result": note})
    posts = []
    for tid in ids[:limit]:
        post, _ = fetch_post(tid)
        if post:
            posts.append(post)
        time.sleep(0.1)
    result = {"posts": posts, "attempts": attempts, "mode": mode,
              "_ts": time.time()}
    try:
        os.makedirs(os.path.dirname(DISCOVERY_CACHE), exist_ok=True)
        with open(DISCOVERY_CACHE, "w") as f:
            json.dump(result, f, indent=1)
    except Exception:
        pass
    return result


# ── keyword match (for --match and the shadow stage) ─────────────

_STOP = set("the a an of to in on for and or at by with from as is "
            "was are be has have had will would".split())

# Ultra-generic terms that appear in a large share of @PBSHABD
# posts: a match on one of these ALONE is not evidence of topical
# relevance (live test 2026-12-22: the single term "india" matched
# a water-conference post to a PLFS employment article and it
# became a file_context/3 shadow pick). A generic-only match needs
# a second, specific term to qualify.
_GENERIC = {"india", "indian", "delhi", "news", "government",
            "minister", "national"}


def match_posts(posts, query, min_overlap=1):
    """Filter posts whose text shares content words with `query`.
    Generic-only single-term matches do not qualify.
    Returns [(post, sorted_matched_terms)] best-first."""
    terms = {w for w in re.findall(r"[a-z0-9]+", (query or "").lower())
             if len(w) > 2 and w not in _STOP}
    out = []
    for p in posts:
        text = (p.get("text") or "").lower()
        hits = sorted(t for t in terms if t in text)
        specific = [t for t in hits if t not in _GENERIC]
        qualifies = len(specific) >= 1 and len(hits) >= min_overlap
        if qualifies:
            out.append((p, hits))
    out.sort(key=lambda x: -len(x[1]))
    return out


# ── download + rights record ─────────────────────────────────────

def download_image(url, dest_dir, filename_hint=""):
    """Download one image, PIL-validate, measure. Returns
    {"path","width","height","format","bytes"} or None."""
    from PIL import Image
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(urllib.parse.urlparse(url).path) \
        or filename_hint or "image.jpg"
    dest = os.path.join(dest_dir, base)
    if not _curl_download(url, dest):
        return None
    try:
        with Image.open(dest) as im:
            im.verify()
        with Image.open(dest) as im:
            w, h, fmt = im.size[0], im.size[1], im.format
    except Exception:
        try:
            os.unlink(dest)
        except OSError:
            pass
        return None
    return {"path": dest, "width": w, "height": h, "format": fmt,
            "bytes": os.path.getsize(dest)}


def record_asset_rights(post, asset_url, article_id=None, slug=None,
                        relevance_score=0):
    """Write the §9 rights record for one fetched asset.
    reviewed_by is deliberately left null: the owner decision
    grants the licence basis, but image_rights.is_publishable()
    still requires a recorded human reviewer per asset."""
    import image_rights
    return image_rights.record_rights(
        provider=PROVIDER,
        source_page_url=post.get("url") or post_url(post["id"]),
        original_asset_url=asset_url,
        photographer=None,
        copyright_owner=COPYRIGHT_OWNER,
        license_type=LICENSE_TYPE,
        permission_evidence=OWNER_EVIDENCE,
        attribution=ATTRIBUTION,
        capture_date=post.get("created_date"),
        relevance_score=relevance_score,
        rights_status="permission_granted",
        article_allowed=True, homepage_allowed=True,
        social_preview_allowed=True, social_upload_allowed=True,
        newsletter_allowed=True, video_allowed=True,
        archive_allowed=True, cropping_allowed=True,
        article_id=article_id, slug=slug,
        notes=("PB-SHABD X post " + str(post.get("id")) +
               "; fetched via pbshabd_source (owner-approved "
               "social route, 2026-12-22)"),
    )


def fetch_assets(ref, out_dir=None, include_videos=False,
                 article_id=None, slug=None):
    """End-to-end: metadata → download photos (and video posters;
    mp4s only with include_videos) → rights record per asset.
    Returns a result dict; never raises on network failure."""
    post, attempts = fetch_post(ref)
    result = {"ref": str(ref), "post": post, "attempts": attempts,
              "assets": [], "videos_noted": []}
    if not post:
        result["error"] = "post metadata unavailable on all read paths"
        return result
    out_dir = out_dir or os.path.join(DEFAULT_OUT, post["id"])
    for ph in post["photos"]:
        got = download_image(ph["orig_url"], out_dir)
        if got:
            rec = record_asset_rights(post, ph["orig_url"],
                                      article_id=article_id, slug=slug)
            result["assets"].append({
                **got, "kind": "photo", "media_id": ph["media_id"],
                "orig_url": ph["orig_url"],
                "hero_ok": got["width"] >= HERO_MIN_WIDTH,
                "rights_asset_id": rec["asset_id"],
            })
    for v in post["videos"]:
        note = {"media_id": v["media_id"], "video_url": v["url"],
                "width": v["width"], "height": v["height"],
                "duration_s": v["duration_s"]}
        result["videos_noted"].append(note)
        if v["poster_orig_url"]:
            got = download_image(v["poster_orig_url"], out_dir)
            if got:
                rec = record_asset_rights(post, v["poster_orig_url"],
                                          article_id=article_id, slug=slug)
                result["assets"].append({
                    **got, "kind": "video_poster",
                    "media_id": v["media_id"],
                    "orig_url": v["poster_orig_url"],
                    "hero_ok": got["width"] >= HERO_MIN_WIDTH,
                    "rights_asset_id": rec["asset_id"],
                })
        if include_videos and v["url"]:
            base = os.path.basename(
                urllib.parse.urlparse(v["url"]).path) or "video.mp4"
            dest = os.path.join(out_dir, base)
            os.makedirs(out_dir, exist_ok=True)
            size = _curl_download(v["url"], dest, max_time=120)
            if size:
                rec = record_asset_rights(post, v["url"],
                                          article_id=article_id, slug=slug)
                result["assets"].append({
                    "path": dest, "kind": "video", "bytes": size,
                    "media_id": v["media_id"], "orig_url": v["url"],
                    "rights_asset_id": rec["asset_id"],
                })
    return result


# ── CLI ──────────────────────────────────────────────────────────

def _print_post(p):
    n_vid = len(p.get("videos") or [])
    print(f"  [{p['created_date'] or '?'}] {p['url']}")
    print(f"    {(p.get('text') or '')[:110].replace(chr(10), ' ')}")
    for ph in p.get("photos") or []:
        print(f"    PHOTO {ph['width']}x{ph['height']} {ph['orig_url']}")
    for v in p.get("videos") or []:
        print(f"    VIDEO {v['width']}x{v['height']} "
              f"({v['duration_s']}s) poster={v['poster_orig_url']}")
    if not p.get("photos") and not n_vid:
        print("    (no media)")


def main(argv):
    args = argv[1:]
    if "--discover" in args:
        limit = 10
        if "--limit" in args:
            limit = int(args[args.index("--limit") + 1])
        res = discover_recent(limit=limit, use_cache=False)
        print(f"discovery mode: {res['mode']}")
        for a in res["attempts"]:
            print(f"  path {a['path']}: {a['result']}")
        print(f"{len(res['posts'])} media-bearing/recent posts:")
        for p in res["posts"]:
            _print_post(p)
        return 0
    if "--fetch" in args:
        ref = args[args.index("--fetch") + 1]
        out = None
        if "--out" in args:
            out = args[args.index("--out") + 1]
        res = fetch_assets(ref, out_dir=out,
                           include_videos="--videos" in args)
        if not res["post"]:
            print(f"FETCH FAILED: {res.get('error')}")
            print(f"  attempts: {res['attempts']}")
            return 1
        _print_post(res["post"])
        for a in res["assets"]:
            print(f"  ✓ {a['kind']}: {a['path']} "
                  f"{a.get('width', '?')}x{a.get('height', '?')} "
                  f"hero_ok={a.get('hero_ok')} rights={a['rights_asset_id']}")
        for v in res["videos_noted"]:
            print(f"  ▸ video noted (not downloaded): {v['video_url']}")
        return 0
    if "--match" in args:
        query = args[args.index("--match") + 1]
        limit = 20
        if "--limit" in args:
            limit = int(args[args.index("--limit") + 1])
        res = discover_recent(limit=limit)
        hits = match_posts(res["posts"], query)
        print(f"query {query!r}: {len(hits)} match(es) "
              f"of {len(res['posts'])} discovered posts "
              f"(mode: {res['mode']})")
        for p, terms in hits:
            print(f"  matched {terms}")
            _print_post(p)
        return 0
    print(__doc__.split("Usage:")[1].strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
