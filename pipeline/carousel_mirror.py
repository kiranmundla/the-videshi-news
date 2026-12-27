#!/usr/bin/env python3
"""
Carousel mirror — post The Videshi's Instagram carousels to Threads,
Facebook and X too (Kiran's directive 2026-12-27: "post what you are
doing with scroll posts in insta … also on all other surfaces").

For every carousel recorded in pipeline/.state/carousels/posted.json
(i.e. already built by carousel_builder.py and posted to Instagram
by carousel_post.py), post the SAME rendered card set with the SAME
caption (carousel_post.build_caption) to:

  threads   threads-cli publish-post with 2–20 --media-item entries
            (account 17841436385342619, @the.videshi). Threads text
            is capped at 500 chars, so an over-long caption is
            shortened by fit_caption() — hashtags drop first, then
            summary sentences; the "Full story:" link never drops.
            Verification is the fetch-post-comments probe (see
            comments_probe_confirms): the direct post read returns
            count 0 even for known-live posts and profile reads
            cannot resolve the account, so no permalink is exposed
            — Threads records keep the confirmed post_id.
  facebook  facebook-cli pages posts create with one --file per
            card (Page 1243823795489375, up to 80 files). Page text
            is capped at 1,024 chars; fit_caption() applies the same
            way (rarely needed).
  x         the pipeline's own X API path (x_lib clients/upload,
            the same code x-autopost.py runs). X caps a post at 4
            images, so the set is trimmed to the cover + next 3.
            The caption is DE-LINKED (delink_caption): X bills any
            post containing a URL at the $0.20 with-link rate vs
            $0.015 link-free, so the mirror post carries NO link at
            all (Kiran approved 2026-12-27; ~$2.25/mo at ~5/day).
            Each posted mirror is metered via x_spend.add(writes=1)
            — the meter's link-free write rate; writes_link is never
            used here, and the daily link budget (x_link_budget) is
            never touched: that slot belongs to x-autopost's top
            pick. The write API returns the tweet id synchronously;
            it is the primary record (same convention as
            tweet-log.json) and the permalink is
            https://x.com/thevideshi/status/<id>.

State: pipeline/.state/carousels/mirrored.json —
  {slug: {"threads":  {"status": "posted"|"posted_unverified"|
                        "unverified", ...},
          "facebook": {"status": "posted"|"unverified", ...},
          "x":        {"status": "posted"|"unverified",
                        "tweet_id": ..., "permalink": ...}}}
plus {"status": "no_build"} for a posted.json slug whose build
directory is gone (nothing to mirror from; recorded once so it is
not re-logged every run — delete the entry by hand if the build
ever comes back).

Hard rules (same discipline as carousel_post.py / fb_mirror.py):
  * One mirror post per article per surface, EVER. A slug+surface
    recorded as "posted", "posted_unverified" or "unverified" is
    never attempted again.
  * A publish whose outcome cannot be verified on the surface is
    recorded "unverified" and never retried blind — a publish can
    land server-side while the client reports an error.
  * THREADS EXCEPTION (2026-12-27): Threads reads are dark (the
    comments probe can fail to confirm a post that did land). A
    Threads publish that RETURNS A POST ID is recorded
    "posted_unverified" — the post_id is the primary record — and
    the run CONTINUES with the remaining carousels instead of
    stopping the surface. Only a Threads publish with no post_id
    at all stays "unverified" + stop, as before.
  * X PRE-PUBLISH EXCEPTIONS: an X attempt that provably created
    nothing records NOTHING, so the slug stays pending for the
    next run. A media-upload failure (outcome "pending") skips
    just that slug and the run continues — upload stalls through
    the proxy are routine and per-item in x-autopost too. An
    account-level block (outcome "blocked": the spend guard
    tripped, or create_tweet was rejected with a 402
    credits-depleted error) stops the X surface, since every
    later attempt would fail identically. A create_tweet failure
    of any other kind is ambiguous (the tweet may exist) and is
    recorded "unverified" as usual.
  * Stop on the first hard error PER SURFACE (that surface's
    remaining slugs stay pending for the next run); the other
    surfaces keep going.
  * Publish calls are never retried.

Run log: pipeline/.state/carousel-mirror-log.json (JSON list).
Stdout prints one "MIRRORED <surface> <slug> <permalink>" line per
verified post, one "POSTED-UNVERIFIED threads <slug> post_id=<id>"
line per Threads post recorded on its post_id alone, one
"UNVERIFIED <surface> <slug>" line per unverified attempt, one
"PENDING <surface> <slug>" line per slug skipped after a
provably-unposted upload failure, and one "BLOCKED <surface>
<slug>" line when an account-level block stops a surface, so the
cron worker can report links.

CLI:
  python3 -u carousel_mirror.py [--dry-run] [slug ...]
  (no slugs = every posted.json carousel with a pending surface)
Exit codes: 0 = all pending work mirrored (or none pending),
1 = a surface stopped early, 2 = setup error, 3 = another run holds
the lock.
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(PIPELINE_DIR, ".state", "carousels")
POSTED_FILE = os.path.join(STATE_DIR, "posted.json")
MIRRORED_FILE = os.path.join(STATE_DIR, "mirrored.json")
LOG_FILE = os.path.join(PIPELINE_DIR, ".state", "carousel-mirror-log.json")
LOCK_FILE = os.path.join(STATE_DIR, "mirror.lock")

THREADS_CLI = "/opt/hatch/bin/threads-cli"
THREADS_ACCOUNT_ID = "17841436385342619"  # @the.videshi
THREADS_TEXT_LIMIT = 500
FB_CLI = "/opt/hatch/bin/facebook-cli"
FB_PAGE_ID = "1243823795489375"
FB_TEXT_LIMIT = 1024
X_HANDLE = "thevideshi"
X_MAX_IMAGES = 4  # X's per-post image cap

SURFACES = ("threads", "facebook", "x")
DONE_STATUSES = ("posted", "posted_unverified", "unverified")

sys.path.insert(0, PIPELINE_DIR)
import carousel_post  # noqa: E402  (build_caption / _sentences)
import x_lib  # noqa: E402  (X clients / upload / canonical delink)
try:
    import x_spend  # noqa: E402  (X spend meter + budget guard)
except Exception:  # pragma: no cover - meter is best-effort, as in
    x_spend = None  # x-autopost.py; the guard just doesn't fire
try:
    from x_errors import is_credits_depleted_error  # noqa: E402
except Exception:  # pragma: no cover - inline fallback, x-autopost style
    def is_credits_depleted_error(exc):
        for obj in (exc, getattr(exc, "response", None)):
            if getattr(obj, "status_code", None) == 402:
                return True
        text = str(exc).lower()
        return ("payment required" in text
                or ("credit" in text and "deplet" in text))


# ---------------------------------------------------------------- pure logic

def fit_caption(caption, limit):
    """Fit a carousel caption into a surface's character limit.

    Returns (text, shortened). The "Full story:" link block is never
    dropped: hashtags shed first (from the end), then trailing
    summary sentences (keeping at least one), then the summary is
    word-trimmed. Only in the pathological case (one sentence + link
    still too long) is the whole text hard-trimmed at a word
    boundary.
    """
    caption = (caption or "").strip()
    if len(caption) <= limit:
        return caption, False
    blocks = [b for b in caption.split("\n\n") if b.strip()]
    link_block = ""
    tag_block = ""
    summary_blocks = []
    for b in blocks:
        if b.startswith("Full story:"):
            link_block = b
        elif b.lstrip().startswith("#") and not summary_blocks \
                and not link_block:
            tag_block = b
        elif b.lstrip().startswith("#") and link_block:
            tag_block = b
        else:
            summary_blocks.append(b)
    summary = " ".join(summary_blocks).strip()
    tags = tag_block.split() if tag_block else []

    def render():
        parts = []
        if summary:
            parts.append(summary)
        if link_block:
            parts.append(link_block)
        if tags:
            parts.append(" ".join(tags))
        return "\n\n".join(parts)

    while len(render()) > limit and tags:
        tags.pop()
    sentences = carousel_post._sentences(summary)
    while len(render()) > limit and len(sentences) > 1:
        sentences.pop()
        summary = " ".join(sentences).strip()
    if len(render()) > limit and summary:
        tail = ("\n\n" + link_block) if link_block else ""
        room = max(0, limit - len(tail))
        trimmed = summary[:room].rsplit(" ", 1)[0].rstrip(" ,;:") \
            if room else ""
        summary = (trimmed + "…") if trimmed else ""
    out = render()
    if len(out) > limit:  # pathological: link alone nearly fills it
        out = out[:limit].rsplit(" ", 1)[0].rstrip()
    return out, True


def delink_caption(caption):
    """Strip EVERY link from a carousel caption for X.

    X bills a post containing any URL at the with-link rate
    ($0.20 vs $0.015 link-free), so the X mirror carries no link at
    all (Kiran approved 2026-12-27). The "Full story: <url>" pointer
    is dropped wholesale — a bare "Full story:" with nothing after
    it is meaningless — whether it sits in its own block or inline;
    every other URL (scheme URLs anywhere in the text, plus bare
    www./thevideshi.com tokens X would still wrap as links) is
    removed via the pipeline's canonical de-linker (x_lib.delink,
    the same one x-autopost.py runs). Headline/summary text and
    hashtags are kept.
    """
    text = caption or ""
    text = re.sub(r"Full story:\s*(?:https?://|www\.)\S+", "", text)
    text = x_lib.delink(text)
    text = re.sub(r"\bwww\.\S+", "", text)
    text = re.sub(r"\bthevideshi\.com\S*", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def surface_done(mirrored, slug, surface):
    """True when slug+surface must never be attempted again."""
    entry = mirrored.get(slug) or {}
    if entry.get("status") == "no_build":
        return True
    return (entry.get(surface) or {}).get("status") in DONE_STATUSES


def pending_work(posted, mirrored, only=None):
    """[(slug, [pending surfaces])] in posted.json order.

    only: optional slug allowlist (order preserved from posted).
    """
    work = []
    for slug in posted:
        if only is not None and slug not in only:
            continue
        surfaces = [s for s in SURFACES
                    if not surface_done(mirrored, slug, s)]
        if surfaces:
            work.append((slug, surfaces))
    return work


def alt_texts(manifest):
    """Per-card alt text for Threads media items: the cover carries
    the headline, other cards their own text (flush convention)."""
    alts = []
    for i, card in enumerate(manifest.get("cards") or []):
        alt = card.get("text") or card.get("deck") or ""
        if i == 0:
            alt = manifest.get("headline") or alt
        alt = re.sub(r"\s+", " ", str(alt)).strip()
        alts.append(alt[:1000] if alt else None)
    return alts


# ------------------------------------------------------------------- state IO

def load_json(path, default):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return default
    if default is None:
        return data
    return data if isinstance(data, type(default)) else default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def record_mirror(slug, surface, entry, path=MIRRORED_FILE):
    mirrored = load_json(path, {})
    rec = dict(mirrored.get(slug) or {})
    rec[surface] = entry
    mirrored[slug] = rec
    save_json(path, mirrored)
    return mirrored


def record_no_build(slug, path=MIRRORED_FILE):
    mirrored = load_json(path, {})
    rec = dict(mirrored.get(slug) or {})
    rec["status"] = "no_build"
    mirrored[slug] = rec
    save_json(path, mirrored)
    return mirrored


def append_log(record):
    log = load_json(LOG_FILE, [])
    log.append(record)
    save_json(LOG_FILE, log)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ CLI calls

def run_cli(cmd, timeout=600):
    """Run a connector CLI. Returns (rc, parsed_json_or_None, stderr).

    Success requires BOTH a zero exit code and parseable JSON — the
    CLIs report real errors on stderr (social-publish-flush.py's
    2026-10-24 lesson). TimeoutExpired propagates to the caller.
    """
    r = subprocess.run(cmd, capture_output=True, text=True,
                       timeout=timeout)
    data = None
    if r.stdout and r.stdout.strip():
        try:
            data = json.loads(r.stdout)
        except ValueError:
            data = None
    return r.returncode, data, (r.stderr or "").strip()


def comments_probe_confirms(data, post_id):
    """Does a fetch-post-comments payload confirm the post exists?

    Control-tested 2026-12-27: a live post's group carries
    error=None and an integer total_count; a nonexistent id returns
    error="Could not load Threads media entity" and total_count
    null. (The direct `post --post-id` read returns count 0 even
    for known-live posts, and profile reads cannot resolve the
    account's user_id — this probe is the working on-surface check.)
    """
    if not isinstance(data, dict):
        return False
    for group in data.get("post_groups") or []:
        if not isinstance(group, dict):
            continue
        if str(group.get("media_id")) != str(post_id):
            continue
        if group.get("error") is None and \
                isinstance(group.get("total_count"), int):
            return True
    return False


def threads_verify(post_id):
    """Confirm a published Threads post exists on-surface via the
    comments probe. Returns True/False (no permalink is exposed by
    any working read, so records keep the post_id)."""
    rc, data, _err = run_cli(
        [THREADS_CLI, "fetch-post-comments", "--account-id",
         THREADS_ACCOUNT_ID, "--post-id", str(post_id)], timeout=120)
    if rc != 0 or not data:
        return False
    return comments_probe_confirms(data, post_id)


def threads_publish(card_paths, alts, text):
    """Publish the carousel to Threads. Returns (outcome, detail):
    ("posted", post_id) | ("posted_unverified", post_id) |
    ("unverified", note).

    A publish that returns a post_id but fails the on-surface
    read-back probe is "posted_unverified": Threads reads are dark
    (probe confirmed flaky on 2026-12-27), the post_id is the
    primary record, and the caller CONTINUES the run instead of
    stopping the surface. A publish failure with NO post_id is
    reported "unverified": per the connector doc a failed carousel
    sequence is ambiguous (an item may have uploaded before the
    stop), and a validation reject cannot be told apart from a
    mid-sequence failure from here — so nothing is ever retried
    blind.
    """
    cmd = [THREADS_CLI, "publish-post", "--account-id",
           THREADS_ACCOUNT_ID, "--text", text]
    for path, alt in zip(card_paths, alts):
        item = {"file": path}
        if alt:
            item["alt_text"] = alt
        cmd += ["--media-item", json.dumps(item)]
    try:
        rc, data, err = run_cli(cmd, timeout=600)
    except subprocess.TimeoutExpired:
        return "unverified", "publish-post timed out (ambiguous)"
    if rc != 0 or not data or not data.get("post_id"):
        detail = (err or "no post_id in result")[:300]
        # A non-zero exit can still mean the sequence stopped AFTER
        # an upload (connector doc: outcome ambiguous). Only a CLI
        # validation reject is provably pre-flight; we cannot tell
        # them apart from here, so treat every failure as ambiguous.
        return "unverified", f"publish-post failed rc={rc}: {detail}"
    post_id = str(data["post_id"])
    for attempt in range(2):
        if threads_verify(post_id):
            return "posted", post_id
        if attempt == 0:
            time.sleep(10)
    return "posted_unverified", post_id


def fb_page_post_ids(limit=10):
    rc, data, _err = run_cli(
        [FB_CLI, "pages", "posts", "list", "--page-id", FB_PAGE_ID,
         "--limit", str(limit)], timeout=120)
    if rc != 0 or not data:
        return set()
    ids = set()
    meta = (data.get("_meta") or {}).get("data", {})
    for v in meta.get("fbids", []) or []:
        ids.add(str(v))
    for post in data.get("posts", []) or []:
        if isinstance(post, dict) and post.get("id"):
            ids.add(str(post["id"]))
    return ids


def fb_publish(card_paths, text):
    """Publish the carousel to the Facebook Page. Returns
    (outcome, detail) with the same contract as threads_publish."""
    cmd = [FB_CLI, "pages", "posts", "create", "--page-id", FB_PAGE_ID,
           "--privacy", "PUBLIC", "--text", text]
    for p in card_paths:
        cmd += ["--file", p]
    try:
        rc, data, err = run_cli(cmd, timeout=600)
    except subprocess.TimeoutExpired:
        return "unverified", "pages posts create timed out (ambiguous)"
    if rc != 0 or not data:
        detail = (err or "no JSON result")[:300]
        return "unverified", f"pages posts create failed rc={rc}: {detail}"
    post_id = str(data.get("post_id") or "")
    if data.get("state") != "published" or not post_id:
        return "unverified", \
            f"unexpected create result: {str(data)[:200]}"
    post_url = data.get("post_url") or ""
    for attempt in range(2):
        if post_id in fb_page_post_ids():
            return "posted", (post_url or post_id)
        if attempt == 0:
            time.sleep(10)
    return "unverified", \
        f"created {post_id} but not found in Page post list"


PUBLISHERS = {"threads": threads_publish, "facebook": fb_publish}
TEXT_LIMITS = {"threads": THREADS_TEXT_LIMIT, "facebook": FB_TEXT_LIMIT}


# ------------------------------------------------------------------ X calls
# The X surface posts through the pipeline's own API credentials via
# x_lib (the exact helpers x-autopost.py uses) — no connector CLI.

_X_CLIENTS = None


def _x_clients():
    global _X_CLIENTS
    if _X_CLIENTS is None:
        _X_CLIENTS = x_lib.make_clients()
    return _X_CLIENTS


def _x_upload_attempt(path):
    """One compress + upload attempt via x-autopost's media path.
    Returns the media_id. The compressed temp copy is removed
    afterwards (never the rendered card itself)."""
    _client, api_v1 = _x_clients()
    up_path = x_lib.compress_for_upload(path)
    try:
        return x_lib.upload_image_file(api_v1, up_path)
    finally:
        if up_path and up_path != path:
            try:
                os.unlink(up_path)
            except OSError:
                pass


def _upload_with_retry(attempt, path, tries=2):
    """Run one media upload with a single retry on failure.

    Uploads are NOT publishes: a stalled attempt creates no post
    and is unmetered, and an orphaned media_id is never attached
    to anything — retrying one cannot duplicate a post (unlike
    create_tweet, which is never retried). upload.twitter.com
    stalls through this proxy often enough (4 of the first 5 X
    mirror slugs lost their first upload to a 60s read timeout,
    2026-12-27) that a single retry is the difference between the
    surface working and not.
    """
    last = None
    for _ in range(tries):
        try:
            return attempt(path)
        except Exception as e:  # noqa: BLE001 - re-raised after retry
            last = e
    raise last


def _x_upload(path):
    return _upload_with_retry(_x_upload_attempt, path)


def _x_post(text, media_ids):
    """Create the tweet; returns the tweet id as a string."""
    client, _api_v1 = _x_clients()
    resp = client.create_tweet(text=text, media_ids=media_ids)
    return str(resp.data["id"])


def x_publish(card_paths, text, poster=None, uploader=None,
              spend=None):
    """Publish the carousel to X, de-linked. Returns
    (outcome, detail):
      ("posted", tweet_id)  — the write API returned the id
        synchronously; it is the primary record. The spend meter
        is booked one link-free write ($0.015).
      ("unverified", note)  — create_tweet failed ambiguously;
        the tweet may exist. Recorded, never retried blind.
      ("pending", note)     — a media upload failed before any
        tweet was attempted: provably nothing was posted, record
        NOTHING; the slug stays pending and the run CONTINUES
        (upload stalls are per-item transient).
      ("blocked", note)     — account-level block (spend guard
        tripped, or a 402 credits-depleted reject): record
        NOTHING; the slug stays pending and the X surface STOPS.

    poster/uploader/spend are injectable for tests; the defaults
    are the real x_lib paths and the real x_spend meter. The daily
    link budget (x_link_budget) is deliberately never consulted —
    mirror posts carry no link, so they must not consume the slot
    reserved for x-autopost's top pick.
    """
    if spend is None:
        spend = x_spend
    if spend is not None and spend.over_budget():
        return "blocked", \
            f"X budget ceiling reached ({spend.status_line()})"
    if uploader is None:
        uploader = _x_upload
    media_ids = []
    for path in card_paths[:X_MAX_IMAGES]:
        try:
            media_ids.append(uploader(path))
        except Exception as e:
            return "pending", \
                f"media upload failed before posting: {e}"
    if poster is None:
        poster = _x_post
    try:
        tweet_id = poster(text, media_ids)
    except Exception as e:
        if is_credits_depleted_error(e):
            return "blocked", \
                f"credits depleted (402) — post rejected: {e}"
        return "unverified", f"create_tweet failed: {e}"
    if spend is not None:
        # Book the rate X actually charges: writes=1 is the meter's
        # link-free write ($0.015). The caption was de-linked by
        # delink_caption, so writes_link ($0.20) never applies.
        spend.add(writes=1)
    return "posted", str(tweet_id)


# ---------------------------------------------------------------------- main

def mirror_slug_surface(slug, surface, manifest, card_paths, dry_run):
    """Attempt one slug on one surface. Returns an outcome string:
    "posted" | "posted_unverified" | "unverified" | "pending" |
    "blocked" | "dry". Records state + log unless dry ("pending"
    and "blocked" log only — they record no state, so the slug
    stays retryable).
    """
    caption = carousel_post.build_caption(manifest)
    if surface == "x":
        # X takes the cover + next 3 cards (4-image cap) and a
        # fully de-linked caption (any URL would bill the post at
        # the $0.20 with-link rate instead of $0.015).
        text = delink_caption(caption)
        shortened = False
        use_paths = card_paths[:X_MAX_IMAGES]
    else:
        text, shortened = fit_caption(caption, TEXT_LIMITS[surface])
        use_paths = card_paths
    if dry_run:
        print(f"  WOULD MIRROR {surface} {slug}: {len(use_paths)} "
              f"cards, caption {len(caption)}"
              f"->{len(text)} chars"
              f"{' (shortened)' if shortened else ''}"
              f"{' (de-linked)' if surface == 'x' else ''}")
        return "dry"
    if surface == "threads":
        outcome, detail = threads_publish(
            use_paths, alt_texts(manifest), text)
    elif surface == "facebook":
        outcome, detail = fb_publish(use_paths, text)
    else:
        outcome, detail = x_publish(use_paths, text)
    ts = now_iso()
    if outcome == "posted":
        entry = {"status": "posted", "mirrored_at": ts,
                 "cards": len(use_paths), "caption_chars": len(text),
                 "shortened": shortened}
        if surface == "threads":
            # No working read exposes a Threads permalink; the
            # post_id (confirmed on-surface by the comments probe)
            # is the durable handle.
            entry["post_id"] = detail
            entry["permalink"] = None
            handle = detail
        elif surface == "x":
            # The tweet id returned by the write API is the primary
            # record (tweet-log.json convention); the permalink is
            # derived from it.
            entry["tweet_id"] = detail
            entry["permalink"] = \
                f"https://x.com/{X_HANDLE}/status/{detail}"
            handle = entry["permalink"]
        else:
            entry["permalink"] = detail
            handle = detail
        record_mirror(slug, surface, entry)
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "posted", "permalink": handle})
        print(f"MIRRORED {surface} {slug} {handle}")
    elif outcome == "posted_unverified":
        # Threads only: publish returned a post_id but the read-back
        # probe could not confirm it (Threads reads are dark). The
        # post_id is the primary record; never retried blind, and
        # the run CONTINUES with the remaining carousels.
        record_mirror(slug, surface, {
            "status": "posted_unverified", "mirrored_at": ts,
            "post_id": detail, "permalink": None,
            "note": "publish returned a post_id; on-surface "
                    "read-back did not confirm (Threads reads "
                    "unreliable) — treated as posted, never "
                    "retried",
            "cards": len(card_paths), "caption_chars": len(text),
            "shortened": shortened})
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "posted_unverified",
                    "post_id": detail})
        print(f"POSTED-UNVERIFIED {surface} {slug} "
              f"post_id={detail}")
    elif outcome == "unverified":
        record_mirror(slug, surface, {
            "status": "unverified", "mirrored_at": ts,
            "detail": detail, "cards": len(use_paths)})
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "unverified", "detail": detail})
        print(f"UNVERIFIED {surface} {slug} — {detail}")
    elif outcome == "pending":
        # X only: a media upload failed before any tweet was
        # attempted — provably nothing was posted, so NO state is
        # recorded; the slug stays pending and the run CONTINUES
        # with the next slug.
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "pending", "detail": detail})
        print(f"PENDING {surface} {slug} — {detail}")
    else:
        # "blocked" (X only): account-level block (spend guard /
        # 402 reject) — again NO state recorded, but the caller
        # stops the surface: later attempts would fail identically.
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "blocked", "detail": detail})
        print(f"BLOCKED {surface} {slug} — {detail}")
    return outcome


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("slugs", nargs="*", help="only these slugs")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the mirror plan; post and write nothing")
    args = ap.parse_args(argv)

    lock_fd = None
    if not args.dry_run:
        os.makedirs(STATE_DIR, exist_ok=True)
        lock_fd = open(LOCK_FILE, "w")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("carousel-mirror: another run holds the lock; "
                  "aborting")
            return 3

    posted = load_json(POSTED_FILE, None)
    if posted is None:
        print(f"ERROR: cannot read {POSTED_FILE}")
        return 2
    mirrored = load_json(MIRRORED_FILE, {})
    only = set(args.slugs) if args.slugs else None
    work = pending_work(posted, mirrored, only=only)
    if args.slugs:
        missing = [s for s in args.slugs if s not in posted]
        for s in missing:
            print(f"NOTE: {s} is not in posted.json; skipped")

    if not work:
        print("carousel-mirror: nothing pending")
        return 0

    stopped = set()
    counts = {"posted": 0, "posted_unverified": 0, "unverified": 0,
              "pending": 0, "blocked": 0}
    for slug, surfaces in work:
        if all(s in stopped for s in surfaces):
            continue
        manifest_path = os.path.join(STATE_DIR, slug, "manifest.json")
        if not os.path.exists(manifest_path):
            if not args.dry_run:
                record_no_build(slug)
                append_log({"ts": now_iso(), "slug": slug,
                            "status": "no_build",
                            "detail": "posted.json entry has no "
                                      "manifest/cards directory"})
            print(f"SKIP {slug}: no build directory (recorded "
                  f"no_build)")
            continue
        with open(manifest_path) as f:
            manifest = json.load(f)
        base = os.path.dirname(manifest_path)
        card_paths = [os.path.join(base, c["file"])
                      for c in manifest.get("cards") or []]
        missing_files = [p for p in card_paths
                         if not os.path.exists(p)]
        if not card_paths or missing_files:
            # Pre-flight failure: nothing was published, so nothing
            # is recorded — a later run can retry once the build is
            # repaired. Stop this slug only, not the surfaces.
            append_log({"ts": now_iso(), "slug": slug,
                        "status": "missing_cards",
                        "detail": f"missing: {missing_files}"})
            print(f"SKIP {slug}: card files missing "
                  f"({len(missing_files)}); not recorded")
            continue
        for surface in surfaces:
            if surface in stopped:
                continue
            outcome = mirror_slug_surface(
                slug, surface, manifest, card_paths, args.dry_run)
            if outcome == "posted":
                counts["posted"] += 1
            elif outcome == "posted_unverified":
                # Recorded with its post_id; the surface does NOT
                # stop — the run continues with the next carousel.
                counts["posted_unverified"] += 1
            elif outcome == "unverified":
                counts["unverified"] += 1
                stopped.add(surface)
            elif outcome == "pending":
                # Nothing recorded and the surface does NOT stop —
                # a transient per-slug failure (X media upload);
                # the slug retries on the next run.
                counts["pending"] += 1
            elif outcome == "blocked":
                # Nothing recorded, but the surface stops — an
                # account-level block (X spend guard / 402) would
                # fail every remaining slug identically.
                counts["blocked"] += 1
                stopped.add(surface)

    print(f"carousel-mirror: done ({counts['posted']} posted, "
          f"{counts['posted_unverified']} posted-unverified, "
          f"{counts['unverified']} unverified, "
          f"{counts['pending']} pending-skipped, "
          f"{counts['blocked']} blocked, "
          f"surfaces stopped: {sorted(stopped) or 'none'})")
    return 1 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
