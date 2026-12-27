#!/usr/bin/env python3
"""
Facebook daily mirror — The Videshi (automated model, Kiran approved
2026-12-26; caps lifted 2026-12-27: "post liberally" on the free
channels — Facebook, Threads, Instagram).

The Facebook Page's 403 gate lifted on 2026-12-26 and Page posting via
facebook-cli works again. This job mirrors FRESH staged Facebook posts
to the Page — ALL eligible entries, no daily or per-category cap:

  sources  pipeline/.state/social-publish-queue.json — the shared
           queue fb-autopost.py stages into today (channel="facebook"
           entries only), AND
           pipeline/.state/social-fb-posts-staged-1107.json
           (dict with an "entries" list — the parked staging file).
           The two pools merge into one candidate set (fixed
           2026-12-27: fb-autopost had moved to the shared queue and
           the mirror never saw its picks). A verified post removes
           the slug from BOTH files so it can never mirror twice.
  scope    entries staged within the last 48 hours ONLY. The older
           backlog (~380 stale Nov/Dec posts) stays parked, untouched:
           its news value has expired and flooding the Page with it
           would hurt more than help.
  gates    flag quarantine (flag_quarantine.flagged_slugs()) skipped;
           permanent social skip-list (.state/social-skip-list.json)
           skipped; duplicate staged entries for one slug collapse to
           a single post; article_post kind only; category looked up
           from Supabase.
  order    category priority: immigration, entertainment, sports,
           news, technology, nri-world, markets-finance, travel,
           food, lifestyle-health (then oldest first within a tier).
  caps     none (lifted 2026-12-27) — every eligible fresh entry is
           posted, in priority order.
  posting  facebook-cli pages posts create (Page 1243823795489375).
           Verify-then-remove discipline: an entry leaves the parked
           file ONLY after its post_id is confirmed in the Page's own
           post list. Any failure, decline, timeout or ambiguous
           result stops the run with the entry still parked — never
           retry blind (a publish can land server-side while the
           client reports an error).

Results append to pipeline/.state/fb-mirror-log.json (a JSON list).
Stdout prints one "POSTED <slug> <post_url>" line per success so the
cron worker can report links; a run with nothing to post prints only
a summary line.

CLI:
  python3 -u fb_mirror.py [--dry-run]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(PIPELINE_DIR, ".state")
PARKED_FILE = os.path.join(STATE_DIR, "social-fb-posts-staged-1107.json")
QUEUE_FILE = os.path.join(STATE_DIR, "social-publish-queue.json")
LOG_FILE = os.path.join(STATE_DIR, "fb-mirror-log.json")
SKIP_LIST_FILE = os.path.join(STATE_DIR, "social-skip-list.json")
ENV_FILE = os.path.expanduser("~/workspace/.env.supabase")

PAGE_ID = "1243823795489375"
FB_CLI = "/opt/hatch/bin/facebook-cli"
WINDOW_HOURS = 48
MAX_TEXT = 1024

CATEGORY_PRIORITY = [
    "immigration", "entertainment", "sports", "news", "technology",
    "nri-world", "markets-finance", "travel", "food", "lifestyle-health",
]

sys.path.insert(0, PIPELINE_DIR)


# ---------------------------------------------------------------- pure logic

def parse_ts(value):
    """ISO-8601 string -> aware datetime, or None if unparseable."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def trim_text(text, limit=MAX_TEXT):
    """Fit a staged post into the Page's character limit.

    Never trims the headline (first block) or the "Read the full
    story:" link line; the body in between absorbs the cut, and a
    trailing hashtag line is kept when it fits.
    """
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    headline = lines[0].strip()
    link_line = ""
    tag_line = ""
    body_lines = []
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("Read the full story:"):
            link_line = s
        elif s.startswith("#") and not body_lines and not link_line:
            tag_line = s
        elif s.startswith("#") and link_line:
            tag_line = s
        else:
            body_lines.append(ln)
    body = "\n".join(body_lines).strip()
    tail_parts = [p for p in (link_line, tag_line) if p]
    tail = "\n\n".join(tail_parts)
    fixed = len(headline) + (2 + len(tail) if tail else 0) + 2
    room = max(0, limit - fixed)
    if len(body) > room:
        body = body[:room].rsplit(" ", 1)[0].rstrip(" ,;:") if room else ""
    out = headline
    if body:
        out += "\n\n" + body
    if tail:
        out += "\n\n" + tail
    return out[:limit]


def merge_sources(parked_entries, queue_entries):
    """Combine the two staging sources into one candidate pool.

    Parked-file entries are facebook by construction (the file
    predates the shared queue) and are tagged _origin="parked".
    Shared-queue entries are kept only when channel == "facebook"
    and tagged _origin="queue". Selection (select_entries) dedupes
    by slug across the merged pool, so an article staged into both
    files still yields exactly one post.
    """
    merged = []
    for e in parked_entries:
        e = dict(e)
        e["_origin"] = "parked"
        merged.append(e)
    for e in queue_entries:
        if e.get("channel") != "facebook":
            continue
        e = dict(e)
        e["_origin"] = "queue"
        merged.append(e)
    return merged


def without_slug(entries, slug, channel=None):
    """Entries minus every entry for slug (optionally one channel)."""
    return [e for e in entries
            if not (e.get("slug") == slug
                    and (channel is None
                         or e.get("channel") == channel))]


def load_skip_slugs(path=SKIP_LIST_FILE):
    """Permanent social skip-list slugs (same file threads_auto reads)."""
    data = load_json(path, {})
    if isinstance(data, list):
        return set(data)
    return set(data.get("slugs", []))


def select_entries(entries, categories, flagged, now,
                   window_hours=WINDOW_HOURS, skip_slugs=frozenset()):
    """Pick the mirror posts from staged entries — ALL eligible ones,
    in category-priority order (caps lifted 2026-12-27).

    entries:       staged dicts from the parked file
    categories:    {slug: category} lookup (Supabase)
    flagged:       set of quarantined slugs
    skip_slugs:    set of permanently skip-listed slugs (never mirror)
    now:           aware datetime
    Returns an ordered list of entry dicts (each with "_category").
    """
    cutoff = now - timedelta(hours=window_hours)
    candidates = []
    for e in entries:
        if e.get("kind") != "article_post":
            continue
        if e.get("held"):
            continue  # Kiran-held entry (e.g. rights-unverified image) — never mirror
        slug = e.get("slug")
        if not slug or slug in flagged or slug in skip_slugs:
            continue
        ts = parse_ts(e.get("created_at"))
        if ts is None or ts < cutoff or ts > now:
            continue
        cat = categories.get(slug)
        rank = (CATEGORY_PRIORITY.index(cat)
                if cat in CATEGORY_PRIORITY else len(CATEGORY_PRIORITY))
        candidates.append((rank, ts, e, cat))
    candidates.sort(key=lambda t: (t[0], t[1]))
    selected = []
    seen_slugs = set()
    for _rank, _ts, e, cat in candidates:
        if e.get("slug") in seen_slugs:
            continue  # re-staged duplicate — one slug, one post
        seen_slugs.add(e.get("slug"))
        e = dict(e)
        e["_category"] = cat
        selected.append(e)
    return selected


# ------------------------------------------------------------------- helpers

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def remove_from_queue(slug):
    """Remove this run's facebook entries for slug from the shared
    queue, under the queue's own flock with a fresh read-modify-write
    (entries other producers appended mid-run are never clobbered).
    Falls back to a plain file rewrite if social_queue is
    unavailable."""
    try:
        import social_queue
        with social_queue.locked_queue() as entries:
            entries[:] = without_slug(entries, slug,
                                      channel="facebook")
        return
    except Exception:
        pass
    queue = load_json(QUEUE_FILE, {"entries": []})
    queue["entries"] = without_slug(queue.get("entries", []), slug,
                                    channel="facebook")
    save_json(QUEUE_FILE, queue)


def load_supabase_env():
    env = {}
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", "")


def fetch_categories(slugs):
    """{slug: category} from p2_articles via curl (urllib fails on proxy)."""
    if not slugs:
        return {}
    url_base, key = load_supabase_env()
    if not url_base or not key:
        raise RuntimeError("Supabase env not available (~/workspace/.env.supabase)")
    from urllib.parse import quote
    in_list = ",".join(f'"{s}"' for s in sorted(slugs))
    url = (f"{url_base}/rest/v1/p2_articles?select=slug,category"
           f"&slug=in.{quote('(' + in_list + ')', safe='(),')}")
    r = subprocess.run(
        ["curl", "-sS", url, "-H", f"apikey: {key}",
         "-H", f"Authorization: Bearer {key}"],
        capture_output=True, text=True, timeout=60)
    rows = json.loads(r.stdout)
    return {row["slug"]: row.get("category") for row in rows}


def download_image(url, dest):
    """Download + PIL-verify an image; True only if it is a real image."""
    r = subprocess.run(
        ["curl", "-sS", "-A", "TheVideshi/1.0", "-o", dest, url],
        capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False
    try:
        from PIL import Image
        with Image.open(dest) as im:
            im.verify()
        return True
    except Exception:
        return False


def fb_json(args, timeout=300):
    """Run facebook-cli, return parsed JSON dict or None."""
    r = subprocess.run([FB_CLI] + args, capture_output=True, text=True,
                       timeout=timeout)
    try:
        return json.loads(r.stdout)
    except (ValueError, TypeError):
        return None


def page_post_ids():
    """Post ids currently on the Page (from its own post list)."""
    d = fb_json(["pages", "posts", "list", "--page-id", PAGE_ID,
                 "--limit", "10"], timeout=120)
    if not d:
        return set()
    ids = set()
    meta = d.get("_meta", {}).get("data", {})
    for v in meta.get("fbids", []):
        ids.add(str(v))
    for post in d.get("posts", []) or []:
        if isinstance(post, dict) and post.get("id"):
            ids.add(str(post["id"]))
    return ids


def append_log(record):
    log = load_json(LOG_FILE, [])
    log.append(record)
    save_json(LOG_FILE, log)


# ---------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="print the selection without posting")
    args = ap.parse_args(argv)

    now = datetime.now(timezone.utc)
    parked = load_json(PARKED_FILE, {"entries": []})
    queue = load_json(QUEUE_FILE, {"entries": []})
    entries = merge_sources(parked.get("entries", []),
                            queue.get("entries", []))

    try:
        from flag_quarantine import flagged_slugs
        flagged = flagged_slugs()
    except Exception as exc:  # fail closed: no quarantine check, no posts
        print(f"ERROR: flag quarantine unavailable ({exc}); not posting")
        return 2

    # Category lookup only for entries that can actually be selected
    # (kind + window + quarantine pre-filter) — keeps the query small.
    skip_slugs = load_skip_slugs()
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    fresh_slugs = []
    for e in entries:
        slug = e.get("slug")
        if (e.get("kind") != "article_post" or not slug
                or slug in flagged or slug in skip_slugs):
            continue
        ts = parse_ts(e.get("created_at"))
        if ts is not None and cutoff <= ts <= now:
            fresh_slugs.append(slug)
    try:
        categories = fetch_categories(fresh_slugs)
    except Exception as exc:
        print(f"ERROR: category lookup failed ({exc}); not posting")
        return 2

    selected = select_entries(entries, categories, flagged, now,
                              skip_slugs=skip_slugs)

    if args.dry_run:
        print(f"DRY RUN: {len(selected)} selected")
        for e in selected:
            print(f"  {e['slug']} [{e.get('_category')}] "
                  f"({e.get('_origin', '?')}) "
                  f"text={len(trim_text(e.get('text', '')))} chars "
                  f"image={'yes' if e.get('image_url') else 'no'}")
        return 0

    if not selected:
        print("fb-mirror: nothing qualifies today")
        return 0

    for entry in selected:
        slug = entry["slug"]
        text = trim_text(entry.get("text", ""))
        cmd = ["pages", "posts", "create", "--page-id", PAGE_ID,
               "--privacy", "PUBLIC", "--text", text]
        tmp_img = None
        if entry.get("image_url"):
            fd, tmp_img = tempfile.mkstemp(suffix=".jpg",
                                           prefix="fb-mirror-")
            os.close(fd)
            if not download_image(entry["image_url"], tmp_img):
                append_log({"ts": now.isoformat(), "slug": slug,
                            "category": entry.get("_category"),
                            "status": "image_failed",
                            "detail": "staged image download/verify failed"})
                print(f"STOP: image for {slug} failed download/verify; "
                      f"entry left parked")
                if tmp_img:
                    os.unlink(tmp_img)
                return 1
            cmd += ["--file", tmp_img]
        try:
            result = fb_json(cmd)
        except subprocess.TimeoutExpired:
            append_log({"ts": now.isoformat(), "slug": slug,
                        "category": entry.get("_category"),
                        "status": "ambiguous",
                        "detail": "facebook-cli timed out"})
            print(f"STOP: publish of {slug} timed out (ambiguous); "
                  f"verify on the Page before any retry")
            return 1
        finally:
            if tmp_img and os.path.exists(tmp_img):
                os.unlink(tmp_img)

        post_id = str(result.get("post_id", "")) if result else ""
        post_url = result.get("post_url", "") if result else ""
        if not result or result.get("state") != "published" or not post_id:
            append_log({"ts": now.isoformat(), "slug": slug,
                        "category": entry.get("_category"),
                        "status": "ambiguous",
                        "detail": f"unexpected create result: "
                                  f"{str(result)[:200]}"})
            print(f"STOP: publish of {slug} returned an ambiguous "
                  f"result; entry left parked — verify on the Page")
            return 1

        if post_id not in page_post_ids():
            append_log({"ts": now.isoformat(), "slug": slug,
                        "category": entry.get("_category"),
                        "status": "unverified", "post_id": post_id,
                        "post_url": post_url,
                        "detail": "post_id not found in Page post list"})
            print(f"STOP: {slug} post {post_id} could not be verified "
                  f"on the Page; entry left parked")
            return 1

        # Verified — only now does the entry leave the staging
        # files. The slug is dropped from BOTH sources (it may sit
        # in both) so it can never be mirrored twice.
        parked["entries"] = without_slug(parked["entries"], slug)
        save_json(PARKED_FILE, parked)
        remove_from_queue(slug)
        append_log({"ts": now.isoformat(), "slug": slug,
                    "category": entry.get("_category"),
                    "source": entry.get("_origin"),
                    "status": "posted", "post_id": post_id,
                    "post_url": post_url})
        print(f"POSTED {slug} {post_url}")

    print(f"fb-mirror: done ({len(selected)} posted)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
