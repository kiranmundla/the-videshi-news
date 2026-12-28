#!/usr/bin/env python3
"""
social_verify_readout.py — The Videshi on-surface social verification.

WHY: on 2026-12-27 job logs both claimed posts that never landed and
reported errors for posts that had. This readout trusts neither: it
compares what the distribution jobs INTENDED to post on a given day
(the ledgers under pipeline/.state/) against what is actually ON each
surface, read back through the connectors:

  Facebook  — facebook-cli pages posts list (object_id / permalink)
  Instagram — instagram-cli insights-media-list (media_id / permalink)
  Threads   — threads-cli fetch-post-comments probe on each recorded
              post_id (carousel_mirror.comments_probe_confirms logic:
              live post => error null + integer total_count)
  X         — records-based by design (live reads are metered):
              pipeline/tweet-log.json API-issued tweet IDs +
              x-usage.json spend ledger.

Intended sources (all timestamps bucketed to the America/Los_Angeles
calendar day):
  fb-mirror-log.json            FB article posts (status == posted)
  carousels/posted.json         IG carousels
  carousels/mirrored.json       carousel mirrors to FB / Threads / X
                                (status posted => verify; unverified
                                => reported as unverified)
  threads-auto-log.json         Threads article posts (posted /
                                confirmed_live_manual => verify via
                                threads-posted.json post_ids;
                                parked_unverified / flush_stopped with
                                no later posted record => unverified)
  tweet-log.json                X article posts

Usage:
  python3 -u social_verify_readout.py [--date YYYY-MM-DD]
      (default: yesterday, America/Los_Angeles)

Writes pipeline/.state/social-verify/<date>.json and prints a compact
report. Exit codes: 0 = everything intended is verified on-surface;
2 = something intended is missing/unverified (or a surface read
failed); 1 = internal error. NEVER posts anything; read-only.
"""
import argparse, json, os, subprocess, sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, ".state")
PT = ZoneInfo("America/Los_Angeles")

FB_CLI = "/opt/hatch/bin/facebook-cli"
IG_CLI = "/opt/hatch/bin/instagram-cli"
FB_PAGE_ID = "1243823795489375"
IG_ACCOUNT_ID = "17841426005310230"

sys.path.insert(0, HERE)


def load_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return default


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def in_window(ts, start, end):
    return ts is not None and start <= ts < end


def run_cli(cmd, timeout=180):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    data = None
    if r.stdout and r.stdout.strip():
        try:
            data = json.loads(r.stdout)
        except ValueError:
            data = None
    return r.returncode, data, (r.stderr or "").strip()


# ---------------------------------------------------------------- intended
def collect_intended(start, end):
    """Return {surface: [ {slug, kind, ref, label} ]} plus an
    'unverified_by_record' list for entries the ledgers themselves
    already mark as not-confirmed."""
    intended = {"facebook": [], "instagram": [], "threads": [], "x": []}
    recorded_unverified = []  # (surface, slug, why)

    # --- Facebook article posts (fb_mirror) ---
    for e in load_json(os.path.join(STATE, "fb-mirror-log.json"), []):
        if e.get("status") != "posted":
            continue
        if in_window(parse_ts(e.get("ts")), start, end):
            intended["facebook"].append({
                "slug": e.get("slug"), "kind": "article_post",
                "ref": str(e.get("post_id") or ""),
                "permalink": e.get("post_url") or ""})

    # --- IG carousels ---
    posted = load_json(os.path.join(STATE, "carousels", "posted.json"), {})
    for slug, e in posted.items():
        if in_window(parse_ts(e.get("posted_at")), start, end):
            intended["instagram"].append({
                "slug": slug, "kind": "carousel",
                "ref": str(e.get("media_fbid") or ""),
                "permalink": e.get("permalink") or ""})

    # --- carousel mirrors (FB / Threads / X) ---
    mirrored = load_json(os.path.join(STATE, "carousels", "mirrored.json"), {})
    for slug, surfaces in mirrored.items():
        if not isinstance(surfaces, dict):
            continue
        for surf, key in (("facebook", "facebook"), ("threads", "threads"),
                          ("x", "x")):
            e = surfaces.get(key)
            if not isinstance(e, dict):
                continue
            if not in_window(parse_ts(e.get("mirrored_at")), start, end):
                continue
            if e.get("status") == "posted":
                intended[surf].append({
                    "slug": slug, "kind": "carousel_mirror",
                    "ref": str(e.get("post_id") or e.get("tweet_id") or ""),
                    "permalink": e.get("permalink") or ""})
            elif e.get("status") in ("unverified", "posted_unverified"):
                recorded_unverified.append(
                    (surf, slug, f"mirror record status={e.get('status')}"))

    # --- Threads article posts (threads_auto) ---
    tlog = load_json(os.path.join(STATE, "threads-auto-log.json"), [])
    tposted = load_json(os.path.join(STATE, "threads-posted.json"), {})
    post_ids = tposted.get("post_ids") or {}
    posted_slugs, troubled = set(), {}
    for e in tlog:
        if not in_window(parse_ts(e.get("ts")), start, end):
            continue
        slug, action = e.get("slug"), e.get("action")
        if not slug:
            continue
        if action in ("posted", "confirmed_live_manual"):
            posted_slugs.add(slug)          # log double-prints; dedupe
            troubled.pop(slug, None)
        elif action in ("parked_unverified", "flush_stopped"):
            if slug not in posted_slugs:
                troubled[slug] = action
    for slug in sorted(posted_slugs):
        intended["threads"].append({
            "slug": slug, "kind": "article_post",
            "ref": str(post_ids.get(slug) or ""), "permalink": ""})
    for slug, action in sorted(troubled.items()):
        recorded_unverified.append(
            ("threads", slug, f"threads_auto log: {action}, no posted record"))

    # --- X article posts (x-autopost) ---
    tlogx = load_json(os.path.join(HERE, "tweet-log.json"), {})
    for tweet_id, e in tlogx.items():
        if in_window(parse_ts(e.get("posted_at")), start, end):
            intended["x"].append({
                "slug": e.get("slug"), "kind": "article_post",
                "ref": str(tweet_id), "permalink": ""})

    return intended, recorded_unverified


# ---------------------------------------------------------------- surfaces
def fb_surface(start, end):
    """All Page posts published in the window.

    Returns ({object_id: permalink}, {article_slug: object_id}).
    The slug map comes from caption excerpts: the pfbid in a carousel
    create-response is NOT stable (2026-12-27: the Anahat carousel's
    recorded pfbid differed from its canonical list permalink), so
    slug-in-caption is the reliable secondary match."""
    found, by_slug, cursor = {}, {}, None
    for _ in range(8):  # up to 80 posts — far beyond a day's volume
        cmd = [FB_CLI, "pages", "posts", "list", "--page-id", FB_PAGE_ID,
               "--limit", "10", "--time-range", "LAST_28D"]
        if cursor:
            cmd += ["--cursor", cursor]
        rc, data, err = run_cli(cmd)
        if rc != 0 or not data:
            raise RuntimeError(f"facebook-cli list failed: {err[:200]}")
        results = data.get("results") or []
        if not results:
            break
        oldest = None
        for r in results:
            ts = parse_ts(r.get("published_time"))
            if ts is not None:
                oldest = ts if oldest is None else min(oldest, ts)
            if in_window(ts, start, end):
                oid = str(r.get("object_id"))
                found[oid] = r.get("permalink") or ""
                caption = ((r.get("metadata") or {}).get("caption_excerpt")
                           or "")
                marker = "thevideshi.com/articles/"
                if marker in caption:
                    slug = caption.split(marker, 1)[1].split()[0] \
                        .strip("/").split("/")[0]
                    if slug:
                        by_slug[slug] = oid
        cursor = data.get("cursor")
        if not cursor or (oldest is not None and oldest < start):
            break
    return found, by_slug


def ig_surface(start, end):
    """Recent IG media in the window: {media_id: permalink}."""
    rc, data, err = run_cli(
        [IG_CLI, "insights-media-list", "--account-id", IG_ACCOUNT_ID])
    if rc != 0 or not data:
        raise RuntimeError(f"instagram-cli insights-media-list failed: {err[:200]}")
    found = {}
    for row in data.get("rows") or []:
        ts = parse_ts(row.get("published_at"))
        if in_window(ts, start, end):
            found[str(row.get("media_id"))] = row.get("permalink") or ""
    return found


def threads_probe(post_id):
    from carousel_mirror import threads_verify
    return threads_verify(str(post_id))


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (PT); default yesterday PT")
    args = ap.parse_args()

    if args.date:
        day = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        day = (datetime.now(PT) - timedelta(days=1)).date()
    start = datetime(day.year, day.month, day.day, tzinfo=PT)
    end = start + timedelta(days=1)

    intended, recorded_unverified = collect_intended(start, end)
    problems = []   # (surface, slug, why)
    lines = [f"Social verify — {day.isoformat()} (PT)"]

    # Facebook ------------------------------------------------------
    try:
        fb, fb_by_slug = fb_surface(start, end)
        ok = 0
        for it in intended["facebook"]:
            hit = (it["ref"] and it["ref"] in fb) or \
                  (it["permalink"] and it["permalink"] in fb.values()) or \
                  (it["slug"] and it["slug"] in fb_by_slug)
            if hit:
                ok += 1
            else:
                problems.append(("facebook", it["slug"],
                                 "not in Page posts list"))
        lines.append(f"Facebook: intended {len(intended['facebook'])}, "
                     f"verified {ok}")
    except Exception as e:
        problems.append(("facebook", "-", f"surface read failed: {e}"))
        lines.append(f"Facebook: intended {len(intended['facebook'])}, "
                     f"verified ? (read failed)")

    # Instagram -----------------------------------------------------
    try:
        ig = ig_surface(start, end)
        ok = 0
        for it in intended["instagram"]:
            hit = (it["ref"] and it["ref"] in ig) or \
                  (it["permalink"] and it["permalink"] in ig.values())
            if hit:
                ok += 1
            else:
                problems.append(("instagram", it["slug"],
                                 "not in insights-media-list"))
        lines.append(f"Instagram: intended {len(intended['instagram'])}, "
                     f"verified {ok}")
    except Exception as e:
        problems.append(("instagram", "-", f"surface read failed: {e}"))
        lines.append(f"Instagram: intended {len(intended['instagram'])}, "
                     f"verified ? (read failed)")

    # Threads -------------------------------------------------------
    ok = 0
    for it in intended["threads"]:
        if not it["ref"]:
            problems.append(("threads", it["slug"], "no post_id recorded"))
            continue
        try:
            if threads_probe(it["ref"]):
                ok += 1
            else:
                problems.append(("threads", it["slug"],
                                 f"probe did not confirm post {it['ref']}"))
        except Exception as e:
            problems.append(("threads", it["slug"], f"probe error: {e}"))
    lines.append(f"Threads: intended {len(intended['threads'])}, "
                 f"verified {ok}")

    # X (records-based) ----------------------------------------------
    xusage = load_json(os.path.join(HERE, "x-usage.json"), {})
    lines.append(f"X: intended {len(intended['x'])}, recorded "
                 f"{len(intended['x'])} (tweet-log API IDs; month spend "
                 f"${xusage.get('cost', 0):.2f} of $25, "
                 f"{xusage.get('writes', 0)} writes + "
                 f"{xusage.get('writes_link', 0)} link writes)")

    for surf, slug, why in recorded_unverified:
        problems.append((surf, slug, f"ledger-unverified: {why}"))

    if problems:
        lines.append("MISSING / UNVERIFIED:")
        for surf, slug, why in problems:
            lines.append(f"  - {surf}: {slug} — {why}")
    else:
        lines.append("All intended posts verified on-surface.")

    out_dir = os.path.join(STATE, "social-verify")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{day.isoformat()}.json"), "w") as fh:
        json.dump({"date": day.isoformat(),
                   "intended": intended,
                   "problems": [{"surface": s, "slug": sl, "why": w}
                                for s, sl, w in problems],
                   "report": lines}, fh, indent=2)

    print("\n".join(lines))
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
