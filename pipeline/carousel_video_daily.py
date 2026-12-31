#!/usr/bin/env python3
"""
carousel_video_daily.py — daily orchestrator for The Videshi
carousel videos (Kiran, 2026-12-29: top 2-3 stories/day, selective
on visual strength; "No short cuts. We want to get this right.")

Pipeline per day:
  1. POOL — articles published in the last --hours (default 30h).
  2. SELECT — keep only articles that clear the SAME eligibility
     gates as the Instagram carousel (carousel_builder.evaluate:
     published, not flag-quarantined, not skip-listed, >= 2 usable
     verified images >= 1080px wide, cover >= 1080px, >= 2
     takeaways, 4-6 card plan) AND have no prior carousel video
     (one video per article ever, tracked in
     pipeline/.state/carousel-videos.json). Rank by visual
     strength (see rank_candidates) and take the top --count
     (default 3). If fewer clear every bar, take what clears —
     bars are NEVER lowered to fill the count.
  3. PER ARTICLE — render (carousel_video_render.py) -> gates
     (carousel_video_produce.py: fact-check + carousel frame QA,
     unmodified) -> on genuine PASS only: publish to YouTube via
     reel_publish.py (PUBLIC, live-verified by the publisher),
     then mirror to Facebook as a Reel via facebook-cli (the
     fb-autopost.py route) with headline + summary + article
     link + hashtags, verified in the Page's post list.
  A gate FAIL is a normal outcome: recorded, nothing published
  for that article, the run moves on. One article's failure never
  blocks the others. Re-running is idempotent — an article with
  a terminal state entry is never re-processed. The one exception:
  ENVIRONMENT failures (missing Python module/binary, subprocess
  timeout — the VM package wipes that used to burn picks, e.g.
  2026-12-31's cv2 ModuleNotFoundError) are recorded as retryable
  env_error entries and stay eligible for later runs, up to
  ENV_ERROR_MAX_ATTEMPTS attempts; only then do they go terminal.

Music: rotation over pipeline/assets/carousel-music/ (see
LICENSES.md there) — never the same track on consecutive videos.

State: pipeline/.state/carousel-videos.json, atomic writes.
Every attempted article gets an entry: status (published /
gate_failed / render_gate_failed / render_error / env_error /
gate_error / publish_failed / fb_failed / dry_run_ready /
dry_run_held), verdict + QA score, YouTube + Facebook URLs,
music track. env_error entries carry retryable + env_attempts
and do not block re-processing until the attempt cap.

CLI:
  python3 -u carousel_video_daily.py [--dry-run] [--count 3]
      [--publish-limit N] [--hours 30]
  --dry-run: select + render + gates only; nothing is published
  and the state file is not written.
  --publish-limit: cap on videos actually published this run
  (default: --count). The proof run used --publish-limit 1.
Exit codes: 0 ok - 2 usage/error.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PIPELINE_DIR))

import carousel_builder as cb
import flag_quarantine

STATE_PATH = PIPELINE_DIR / ".state" / "carousel-videos.json"
BUILD_ROOT = PIPELINE_DIR / ".state" / "carousel-videos"
MUSIC_DIR = PIPELINE_DIR / "assets" / "carousel-music"
FB_CLI = "/opt/hatch/bin/facebook-cli"
FB_PAGE_ID = "1243823795489375"
SITE_ARTICLE = "https://www.thevideshi.com/articles/{slug}"

# Rotation order (LICENSES.md order). Never repeat consecutively.
TRACKS = [
    {"file": "deep-urban.mp3",       "title": "Deep Urban",
     "artist": "Eugenio Mininni", "start": 20.0},
    {"file": "driving-ambition.mp3", "title": "Driving Ambition",
     "artist": "Ahjay Stelino", "start": 10.0},
    {"file": "silent-descent.mp3",   "title": "Silent Descent",
     "artist": "Eugenio Mininni", "start": 10.0},
    {"file": "mountains.mp3",        "title": "Mountains",
     "artist": "Andrew Ev", "start": 10.0},
    {"file": "happy-times.mp3",      "title": "Happy Times",
     "artist": "Alejandro Magaña (A. M.)", "start": 10.0},
    {"file": "a-new-life.mp3",       "title": "A New Life",
     "artist": "Eugenio Mininni", "start": 10.0},
]

# Visual category fit: photo-led categories ahead of text-led
# policy explainers (Kiran's selection criteria, 2026-12-29).
CATEGORY_FIT = {
    "sports": 1.00, "entertainment": 0.95, "travel": 0.90,
    "food": 0.90, "lifestyle-health": 0.85, "news": 0.70,
    "technology": 0.60, "nri-world": 0.50, "markets-finance": 0.35,
    "immigration": 0.30,
}
DEFAULT_FIT = 0.50

# Environment-failure handling (2026-12-31): a subprocess failure
# caused by the environment — a wiped Python package
# (ModuleNotFoundError / ImportError), a missing binary
# (FileNotFoundError, e.g. ffmpeg), or a subprocess timeout — is
# NOT a verdict on the article. Such failures are recorded as
# retryable env_error entries; the article stays eligible until
# it has burned this many attempts across runs, then goes
# terminal so a genuinely broken environment can't loop forever.
ENV_ERROR_MAX_ATTEMPTS = 3
ENV_ERROR_MARKERS = ("ModuleNotFoundError", "ImportError",
                     "FileNotFoundError")


def is_env_error(text):
    """True when subprocess output shows an environment failure
    (missing module/binary) rather than a content/gate outcome."""
    if not text:
        return False
    return any(m in text for m in ENV_ERROR_MARKERS)


def entry_is_terminal(entry):
    """A state entry blocks re-processing, except a retryable
    environment failure still under the attempt cap."""
    if not entry or not entry.get("retryable"):
        return True
    if entry.get("terminal"):
        return True
    return (entry.get("env_attempts") or 0) >= ENV_ERROR_MAX_ATTEMPTS


def env_error_entry(entry, state, detail, stage):
    """Mark `entry` as a retryable environment failure, carrying
    the attempt count forward from the slug's previous entry.
    At the cap the entry goes terminal with the reason recorded."""
    slug = entry["slug"]
    prev = (state.get("videos", {}) or {}).get(slug) or {}
    attempts = (prev.get("env_attempts") or 0) + 1
    entry["status"] = "env_error"
    entry["retryable"] = True
    entry["env_attempts"] = attempts
    entry["env_stage"] = stage
    entry["detail"] = (detail or "")[-400:]
    if attempts >= ENV_ERROR_MAX_ATTEMPTS:
        entry["terminal"] = True
        entry["detail"] = (
            f"environment retries exhausted "
            f"({attempts}/{ENV_ERROR_MAX_ATTEMPTS} attempts, "
            f"last stage: {stage}): " + (detail or "")[-300:])
    return entry


# -- env / IO ------------------------------------------------------

def load_env_files():
    """Parse the pipeline env files into os.environ (setdefault),
    so subprocesses (produce / publish) inherit Supabase + OpenAI
    credentials the way the cron jobs source them."""
    for name in (".env.supabase", ".env.openai", ".env.youtube"):
        path = Path.home() / "workspace" / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(),
                                      v.strip().strip('"').strip("'"))


def _sb_env():
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        url, key = cb._sb_env()
    return url, key


def fetch_pool(hours):
    """Published articles from the last `hours`, newest first."""
    sb, key = _sb_env()
    since = (datetime.now(timezone.utc)
             - timedelta(hours=hours)).isoformat()
    cmd = ["curl", "-sS", "--fail", "-G", f"{sb}/rest/v1/p2_articles",
           "--data-urlencode",
           "select=id,slug,headline,subheadline,body,category,status,"
           "published_at,image_url,gallery_images,key_takeaways,tags,"
           "image_entities",
           "--data-urlencode", "status=eq.published",
           "--data-urlencode", f"published_at=gte.{since}",
           "--data-urlencode", "order=published_at.desc",
           "--data-urlencode", "limit=100",
           "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        raise RuntimeError(f"pool fetch failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)


def load_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    # Seed: the Kashmir video was produced and published by hand
    # through the same gates on 2026-12-29 (the format's proof).
    return {"videos": {
        "kashmir-cold-wave-freezes-dal-lake-gulmarg-minus-12-5": {
            "slug": "kashmir-cold-wave-freezes-dal-lake-gulmarg-minus-12-5",
            "headline": "Kashmir Cold Wave Freezes Dal Lake, Gulmarg "
                        "Drops to Minus 12.5 Degrees",
            "category": "news", "status": "published",
            "qa_score": 10.0, "factcheck": "pass",
            "youtube_url": "https://youtube.com/shorts/Ho8LYUmc6tg",
            "facebook_url": "https://facebook.com/reel/1893086315339643/",
            "music_track": "deep-urban.mp3",
            "published_at": "2026-12-30T02:27:00Z",
            "note": "seeded: manual gated run 2026-12-29 (format proof)",
        }}, "updated_at": None}


def save_state(state):
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, STATE_PATH)


# -- selection (pure, unit-tested) ---------------------------------

def upscale_of(width, height):
    """9:16-crop upscale factor for a source photo (renderer math)."""
    win_w = min(width, int(height * 1080 / 1920))
    return round(1080 / win_w, 3) if win_w else 99.0


def rank_candidates(cands):
    """Rank eligible candidates by visual strength. Each cand:
    {slug, category, published_at, n_cards,
     images: [{width, height}, ...] in article order (cover first)}.
    Score = 0.45 photo fitness + 0.25 card count + 0.30 category
    fit; ties break to the newer article. Photo fitness per image
    is min(1, 1.25/upscale) — full marks at <= 1.25x upscale,
    degrading linearly beyond; the cover counts double."""
    def score(c):
        qs, ws = [], []
        for i, im in enumerate(c["images"]):
            u = upscale_of(im["width"], im["height"])
            qs.append(min(1.0, 1.25 / u))
            ws.append(2.0 if i == 0 else 1.0)
        photo = sum(q * w for q, w in zip(qs, ws)) / sum(ws) if ws else 0.0
        card = min(1.0, max(0.0, (c["n_cards"] - 4) / 2.0))
        fit = CATEGORY_FIT.get(c.get("category") or "", DEFAULT_FIT)
        total = 0.45 * photo + 0.25 * card + 0.30 * fit
        return {"photo": round(photo, 3), "cards": round(card, 3),
                "fit": fit, "total": round(total, 4)}

    out = []
    for c in cands:
        c = dict(c)
        c["score"] = score(c)
        c["upscales"] = [upscale_of(im["width"], im["height"])
                          for im in c["images"]]
        out.append(c)
    out.sort(key=lambda c: (c["score"]["total"], c["published_at"]),
             reverse=True)
    return out


def select(pool, state, hours):
    """Apply the carousel gates + the one-video-per-article guard.
    Returns (ranked, rejected) where rejected is [{slug, reason}]."""
    flagged = flag_quarantine.flagged_slugs()
    try:
        with open(PIPELINE_DIR / ".state" / "social-skip-list.json") as f:
            data = json.load(f)
        skip = set(data if isinstance(data, list) else data.get("slugs", []))
    except (OSError, ValueError):
        skip = set()
    videos = state.get("videos", {})
    cands, rejected = [], []
    for article in pool:
        slug = article.get("slug") or "?"
        prev = videos.get(slug)
        if prev is not None and entry_is_terminal(prev):
            reason = ("environment failure retries exhausted"
                      if prev.get("retryable")
                      else "already has a carousel video")
            rejected.append({"slug": slug, "reason": reason})
            continue
        outdir = BUILD_ROOT / slug
        outdir.mkdir(parents=True, exist_ok=True)
        urls = cb.extract_image_urls(article)
        sizes, _local = cb.download_images(urls, str(outdir))
        try:
            usable = cb.evaluate(article, flagged, sizes, skip_slugs=skip)
            plan = cb.plan_cards(article, usable)
        except cb.GateFailure as e:
            rejected.append({"slug": slug, "reason": str(e)})
            continue
        cands.append({
            "slug": slug, "article": article,
            "category": article.get("category"),
            "published_at": article.get("published_at") or "",
            "n_cards": len(plan),
            "images": [{"width": u["width"], "height": u["height"]}
                       for u in usable],
        })
    return rank_candidates(cands), rejected


def next_track(state):
    """Next music track in rotation — never the track used by the
    most recent published video."""
    used = [v.get("music_track") for v in state.get("videos", {}).values()
            if v.get("status") == "published" and v.get("music_track")]
    last = used[-1] if used else None
    files = [t["file"] for t in TRACKS]
    if last in files:
        nxt = TRACKS[(files.index(last) + 1) % len(TRACKS)]
    else:
        nxt = TRACKS[0]
    if nxt["file"] == last and len(TRACKS) > 1:
        nxt = TRACKS[(files.index(nxt["file"]) + 1) % len(TRACKS)]
    return nxt


# -- publishing ------------------------------------------------------

def _hashtag(tag):
    words = re.findall(r"[A-Za-z0-9]+", tag or "")
    return "".join(w[:1].upper() + w[1:] for w in words)


def fb_caption(article):
    """Headline + summary + article link + hashtags, <= 1024 chars
    (facebook-cli text cap), the Kashmir mirror's proven shape."""
    headline = cb._clean_text(article.get("headline") or "")
    summary = cb._clean_text(article.get("subheadline") or "")
    url = SITE_ARTICLE.format(slug=article["slug"])
    tags = []
    for t in article.get("tags") or []:
        h = _hashtag(t)
        if h and h not in tags:
            tags.append(h)
    tags += [t for t in ("TheVideshi", "IndianDiaspora") if t not in tags]
    tagline = " ".join(f"#{t}" for t in tags[:6])
    parts = [headline]
    if summary:
        parts.append(summary)
    parts.append(f"Read the full story: {url}")
    parts.append(tagline)
    text = "\n\n".join(parts)
    if len(text) > 1024:  # trim the summary, never the link/tags
        over = len(text) - 1024
        summary = summary[:max(0, len(summary) - over - 1)].rstrip() + "…"
        parts[1] = summary
        text = "\n\n".join(p for p in parts if p)
    return text


def fb_publish(video_path, article):
    """Post the video to the Page via facebook-cli (fb-autopost.py
    route). Returns (post_dict, error)."""
    text = fb_caption(article)
    cmd = [FB_CLI, "pages", "posts", "create", "--page-id", FB_PAGE_ID,
           "--text", text, "--privacy", "PUBLIC",
           "--file", str(video_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=300)
    except subprocess.TimeoutExpired:
        post = fb_verify(article)
        return (post, None) if post else (None, "facebook-cli timed out "
                                                 "and post not found")
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        post = fb_verify(article)
        return (post, None) if post else (None, f"facebook-cli output "
                                                 f"not JSON: {r.stdout[:200]}")
    if data.get("state") == "published" or data.get("post_id") \
            or data.get("object_id"):
        return data, None
    return None, f"facebook-cli: {r.stdout[:300] or r.stderr[:300]}"


def fb_verify(article, polls=8, wait_s=20):
    """Read-back: find the post in the Page's recent posts by its
    article URL (unique per article). Returns the post dict."""
    url = SITE_ARTICLE.format(slug=article["slug"])
    cmd = [FB_CLI, "pages", "posts", "list", "--page-id", FB_PAGE_ID]
    for attempt in range(polls):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=60)
            data = json.loads(r.stdout)
        except Exception:
            data = {}
        for post in data.get("results", []):
            meta = post.get("metadata") or {}
            text = post.get("text") or meta.get("caption_excerpt") or ""
            if url in text:
                return post
        if attempt < polls - 1:
            time.sleep(wait_s)
    return None


def fb_post_url(post):
    if not post:
        return None
    if post.get("post_url"):
        return post["post_url"]
    pid = post.get("post_id") or post.get("object_id")
    return f"https://www.facebook.com/{pid}" if pid else None


def run_step(cmd, timeout=1800):
    print("+", " ".join(str(c) for c in cmd[:8]), "...", flush=True)
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout)


def process(cand, state, track, dry_run):
    """Render -> gates -> (publish -> FB) for one candidate.
    Returns the state entry dict."""
    slug = cand["slug"]
    article = cand["article"]
    outdir = BUILD_ROOT / slug
    run_dir = PIPELINE_DIR / "reel-runs" / f"carousel-{slug}"
    entry = {"slug": slug,
             "headline": article.get("headline"),
             "category": article.get("category"),
             "score": cand["score"], "n_cards": cand["n_cards"],
             "upscales": cand["upscales"],
             "music_track": track["file"],
             "attempted_at": datetime.now(timezone.utc).isoformat()}

    # 1. Render.
    try:
        r = run_step([sys.executable, "-u",
                      str(PIPELINE_DIR / "carousel_video_render.py"),
                      "--slug", slug,
                      "--music", str(MUSIC_DIR / track["file"]),
                      "--music-start", str(track["start"]),
                      "--outdir", str(outdir)])
    except subprocess.TimeoutExpired:
        return env_error_entry(entry, state,
                               "render subprocess timed out", "render")
    if r.returncode == 3:
        entry["status"] = "render_gate_failed"
        m = re.search(r"CAROUSEL GATE FAIL: (.*)", r.stdout + r.stderr)
        entry["detail"] = m.group(1)[:400] if m else "carousel gate"
        return entry
    if r.returncode != 0:
        out = r.stdout + r.stderr
        if is_env_error(out):
            return env_error_entry(entry, state, out, "render")
        entry["status"] = "render_error"
        entry["detail"] = out[-400:]
        return entry
    master = outdir / "master.mp4"
    entry["video"] = str(master)

    # 2. Gates (fact-check + frame QA, unmodified).
    try:
        r = run_step([sys.executable, "-u",
                      str(PIPELINE_DIR / "carousel_video_produce.py"),
                      "--slug", slug, "--video", str(master),
                      "--outdir", str(run_dir),
                      "--carousel-manifest",
                      str(outdir / "manifest.json"),
                      "--qa-plan", str(outdir / "qa-plan.json")])
    except subprocess.TimeoutExpired:
        return env_error_entry(entry, state,
                               "gate subprocess timed out", "gates")
    verdict_path = run_dir / "verdict.json"
    verdict = json.loads(verdict_path.read_text()) \
        if verdict_path.exists() else {}
    entry["verdict_status"] = verdict.get("status")
    entry["stage"] = verdict.get("stage")
    qa = verdict.get("qa") or {}
    entry["qa_score"] = qa.get("score")
    entry["qa_failing_checks"] = qa.get("failing_checks")
    fc = verdict.get("factcheck") or {}
    entry["factcheck"] = fc.get("verdict")
    entry["factcheck_held_claims"] = fc.get("held_claims")
    if r.returncode != 0 or verdict.get("status") != "ready":
        # No verdict at all + an environment signature in the
        # output = the gate machinery never ran (e.g. a wiped
        # package): retryable, not a gate verdict on the article.
        # A real verdict (held/failed) always stands as terminal.
        if not verdict and is_env_error(r.stdout + r.stderr):
            return env_error_entry(entry, state,
                                   r.stdout + r.stderr, "gates")
        entry["status"] = "gate_failed"
        return entry
    if dry_run:
        entry["status"] = "dry_run_ready"
        return entry

    # 3. YouTube publish (reel_publish.py, unmodified, PUBLIC).
    r = run_step([sys.executable, "-u",
                  str(PIPELINE_DIR / "reel_publish.py"),
                  "--verdict", str(verdict_path)])
    result = None
    try:
        start = r.stdout.index("{")
        result, _ = json.JSONDecoder().raw_decode(r.stdout[start:])
    except Exception:
        pass
    if r.returncode != 0 or not result or not result.get("video_id"):
        entry["status"] = "publish_failed"
        entry["detail"] = (r.stdout + r.stderr)[-500:]
        return entry
    entry["youtube_url"] = result.get("shorts_url") or result.get("url")
    entry["youtube_privacy"] = result.get("privacy")
    entry["youtube_title"] = result.get("live_title")

    # 4. Facebook mirror (facebook-cli), verified in the post list.
    post, err = fb_publish(master, article)
    if post is None:
        entry["status"] = "fb_failed"
        entry["detail"] = err
        return entry
    verified = fb_verify(article)
    entry["facebook_url"] = fb_post_url(verified) or fb_post_url(post)
    entry["facebook_post_id"] = (verified or post).get("post_id") \
        or (verified or post).get("object_id")
    entry["facebook_verified"] = bool(verified)
    entry["status"] = "published"
    entry["published_at"] = datetime.now(timezone.utc).isoformat()
    return entry


# -- main ------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--dry-run", action="store_true",
                    help="select + render + gates only; no publish, "
                         "no state writes")
    ap.add_argument("--count", type=int, default=3,
                    help="articles to attempt (default 3)")
    ap.add_argument("--publish-limit", type=int, default=None,
                    help="max videos to publish this run "
                         "(default: --count)")
    ap.add_argument("--hours", type=float, default=30.0,
                    help="pool window in hours (default 30)")
    args = ap.parse_args(argv)
    publish_limit = args.publish_limit if args.publish_limit is not None \
        else args.count

    load_env_files()
    state = load_state()
    pool = fetch_pool(args.hours)
    print(f"pool: {len(pool)} published articles in last {args.hours}h")
    ranked, rejected = select(pool, state, args.hours)
    print(f"eligible: {len(ranked)} - rejected: {len(rejected)}")
    for j, rj in enumerate(rejected, 1):
        print(f"  reject: {rj['slug']} - {rj['reason']}")
    print("ranked:")
    for i, c in enumerate(ranked, 1):
        s = c["score"]
        print(f"  {i}. {c['slug']} - total {s['total']} "
              f"(photo {s['photo']}, cards {s['cards']} "
              f"[{c['n_cards']} cards], fit {s['fit']}, "
              f"upscales {c['upscales']}) [{c['category']}]")

    picked = ranked[:args.count]
    published = 0
    results = []
    for cand in picked:
        if not args.dry_run and published >= publish_limit:
            print(f"publish limit ({publish_limit}) reached - stopping")
            break
        track = next_track(state)
        print(f"\n=== {cand['slug']} - music {track['file']} ===")
        entry = process(cand, state, track, args.dry_run)
        print(f"  -> {entry['status']}"
              + (f" - QA {entry.get('qa_score')}" if entry.get("qa_score")
                 is not None else "")
              + (f" - {entry.get('detail', '')}" if entry.get("detail")
                 else ""))
        if entry.get("youtube_url"):
            print(f"  YouTube: {entry['youtube_url']}")
        if entry.get("facebook_url"):
            print(f"  Facebook: {entry['facebook_url']}")
        results.append(entry)
        if not args.dry_run:
            state.setdefault("videos", {})[cand["slug"]] = entry
            save_state(state)
        if entry["status"] == "published":
            published += 1

    print(f"\nsummary: attempted {len(results)}, published {published}"
          + (" (dry run - nothing published, state untouched)"
             if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
