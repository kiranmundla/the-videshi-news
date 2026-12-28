#!/usr/bin/env python3
"""
Automated Threads poster — The Videshi (automated model, Kiran's go
2026-12-27: "post liberally on threads, facebook and instagram —
since they are free"; X stays metered, it is paid per post).

Replaces the delayed-publish sitting for Threads. Twice a day this
script drains the Threads entries staged in the shared publish queue
(pipeline/.state/social-publish-queue.json) through the standard
flush (social-publish-flush.py), under these rules:

  eligible    Threads entries that are not quarantined, not held,
              not skip-listed and not unverified (below) are flushed.
  quarantine  slugs in flag_quarantine.flagged_slugs() are SKIPPED —
              the entry stays queued and the skip is logged.
  held        entries flagged "held" are SKIPPED — stay queued, logged.
  skip-list   slugs in pipeline/.state/social-skip-list.json are
              DROPPED from the queue permanently (staging keeps
              re-adding some posts Kiran has already held; they must
              not be re-reported or re-posted every run).
  unverified  an entry marked "unverified": true was attempted before
              but its publish returned a confirmation error, so it may
              already be live. It is NEVER re-posted blind. Each run
              first tries to verify it against our own Threads
              profile (threads-cli): if a post carrying the article
              URL is found, the entry is dropped as done; otherwise
              (not found, or the profile cannot be read at all) the
              entry is moved to pipeline/.state/threads-parked.json
              for a human decision.
  other       non-Threads entries in the shared queue are not this
              job's business: they are set aside during the flush and
              restored afterwards, untouched.

Mechanics: the queue is partitioned under the queue lock, the flush
runs against ONLY the eligible Threads set, then the set-aside
entries are merged back. The queue file is never edited while a
flush process is running (checked up front — a running flush
aborts this run).

Flush stops: a threads-cli publish can fail its confirmation step
AFTER the post has actually landed (2026-12-27: the Ruhan Gupta
post went live while the flush reported failure and halted). A
flush stop therefore means "attempted, outcome unconfirmed", not
"failed, retry later". When the flush halts at an entry, this
script parks that entry as unverified (never re-posted blind) and
RESUMES the flush with the remaining eligible entries, so one
unconfirmed publish no longer blocks the whole run. Every flush
invocation's exit status and raw stdout/stderr are written to the
run log, so a stop always records the actual error text. Only a
stop whose entry cannot be identified halts the run for real.

Run log: pipeline/.state/threads-auto-log.json (JSON list).
Stdout prints one "POSTED <slug> <permalink-or-post-id>" line per
published post and one "PARKED <slug> ..." line per entry parked
mid-run, so the cron worker can report links; a quiet run prints
only a summary.

CLI:
  python3 -u threads_auto.py [--dry-run]
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(PIPELINE_DIR, ".state")
SKIP_LIST_FILE = os.path.join(STATE_DIR, "social-skip-list.json")
PARKED_FILE = os.path.join(STATE_DIR, "threads-parked.json")
LOG_FILE = os.path.join(STATE_DIR, "threads-auto-log.json")
ENV_FILE = os.path.expanduser("~/workspace/.env.supabase")

THREADS_CLI = "/opt/hatch/bin/threads-cli"
THREADS_ACCOUNT_ID = "17841436385342619"  # @the.videshi

sys.path.insert(0, PIPELINE_DIR)
import social_queue  # noqa: E402


# ---------------------------------------------------------------- pure logic

def partition_entries(entries, flagged, skip_slugs):
    """Classify queue entries for an automated Threads run.

    Returns {"eligible": [...], "keep": [...], "dropped": [...],
    "unverified": [...]} — input order preserved within each bucket.
      eligible:   Threads entries the flush may publish now
      keep:       entries restored to the queue after the flush
                  (non-Threads entries + quarantined/held Threads)
      dropped:    skip-listed Threads entries (removed for good)
      unverified: attempted-but-unverified Threads entries (handled
                  separately — never flushed blind)
    """
    eligible, keep, dropped, unverified = [], [], [], []
    for e in entries:
        if e.get("channel") != "threads":
            keep.append(e)
            continue
        slug = e.get("slug")
        if slug and slug in skip_slugs:
            dropped.append(e)
            continue
        if e.get("unverified"):
            unverified.append(e)
            continue
        if e.get("held"):
            keep.append(e)
            continue
        if slug and slug in flagged:
            keep.append(e)
            continue
        eligible.append(e)
    return {"eligible": eligible, "keep": keep,
            "dropped": dropped, "unverified": unverified}


def skip_reason(entry, flagged):
    """Why a kept Threads entry was skipped this run."""
    if entry.get("held"):
        return "held"
    if entry.get("slug") in flagged:
        return "flag_quarantined"
    return "other_channel"


def unverified_outcome(entry, profile_posts):
    """Decide an attempted-but-unverified entry's fate.

    profile_posts: list of our profile's post dicts, or None when the
    profile could not be read (CLI cannot resolve the account).
    Returns "live" only when a post carrying the article URL (or the
    slug) is actually found; every other outcome is "park" — the
    entry leaves the queue for threads-parked.json and is never
    re-posted blind.
    """
    if profile_posts is None:
        return "park"
    slug = entry.get("slug") or ""
    if not slug:
        return "park"
    needle = f"thevideshi.com/articles/{slug}"
    for post in profile_posts:
        blob = " ".join(str(post.get(k) or "") for k in
                        ("text", "caption", "permalink", "url"))
        if needle in blob or slug in blob:
            return "live"
    return "park"


def parse_flush_output(stdout, eligible):
    """Extract (posted, stopped_slug) from a flush run's stdout.

    posted: [(slug, result_id)] for "[threads/article_post]" success
    and already-published lines belonging to the eligible set.
    stopped_slug: slug of the entry the flush halted at, or None.

    Each post is recorded ONCE: the flush prints every success line
    twice — once inline as it publishes and once again in its
    end-of-run recap — so without dedupe the run's POSTED lines (and
    its log records) doubled every post (2026-12-27 evening run).
    """
    by_headline = {e.get("headline"): e.get("slug") for e in eligible}
    posted, stopped = [], None
    seen = set()

    def _record(slug, rid):
        pair = (slug, rid)
        if slug and pair not in seen:
            seen.add(pair)
            posted.append(pair)

    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("✓ [threads/article_post]"):
            label, _, rid = line.partition(" -> ")
            headline = label[len("✓ [threads/article_post]"):].strip()
            _record(by_headline.get(headline), rid.strip())
        elif line.startswith("Already published per ledger — dropped: "
                             "[threads/article_post]"):
            headline = line.split("[threads/article_post]", 1)[1].strip()
            _record(by_headline.get(headline), "already-published")
        elif line.startswith("STOPPED at: [threads/article_post]"):
            headline = line.split("[threads/article_post]", 1)[1].strip()
            stopped = by_headline.get(headline)
    return posted, stopped


def flush_attempt_record(returncode, stdout, stderr, batch):
    """Log record for one flush invocation: exit status plus the
    RAW stdout/stderr. The flush's own output is the only evidence
    when a publish's outcome is unclear, so it is captured in full
    — a stop must always leave the actual error text in the log."""
    return {"action": "flush_run",
            "returncode": returncode,
            "batch_slugs": [e.get("slug") for e in batch],
            "stdout": stdout,
            "stderr": stderr}


def error_excerpt(stdout, stderr, limit=2000):
    """Tail of a flush run's combined output — where the publish
    error behind a stop lives."""
    text = (stdout or "") + (stderr or "")
    return text[-limit:] if len(text) > limit else text


def after_stop(batch, posted_slugs, stopped_slug):
    """Split a halted flush batch into (park_entry, remaining).

    The stopped entry was attempted and its outcome is unconfirmed:
    it is parked as unverified, never re-posted blind. Entries the
    flush already posted are done; the rest were never attempted
    and stay eligible for a resumed flush. When the stopped entry
    cannot be identified, park_entry is None and remaining is
    empty — the caller must halt rather than guess which entry
    was attempted.
    """
    park_entry, remaining = None, []
    for e in batch:
        if e.get("slug") in posted_slugs:
            continue
        if stopped_slug is not None and e.get("slug") == stopped_slug:
            park_entry = e
            continue
        remaining.append(e)
    if park_entry is None:
        remaining = []
    return park_entry, remaining


def build_summary(posted, parked_unverified, skipped, dropped,
                  verified_done):
    """End-of-run accounting: what went out, what was parked
    unverified, and what was skipped (with reasons)."""
    return {
        "posted": [slug for slug, _rid in posted],
        "parked_unverified": [e.get("slug") for e in parked_unverified],
        "skipped": [{"slug": e.get("slug"), "reason": reason}
                    for e, reason in skipped],
        "dropped_skip_list": [e.get("slug") for e in dropped],
        "verified_done": [e.get("slug") for e in verified_done],
    }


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


def load_skip_slugs():
    data = load_json(SKIP_LIST_FILE, {})
    if isinstance(data, list):
        return set(data)
    return set(data.get("slugs", []))


def append_log(record):
    log = load_json(LOG_FILE, [])
    log.append(record)
    save_json(LOG_FILE, log)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def flush_running():
    r = subprocess.run(["pgrep", "-f", "social-publish-flus[h]"],
                       capture_output=True, text=True)
    return r.returncode == 0


def load_env():
    env = dict(os.environ)
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass
    return env


def cli_json(args, timeout=120):
    """Run threads-cli, return parsed JSON dict or None."""
    try:
        r = subprocess.run([THREADS_CLI] + args, capture_output=True,
                           text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        return json.loads(r.stdout)
    except (ValueError, TypeError):
        return None


def fetch_profile_posts():
    """Our own Threads posts via threads-cli, or None when the CLI
    cannot resolve the account (profile returns no user_id)."""
    profile = cli_json(["profile", "--account-id", THREADS_ACCOUNT_ID])
    user_id = None
    for p in (profile or {}).get("profiles", []) or []:
        if isinstance(p, dict) and p.get("user_id"):
            user_id = str(p["user_id"])
            break
    if not user_id:
        return None
    data = cli_json(["profile-threads", "--account-id", THREADS_ACCOUNT_ID,
                     "--user-id", user_id, "--first", "50"])
    if not data:
        return None
    posts = (data.get("threads") or data.get("posts")
             or data.get("data") or [])
    return [p for p in posts if isinstance(p, dict)]


def resolve_permalink(post_id):
    """Best-effort permalink for a Threads post id; None if unknown."""
    if not post_id or not str(post_id).isdigit():
        return None
    data = cli_json(["post", "--account-id", THREADS_ACCOUNT_ID,
                     "--post-id", str(post_id)], timeout=60)
    if not data:
        return None
    post = data.get("post") if isinstance(data.get("post"), dict) else data
    for key in ("permalink", "url"):
        if post.get(key):
            return post[key]
    return None


def park_entries(new_entries, reason):
    """Append entries to threads-parked.json (dedupe by entry id)."""
    if not new_entries:
        return
    parked = load_json(PARKED_FILE, {"entries": []})
    have = {e.get("id") for e in parked.get("entries", [])}
    for e in new_entries:
        if e.get("id") in have:
            continue
        rec = dict(e)
        rec["parked_at"] = now_iso()
        rec["parked_reason"] = reason
        parked.setdefault("entries", []).append(rec)
    save_json(PARKED_FILE, parked)


def created_ts(entry):
    try:
        return datetime.fromisoformat(
            entry.get("created_at") or "").timestamp()
    except Exception:
        return 0.0


# ---------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="print the partition plan without writing "
                         "or posting")
    args = ap.parse_args(argv)

    if flush_running():
        print("threads-auto: a social-publish-flush process is "
              "already running; aborting without touching the queue")
        return 3

    try:
        from flag_quarantine import flagged_slugs
        flagged = flagged_slugs()
    except Exception as exc:  # fail closed: no quarantine check, no posts
        print(f"ERROR: flag quarantine unavailable ({exc}); not posting")
        return 2

    skip_slugs = load_skip_slugs()
    snapshot = social_queue.load_entries()
    snapshot_ids = {e.get("id") for e in snapshot}
    parts = partition_entries(snapshot, flagged, skip_slugs)

    # Attempted-but-unverified entries: verify against the profile
    # before anything else. Verified live -> done; anything else ->
    # parked for a human, never re-posted blind.
    profile_posts = None
    if parts["unverified"]:
        profile_posts = fetch_profile_posts()
    verified_done, to_park = [], []
    park_reason = ("profile_unverifiable" if profile_posts is None
                   else "not_found_on_profile")
    for e in parts["unverified"]:
        if unverified_outcome(e, profile_posts) == "live":
            verified_done.append(e)
        else:
            to_park.append(e)

    if args.dry_run:
        print(f"DRY RUN: {len(parts['eligible'])} eligible, "
              f"{len(parts['keep'])} kept/skipped, "
              f"{len(parts['dropped'])} skip-list drops, "
              f"{len(verified_done)} unverified-but-live, "
              f"{len(to_park)} unverified-to-park")
        for e in parts["eligible"]:
            print(f"  WOULD POST {e.get('slug')}")
        for e in parts["keep"]:
            if e.get("channel") == "threads":
                print(f"  SKIP {e.get('slug')} ({skip_reason(e, flagged)})")
        for e in parts["dropped"]:
            print(f"  DROP {e.get('slug')} (skip-list)")
        for e in verified_done:
            print(f"  DONE {e.get('slug')} (verified live on profile)")
        for e in to_park:
            print(f"  PARK {e.get('slug')} ({park_reason})")
        return 0

    ts = now_iso()
    for e in parts["dropped"]:
        append_log({"ts": ts, "action": "dropped_skip_list",
                    "slug": e.get("slug")})
    for e in verified_done:
        append_log({"ts": ts, "action": "dropped_verified_live",
                    "slug": e.get("slug")})
    for e in to_park:
        append_log({"ts": ts, "action": "parked_unverified",
                    "slug": e.get("slug"), "detail": park_reason})
    park_entries(to_park, park_reason)
    for e in parts["keep"]:
        if e.get("channel") == "threads":
            append_log({"ts": ts, "action": "skipped",
                        "slug": e.get("slug"),
                        "detail": skip_reason(e, flagged)})

    # Partition the live queue: the flush sees ONLY the eligible set.
    # Entries staged after the snapshot are set aside too (unvetted —
    # the next run handles them) and merged back below.
    set_aside = list(parts["keep"])
    with social_queue.locked_queue() as entries:
        set_aside += [e for e in entries
                      if e.get("id") not in snapshot_ids]
        entries[:] = list(parts["eligible"])

    # Flush loop. A halt at an identifiable entry parks that entry
    # as attempted-but-unverified (it may already be live — never
    # re-post blind) and the flush RESUMES with the entries after
    # it. Only an unidentifiable stop halts the run.
    posted, parked_mid_run, halted = [], [], None
    remaining = list(parts["eligible"])
    while remaining:
        if parked_mid_run:
            # Re-partition to the unattempted remainder; sweep any
            # entries staged mid-run into the set-aside.
            with social_queue.locked_queue() as entries:
                set_aside += [e for e in entries
                              if e.get("id") not in snapshot_ids]
                entries[:] = list(remaining)
        batch = list(remaining)
        try:
            r = subprocess.run(
                [sys.executable, "-u", "social-publish-flush.py"],
                cwd=PIPELINE_DIR, env=load_env(),
                capture_output=True, text=True, timeout=1800)
            rc, out, err = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired as exc:
            rc = None
            out = (exc.stdout or b"").decode("utf-8", "replace") \
                if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = (exc.stderr or b"").decode("utf-8", "replace") \
                if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            err += "\nthreads-auto: flush timed out after 1800s"
        append_log({"ts": now_iso(),
                    **flush_attempt_record(rc, out, err, batch)})
        batch_posted, stopped_slug = parse_flush_output(out, batch)
        posted.extend(batch_posted)
        for slug, rid in batch_posted:
            append_log({"ts": now_iso(), "action": "posted",
                        "slug": slug, "result": rid})
        if stopped_slug is None:
            if rc != 0:
                rc_label = rc if rc is not None else "(timeout)"
                halted = (f"flush exited {rc_label} without a "
                          "STOPPED line; full output is in the "
                          "flush_run log record")
                print(f"threads-auto: {halted}; tail of its "
                      "output follows")
                print("\n".join((out + err).splitlines()[-10:]))
            remaining = []
            break
        park_entry, rest = after_stop(
            batch, {slug for slug, _rid in batch_posted}, stopped_slug)
        if park_entry is None:
            halted = (f"flush stopped at an entry that could not "
                      f"be identified ({stopped_slug!r}); full "
                      "output is in the flush_run log record")
            remaining = []
            break
        excerpt = error_excerpt(out, err)
        append_log({"ts": now_iso(), "action": "flush_stopped",
                    "slug": stopped_slug,
                    "detail": "publish attempted, outcome "
                              "unconfirmed; entry parked as "
                              "unverified and the flush resumed "
                              "with the remaining entries",
                    "error": excerpt})
        rec = dict(park_entry)
        rec["unverified"] = True
        rec["unverified_note"] = (
            "Publish attempted by the threads_auto flush; no "
            "confirmation returned, so the post may already be "
            "live. Parked — never re-post blind. Flush output "
            f"tail: {error_excerpt(out, err, 800)}")
        park_entries([rec], "publish_unconfirmed")
        parked_mid_run.append(park_entry)
        remaining = rest

    # Merge the set-aside entries back (flush leftovers + anything
    # staged during the flush are already in the file — never
    # duplicate a key, never resurrect dropped/parked entries).
    with social_queue.locked_queue() as entries:
        present = {social_queue.entry_key(e) for e in entries}
        for e in set_aside:
            if social_queue.entry_key(e) not in present:
                entries.append(e)
                present.add(social_queue.entry_key(e))
        entries.sort(key=created_ts)

    skipped = [(e, skip_reason(e, flagged)) for e in parts["keep"]
               if e.get("channel") == "threads"]
    parked_all = list(to_park) + parked_mid_run
    summary = build_summary(posted, parked_all, skipped,
                            parts["dropped"], verified_done)
    append_log({"ts": now_iso(), "action": "run_summary", **summary})

    for slug, rid in posted:
        link = resolve_permalink(rid) or rid
        print(f"POSTED {slug} {link}")
    for e in parked_mid_run:
        print(f"PARKED {e.get('slug')} (publish attempted, outcome "
              "unconfirmed — parked as unverified, NOT re-posted; "
              "the run continued)")
    if halted:
        print(f"HALTED {halted}")
    print(f"threads-auto: done — posted {len(posted)}, "
          f"parked-unverified {len(parked_all)}, "
          f"skipped {len(skipped)}, "
          f"dropped {len(parts['dropped'])}, "
          f"verified-done {len(verified_done)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
