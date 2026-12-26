#!/usr/bin/env python3
"""
Post a built Instagram carousel for The Videshi (trial approved by
Kiran 2026-12-26).

Takes a carousel_builder.py manifest, publishes the cards as one
Instagram carousel via instagram-cli post-feed, then verifies the
post on our own profile and records it in
pipeline/.state/carousels/posted.json.

Rules:
  * ONE carousel per article, ever — posted.json is checked first;
    an already-posted slug exits 3 without touching Instagram.
  * post-feed is called WITHOUT retries (a retry can duplicate).
  * Verification reads our own posts and matches the article URL in
    the caption; only a verified post is recorded with a permalink.
    If the post cannot be verified, a marker with verified=false is
    still recorded (so nothing ever reposts it blind) and the exit
    code is 4 — surface it, check the profile by hand.

Caption: 2–3 sentence summary from the article (subheadline, else
the first takeaways), then "Full story: https://www.thevideshi.com/
articles/<slug>", then up to 5 hashtags from the article's tags /
entities / category.

CLI:
  python3 -u carousel_post.py <slug>
  python3 -u carousel_post.py --manifest <path/to/manifest.json>
  python3 -u carousel_post.py <slug> --dry-run   # caption only
Exit codes: 0 posted+verified, 3 already posted, 4 posted but
unverified, 2 usage/error.
"""
import argparse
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
IG_CLI = "/opt/hatch/bin/instagram-cli"
ACCOUNT_ID = "17841426005310230"
USERNAME = "the.videshi"
ARTICLE_URL = "https://www.thevideshi.com/articles/{slug}"


# ── posted registry ─────────────────────────────────────────────────

def load_posted(path=POSTED_FILE):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def already_posted(slug, path=POSTED_FILE):
    return slug in load_posted(path)


def record_posted(slug, entry, path=POSTED_FILE):
    posted = load_posted(path)
    posted[slug] = entry
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(posted, f, indent=1, sort_keys=True)
    os.replace(tmp, path)
    return posted


# ── caption (pure) ──────────────────────────────────────────────────

_SENTENCE_RE = re.compile(r"[^.!?]+[.!?]+(?:\s|$)")


def _sentences(text):
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if not text:
        return []
    parts = [m.group(0).strip() for m in _SENTENCE_RE.finditer(text)]
    if not parts:
        return [text]
    return [p for p in parts if p]


def _hashtag(raw):
    words = re.findall(r"[A-Za-z0-9]+", raw or "")
    if not words:
        return None
    tag = "".join(w if w.isupper() and len(w) <= 4 else w.capitalize()
                  for w in words)
    return tag or None


def build_hashtags(manifest, limit=5):
    tags, seen = [], set()
    candidates = list(manifest.get("tags") or [])
    candidates += list(manifest.get("image_entities") or [])
    if manifest.get("category"):
        candidates.append(manifest["category"])
    for cand in candidates:
        tag = _hashtag(str(cand))
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append("#" + tag)
        if len(tags) >= limit:
            break
    return tags


def build_caption(manifest):
    slug = manifest["slug"]
    summary = manifest.get("subheadline") or ""
    sentences = _sentences(summary)
    if len(sentences) < 2:
        for t in manifest.get("key_takeaways") or []:
            sentences.extend(_sentences(t))
            if len(sentences) >= 2:
                break
    summary_text = " ".join(sentences[:3]).strip()
    parts = []
    if summary_text:
        parts.append(summary_text)
    parts.append(f"Full story: {ARTICLE_URL.format(slug=slug)}")
    tags = build_hashtags(manifest)
    if tags:
        parts.append(" ".join(tags))
    return "\n\n".join(parts)


# ── instagram IO ────────────────────────────────────────────────────

def post_feed(card_paths, caption):
    """Publish the carousel. NEVER retried — a retry can duplicate.
    Returns (returncode, stdout, stderr)."""
    cmd = [IG_CLI, "post-feed", "--account-id", ACCOUNT_ID]
    for p in card_paths:
        cmd += ["--file", p]
    cmd += ["--caption", caption]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return r.returncode, r.stdout, r.stderr


def find_our_post(slug, limit=3):
    """Read our own recent posts; return the one whose caption links
    this article, as {permalink, media_fbid, created_at}, or None."""
    r = subprocess.run(
        [IG_CLI, "posts", "--account-id", ACCOUNT_ID,
         "--username", USERNAME, "--limit", str(limit)],
        capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None
    needle = f"thevideshi.com/articles/{slug}"
    for post in data.get("posts") or []:
        if needle in (post.get("post_caption") or ""):
            return {"permalink": post.get("url"),
                    "media_fbid": post.get("post_id"),
                    "created_at": post.get("created_at")}
    return None


# ── post ────────────────────────────────────────────────────────────

def post(manifest_path, posted_file=POSTED_FILE, dry_run=False):
    with open(manifest_path) as f:
        manifest = json.load(f)
    slug = manifest["slug"]
    if already_posted(slug, posted_file):
        entry = load_posted(posted_file)[slug]
        print(f"ALREADY POSTED: {slug} — {entry.get('permalink')}")
        return 3
    base = os.path.dirname(os.path.abspath(manifest_path))
    card_paths = [os.path.join(base, c["file"]) for c in manifest["cards"]]
    for p in card_paths:
        if not os.path.exists(p):
            print(f"ERROR: card file missing: {p}")
            return 2
    caption = build_caption(manifest)
    if dry_run:
        print(f"DRY RUN — would post {len(card_paths)} cards for {slug}")
        print("--- caption ---")
        print(caption)
        return 0

    rc, out, err = post_feed(card_paths, caption)
    if rc != 0:
        print(f"ERROR: post-feed failed (rc={rc}): {(err or out).strip()[:300]}")
        return 2

    found = None
    for attempt in range(3):
        found = find_our_post(slug)
        if found:
            break
        if attempt < 2:
            time.sleep(10)
    now = datetime.now(timezone.utc).isoformat()
    if found:
        record_posted(slug, {
            "permalink": found["permalink"],
            "media_fbid": found["media_fbid"],
            "posted_at": now,
        }, posted_file)
        print(f"POSTED: {slug} — {found['permalink']}")
        return 0
    # Posted (post-feed returned success) but not yet visible on the
    # profile read. Record a marker so it is never reposted blind.
    record_posted(slug, {
        "permalink": None,
        "media_fbid": None,
        "posted_at": now,
        "verified": False,
    }, posted_file)
    print(f"WARNING: post-feed succeeded for {slug} but the post was "
          f"not found on the profile yet — recorded as unverified; "
          f"check @{USERNAME} by hand before doing anything else.")
    return 4


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("slug", nargs="?", help="article slug")
    ap.add_argument("--manifest", help="manifest path (instead of slug)")
    ap.add_argument("--posted-file", default=POSTED_FILE)
    ap.add_argument("--dry-run", action="store_true",
                    help="print the caption and exit; post nothing")
    args = ap.parse_args(argv)
    if args.manifest:
        manifest_path = args.manifest
    elif args.slug:
        manifest_path = os.path.join(STATE_DIR, args.slug, "manifest.json")
    else:
        ap.print_usage(sys.stderr)
        return 2
    if not os.path.exists(manifest_path):
        print(f"ERROR: manifest not found: {manifest_path} "
              f"(run carousel_builder.py first)")
        return 2
    return post(manifest_path, posted_file=args.posted_file,
                dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
