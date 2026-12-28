#!/usr/bin/env python3
"""
Celebrity social watcher for The Videshi.

Kiran's scoped policy (2026-11-08): for a WHITELIST of celebrities
(pipeline/celeb-whitelist.json) we may do the NDTV model — take the
celebrity's OWN public Instagram posts and republish the updates as
our own branded carousels — under these guardrails:

  * whitelist only; the source is the celeb's own verified post
    (handle + verified flag re-checked on every fetch) — never fan
    accounts, paparazzi, or other outlets;
  * brand-collab / ad posts are skipped (marked seen, reason logged);
  * "📸 @<handle>" credit rides on the queue captions AND on the
    deck's closing slide, with the original post URL;
  * provenance for every staged photo set is appended to the image
    ledger (pipeline/.state/image-provenance.jsonl);
  * everything lands in the delayed-publish queue
    (social_queue.add_entry) — NOTHING is published here; Kiran
    vetoes the actual photos at a flush sitting, as with every
    other staged entry.

Articles on the site are untouched by this — they keep using
official embeds. Videos/reels are never downloaded; they are
recorded as reel candidates in the state file for Kiran to see.

Detection (rebuilt 2026-11-11 for the connector posts
regression): instagram-cli `posts` rows can no longer be trusted
beyond their URLs — a row may carry only platform/rank/source_app/
url, with username, verified, post_id, caption, created_at and
media_type stripped, and the shape flaps between backends. So:
the account is verified once per run via instagram-cli
`user-profile` (full data); candidate post URLs are taken in rank
order; and every new candidate is PROVEN through its public embed
page — the page's Username anchor must name the handle exactly,
and the caption is recovered from that page. Media (switched
2026-12-28): the logged-out embed page now serves only ~240px
renditions, so its photos all failed the 800px floor; frames are
sourced from the connected instagram-cli instead — the rich
saved-posts record when the backend populates its media URLs,
else the analytics top-post cover (verified full-res). A post
the CLI can serve no media for is skipped and the run report
says so. A post whose embed proof fails is left UNSEEN so the
next run retries it; a post the page proves belongs to a
different owner is rejected definitively (marked seen, loudly
logged).

State: pipeline/.state/celeb-watch-state.json
  {handle: {"seen_post_ids": [...], "reel_candidates": [...],
            "author_name": ..., "followers": ...}}
The first run for a handle SEEDS all currently-visible posts as
seen without staging anything (no backlog dump into the queue).

Usage:
  python3 -u celeb_social_watch.py              detect new + stage
  python3 -u celeb_social_watch.py --dry-run    detect + report only
  python3 -u celeb_social_watch.py --stage-post <post_id>
      stage one specific post even if already seen (sample/testing)
  python3 -u celeb_social_watch.py --make-reel <post_id>
      build a YouTube Short for one celeb post through the
      production reel chain (fact-check gate -> Reels v7 render ->
      frame QA, exactly as reel_produce.py drives them) and, only
      if every gate passes, upload it UNLISTED via
      reel_publish.py (sample protocol: Kiran reviews and flips
      it public himself). The reel's ground truth is the post's
      own caption; its photos are the post's own frames; the
      closing scene is the navy credit card. A gate hold stops
      the chain — nothing uploads.
"""
import argparse
import hashlib
import html as html_mod
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import social_card as sc          # noqa: E402  Cards v1 style/helpers
import social_queue               # noqa: E402

IG_CLI = "/opt/hatch/bin/instagram-cli"
IG_ACCOUNT_ID = "17841426005310230"        # @the.videshi
WHITELIST_FILE = HERE / "celeb-whitelist.json"
STATE_FILE = HERE / ".state" / "celeb-watch-state.json"
OUT_ROOT = HERE / ".state" / "celeb-cards"
LEDGER_PATH = HERE / ".state" / "image-provenance.jsonl"
SOURCE_TAG = "celeb-social-watch"

# Mobile UA is load-bearing: Instagram serves a logged-out checkpoint
# shell (no media) to desktop UAs from this box, but the real embed —
# caption + scontent media URLs — to an iPhone UA (verified 2026-11-08:
# desktop UA -> 512 KB shell with zero media; iPhone UA -> 291 KB with
# the carousel's media URLs).
BROWSER_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Version/17.0 Mobile/15E148 Safari/604.1")

MIN_LONG_SIDE = 800        # hard floor: frames below this are dropped
TARGET_LONG_SIDE = 1080    # preferred minimum where the post offers it
THREADS_TEXT_LIMIT = 500
FB_TEXT_LIMIT = 1000

# Brand-collab / ad markers (Kiran's rule: personal and festive
# updates are the genre; ads are not). Matched against the
# lowercased caption; a hit skips the post but marks it seen.
AD_MARKERS = ["#ad", "#sponsored", "#collab", "paid partnership",
              "in collaboration with", "use code", "% off", "shop now"]

VIDEO_MEDIA_TYPES = {"video", "reel", "clip"}

# Topical hashtag hooks (caption keyword -> tag). Capped so the
# total hashtag count never exceeds 4 including the name tag and
# #TheVideshi.
TOPIC_TAGS = [("diwali", "#Diwali"), ("birthday", "#HappyBirthday"),
              ("trailer", "#TrailerOut"), ("wedding", "#Wedding"),
              ("song", "#NewMusic"), ("festival", "#Festival"),
              ("movie", "#Cinema"), ("film", "#Cinema")]


# ── whitelist ─────────────────────────────────────────────────────
def load_whitelist(path=WHITELIST_FILE):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    entries = data.get("celebrities", [])
    out = []
    for e in entries:
        if not e.get("name"):
            continue
        out.append({"name": e["name"],
                    "handle": (e.get("handle") or "").strip().lstrip("@"),
                    "enabled": bool(e.get("enabled")),
                    "note": e.get("note") or ""})
    return out


def enabled_entries(entries):
    return [e for e in entries if e["enabled"] and e["handle"]]


# ── ad / collab filter ────────────────────────────────────────────
def ad_marker_in(caption):
    """Return the matched ad marker, or None for a clean caption."""
    low = (caption or "").lower()
    for marker in AD_MARKERS:
        if marker in low:
            return marker
    return None


# ── instagram-cli detection ───────────────────────────────────────
# CONNECTOR REGRESSION (2026-11-11): posts rows lost their
# authorship fields — see the module docstring. Nothing in a row
# is trusted beyond its URL (and its post_id when the row's own
# username attests it). Verification moved to user-profile;
# ownership + caption moved to the embed-page proof below.
IG_RATE_LIMITED = False


class IGRateLimitedError(RuntimeError):
    """instagram-cli reported a 429 — hard stop for the run."""


def _is_ig_rate_limit_text(text):
    low = (text or "").lower()
    return "429" in low or "too many requests" in low \
        or "rate limit" in low


def ig_cli_json(subcommand, extra_args, timeout=180):
    """Run one instagram-cli command -> parsed JSON dict.
    Raises RuntimeError on CLI/parse/provider failure and
    IGRateLimitedError on a 429 (which also sets IG_RATE_LIMITED,
    stopping every further IG call this run). Rate-limit detection
    is STRUCTURAL — the parsed provider_error object; raw output
    is scanned only when it is not JSON at all — the same
    discipline as enrich-on-publish.py's _ig_cli_json (payload
    substrings false-positive: post ids are long digit strings
    that can legitimately contain '429')."""
    global IG_RATE_LIMITED
    if IG_RATE_LIMITED:
        raise IGRateLimitedError("instagram-cli rate limited "
                                 "earlier this run")
    cmd = [IG_CLI, subcommand, "--account-id", IG_ACCOUNT_ID] \
        + list(extra_args)
    r = subprocess.run(cmd, capture_output=True, text=True,
                       timeout=timeout)
    try:
        start = r.stdout.find("{")
        data = json.loads(r.stdout[start:]) if start >= 0 else {}
        if not isinstance(data, dict):
            data = {}
    except (json.JSONDecodeError, TypeError):
        data = {}
    if not data:
        if _is_ig_rate_limit_text(f"{r.stdout}\n{r.stderr}"):
            IG_RATE_LIMITED = True
            raise IGRateLimitedError(
                "instagram-cli rate limit (429) — non-JSON output")
        raise RuntimeError(
            f"instagram-cli exit {r.returncode}, non-JSON output: "
            f"{(r.stderr or r.stdout)[:200]}")
    provider_error = data.get("provider_error") or data.get("error")
    if provider_error:
        err_text = json.dumps(provider_error)
        if _is_ig_rate_limit_text(err_text):
            IG_RATE_LIMITED = True
            raise IGRateLimitedError(
                f"instagram-cli rate limit (429): {err_text[:160]}")
        raise RuntimeError(f"instagram-cli error: {err_text[:200]}")
    if r.returncode != 0:
        raise RuntimeError(f"instagram-cli exit {r.returncode}: "
                           f"{(r.stderr or r.stdout)[:200]}")
    return data


def fetch_posts(handle, limit=5):
    """instagram-cli posts for one handle -> parsed JSON dict.
    Read-only; raises RuntimeError on failure, IGRateLimitedError
    on a 429. Callers must use the rows for their URLs only."""
    return ig_cli_json("posts", ["--username", handle,
                                 "--limit", str(limit)])


def fetch_profile(handle):
    """instagram-cli user-profile for one handle -> the profile
    dict, or None when the response carries no usable profile.
    user-profile still returns FULL data (verified included)."""
    data = ig_cli_json("user-profile", ["--username", handle])
    profiles = data.get("profiles") or []
    if profiles and isinstance(profiles[0], dict):
        return profiles[0]
    return None


def verify_profile(handle):
    """(ok, info) — the guardrail that replaces per-row author
    checks: ok only when user-profile returns this exact handle
    with a verified flag. info carries author_name/followers for
    the state file (the keys the posts rows used to provide).
    Fail-closed on any mismatch or fetch failure."""
    try:
        prof = fetch_profile(handle)
    except IGRateLimitedError:
        raise
    except Exception:
        return False, {}
    if not prof:
        return False, {}
    if (prof.get("username") or "").lower().lstrip("@") \
            != handle.lower():
        return False, {}
    if prof.get("is_verified") is not True \
            and prof.get("verified") is not True:
        return False, {}
    info = {"author_name": prof.get("name")
            or prof.get("full_name"),
            "followers": prof.get("follower_count")
            or prof.get("followers_count")
            or prof.get("followers")}
    return True, info


def is_feed_post(post):
    """True for real feed posts/reels. The posts response also
    carries story + highlight items (URLs under /stories/) — those
    are not posts and are never staged or treated as candidates."""
    return shortcode_from_url(post.get("url")) is not None


def _rank_key(row):
    try:
        return (0, int(row.get("rank")))
    except (TypeError, ValueError):
        return (1, 0)


def candidate_posts(data, handle):
    """Ordered post candidates from a posts response: feed-post
    rows sorted by rank (the connector's recency order — the
    embed page carries no timestamp, so rank is the only order),
    deduplicated by shortcode. A row whose username is present
    and names a DIFFERENT account is dropped outright (provably
    not this handle's); a row whose username matches lends its
    post_id. Stripped rows contribute only their URL."""
    rows = [p for p in (data.get("posts") or [])
            if isinstance(p, dict)]
    rows.sort(key=_rank_key)
    out, seen_sc = [], set()
    for row in rows:
        if not is_feed_post(row):
            continue
        url = row.get("url")
        sc = shortcode_from_url(url)
        if not sc or sc in seen_sc:
            continue
        username = (row.get("username") or "").lower()
        row_post_id = None
        if username:
            if username != handle.lower():
                continue
            if row.get("post_id"):
                row_post_id = str(row["post_id"])
        seen_sc.add(sc)
        out.append({"url": url, "shortcode": sc,
                    "row_post_id": row_post_id})
    return out


def canonical_post_id(cand):
    """The post's identity: the connector's numeric post_id when
    an attested row carried it (continuity with pre-regression
    state, slugs and queue entries), else the shortcode."""
    return cand.get("row_post_id") or cand["shortcode"]


def url_is_reel(url):
    return re.search(r"instagram\.com/reels?/", url or "") \
        is not None


# ── legacy identity bridge ────────────────────────────────────────
def legacy_shortcode_map(state):
    """{handle: {legacy numeric post_id: shortcode}} — built from
    the mappings that survive the regression: the state file's
    reel candidates (post_id + url pairs) and the provenance
    ledger's staged records (post_id + post_url). Used ONLY to
    recognize an already-processed post under its other identity
    — never as a source of posts to stage."""
    out = {}
    for handle, hs in (state or {}).items():
        if not isinstance(hs, dict):
            continue
        m = {}
        for cand in hs.get("reel_candidates") or []:
            sc = shortcode_from_url(cand.get("url"))
            if cand.get("post_id") and sc:
                m[str(cand["post_id"])] = sc
        if m:
            out[handle] = m
    try:
        with open(LEDGER_PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                handle = rec.get("handle")
                sc = shortcode_from_url(rec.get("post_url"))
                if handle and rec.get("post_id") and sc:
                    out.setdefault(handle, {})[
                        str(rec["post_id"])] = sc
    except FileNotFoundError:
        pass
    return out


def candidate_seen(seen, bridge_for_handle, cand):
    """True when this candidate was already processed under
    EITHER identity — its own canonical id, its shortcode, or a
    legacy numeric id the bridge maps to its shortcode."""
    if canonical_post_id(cand) in seen or cand["shortcode"] in seen:
        return True
    pid = cand.get("row_post_id")
    if pid and bridge_for_handle.get(pid) == cand["shortcode"]:
        return True
    mapped = {bridge_for_handle[x] for x in seen
              if x in bridge_for_handle}
    return cand["shortcode"] in mapped


def mark_candidate_seen(seen, cand):
    """Record a processed candidate under every identity known
    for it, so later runs recognize it in either row shape."""
    seen.add(cand["shortcode"])
    if cand.get("row_post_id"):
        seen.add(str(cand["row_post_id"]))


# ── embed-page media extraction ───────────────────────────────────
# Retained for the embed parser tests and as a record of the old
# frame source; download_frames no longer uses it (the embed now
# serves only ~240px renditions — frames come from the CLI, see
# "CLI media sourcing" below). The embed page itself is still
# fetched for the ownership + caption proof.
_SCONTENT_RE = re.compile(r"https?://[^\"'\\<>\s]+?\.jpg[^\"'\\<>\s]*")
_SIZE_RE = re.compile(r"[?&]stp=dst-jpg_e35_s(\d+)x(\d+)")
_SIZE_PATH_RE = re.compile(r"/s(\d+)x(\d+)/")
_STEM_RE = re.compile(r"/([A-Za-z0-9._-]+?)_n\.jpg")


def _url_size(url):
    # Rendition sizes live in the stp parameter in several shapes:
    # dst-jpg_e35_s640x640, dst-jpg_e35_p1080x1080 (portrait box),
    # and crop-prefixed c0.512.3072.3072a_dst-jpg_e35_s1080x1080.
    # Scan the whole stp value for [sp]<w>x<h> tokens and take the
    # largest; fall back to a /s<w>x<h>/ path segment.
    m = re.search(r"[?&]stp=([^&]+)", url)
    if m:
        sizes = re.findall(r"[sp](\d{3,4})x(\d{3,4})", m.group(1))
        if sizes:
            return max(((int(w), int(h)) for w, h in sizes),
                       key=lambda s: s[0] * s[1])
    m = _SIZE_PATH_RE.search(url)
    if m:
        return int(m.group(1)), int(m.group(2))
    return (0, 0)


def extract_scontent_photos(page_html):
    """Group every scontent .jpg URL in an embed page by media
    filename stem (the part before '_n.jpg') and pick the largest
    s<w>x<h> variant per photo. Returns an ordered list of
    {"stem", "url", "width", "height"} — order = first appearance
    of the stem in the page (the carousel order)."""
    text = html_mod.unescape(page_html or "")
    # The embed page embeds its media JSON with JSON escapes — the
    # full-size variants only become matchable URLs after unescaping
    # them too (verified 2026-11-08: without this, the picker saw
    # only the small srcset renditions and every frame failed the
    # resolution floor).
    text = (text.replace("\\u0026", "&").replace("\\u002F", "/")
            .replace("\\/", "/"))
    best = {}
    order = []
    for m in _SCONTENT_RE.finditer(text):
        url = m.group(0)
        if "scontent" not in url:
            continue
        # Post media lives under t51.82787-15; the author's profile
        # picture (t51.82787-19) is also an scontent .jpg in the page
        # and must never become a "frame".
        if "t51.82787-15" not in url:
            continue
        sm = _STEM_RE.search(url)
        if not sm:
            continue
        stem = sm.group(1)
        w, h = _url_size(url)
        if stem not in best:
            best[stem] = {"stem": stem, "url": url,
                          "width": w, "height": h}
            order.append(stem)
        else:
            cur = best[stem]
            if (w * h, max(w, h)) > (cur["width"] * cur["height"],
                                     max(cur["width"], cur["height"])):
                best[stem] = {"stem": stem, "url": url,
                              "width": w, "height": h}
    return [best[s] for s in order]


def curl_text(url, timeout=60):
    r = subprocess.run(
        ["curl", "-sSL", "-A", BROWSER_UA, "--max-time", str(timeout),
         url], capture_output=True, text=True, timeout=timeout + 30)
    if r.returncode != 0:
        raise RuntimeError(f"curl failed for {url}: {r.stderr[:200]}")
    return r.stdout


def curl_download(url, dest, timeout=120):
    r = subprocess.run(
        ["curl", "-sSL", "-A", BROWSER_UA, "--max-time", str(timeout),
         "-o", str(dest), url],
        capture_output=True, text=True, timeout=timeout + 30)
    if r.returncode != 0 or not Path(dest).exists() \
            or Path(dest).stat().st_size < 5000:
        raise RuntimeError(f"download failed for {url}: "
                           f"{r.stderr[:160]}")


def shortcode_from_url(url):
    m = re.search(r"instagram\.com/(?:p|reel)/([^/?#]+)", url or "")
    return m.group(1) if m else None


# ── embed-page proof (owner + caption) ────────────────────────────
def parse_ig_embed_page(page_html):
    """(owner_handle, caption) from an embed/captioned page.
    Owner comes from the Username anchor (the CaptionUsername
    anchor as fallback); the caption is the Caption block's text
    with tags stripped and entities unescaped. Returns
    (None, "") when the page carries no provable owner.

    Mirrored from enrich-on-publish.py's parse_ig_embed_page
    (the parser its handle derivation proved in production,
    commit e6790bfa6) rather than imported: this watcher is a
    standalone cron script and its network-free tests must not
    pull in the enricher's import graph (social_registry, env
    loading, the YouTube/X machinery). The one deliberate
    deviation is whitespace — line breaks are preserved (the
    enricher collapses them) because the watcher's headline,
    excerpt and reel-script composition is line-based; the
    proof-relevant extraction (owner anchors, Caption block) is
    byte-identical."""
    if not page_html:
        return None, ""
    owner = None
    m = re.search(r'class="Username"\s+href="https://www\.instagram'
                  r'\.com/([^/"?]+)/', page_html)
    if not m:
        m = re.search(r'class="CaptionUsername"\s+href="https://www'
                      r'\.instagram\.com/([^/"?]+)/', page_html)
    if m:
        owner = m.group(1).lower()
    caption = ""
    cm = re.search(r'<div class="Caption">(.*?)(?:<div class='
                   r'"CaptionComments"|<div class="Footer"|</div>'
                   r'\s*</div>)', page_html, re.S)
    if cm:
        frag = cm.group(1)
        frag = re.sub(r'<a class="CaptionUsername".*?</a>', " ",
                      frag, flags=re.S)
        frag = re.sub(r"<br\s*/?>", "\n", frag)
        frag = re.sub(r"<[^>]+>", " ", frag)
        lines = [re.sub(r"\s+", " ", ln).strip()
                 for ln in html_mod.unescape(frag).splitlines()]
        caption = "\n".join(ln for ln in lines if ln)
    return owner, caption


def fetch_embed_page(shortcode):
    """The post's public embed page (curl, iPhone UA), or "" on
    any failure — a failed proof fetch is a retry-next-run
    outcome, never a pass."""
    try:
        return curl_text(
            f"https://www.instagram.com/p/{shortcode}"
            f"/embed/captioned/")
    except Exception:
        return ""


def prove_candidate(handle, cand):
    """Prove one candidate post through its embed page.
    Returns (status, payload):
      ("ok", post)        the page's owner IS `handle`; post is
                          the full post dict (canonical post_id,
                          url, caption recovered from the page,
                          media kind derived from the URL, and the
                          fetched page riding as _embed_html so
                          download_frames reuses it — one fetch
                          per post).
      ("retry", reason)   the fetch failed or the page carried
                          no provable owner — NOT a verdict; the
                          caller must leave the post unseen.
      ("mismatch", owner) the page proves a DIFFERENT owner —
                          definitively not this handle's post."""
    page = fetch_embed_page(cand["shortcode"])
    if not page:
        return "retry", "embed page fetch failed"
    owner, caption = parse_ig_embed_page(page)
    if owner is None:
        return "retry", "embed page carried no provable owner"
    if owner != handle.lower():
        return "mismatch", owner
    post = {"post_id": canonical_post_id(cand),
            "url": cand["url"],
            "handle": handle,
            "post_caption": caption,
            "media_type": "reel" if url_is_reel(cand["url"])
            else "photo",
            "_embed_html": page}
    return "ok", post


# ── CLI media sourcing (frames) ─────────────────────────────────
# Sourcing switched 2026-12-28 (Kiran's pre-launch reliability
# pass): the logged-out embed page now serves only ~240px
# renditions of a post's photos, so every frame failed the
# MIN_LONG_SIDE floor and photo posts skipped as no-frames
# (2026-12-27 run: 6 posts across SRK / Salman / Deepika /
# Allu Arjun / Rashmika / Anil Kapoor). Frames now come from
# the connected instagram-cli (authenticated as @the.videshi),
# READ-ONLY — the watcher never writes to the account (the
# CLI's save route was rejected for this: global unsaving is
# unsupported, so saved media would accumulate on the account):
#   1. the rich saved-posts record, when the post is already
#      in the account's saved collection and the backend
#      populates its media_url / carousel children — every
#      frame full-res;
#   2. the analytics top-post cover — when the post is the
#      account's most-liked of the window, its media_url is a
#      verified full-res original (SRK Christmas post: the CLI
#      served 1280x1707 where the embed served 240x240).
# The embed page is still fetched by prove_candidate — for the
# ownership + caption PROOF only; it no longer sources frames.
# A post the CLI can serve no media for returns no frames and
# stays unseen for the next run, exactly as a no-media embed
# did. The floor and the download path are unchanged.


def _cli_media_id(post):
    """Numeric IG media id for the post: the canonical post_id
    when it is numeric, else resolved from the shortcode via the
    CLI `post` read. None when unresolvable."""
    pid = str(post.get("post_id") or "")
    if pid.isdigit():
        return pid
    sc = shortcode_from_url(post.get("url"))
    if not sc:
        return None
    try:
        data = ig_cli_json("post", ["--id", sc])
    except Exception:
        return None
    rows = data.get("posts") or []
    if rows and str(rows[0].get("post_id") or "").isdigit():
        return str(rows[0]["post_id"])
    return None


def _media_urls_from_record(rec):
    """Ordered full-res image URLs from a rich CLI media record
    (saved-posts shape): the record's own media_url first, then
    carousel children in order (top-level carousel_children and
    unified_media.children). Author/profile pictures are never
    collected. Deduped by filename stem."""
    urls, seen = [], set()

    def stem(u):
        m = _STEM_RE.search(u or "")
        return m.group(1) if m else (u or "")

    def take(u):
        if isinstance(u, str) and "scontent" in u and ".jpg" in u \
                and "t51.2885-19" not in u \
                and "t51.82787-19" not in u and stem(u) not in seen:
            seen.add(stem(u))
            urls.append(u)

    if not isinstance(rec, dict):
        return urls
    take(rec.get("media_url"))
    children = list(rec.get("carousel_children") or [])
    um = rec.get("unified_media") or {}
    if isinstance(um, dict):
        take(um.get("media_url"))
        children += list(um.get("children") or [])
    for ch in children:
        if isinstance(ch, dict):
            take(ch.get("media_url"))
            take(ch.get("display_url"))
    return urls


def _cli_saved_media_urls(media_id):
    """Full-res media URLs for one post from its CLI saved-posts
    record — READ-ONLY, and only when the post is already in the
    connected account's saved collection (the watcher never
    saves on the account's behalf: the CLI cannot globally
    unsave, so watcher saves would accumulate there). Returns
    (urls, note); an absent record or unpopulated media fields
    (the connector backend flaps) yields no URLs."""
    try:
        data = ig_cli_json("saved-posts", ["--limit", "50"])
    except Exception as e:
        return [], f"CLI saved-posts read failed: {e}"
    for rec in data.get("posts") or []:
        if str(rec.get("media_id")) == str(media_id):
            return _media_urls_from_record(rec), ""
    return [], "post not in the account's saved collection"


def _cli_top_post_media_url(handle, media_id):
    """Full-res cover URL via CLI analytics-top-post when this
    post is the account's most-liked in the window; else None."""
    if not handle:
        return None
    try:
        data = ig_cli_json("analytics-top-post",
                           ["--username", handle, "--days", "30"])
    except Exception:
        return None
    for acc in data.get("accounts") or []:
        if str(acc.get("media_id")) == str(media_id) \
                and acc.get("media_url"):
            return acc["media_url"]
    return None


def cli_frame_urls(post):
    """All full-res photo URLs the connected instagram-cli can
    give for this post, in post order. (urls, source_note)"""
    media_id = _cli_media_id(post)
    if not media_id:
        return [], "no numeric media id resolvable via the CLI"
    urls, note = _cli_saved_media_urls(media_id)
    if urls:
        return urls, f"instagram-cli saved-posts ({len(urls)} media)"
    cover = _cli_top_post_media_url(post.get("handle"), media_id)
    if cover:
        return [cover], "instagram-cli analytics-top-post cover"
    return [], (note or "instagram-cli returned no media URLs "
                "for this post")


def download_frames(post):
    """Download the post's photos via the connected instagram-cli.
    Returns (frames, note): frames is a list of PIL Images (RGB)
    that clear the size floor; note explains an empty result.
    The embed page prove_candidate fetched rides on
    post['_embed_html'] — it is proof only now and is discarded
    here, never a frame source."""
    shortcode = shortcode_from_url(post.get("url"))
    if not shortcode:
        return [], f"no shortcode in post url {post.get('url')!r}"
    post.pop("_embed_html", None)
    urls, source = cli_frame_urls(post)
    if not urls:
        return [], (f"instagram-cli gave no media for "
                    f"{shortcode}: {source}")
    tmp = OUT_ROOT / ".download-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    frames, dropped = [], []
    for i, url in enumerate(urls):
        dest = tmp / f"{shortcode}-{i}.jpg"
        try:
            curl_download(url, dest)
            img = Image.open(dest)
            from PIL import ImageOps
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.load()
        except Exception as e:
            dropped.append(f"frame {i}: {e}")
            continue
        long_side = max(img.size)
        if long_side < MIN_LONG_SIDE:
            dropped.append(f"frame {i}: {img.size[0]}x{img.size[1]} "
                           f"below {MIN_LONG_SIDE}px floor")
            continue
        frames.append(img)
    note = "; ".join(dropped)
    return frames, note


# ── text composition (no invented facts — caption-derived only) ──
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿️‍]+")
_HASHTAG_RE = re.compile(r"#\w+")


def clean_text(text):
    t = _EMOJI_RE.sub("", text or "")
    t = t.replace(" ", " ")
    return re.sub(r"\s+", " ", t).strip()


def caption_first_line(caption):
    for line in (caption or "").splitlines():
        line = clean_text(_HASHTAG_RE.sub("", line))
        if len(line) >= 8:
            return line
    return ""


def caption_excerpt(caption, limit=200):
    para = ""
    for chunk in re.split(r"\n\s*\n", caption or ""):
        para = clean_text(_HASHTAG_RE.sub("", chunk))
        if para:
            break
    if len(para) > limit:
        para = para[:limit].rsplit(" ", 1)[0] + "…"
    return para


def derive_headline(name, caption):
    """A short factual headline from the caption's own first line —
    the celebrity's words, never an invented claim. Falls back to a
    plain factual label when the caption carries no usable line."""
    line = caption_first_line(caption)
    if line:
        if len(line) > 110:
            line = line[:110].rsplit(" ", 1)[0] + "…"
        return line
    return f"{name} shares a new post"


def hashtags_for(name, caption):
    tags = ["#" + re.sub(r"[^A-Za-z0-9]", "", name), "#TheVideshi"]
    low = (caption or "").lower()
    for key, tag in TOPIC_TAGS:
        if key in low and tag not in tags:
            tags.append(tag)
        if len(tags) >= 4:
            break
    return tags[:4]


def compose_caption(name, handle, caption, post_url, channel):
    """Queue caption: factual line + mandatory handle credit +
    hashtags (max 4). Facebook additionally carries the original
    post URL in the text."""
    excerpt = caption_excerpt(caption)
    factual = f"{name}: {excerpt}" if excerpt \
        else f"New update from {name} (@{handle})"
    credit = f"📸 @{handle} on Instagram"
    parts = [factual, credit]
    if channel == "facebook":
        parts.append(f"Original post: {post_url}")
    parts.append(" ".join(hashtags_for(name, caption)))
    text = "\n\n".join(parts)
    limit = THREADS_TEXT_LIMIT if channel == "threads" else FB_TEXT_LIMIT
    if len(text) > limit:
        room = limit - (len(text) - len(factual))
        factual = factual[:max(40, room - 1)].rsplit(" ", 1)[0] + "…"
        parts[0] = factual
        text = "\n\n".join(parts)
    return text


# ── rendering (Cards v1 via social_card helpers) ──────────────────
def kicker_for_name(name):
    return clean_text(name).upper()


def render_hook(img, headline, kicker):
    track, _scale, _note = sc.choose_track(*img.size)
    if track == "full-bleed":
        card, _info = sc.render_full_bleed(img, headline, kicker)
        return card, "full-bleed"
    card, _info = sc.render_backdrop(img, headline, kicker)
    return card, "backdrop"


def render_middle_photo(img, pos, total):
    """A plain photo slide: cover-crop to the 4:5 canvas, small
    brand chip, discreet position marker."""
    fx, fy, _m = sc.focal_anchor(img)
    card, _scale = sc.cover_crop(img, fx, fy)
    sc.brand_chip(card, 48, 44)
    sc._position_marker(ImageDraw.Draw(card), pos, total)
    return card


def render_credit_closer(name, handle, caption, post_url, pos, total):
    """Navy closer: handle credit, caption excerpt, original URL."""
    card = Image.new("RGB", (sc.W, sc.H), sc.NAVY)
    sc.brand_mark_v(card)
    d = ImageDraw.Draw(card)
    y = 300
    sc.draw_tracked(d, (sc.M, y), "PHOTO CREDIT",
                    sc.inter(sc.KICKER_SIZE, "700"),
                    sc.KICKER_TRACKING, sc.GOLD)
    y += sc.KICKER_TO_RULE
    d.rectangle((sc.M, y, sc.M + sc.RULE_W, y + sc.RULE_H), fill=sc.GOLD)
    y += sc.RULE_TO_HEADLINE + 10
    font, lines, size, _tr = sc.fit_headline(
        d, f"@{handle}", sc.CW, max_lines=2, start=64, floor=44)
    for ln in lines:
        d.text((sc.M, y), ln, font=font, fill=sc.WHITE)
        y += int(size * sc.LINE_RATIO)
    excerpt = caption_excerpt(caption, limit=280)
    if excerpt:
        y += 26
        ef = sc.inter(30, "400")
        for ln in sc.wrap(d, excerpt, ef, sc.CW):
            d.text((sc.M, y), ln, font=ef, fill=(214, 219, 228))
            y += 42
    y += 34
    uf = sc.inter(27, "600")
    for ln in sc.wrap(d, post_url, uf, sc.CW):
        d.text((sc.M, y), ln, font=uf, fill=sc.GOLD)
        y += 38
    sc._position_marker(ImageDraw.Draw(card), pos, total)
    return card


def render_deck(celeb, post, frames):
    """Render the full slide set for one post into
    .state/celeb-cards/<handle>-<post_id>/. Returns
    (card_files, card_texts, card_track)."""
    handle, name = celeb["handle"], celeb["name"]
    post_id = str(post.get("post_id"))
    out_dir = OUT_ROOT / f"{handle}-{post_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    headline = derive_headline(name, post.get("post_caption"))
    kicker = kicker_for_name(name)
    total = len(frames) + 1
    card_files, card_texts = [], []

    hook, track = render_hook(frames[0], headline, kicker)
    p = out_dir / "card-1.png"
    hook.save(p)
    card_files.append(str(p))
    card_texts.append(headline)

    for i, img in enumerate(frames[1:], start=2):
        card = render_middle_photo(img, i, total)
        p = out_dir / f"card-{i}.png"
        card.save(p)
        card_files.append(str(p))
        card_texts.append(
            f"Photo {i - 1} from @{handle}'s Instagram post")

    closer = render_credit_closer(name, handle,
                                  post.get("post_caption"),
                                  post.get("url"), total, total)
    p = out_dir / f"card-{total}.png"
    closer.save(p)
    card_files.append(str(p))
    card_texts.append(f"📸 @{handle} on Instagram — {post.get('url')}")
    return card_files, card_texts, track


# ── provenance ────────────────────────────────────────────────────
def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def append_provenance(celeb, post, card_files):
    """One JSONL record per staged photo set, in the image
    ledger's style (append with flock, same file the ledger uses)."""
    record = {
        "source": "celeb_own_post",
        "celeb": celeb["name"],
        "handle": celeb["handle"],
        "post_id": str(post.get("post_id")),
        "post_url": post.get("url"),
        "slug": f"celeb-{celeb['handle']}-{post.get('post_id')}",
        "files": [{"path": p, "sha256": file_sha256(p)}
                  for p in card_files],
        "staged_at": datetime.now(timezone.utc).isoformat(),
        "staged_by": SOURCE_TAG,
    }
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False)
    import fcntl
    with open(LEDGER_PATH, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(line + "\n")
        fcntl.flock(f, fcntl.LOCK_UN)
    return record


# ── hook face-completeness check ──────────────────────────────────
# Kiran's order (2026-11-09) after the Anil Kapoor birthday deck
# published with Harsh's face sliced at the photo's bottom edge:
# a celeb hook card may stage only when a detected face survives
# the hook render COMPLETE. The watcher's frame 1 of that post
# (992x992) shows only a forehead — YuNet finds no face in it at
# all — and the renderer's own focal fallback quietly centred a
# saliency guess instead. The check below runs BEFORE any entry
# is staged (deck + IG single card both derive from this hook
# render) and fails closed: a cut face, no detectable face, or a
# detector problem all skip the post, marked seen with the reason
# in the run report — the same recording pattern as ad skips.

def detect_hook_faces(img):
    """All faces in a PIL image via the pipeline's shared detector
    (reel_renderer.yunet_faces — YuNet at the pipeline's standard
    0.6 threshold, the detector the card/reel renderers use; Haar
    all-faces only when YuNet itself is unavailable, mirroring
    reel_renderer's wholesale-fallback rule — Haar is never
    consulted on a YuNet 'no face' answer).
    Returns (faces, method): faces is a list of (x, y, w, h) in
    SOURCE pixels (possibly empty — a real 'no face' answer), or
    None when detection is unavailable/errored."""
    try:
        import numpy as np
        import reel_renderer as rr
    except Exception:
        return None, "detector import failed"
    if img.mode != "RGB":
        img = img.convert("RGB")
    arr = np.array(img)
    h, w = arr.shape[:2]
    scale = 1.0
    if max(h, w) > 800:
        # Same <=800px detection resize detect_face_box uses.
        scale = 800 / max(h, w)
        try:
            import cv2
            arr = cv2.resize(arr, (int(w * scale), int(h * scale)))
        except Exception:
            return None, "detection resize failed"
    try:
        faces = rr.yunet_faces(arr)
    except Exception:
        faces = None
    if faces is not None:
        return [tuple(float(v) / scale for v in f[:4])
                for f in faces], "yunet"
    # YuNet unavailable -> Haar all-faces fallback (frontal, then
    # profile), exactly reel_renderer's fallback circumstances.
    try:
        import cv2
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        sh, sw = gray.shape[:2]
        min_size = (int(sw * 0.04), int(sh * 0.04))
        for name in ("haarcascade_frontalface_default.xml",
                     "haarcascade_profileface.xml"):
            cascade = cv2.CascadeClassifier(
                cv2.data.haarcascades + name)
            found = cascade.detectMultiScale(
                gray, scaleFactor=1.1, minNeighbors=5,
                minSize=min_size)
            if len(found) > 0:
                return [tuple(float(v) / scale for v in f)
                        for f in found], f"haar:{name}"
        return [], "haar (yunet unavailable)"
    except Exception:
        return None, "no detector available (yunet + haar failed)"


def hook_crop_window(w, h, fx=0.5, fy=0.5):
    """(window, track): the source-pixel window (x0, y0, x1, y1)
    of the hook photo that survives render_hook. For the
    full-bleed track this is social_card.cover_crop's window for
    anchor (fx, fy) — the math mirrors cover_crop exactly. For
    the backdrop track the whole photo is placed (scaled, never
    cropped), so the window is the full frame."""
    track, _scale, _note = sc.choose_track(w, h)
    if track != "full-bleed":
        return (0.0, 0.0, float(w), float(h)), track
    if w >= h * 0.8:
        win_w, win_h = int(h * 0.8), h
        x0 = min(max(int(fx * w - win_w / 2), 0), w - win_w)
        y0 = 0
    else:
        win_w, win_h = w, int(w / 0.8)
        x0 = 0
        y0 = min(max(int(fy * h - win_h / 2), 0), h - win_h)
    return (float(x0), float(y0), float(x0 + win_w),
            float(y0 + win_h)), track


def evaluate_face_completeness(faces, window):
    """Pure completeness test: (ok, reason). Staging requires the
    largest detected face FULLY inside the hook crop window (which
    also satisfies 'at least one face fully inside'); a face the
    crop slices, or no detectable face at all, refuses."""
    x0, y0, x1, y1 = window
    eps = 1.0

    def inside(b):
        bx, by, bw, bh = b
        return (bx >= x0 - eps and by >= y0 - eps
                and bx + bw <= x1 + eps and by + bh <= y1 + eps)

    if not faces:
        return False, "no face detected in the hook photo"
    largest = max(faces, key=lambda b: b[2] * b[3])
    if not inside(largest):
        return False, (
            f"largest face {tuple(round(v) for v in largest)} is "
            f"cut by the hook crop window "
            f"{tuple(round(v) for v in window)}")
    if not any(inside(b) for b in faces):
        return False, ("no detected face is fully inside the "
                       "hook crop window")
    return True, (f"{len(faces)} face(s) detected, largest fully "
                  f"inside the hook crop window")


def hook_face_check(img, detector=None):
    """(ok, reason) for the hook photo's render treatment: detect
    faces, apply the renderer's crop transform (the same focal
    anchor render_full_bleed will use), and test completeness.
    Fail-closed: a detector problem is a skip whose reason names
    it — never a silent pass."""
    detector = detector or detect_hook_faces
    faces, method = detector(img)
    if faces is None:
        return False, f"face check unavailable: {method}"
    w, h = img.size
    track, _s, _n = sc.choose_track(w, h)
    fx = fy = 0.5
    if track == "full-bleed":
        fx, fy, _m = sc.focal_anchor(img)
    window, _t = hook_crop_window(w, h, fx, fy)
    ok, reason = evaluate_face_completeness(faces, window)
    return ok, f"{reason} [detector: {method}, track: {track}]"


# ── staging ───────────────────────────────────────────────────────
def queue_entries(celeb, post, card_files, card_texts, card_track):
    handle, name = celeb["handle"], celeb["name"]
    post_id = str(post.get("post_id"))
    slug = f"celeb-{handle}-{post_id}"
    headline = derive_headline(name, post.get("post_caption"))
    caption = post.get("post_caption")
    post_url = post.get("url")
    base = {"kind": "article_post", "slug": slug, "headline": headline,
            "image_url": None, "card_file": card_files[0],
            "card_files": card_files, "card_texts": card_texts,
            "card_track": card_track, "media_file": None,
            "cover_file": None, "alt_text": headline,
            "source": SOURCE_TAG}
    entries = []
    fb = dict(base, channel="facebook",
              text=compose_caption(name, handle, caption, post_url,
                                   "facebook"),
              link=post_url)
    entries.append(fb)
    th = dict(base, channel="threads",
              text=compose_caption(name, handle, caption, post_url,
                                   "threads"),
              link=post_url, with_link=True)
    entries.append(th)
    # Instagram: the flush's proven IG article shape is a single
    # card (publish_ig_article posts card_file only — IG stays
    # single-card per social_queue's field contract), so the IG
    # entry mirrors the deck entry with the hook card as card_file.
    ig = dict(base, channel="instagram",
              text=compose_caption(name, handle, caption, post_url,
                                   "instagram"),
              link=None)
    entries.append(ig)
    return entries


def stage_post(celeb, post, dry_run, report):
    """Full path for one photo post: ad filter -> download ->
    hook face-completeness check -> render -> stage
    FB+Threads+IG -> provenance. Returns one of
    'staged' / 'ad-skip' / 'no-frames' / 'face-skip' / 'dry-run'."""
    handle = celeb["handle"]
    post_id = str(post.get("post_id"))
    marker = ad_marker_in(post.get("post_caption"))
    if marker:
        report["skipped_ads"].append(
            f"{handle}/{post_id}: ad marker {marker!r}")
        return "ad-skip"
    frames, note = download_frames(post)
    if note:
        report.setdefault("notes", []).append(f"{handle}/{post_id}: {note}")
    if not frames:
        report["no_frames"].append(f"{handle}/{post_id}")
        return "no-frames"
    face_ok, face_reason = hook_face_check(frames[0])
    if not face_ok:
        report.setdefault("skipped_face", []).append(
            f"{handle}/{post_id}: {face_reason}")
        return "face-skip"
    if dry_run:
        report["would_stage"].append(f"{handle}/{post_id} "
                                     f"({len(frames)} photos)")
        return "dry-run"
    card_files, card_texts, track = render_deck(celeb, post, frames)
    staged_ids = []
    for entry in queue_entries(celeb, post, card_files, card_texts,
                               track):
        if social_queue.add_entry(entry):
            staged_ids.append(f"{entry['channel']}:{entry['id']}")
    append_provenance(celeb, post, card_files)
    report["staged"].append(
        f"{handle}/{post_id}: {len(card_files)} slides "
        f"({track}) -> {', '.join(staged_ids) or 'already queued'}")
    return "staged"


# ── YouTube Short (production reel chain, caption as ground truth) ──
# The celeb reel is NOT a fork: the spec is built in the exact
# reel_produce.py shape, the gates are reel_factcheck.run_gate and
# reel_frame_qa.run_qa called the way reel_produce.main calls them,
# the render goes through reel_produce.render (Reels v7), and the
# upload goes through reel_publish.publish(..., unlisted=True).
# Differences from an article reel, all forced by the source:
#   * ground truth = the post's own caption (+ a source line
#     naming the author/handle/URL — the post's own metadata);
#   * images = the post's own downloaded frames only (no
#     supplementary sourcing ladder — outside pictures have no
#     place in a celeb-update reel);
#   * the article "category" carries the celeb's name, because in
#     the v7 hook scene the category slot IS the kicker pill —
#     the carousel puts the celeb's name in that slot too;
#   * the payoff (the v7 navy closer) carries the photo credit +
#     the original post URL, mirroring the deck's closer card.
REEL_RUNS_DIR = HERE / "reel-runs"
MUSIC_DIR = HERE / "music"
REEL_STAGE = "navy"            # celeb reels use the navy stage
BANNED_MUSIC = {"anthemic-triumph-eternal-hope.mp3"}
# Full-length beds only (the -15s/-30s/-20s cuts are for other
# formats); news beds are wrong for a celeb update by genre.
_MUSIC_VARIANT_RE = re.compile(r"-(15|20|30)s\.mp3$")
_MUSIC_EXCLUDE_PREFIXES = ("breaking-", "pixabay-breaking",
                           "tech-corporate", "dramatic-")
# Festive/topic anchors for the stat grid: keyword -> on-screen
# big text. Only anchors literally present in the caption are
# used; labels are the caption's own sentences.
REEL_ANCHORS = [("homam", "HOMAM"), ("diwali", "DIWALI"),
                ("japan", "JAPAN"), ("birthday", "BIRTHDAY"),
                ("wedding", "WEDDING"), ("holi", "HOLI"),
                ("christmas", "CHRISTMAS"), ("new year", "NEW YEAR"),
                ("pongal", "PONGAL"), ("onam", "ONAM"),
                ("eid", "EID"), ("anniversary", "ANNIVERSARY")]


def caption_sentences(caption):
    """The caption as a list of cleaned sentences (emoji and
    hashtags stripped, the celeb's own words otherwise intact).
    Lines are split FIRST: Instagram captions carry no sentence
    punctuation between their lines, and collapsing the whole
    caption to one blob sentence starves every downstream
    derivation (sub, bullets, labels) into invented fallbacks —
    the first sample's fact-check hold was exactly that."""
    out = []
    for line in (caption or "").splitlines():
        text = clean_text(_HASHTAG_RE.sub("", line))
        for part in re.split(r"(?<=[.!?])\s+", text):
            part = part.strip()
            if len(part) >= 8:
                out.append(part)
    return out


def _anchor_label(sentences, key):
    """A short label for one stat-grid anchor: the word window
    around the anchor's first occurrence in the caption (the
    celeb's own words, never a paraphrase)."""
    for s in sentences:
        words = s.split()
        for i, w in enumerate(words):
            if key in w.lower().strip("(),.!?"):
                lo = max(0, i - 4)
                window = " ".join(words[lo:i + 5])
                window = window.strip(" ,;()")
                return _trim(window, 90)
    return ""


def _trim(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"


def reel_slug(celeb, post):
    return f"celeb-{celeb['handle']}-{post.get('post_id')}"


def build_reel_article(celeb, post):
    """The reel_factcheck 'article' for a celeb post: headline +
    subheadline derived from the caption, body = the caption
    verbatim plus the source line (the post's own metadata:
    author name, handle, URL). Nothing else is asserted."""
    name, handle = celeb["name"], celeb["handle"]
    caption = post.get("post_caption")
    body = (caption or "").strip()
    source_line = (f"Source: {name} (@{handle}) on Instagram — "
                   f"{post.get('url')}")
    if body:
        body = body + "\n\n" + source_line
    else:
        body = source_line
    return {
        "id": None,
        "slug": reel_slug(celeb, post),
        "headline": derive_headline(name, caption),
        "subheadline": caption_excerpt(caption, limit=160),
        # v7 renders the category as the hook scene's kicker pill;
        # for a celeb reel the kicker is the celeb's name (the
        # same choice the carousel deck makes).
        "category": name.lower().replace(" ", "-"),
        "body": body,
        "image_url": post.get("url"),
        "tags": [],
        "sources": [{"name": f"@{handle} on Instagram",
                     "url": post.get("url")}],
    }


def _reel_anchors(caption):
    low = (caption or "").lower()
    found = []
    for key, big in REEL_ANCHORS:
        if key in low and big not in [b for _k, b in found]:
            found.append((key, big))
    return found


def build_reel_script(celeb, post):
    """The reel_produce-shaped script for a celeb post. Every
    on-screen string is built ONLY from the post's caption (plus
    the fixed credit template on the closer)."""
    name, handle = celeb["name"], celeb["handle"]
    caption = post.get("post_caption")
    sentences = caption_sentences(caption)
    first = caption_first_line(caption) \
        or f"{name} shares a new post"
    summary = _trim(" ".join(sentences), 260) if sentences else first
    anchors = _reel_anchors(caption)

    # Hero stat scene: the caption's signature term if it has one
    # (a parenthesised ritual/festival term), else its first
    # anchor, else the update itself.
    paren = re.search(r"([A-Za-z]+)\s*\(([^)]+)\)", caption or "")
    if paren:
        big = f"{paren.group(1).upper()} ({paren.group(2).upper()})"
    elif anchors:
        big = anchors[0][1]
    else:
        big = "NEW POST"
    # Sub: the caption's second sentence. NEVER an invented
    # fallback — a builder-written sentence ("X's latest update
    # on Instagram") is precisely what the fact-check gate held
    # on the first sample (ungrounded possessive entity). When
    # the caption is a single sentence, reuse its own words.
    sub = sentences[1] if len(sentences) > 1 else first
    hook_stat = {"eyebrow": "THE BIG PICTURE", "big": big,
                 "sub": _trim(sub, 130)}

    # Stat grid: up to two caption anchors (skipping any whose
    # key already rides in the hero stat's big text), labelled
    # with the caption's own word window around the anchor. At
    # least one entry is required by the grid measurer; the
    # fallback big is a template label, its text the caption's
    # own first line.
    stats = []
    for _key, abig in anchors:
        if abig == big or _key in big.lower():
            continue
        label = _anchor_label(sentences, _key)
        if not label:
            continue
        stats.append({"big": abig, "label": label})
        if len(stats) >= 2:
            break
    if not stats:
        stats = [{"big": "THE UPDATE",
                  "label": _trim(first, 90)}]

    bullets = [_trim(s, 140) for s in sentences[1:3]]
    if not bullets:
        bullets = [_trim(first, 140)]

    shortcode = shortcode_from_url(post.get("url")) or ""
    payoff = (f"Photos from @{handle}'s Instagram post: "
              f"https://www.instagram.com/p/{shortcode}/")
    entities = [name] + [abig.title() if abig.isupper() else abig
                         for _k, abig in anchors[:2]]
    return {
        "hook_line": _trim(first, 90),
        "hook_stat": hook_stat,
        "stats": stats,
        "diaspora_bullets": bullets,
        "key_entities": entities,
        "news_summary": summary,
        "payoff": payoff,
        "versus": "",
        "story_mood": "celebratory",
    }


def build_scene_plan(celeb, post, n_frames):
    """The intended scene composition (mirrors the v7 planner's
    assignment order): hook takes photo 0; the middle beats
    consume any further floor-passing photos in order, then fall
    back to text-on-stage; the payoff is always the navy credit
    closer. Photo indices in the plan are unique by construction.
    Returns [{beat, source, texts}] with source 'photo:<i>',
    'stage', or 'credit'."""
    script = build_reel_script(celeb, post)
    plan = [{"beat": "hook", "source": "photo:0",
             "texts": [celeb["name"], script["hook_line"]]}]
    photo_i = 1
    middle = [
        ("news", [script["news_summary"]]),
        ("hero", [script["hook_stat"]["big"],
                  script["hook_stat"]["sub"]]),
        ("grid", [f"{s['big']} — {s['label']}"
                  for s in script["stats"]]),
        ("diaspora", list(script["diaspora_bullets"])),
    ]
    for beat, texts in middle:
        if photo_i < n_frames:
            plan.append({"beat": beat, "source": f"photo:{photo_i}",
                         "texts": texts})
            photo_i += 1
        else:
            plan.append({"beat": beat, "source": "stage",
                         "texts": texts})
    plan.append({"beat": "payoff", "source": "credit",
                 "texts": [script["payoff"]]})
    return plan


def pick_music(caption, music_dir=MUSIC_DIR):
    """Pick a festive/entertainment bed from the production music
    pool. Topical first (a Diwali caption gets the Diwali bed),
    then celebration/inspiring beds. Never the banned track,
    never a news/tech bed. Returns a Path or None."""
    if not music_dir.exists():
        return None
    pool = []
    for p in sorted(music_dir.glob("*.mp3")):
        n = p.name.lower()
        if n in BANNED_MUSIC or _MUSIC_VARIANT_RE.search(n):
            continue
        if n.startswith(_MUSIC_EXCLUDE_PREFIXES):
            continue
        pool.append(p)
    low = (caption or "").lower()

    def first_with(*words):
        for p in pool:
            if all(w in p.name.lower() for w in words):
                return p
        return None

    if "diwali" in low:
        pick = first_with("diwali")
        if pick:
            return pick
    for words in [("indian-classical",), ("celebration",),
                  ("inspiring-uplifting",), ("indian",),
                  ("upbeat",)]:
        pick = first_with(*words)
        if pick:
            return pick
    return pool[0] if pool else None


def build_celeb_tiktok_caption(celeb, post):
    """TikTok caption in Kiran's copyable-text format: the update
    line, the 📸 credit with the post URL as plain text, then
    hashtags (max 4, the watcher's own hashtag set)."""
    name, handle = celeb["name"], celeb["handle"]
    headline = derive_headline(name, post.get("post_caption"))
    return "\n\n".join([
        headline,
        f"📸 @{handle} on Instagram — full post: {post.get('url')}",
        " ".join(hashtags_for(name, post.get("post_caption"))),
    ])


def _find_post(post_id):
    """Locate one post across the enabled handles (same proof
    route as run()). The target may be a legacy numeric post_id
    or a shortcode. Posts already recorded in state (reel
    candidates carry their URLs) and staged posts in the
    provenance ledger resolve without a live scan; anything else
    is found by scanning the handles' latest candidates and
    proving the match through its embed page. Returns
    (celeb, post) or (None, reason)."""
    target = str(post_id)
    celebs = enabled_entries(load_whitelist())
    by_handle = {c["handle"]: c for c in celebs}
    state = load_state()
    bridge = legacy_shortcode_map(state)

    # 1) State reel candidates carry their URLs — resolve directly.
    for handle, hs in state.items():
        celeb = by_handle.get(handle)
        if celeb is None or not isinstance(hs, dict):
            continue
        for cand in hs.get("reel_candidates") or []:
            sc = shortcode_from_url(cand.get("url"))
            if target in (str(cand.get("post_id")), sc):
                return celeb, {
                    "post_id": str(cand.get("post_id")),
                    "url": cand.get("url"),
                    "handle": handle,
                    "post_caption": cand.get("caption") or "",
                    "media_type": "reel"}

    # 2) The bridge knows staged posts' URLs (ledger): prove the
    #    target live to recover its full caption.
    for handle, m in bridge.items():
        celeb = by_handle.get(handle)
        if celeb is None:
            continue
        sc = m.get(target)
        if sc:
            status, proven = prove_candidate(handle, {
                "url": f"https://www.instagram.com/p/{sc}/",
                "shortcode": sc, "row_post_id": target})
            if status == "ok":
                return celeb, proven

    # 3) Live scan: latest candidates per handle, embed-proved.
    for celeb in celebs:
        handle = celeb["handle"]
        try:
            ok, _info = verify_profile(handle)
            if not ok:
                continue
            data = fetch_posts(handle, limit=5)
        except Exception:
            continue
        hb = bridge.get(handle, {})
        for cand in candidate_posts(data, handle):
            if target not in (canonical_post_id(cand),
                              cand["shortcode"]) \
                    and hb.get(target) != cand["shortcode"]:
                continue
            status, proven = prove_candidate(handle, cand)
            if status == "ok":
                return celeb, proven
    return None, (f"post {post_id} not found in state or in the "
                  f"latest posts of any enabled handle")


def make_reel(post_id, log=print):
    """Build + gate + (on a full pass) upload UNLISTED a YouTube
    Short for one celeb post. Mirrors reel_produce.main's chain
    and verdict shape. Returns a result dict; a gate hold is a
    result, not an exception."""
    import reel_factcheck          # lazy: production import graph
    import reel_frame_qa
    import reel_produce
    import reel_publish
    reel_publish.load_env()
    reel_publish.load_env_file(
        Path.home() / "workspace" / ".env.openai")

    celeb, post = _find_post(post_id)
    if celeb is None:
        return {"status": "error", "detail": post}
    handle, name = celeb["handle"], celeb["name"]
    marker = ad_marker_in(post.get("post_caption"))
    if marker:
        return {"status": "ad-skip",
                "detail": f"ad marker {marker!r} — celeb reels "
                          f"follow the same genre rule as decks"}
    if (post.get("media_type") or "").lower() in VIDEO_MEDIA_TYPES:
        return {"status": "error",
                "detail": "post is a video/reel — the celeb Short "
                          "path is for photo updates"}

    frames, note = download_frames(post)
    if not frames:
        return {"status": "no-frames", "detail": note}
    slug = reel_slug(celeb, post)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    run_dir = REEL_RUNS_DIR / f"{today}-{slug}"
    outdir = run_dir / "output"
    outdir.mkdir(parents=True, exist_ok=True)

    frame_paths = []
    for i, img in enumerate(frames):
        p = outdir / f"frame-{i}.jpg"
        img.save(p, quality=95)
        frame_paths.append((p, img.size))
    hero_path, inline_paths = frame_paths[0][0], frame_paths[1:]

    article = build_reel_article(celeb, post)
    script = build_reel_script(celeb, post)
    (run_dir / "article.json").write_text(
        json.dumps(article, indent=2, ensure_ascii=False))
    script_path = run_dir / "script.json"
    script_path.write_text(
        json.dumps(script, indent=2, ensure_ascii=False))
    music = pick_music(post.get("post_caption"))
    if music is None:
        return {"status": "error",
                "detail": "no eligible music bed in the pool"}

    verdict = {"driver": "celeb_social_watch.py --make-reel",
               "status": "held", "stage": None,
               "render": {"renderer": "reel_renderer_v7.py",
                          "stage_color": REEL_STAGE},
               "article_slug": slug, "name": slug,
               "script": str(script_path),
               "celeb": {"name": name, "handle": handle,
                         "post_id": str(post_id),
                         "post_url": post.get("url")},
               "scene_plan": build_scene_plan(celeb, post,
                                              len(frames)),
               "music": str(music)}

    def finish():
        (outdir / "verdict.json").write_text(
            json.dumps(verdict, indent=2, ensure_ascii=False))
        return verdict

    # ── Gate 1: fact-check (ground truth = the caption) ──
    log("── gate 1/3: fact-check")
    fc = reel_factcheck.run_gate(script, article, use_llm=True)
    (outdir / "factcheck-report.json").write_text(
        json.dumps(fc, indent=2, ensure_ascii=False))
    verdict["factcheck"] = {
        "verdict": fc["verdict"], "held_claims": fc["held_claims"],
        "llm_cost_usd": fc["llm"]["cost_usd"]}
    if fc["verdict"] != "pass":
        verdict["stage"] = "factcheck"
        log(f"HELD at fact-check: {fc['held_claims']}")
        return finish()
    log("   all claims grounded in the caption")

    # ── Gate 2: render (Reels v7 via reel_produce.render) ──
    log("── gate 2/3: render (reel_renderer_v7, stage=navy)")
    import reel_renderer
    try:
        manifest = reel_produce.render(
            script, article, hero_path, inline_paths, {}, music,
            outdir, slug, REEL_STAGE, log=log)
    except reel_renderer.PhotoTooSmallError as e:
        verdict["stage"] = "render_photo_floor"
        verdict["detail"] = str(e)
        return finish()
    except (reel_renderer.TextFitError, RuntimeError,
            FileNotFoundError) as e:
        verdict["stage"] = "render"
        verdict["detail"] = str(e)[:500]
        return finish()
    verdict["manifest"] = str(outdir / "render-manifest.json")
    verdict["video"] = manifest["video"]
    verdict["scene_sources"] = {
        k: s["v7"]["image_source"]
        for k, s in manifest["scenes"].items()}

    # ── Gate 3: frame QA ──
    log("── gate 3/3: frame QA")
    try:
        qa = reel_frame_qa.run_qa(manifest["video"],
                                  outdir / "render-manifest.json",
                                  outdir / "qa")
    except Exception as e:
        verdict["stage"] = "frame_qa_error"
        verdict["detail"] = str(e)[:500]
        return finish()
    (outdir / "qa-report.json").write_text(
        json.dumps(qa, indent=2, ensure_ascii=False))
    verdict["qa"] = {"score": qa["qa_score"],
                     "passed": qa["qa_passed"],
                     "failing_checks": qa["failing_checks"]}
    if not qa["qa_passed"]:
        verdict["stage"] = "frame_qa"
        log(f"HELD at frame QA (score {qa['qa_score']}): "
            f"{qa['failing_checks']}")
        return finish()

    verdict["status"] = "ready"
    verdict["stage"] = "complete"
    finish()

    # TikTok pack beside the verdict (file artifact only).
    pack = outdir / "tiktok-caption.txt"
    pack.write_text(build_celeb_tiktok_caption(celeb, post) + "\n",
                    encoding="utf-8")
    verdict["tiktok_pack"] = str(pack)

    # ── Upload: UNLISTED only (sample protocol) ──
    log("── upload (UNLISTED via reel_publish.py)")
    try:
        result = reel_publish.publish(str(outdir / "verdict.json"),
                                      unlisted=True)
        verdict["publish"] = {"video_id": result["video_id"],
                              "url": result["shorts_url"],
                              "privacy": result["privacy"],
                              "live_title": result["live_title"]}
    except reel_publish.PublishRefused as e:
        verdict["publish"] = {"error": f"REFUSED: {e}"}
    except reel_publish.PublishFailed as e:
        verdict["publish"] = {"error": f"FAILED: {e}"}
        # reel_publish appends the publish log BEFORE the DB
        # write-back, so an upload that succeeded but failed
        # write-back is still recoverable from the log.
        try:
            for entry in reversed(reel_publish.load_publish_log()):
                if entry.get("article_slug") == slug:
                    verdict["publish"]["video_id"] = \
                        entry.get("video_id")
                    verdict["publish"]["url"] = (
                        "https://youtube.com/shorts/"
                        f"{entry.get('video_id')}")
                    break
        except Exception:
            pass
    (outdir / "verdict.json").write_text(
        json.dumps(verdict, indent=2, ensure_ascii=False))
    return verdict


# ── state ─────────────────────────────────────────────────────────
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


# ── main run ──────────────────────────────────────────────────────
def run(dry_run=False, stage_post_id=None):
    whitelist = load_whitelist()
    celebs = enabled_entries(whitelist)
    state = load_state()
    report = {"handles": {}, "staged": [], "would_stage": [],
              "skipped_ads": [], "skipped_face": [], "no_frames": [],
              "reel_candidates": [],
              "errors": [], "notes": []}
    target_found = False

    bridge = legacy_shortcode_map(state)

    for celeb in celebs:
        handle = celeb["handle"]
        hrep = {"new": 0, "seeded": False}
        report["handles"][handle] = hrep
        if IG_RATE_LIMITED:
            report["errors"].append(
                f"{handle}: skipped — instagram rate limit (429) "
                f"stopped this run")
            continue
        try:
            ok, info = verify_profile(handle)
        except IGRateLimitedError as e:
            report["errors"].append(
                f"{handle}: instagram rate limit (429) — "
                f"stopping this run: {e}")
            break
        if not ok:
            report["errors"].append(
                f"{handle}: user-profile NOT verified or "
                f"unreachable — skipped (guardrail: unverified "
                f"handle)")
            continue
        hrep.update(info)
        try:
            data = fetch_posts(handle, limit=5)
        except IGRateLimitedError as e:
            report["errors"].append(
                f"{handle}: instagram rate limit (429) — "
                f"stopping this run: {e}")
            break
        except Exception as e:
            report["errors"].append(f"{handle}: fetch failed: {e}")
            continue
        cands = candidate_posts(data, handle)
        if not cands:
            report["errors"].append(
                f"{handle}: no candidate posts in response — "
                f"skipped")
            continue
        hstate = state.setdefault(
            handle, {"seen_post_ids": [], "reel_candidates": []})
        hstate["author_name"] = info.get("author_name")
        hstate["followers"] = info.get("followers")
        seen = {str(x) for x in (hstate.get("seen_post_ids") or [])}
        hbridge = bridge.get(handle, {})
        first_run = not hstate.get("seeded_once")

        for cand in cands:
            post_id = canonical_post_id(cand)
            is_target = bool(stage_post_id) and (
                str(stage_post_id) in (post_id, cand["shortcode"])
                or hbridge.get(str(stage_post_id))
                == cand["shortcode"])
            if is_target:
                target_found = True
            was_seen = candidate_seen(seen, hbridge, cand)
            if was_seen and not is_target:
                continue
            if not url_is_reel(cand["url"]) and first_run \
                    and not is_target:
                # Seed silently — never dump a backlog into the
                # queue. (Reels are exempt, as before: they are
                # only ever recorded as candidates, never staged.)
                mark_candidate_seen(seen, cand)
                hrep["seeded"] = True
                continue
            status, proven = prove_candidate(handle, cand)
            if status == "retry":
                # No verdict — leave the post unseen so the next
                # run retries it; never stage on an unproven post.
                report["errors"].append(
                    f"{handle}/{cand['shortcode']}: embed proof "
                    f"failed ({proven}) — left unseen, will "
                    f"retry next run")
                continue
            if status == "mismatch":
                # The page proves a different owner: this URL is
                # definitively not this handle's post. Mark it
                # seen so it is not re-fetched every run, and log
                # it loudly — it can never become valid.
                report["errors"].append(
                    f"{handle}/{cand['shortcode']}: embed page "
                    f"owner @{proven} != @{handle} — REJECTED "
                    f"(not this handle's post); marked seen")
                mark_candidate_seen(seen, cand)
                continue
            post = proven
            if post["media_type"] in VIDEO_MEDIA_TYPES:
                cand_rec = {"handle": handle, "post_id": post_id,
                            "url": post.get("url"),
                            "caption": caption_excerpt(
                                post.get("post_caption"), 160),
                            # The embed page carries no timestamp;
                            # never invent one.
                            "date": ""}
                known_ids = {str(c.get("post_id")) for c in
                             hstate["reel_candidates"]}
                known_sc = {shortcode_from_url(c.get("url"))
                            for c in hstate["reel_candidates"]}
                if post_id not in known_ids \
                        and cand["shortcode"] not in known_sc:
                    hstate["reel_candidates"].append(cand_rec)
                report["reel_candidates"].append(
                    f"{handle}/{post_id}: {post.get('url')}")
                mark_candidate_seen(seen, cand)
                continue
            if not was_seen:
                hrep["new"] += 1
            outcome = stage_post(celeb, post, dry_run, report)
            if outcome != "no-frames":
                # A no-frames skip (e.g. the embed page served no
                # usable media) stays unseen so a later run can
                # retry it.
                mark_candidate_seen(seen, cand)
        hstate["seen_post_ids"] = sorted(seen)
        hstate["seeded_once"] = True

    if stage_post_id and not target_found:
        report["errors"].append(
            f"--stage-post {stage_post_id}: post not found in the "
            f"latest 5 posts of any enabled handle")
    if not dry_run:
        save_state(state)
    return report


def print_report(report):
    print("=" * 64)
    print("CELEB SOCIAL WATCH — RUN REPORT")
    print("=" * 64)
    for handle, h in report["handles"].items():
        print(f"{handle}: new={h['new']} seeded={h['seeded']} "
              f"followers={h.get('followers')}")
    for label, key in [("STAGED", "staged"),
                       ("WOULD STAGE (dry-run)", "would_stage"),
                       ("SKIPPED (ad/collab)", "skipped_ads"),
                       ("SKIPPED (face check)", "skipped_face"),
                       ("SKIPPED (no usable frames)", "no_frames"),
                       ("REEL CANDIDATES (not downloaded)",
                        "reel_candidates"),
                       ("NOTES", "notes"), ("ERRORS", "errors")]:
        if report[key]:
            print(f"\n{label}:")
            for line in report[key]:
                print(f"  - {line}")
    print("\nDone.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="detect + report, stage nothing")
    ap.add_argument("--stage-post", metavar="POST_ID",
                    help="stage one specific post even if seen")
    ap.add_argument("--make-reel", metavar="POST_ID",
                    help="build a YouTube Short for one celeb post "
                         "through the production reel gates and, on "
                         "a full pass, upload it UNLISTED")
    args = ap.parse_args(argv)
    if args.make_reel:
        result = make_reel(args.make_reel)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result.get("status") in ("ready",) else 1
    report = run(dry_run=args.dry_run, stage_post_id=args.stage_post)
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
