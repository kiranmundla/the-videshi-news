#!/usr/bin/env python3
"""
Carousel mirror — post The Videshi's Instagram carousels to Threads
and Facebook too (Kiran's directive 2026-12-27: "post what you are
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

State: pipeline/.state/carousels/mirrored.json —
  {slug: {"threads":  {"status": "posted"|"posted_unverified"|
                        "unverified", ...},
          "facebook": {"status": "posted"|"unverified", ...}}}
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
  * Stop on the first hard error PER SURFACE (that surface's
    remaining slugs stay pending for the next run); the other
    surface keeps going.
  * Publish calls are never retried.

Run log: pipeline/.state/carousel-mirror-log.json (JSON list).
Stdout prints one "MIRRORED <surface> <slug> <permalink>" line per
verified post, one "POSTED-UNVERIFIED threads <slug> post_id=<id>"
line per Threads post recorded on its post_id alone, and one
"UNVERIFIED <surface> <slug>" line per unverified attempt, so the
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

SURFACES = ("threads", "facebook")
DONE_STATUSES = ("posted", "posted_unverified", "unverified")

sys.path.insert(0, PIPELINE_DIR)
import carousel_post  # noqa: E402  (build_caption / _sentences)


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


# ---------------------------------------------------------------------- main

def mirror_slug_surface(slug, surface, manifest, card_paths, dry_run):
    """Attempt one slug on one surface. Returns an outcome string:
    "posted" | "posted_unverified" | "unverified" | "dry".
    Records state + log unless dry.
    """
    caption = carousel_post.build_caption(manifest)
    text, shortened = fit_caption(caption, TEXT_LIMITS[surface])
    if dry_run:
        print(f"  WOULD MIRROR {surface} {slug}: {len(card_paths)} "
              f"cards, caption {len(caption)}"
              f"->{len(text)} chars"
              f"{' (shortened)' if shortened else ''}")
        return "dry"
    if surface == "threads":
        outcome, detail = threads_publish(
            card_paths, alt_texts(manifest), text)
    else:
        outcome, detail = fb_publish(card_paths, text)
    ts = now_iso()
    if outcome == "posted":
        entry = {"status": "posted", "mirrored_at": ts,
                 "cards": len(card_paths), "caption_chars": len(text),
                 "shortened": shortened}
        if surface == "threads":
            # No working read exposes a Threads permalink; the
            # post_id (confirmed on-surface by the comments probe)
            # is the durable handle.
            entry["post_id"] = detail
            entry["permalink"] = None
        else:
            entry["permalink"] = detail
        record_mirror(slug, surface, entry)
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "posted", "permalink": detail})
        print(f"MIRRORED {surface} {slug} {detail}")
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
    else:
        record_mirror(slug, surface, {
            "status": "unverified", "mirrored_at": ts,
            "detail": detail, "cards": len(card_paths)})
        append_log({"ts": ts, "slug": slug, "surface": surface,
                    "status": "unverified", "detail": detail})
        print(f"UNVERIFIED {surface} {slug} — {detail}")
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
    counts = {"posted": 0, "posted_unverified": 0, "unverified": 0}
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

    print(f"carousel-mirror: done ({counts['posted']} posted, "
          f"{counts['posted_unverified']} posted-unverified, "
          f"{counts['unverified']} unverified, "
          f"surfaces stopped: {sorted(stopped) or 'none'})")
    return 1 if stopped else 0


if __name__ == "__main__":
    sys.exit(main())
