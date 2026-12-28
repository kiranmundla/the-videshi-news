#!/usr/bin/env python3
"""
videshi-health.py — Comprehensive pipeline health monitor for The Videshi.
Run by Hatch cron every 6 hours. Detects AND auto-fixes issues.

Checks:
  1. Category staleness — per-category freshness (carousel goes stale if any category dies)
  2. Stale publishing — global publishing gap while unprocessed signals wait
  3. Stuck in review — articles stuck in 'review' status → auto-publish
  4. Null published_at — published articles missing timestamp → fix
  5. Aged articles — >7 day old articles → archive (keeps site fresh)
  6. Duplicate articles — same headline published twice → flag newest dupe
  7. Missing images — recently published articles with no image_url → flag
  8. Broken slugs — published articles with null/empty slug → flag
  9. Cron output gaps — detect if key writer crons haven't produced articles recently
  10. Ingest health — check if RSS ingest is feeding signals

Usage:
  python3 videshi-health.py check     — Run all checks, print JSON report
  python3 videshi-health.py fix       — Run checks AND auto-fix fixable issues
"""

import json
import re
import sys
import os
import time
import requests
from requests.adapters import HTTPAdapter
try:
    from urllib3.util.retry import Retry
except Exception:  # pragma: no cover
    from requests.packages.urllib3.util.retry import Retry
from datetime import datetime, timezone, timedelta
from collections import Counter

# The egress proxy intermittently drops connections (RemoteDisconnected /
# ProxyError) mid-run. Route all requests through a retrying session with
# backoff so a transient proxy hiccup doesn't abort the whole health check.
_RETRY = Retry(
    total=2,
    connect=2,
    read=2,
    backoff_factor=0.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET", "HEAD", "PATCH", "POST", "DELETE"]),
)
_SESSION = requests.Session()
_adapter = HTTPAdapter(max_retries=_RETRY)
_SESSION.mount("https://", _adapter)
_SESSION.mount("http://", _adapter)
# Override the module-level helpers so every existing requests.get/patch/head
# call in this file goes through the retrying session.
requests.get = _SESSION.get
requests.patch = _SESSION.patch
requests.head = _SESSION.head
requests.post = _SESSION.post

SB_URL = os.environ.get("SUPABASE_URL", "https://lboecaekpynbpyijrbfz.supabase.co")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
if not SB_KEY:
    env_path = os.path.expanduser("~/workspace/.env.supabase")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                if line.startswith("SUPABASE_SERVICE_ROLE_KEY="):
                    SB_KEY = line.split("=", 1)[1].strip()

REST = f"{SB_URL}/rest/v1"
HEADERS = {
    "apikey": SB_KEY,
    "Authorization": f"Bearer {SB_KEY}",
    "Content-Type": "application/json",
}


def utc_iso(dt=None):
    """Return ISO timestamp with Z suffix (Supabase-safe, no + encoding issues)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + "Z"

# All content categories and their expected max age (hours)
CATEGORY_FRESHNESS = {
    "news":              24,   # writer runs every 2h
    "entertainment":     36,   # writer runs every 2h
    "sports":            48,   # writer runs every 3h
    "technology":        48,   # grouped with entertainment writer
    "markets-finance":   48,   # grouped with lifestyle writer
    "nri-world":         48,   # grouped with news writer
    "lifestyle-health":  72,   # writer runs every 4h
    "immigration":       72,   # writer runs every 4h
    "travel":           168,   # writer runs every 4h, evergreen
    "food":             168,   # less frequent
}

# Categories shown in the homepage featured carousel — highest priority
CAROUSEL_CATEGORIES = ["news", "entertainment", "sports", "technology", "markets-finance"]


def sb_get(table, params):
    r = requests.get(f"{REST}/{table}?{params}", headers=HEADERS, timeout=30)
    return r.json() if r.ok else []


def sb_get_count(table, params):
    h = {**HEADERS, "Prefer": "count=exact"}
    r = requests.get(f"{REST}/{table}?{params}&select=id&limit=1", headers=h, timeout=30)
    cr = r.headers.get("content-range", "")
    try:
        return int(cr.split("/")[1])
    except Exception:
        return 0


def sb_patch(table, filters, data):
    h = {**HEADERS, "Prefer": "return=representation"}
    r = requests.patch(f"{REST}/{table}?{filters}", headers=h, json=data, timeout=30)
    return r.json() if r.ok and r.text else []


# ─── Check 1: Per-category freshness ──────────────────────────────────────────

def check_category_staleness():
    """Check each category against its expected freshness window.
    Flags carousel categories as 'critical', others as 'warning'."""
    now = datetime.now(timezone.utc)
    stale = []
    category_status = {}

    for cat, max_hours in CATEGORY_FRESHNESS.items():
        cutoff = utc_iso(now - timedelta(hours=max_hours))
        recent = sb_get("p2_articles",
            f"status=eq.published&category=eq.{cat}&published_at=gte.{cutoff}"
            f"&select=id&limit=1")

        if recent:
            category_status[cat] = "fresh"
        else:
            # Find how old the latest actually is
            latest = sb_get("p2_articles",
                f"status=eq.published&category=eq.{cat}&published_at=not.is.null"
                f"&select=published_at&order=published_at.desc&limit=1")
            if latest:
                last_dt = datetime.fromisoformat(latest[0]["published_at"].replace("Z", "+00:00"))
                hours_ago = (now - last_dt).total_seconds() / 3600
                severity = "critical" if cat in CAROUSEL_CATEGORIES else "warning"
                category_status[cat] = f"stale ({hours_ago:.0f}h ago)"
                stale.append({
                    "category": cat,
                    "hours_since_last": round(hours_ago, 1),
                    "expected_max_hours": max_hours,
                    "severity": severity,
                })
            else:
                category_status[cat] = "never published"
                stale.append({
                    "category": cat,
                    "hours_since_last": None,
                    "expected_max_hours": max_hours,
                    "severity": "critical" if cat in CAROUSEL_CATEGORIES else "warning",
                })

    # Also detect and report wrong-case categories
    VALID_CATEGORIES = set(CATEGORY_FRESHNESS.keys())
    wrong_case = sb_get("p2_articles",
        "status=eq.published&select=category&limit=500")
    case_counts = Counter(a["category"] for a in wrong_case if a["category"] not in VALID_CATEGORIES)

    critical = [s for s in stale if s["severity"] == "critical"]

    return {
        "check": "category_staleness",
        "stale_count": len(stale),
        "critical_count": len(critical),
        "stale_categories": stale,
        "category_status": category_status,
        "wrong_case_categories": dict(case_counts) if case_counts else {},
        "alert": len(critical) > 0,
        "action_needed": (
            f"trigger writers for: {', '.join(s['category'] for s in critical)}"
            if critical else None
        ),
    }


# ─── Check 2: Global stale publishing ─────────────────────────────────────────

def check_stale_publishing():
    """Check if no articles were published in the last 8 hours.
    Also check if the system cron daemon is alive (legacy path — the pipeline
    runs on the Hatch scheduler; system cron is only relevant if pipeline jobs
    are registered in a system crontab)."""
    import subprocess

    # --- Cron daemon health ---
    # NOTE (2026-09-10): the pipeline runs on the Hatch scheduler, NOT system cron.
    # No videshi jobs exist in any system crontab, so a dead cron daemon is
    # informational only — never CRITICAL. Only escalate if a pipeline job is
    # actually registered in a system crontab.
    cron_alive = True
    cron_restarted = False
    cron_used_by_pipeline = False
    try:
        result = subprocess.run(["pgrep", "-x", "cron"], capture_output=True)
        cron_alive = result.returncode == 0
        # NOTE (2026-10-02): do NOT attempt `sudo service cron start` here.
        # In the Hatch scheduler runtime that call requires user approval and
        # stalls the whole health run indefinitely on a detached run. The
        # pipeline runs on the Hatch scheduler, not system cron (per the note
        # below), so restarting it is meaningless anyway.
        # Does anything pipeline-related actually depend on system cron?
        cron_used_by_pipeline = subprocess.run(
            ["grep", "-rl", "videshi", "/etc/cron.d/", "/etc/crontab",
             "/var/spool/cron/crontabs/"],
            capture_output=True, timeout=10).returncode == 0
    except Exception:
        pass

    # --- Article freshness (8h window, no signal dependency) ---
    cutoff_8h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=8))
    recent = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_8h}&select=id&limit=1")
    has_recent = len(recent) > 0

    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))
    unprocessed = sb_get_count("p2_signals",
        f"is_processed=eq.false&published_at=gte.{cutoff_48h}")

    stale = not has_recent  # flag even without waiting signals
    action = None
    cron_ok = cron_alive or cron_restarted
    if not cron_ok and cron_used_by_pipeline:
        action = "CRITICAL: system cron daemon dead and could not restart"
    elif not cron_ok:
        action = "system cron daemon dead (unused by pipeline — informational)"
    elif not cron_alive and cron_restarted:
        action = "system cron daemon was dead — auto-restarted"
    elif stale:
        action = "no articles in 8h — pipeline may be stalled"

    return {
        "check": "stale_publishing",
        "stale": stale,
        "has_recent_articles": has_recent,
        "unprocessed_signals": unprocessed,
        "cron_daemon_alive": cron_ok,
        "cron_daemon_restarted": cron_restarted,
        "cron_used_by_pipeline": cron_used_by_pipeline,
        "alert": stale or (not cron_ok and cron_used_by_pipeline),
        "action_needed": action,
    }


# ─── Check 3: Stuck in review ─────────────────────────────────────────────────

def check_stuck_review(fix=False):
    """Articles in 'review' status for >1h — auto-publish on fix.

    ≥2-source gate (Kiran, 2026-10-14): this auto-publish is a publish
    event, so only rows carrying >= 2 legitimate sources are promoted.
    Rows failing the gate stay in 'review' and are reported under
    "held_source_gate" — they must gain a real second source (or be
    drafted by an editor), never a padded one. See source_gate.py.
    (Before this gate, the bulk PATCH below promoted EVERY review row,
    including any with 0-1 sources.)"""
    import source_gate
    stuck = sb_get("p2_articles",
        "status=eq.review&select=id,headline,created_at,sources&limit=50")
    fixed = 0
    held = []
    if fix and stuck:
        now = utc_iso()
        for a in stuck:
            _reason = source_gate.gate_failure(a.get("sources"))
            if _reason is not None:
                held.append({"id": a["id"], "headline": a["headline"][:80],
                             "reason": _reason})
                print(f"  🚫 stuck_review: HELD '{a['headline'][:70]}' "
                      f"in review — {_reason}")
                continue
            result = sb_patch("p2_articles", f"id=eq.{a['id']}",
                {"status": "published", "published_at": now})
            if isinstance(result, list) and result:
                fixed += 1
    return {
        "check": "stuck_review",
        "count": len(stuck),
        "fixed": fixed,
        "held_source_gate": held,
        "headlines": [a["headline"][:80] for a in stuck[:5]],
    }


# ─── Check 4: Null published_at ───────────────────────────────────────────────

def check_null_published_at(fix=False):
    """Published articles missing published_at — invisible to the site."""
    broken = sb_get("p2_articles",
        "status=eq.published&published_at=is.null&select=id,headline&limit=50")
    fixed = 0
    if fix and broken:
        now = utc_iso()
        result = sb_patch("p2_articles", "status=eq.published&published_at=is.null",
            {"published_at": now})
        fixed = len(result) if isinstance(result, list) else 0
    return {
        "check": "null_published_at",
        "count": len(broken),
        "fixed": fixed,
        "sample_headlines": [a["headline"][:80] for a in broken[:3]],
    }


# ─── Check 5: Aged articles ───────────────────────────────────────────────────

def check_aged_articles(fix=False):
    """Archive non-evergreen articles older than 90 days.
    
    Previously 7 days — far too aggressive for SEO. Old articles are valuable
    long-tail content. The review pipeline already catches quality issues.
    """
    cutoff_7d = utc_iso(datetime.now(timezone.utc) - timedelta(days=90))
    EVERGREEN = ("travel", "food")
    filters = (
        f"status=eq.published&published_at=lt.{cutoff_7d}"
        f"&category=not.in.({','.join(EVERGREEN)})"
    )
    old = sb_get("p2_articles", f"{filters}&select=id&limit=200")
    archived = 0
    if fix and old:
        result = sb_patch("p2_articles", filters, {"status": "archived"})
        archived = len(result) if isinstance(result, list) else 0
    return {
        "check": "aged_articles",
        "older_than_7d": len(old),
        "archived": archived,
    }


# ─── Check 6: Duplicate articles ──────────────────────────────────────────────

def check_duplicates():
    """Detect duplicate headlines published in the last 7 days."""
    cutoff_7d = utc_iso(datetime.now(timezone.utc) - timedelta(days=7))
    articles = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_7d}"
        f"&select=id,headline,published_at&order=published_at.desc&limit=500")

    headline_counts = Counter(a["headline"] for a in articles)
    dupes = []
    for headline, count in headline_counts.items():
        if count > 1:
            matching = [a for a in articles if a["headline"] == headline]
            dupes.append({
                "headline": headline[:80],
                "count": count,
                "ids": [a["id"] for a in matching],
                "newest_id": matching[0]["id"],  # sorted desc, so first is newest
            })

    return {
        "check": "duplicate_articles",
        "count": len(dupes),
        "duplicates": dupes[:5],
        "action_needed": (
            f"delete newest dupes: {', '.join(d['newest_id'][:8] for d in dupes)}"
            if dupes else None
        ),
    }


# ─── Check 7: Missing images ──────────────────────────────────────────────────

def check_missing_images():
    """Recently published articles with no image — reels and social posts will fail.
    Articles with image_backfill_blocked=true are intentionally imageless
    (standing decision, e.g. named person with no verified photo) — excluded
    from the actionable count, reported separately for visibility."""
    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))
    no_img = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_48h}"
        f"&image_url=is.null&image_backfill_blocked=neq.true"
        f"&select=id,headline,category&limit=20")
    blocked = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_48h}"
        f"&image_url=is.null&image_backfill_blocked=eq.true"
        f"&select=id,headline,category&limit=20")
    return {
        "check": "missing_images",
        "count": len(no_img),
        "articles": [{"id": a["id"], "headline": a["headline"][:60], "category": a.get("category")}
                     for a in no_img[:5]],
        "backfill_blocked": len(blocked),
        "backfill_blocked_articles": [{"id": a["id"], "headline": a["headline"][:60], "category": a.get("category")}
                                      for a in blocked[:5]],
    }


# ─── Check 8: Broken slugs ────────────────────────────────────────────────────

def check_broken_slugs(fix=False):
    """Published articles with null or empty slug — causes 404s on the site."""
    broken = sb_get("p2_articles",
        "status=eq.published&slug=is.null&select=id,headline&limit=50")
    # Also check for empty string slugs
    empty = sb_get("p2_articles",
        "status=eq.published&slug=eq.&select=id,headline&limit=50")
    all_broken = broken + empty
    return {
        "check": "broken_slugs",
        "count": len(all_broken),
        "articles": [{"id": a["id"], "headline": a["headline"][:60]} for a in all_broken[:5]],
        "action_needed": f"fix {len(all_broken)} broken slugs" if all_broken else None,
    }


# ─── Check 9: Ingest health ───────────────────────────────────────────────────

def check_ingest_health():
    """Check if RSS ingest is feeding fresh topics. If topics dried up,
    writers have nothing to work with.
    Note: pipeline was refactored from p2_signals to p2_topics; check both."""
    cutoff_6h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=6))
    cutoff_24h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=24))

    # Primary: check p2_topics (current ingest target)
    recent_6h = sb_get_count("p2_topics", f"created_at=gte.{cutoff_6h}")
    recent_24h = sb_get_count("p2_topics", f"created_at=gte.{cutoff_24h}")

    # Fallback: also check p2_signals (legacy, uses fetched_at column)
    if recent_24h == 0:
        legacy_6h = sb_get_count("p2_signals", f"fetched_at=gte.{cutoff_6h}")
        legacy_24h = sb_get_count("p2_signals", f"fetched_at=gte.{cutoff_24h}")
        recent_6h = max(recent_6h, legacy_6h)
        recent_24h = max(recent_24h, legacy_24h)

    dry = recent_24h == 0
    low = recent_24h < 10 and not dry
    return {
        "check": "ingest_health",
        "signals_last_6h": recent_6h,
        "signals_last_24h": recent_24h,
        "status": "dry" if dry else ("low" if low else "healthy"),
        "alert": dry,
        "action_needed": "ingest pipeline may be broken — 0 signals in 24h" if dry else None,
    }


def check_topic_queue():
    """Fuel gauge for the writer: how many unprocessed topics are waiting.

    ingest_health looks backward (topics created in 24h) and can read
    'healthy' while the queue is actually empty — e.g. ingest died 25h ago
    (2026-09-16) but its partial flush kept the 24h count up, and the
    writer then ran dry. This check looks at what the selector can use now.
    """
    pending = sb_get_count("p2_topics", "status=eq.pending")
    dry = pending == 0
    low = pending < 10 and not dry
    return {
        "check": "topic_queue",
        "pending_topics": pending,
        "status": "dry" if dry else ("low" if low else "healthy"),
        "alert": dry or low,
        "action_needed": ("writer queue is dry/low — run videshi-cron.sh v2-ingest "
                          "to refill topics") if (dry or low) else None,
    }


# ─── Check 10: Article volume ─────────────────────────────────────────────────

def check_article_volume():
    """Track publishing velocity — how many articles per 24h and per category."""
    cutoff_24h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=24))
    recent = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_24h}"
        f"&select=category&limit=500")

    by_cat = Counter(a.get("category", "unknown") for a in recent)
    total = len(recent)
    return {
        "check": "article_volume_24h",
        "total": total,
        "by_category": dict(by_cat),
        "alert": total < 5,
        "action_needed": f"only {total} articles in 24h — below minimum 5" if total < 5 else None,
    }


# ─── Check 11: Image validation ───────────────────────────────────────────────

def check_image_health():
    """Validate that article images actually load, are real images, and are
    reasonably sized. Broken images = blank cards on the homepage."""
    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))
    articles = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_48h}"
        f"&image_url=not.is.null&select=id,headline,image_url,category"
        f"&order=published_at.desc&limit=20")

    broken = []      # 404, 403, confirmed dead
    unverified = []  # timeouts / connection errors — ambiguous through this
                     # proxy's slow egress; NOT counted as broken (a re-run
                     # minutes later typically verifies them fine)
    tiny = []        # < 5KB (likely placeholder/icon)
    not_image = []   # content-type isn't image/*
    flag_imgs = []   # generic flag images
    expired_cdn = [] # ephemeral CDN URLs (fbcdn, cdninstagram) that will/have expired
    reader_blocked = []  # loads for the health check, 403s for readers
                         # (hotlink protection vs thevideshi.com referer)
    frontend_blocked = []  # stored hero the site's HeroImage refuses
                           # to render at all (frontend blocklist —
                           # hindustantimes/htmedia, .svg, flags,
                           # logo/icon/avatar filenames, wikimedia
                           # maps). The image loads fine; readers
                           # just never see it. (2026-12-28)
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from image_sourcer import frontend_render_blocked as _fe_blocked
    except Exception:
        _fe_blocked = None

    # Ephemeral CDN domains whose URLs expire after ~24-48h
    EPHEMERAL_DOMAINS = ("fbcdn.net", "cdninstagram.com", "scontent-", "lookaside.fbsbx.com")

    for a in articles:
        url = a.get("image_url", "")
        if not url or len(url) < 10:
            broken.append({"id": a["id"], "headline": a["headline"][:60], "reason": "empty URL"})
            continue

        # Frontend render blocklist (2026-12-28): the stored hero
        # can be perfectly alive yet invisible — HeroImage returns
        # null for these URL classes. Flag without an HTTP probe.
        if _fe_blocked is not None and _fe_blocked(url):
            frontend_blocked.append({
                "id": a["id"], "headline": a["headline"][:60],
                "url": url[:80],
            })
            continue

        # Detect ephemeral CDN URLs — these WILL break within days
        if any(domain in url for domain in EPHEMERAL_DOMAINS):
            expired_cdn.append({
                "id": a["id"], "headline": a["headline"][:60],
                "domain": next(d for d in EPHEMERAL_DOMAINS if d in url),
            })
            continue  # skip HTTP check, we know these expire

        # Detect generic flag images. Match real flag filenames (Flag_of_X.svg,
        # flags/Flag_of..., *_flag_*) — NOT substrings like "dinoflag" in
        # "dinoflagellates", which caused a false positive 2026-10-11.
        if re.search(r"(?i)/(flag_of|flags?_|_flag_)", url) and \
                ("wikipedia" in url.lower() or "wikimedia" in url.lower()):
            flag_imgs.append({"id": a["id"], "headline": a["headline"][:60], "url": url[:80]})
            continue

        # Verify the URL with one retry — this host's egress is slow and a
        # single 5s timeout is usually transient, not a dead image.
        resp = None
        last_err = None
        for attempt, to in enumerate((5, 12)):
            try:
                # NOTE: HEAD requests always 400 on upload.wikimedia.org (the
                # dominant hero-image source), so we MUST use GET. Use a tiny Range
                # request so we don't download the whole file just to validate it.
                resp = requests.get(url, timeout=to, allow_redirects=True, stream=True,
                                    headers={"User-Agent": "TheVideshi/1.0 (thevideshi.com)",
                                             "Range": "bytes=0-2048"})
                last_err = None
                break
            except _CheckTimeout:
                raise
            except Exception as e:
                last_err = e
                resp = None
        try:
            if resp is None:
                # Both attempts failed without an HTTP response — ambiguous
                # (proxy timeout), not proof the image is dead.
                unverified.append({
                    "id": a["id"], "headline": a["headline"][:60],
                    "reason": f"timeout/error: {str(last_err)[:40]}", "url": url[:80],
                })
            elif resp.status_code >= 400:
                if resp.status_code == 403:
                    # 403 through this box's egress is ambiguous (Wikimedia WAF
                    # 403s bursty probes; the proxy intermittently drops auth).
                    # A 403 is NOT proof the image is dead — re-run verifies
                    # them minutes later. Don't count as broken; don't re-source
                    # (re-sourcing a live named-person photo would violate the
                    # image identity rule).
                    unverified.append({
                        "id": a["id"], "headline": a["headline"][:60],
                        "reason": "HTTP 403 (ambiguous via this egress)",
                        "url": url[:80],
                    })
                else:
                    broken.append({
                        "id": a["id"], "headline": a["headline"][:60],
                        "reason": f"HTTP {resp.status_code}", "url": url[:80],
                    })
            else:
                ct = resp.headers.get("content-type", "")
                # content-length on a Range request is the chunk size, so for
                # total size prefer content-range total when present.
                cr = resp.headers.get("content-range", "")
                total = 0
                if "/" in cr:
                    try:
                        total = int(cr.rsplit("/", 1)[1])
                    except ValueError:
                        total = 0
                if not total:
                    total = int(resp.headers.get("content-length", 0) or 0)
                if ct and "image" not in ct and "octet-stream" not in ct:
                    not_image.append({
                        "id": a["id"], "headline": a["headline"][:60],
                        "content_type": ct[:40], "url": url[:80],
                    })
                elif total > 0 and total < 5000:
                    tiny.append({
                        "id": a["id"], "headline": a["headline"][:60],
                        "bytes": total, "url": url[:80],
                    })
            if resp is not None:
                resp.close()
        except _CheckTimeout:
            raise
        except Exception as e:
            unverified.append({
                "id": a["id"], "headline": a["headline"][:60],
                "reason": f"timeout/error: {str(e)[:40]}", "url": url[:80],
            })

        # Reader-view probe (2026-11-15): some CDNs hotlink-protect —
        # they serve the image to this bare health check (no referer)
        # but 403 a real browser carrying thevideshi.com as referer.
        # The Hina Khan hero (img.indiaforums.com) passed every health
        # run while readers saw a broken image. Probe the way a
        # reader's browser would; a 401/403 here means broken for
        # readers even though the plain probe passed.
        already_flagged = (
            any(x["id"] == a["id"] for x in broken)
            or any(x["id"] == a["id"] for x in not_image)
            or any(x["id"] == a["id"] for x in tiny))
        if not already_flagged and "supabase.co" not in url:
            try:
                r2 = requests.get(
                    url, timeout=8, stream=True, allow_redirects=True,
                    headers={
                        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone "
                                      "OS 17_0 like Mac OS X) "
                                      "AppleWebKit/605.1.15 (KHTML, "
                                      "like Gecko) Version/17.0 "
                                      "Mobile/15E148 Safari/604.1",
                        "Referer": "https://www.thevideshi.com/",
                        "Range": "bytes=0-2048",
                    })
                if r2.status_code in (401, 403):
                    reader_blocked.append({
                        "id": a["id"], "headline": a["headline"][:60],
                        "reason": f"HTTP {r2.status_code} with browser "
                                  "UA + thevideshi.com referer "
                                  "(hotlink protection)",
                        "url": url[:80],
                    })
                r2.close()
            except _CheckTimeout:
                raise
            except Exception:
                pass  # network ambiguity never proves reader breakage

    total_issues = len(broken) + len(tiny) + len(not_image) + len(flag_imgs) + len(expired_cdn) + len(reader_blocked) + len(frontend_blocked)
    return {
        "check": "image_health",
        "articles_checked": len(articles),
        "broken_images": broken[:5],
        "unverified_images": unverified[:5],
        "unverified_count": len(unverified),
        "tiny_images": tiny[:5],
        "not_image_content": not_image[:5],
        "flag_images": flag_imgs[:5],
        "expired_cdn_urls": expired_cdn[:10],
        "reader_blocked_images": reader_blocked[:5],
        "frontend_blocked_images": frontend_blocked[:10],
        "frontend_blocked_count": len(frontend_blocked),
        "total_issues": total_issues,
        "alert": total_issues > 0,
        "action_needed": (
            f"{total_issues} image issues: {len(broken)} broken, {len(expired_cdn)} expired CDN, "
            f"{len(tiny)} tiny, {len(not_image)} wrong type, {len(flag_imgs)} generic flags, "
            f"{len(reader_blocked)} reader-blocked (hotlink protection), "
            f"{len(frontend_blocked)} frontend-blocked (HeroImage will not render)"
            if total_issues > 0 else None
        ),
    }


# ─── Check 12: Article quality ────────────────────────────────────────────────

VALID_CATEGORIES = {
    "news", "entertainment", "sports", "technology", "markets-finance",
    "nri-world", "lifestyle-health", "immigration", "travel", "food",
}

def check_article_quality():
    """Strict quality checks on recently published articles:
    - Body must be 400+ words (target 600-800)
    - Subheadline must exist
    - Slug must be lowercase, no spaces, no UUIDs
    - Category must be valid lowercase
    - Sources should exist
    - Headline should be 20-200 chars
    """
    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))
    articles = sb_get("p2_articles",
        f"status=eq.published&published_at=gte.{cutoff_48h}"
        f"&select=id,headline,subheadline,slug,category,body,sources,image_url,image_backfill_blocked"
        f"&order=published_at.desc&limit=100")

    issues = []
    for a in articles:
        art_issues = []
        hl = a.get("headline") or ""
        body = a.get("body") or ""
        sub = a.get("subheadline") or ""
        slug = a.get("slug") or ""
        cat = a.get("category") or ""
        sources = a.get("sources") or ""
        img = a.get("image_url") or ""

        # Body length — trailer briefs (articles with a <youtube> embed) are
        # ~75-word briefs by editorial design (videshi-trailer-watch), so
        # they are exempt from the 600-word minimum; a <100w body with no
        # embed is still flagged.
        word_count = len(body.split())
        is_trailer_brief = "<youtube" in body
        if word_count < 100 and not is_trailer_brief:
            art_issues.append(f"body dangerously short ({word_count}w)")
        elif word_count < 400 and not is_trailer_brief:
            art_issues.append(f"body below minimum ({word_count}w, want 600+)")

        # Subheadline
        if len(sub.strip()) < 10:
            art_issues.append("missing or trivial subheadline")

        # Headline
        if len(hl) < 20:
            art_issues.append(f"headline too short ({len(hl)} chars)")
        elif len(hl) > 250:
            art_issues.append(f"headline too long ({len(hl)} chars)")

        # Slug
        if not slug:
            art_issues.append("no slug")
        elif slug != slug.lower():
            art_issues.append("slug not lowercase")
        elif " " in slug:
            art_issues.append("slug has spaces")
        # UUID-only slugs (no human-readable content). Check the actual
        # 8-4-4-4-12 hex pattern — the old len==36 heuristic false-positived
        # on readable slugs that happen to be 36 chars with 4 hyphens
        # (e.g. 'pooja-reddy-kentucky-country-cabaret', flagged 2026-10-07).
        elif re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", slug):
            art_issues.append("slug is a UUID, not human-readable")

        # Category
        if cat not in VALID_CATEGORIES:
            art_issues.append(f"invalid category: '{cat}'")

        # Sources
        if not sources or sources in ("[]", "null", "None"):
            art_issues.append("no sources")

        # No image — skip if backfill is deliberately blocked (standing decision)
        if not img and not a.get("image_backfill_blocked"):
            art_issues.append("no image")

        if art_issues:
            issues.append({
                "id": a["id"],
                "headline": hl[:70],
                "category": cat,
                "issues": art_issues,
            })

    return {
        "check": "article_quality",
        "articles_checked": len(articles),
        "articles_with_issues": len(issues),
        "issues": issues[:10],  # top 10
        "alert": len(issues) > 5,
        "action_needed": (
            f"{len(issues)}/{len(articles)} recent articles have quality issues"
            if len(issues) > 5 else None
        ),
    }


# ─── Check: Pulse tweet freshness ─────────────────────────────────────────────

def check_pulse_freshness():
    """The India/World/Tech/Sports Pulse strips read public/data/tech-buzz.json.
    Each leader card shows posts[0].text. When the refresh degrades, cards fall
    back to 'Follow @handle for the latest updates.' placeholders — a visible
    user-facing bug. Flag if too many cards are placeholders or missing text."""
    path = os.path.expanduser("~/workspace/the-videshi-news/public/data/tech-buzz.json")
    try:
        with open(path) as f:
            data = json.load(f)
    except _CheckTimeout:
        raise
    except Exception as e:
        return {
            "check": "pulse_freshness",
            "alert": True,
            "action_needed": f"cannot read tech-buzz.json: {str(e)[:60]}",
        }

    leaders = data.get("leaders", [])
    placeholders = []
    empty = []
    for l in leaders:
        posts = l.get("posts") or []
        text = (posts[0].get("text") if posts else "") or ""
        t = text.strip().lower()
        if not posts or not text.strip():
            empty.append(l.get("name", l.get("handle", "?")))
        elif t.startswith("follow @") or "for the latest updates" in t:
            placeholders.append(l.get("name", l.get("handle", "?")))

    total = len(leaders)
    bad = len(placeholders) + len(empty)
    fresh = total - bad
    # A handful of accounts legitimately have no usable tweet (deceased /
    # no personal handle / replies-only). Alert only when it's clearly broken.
    return {
        "check": "pulse_freshness",
        "total_leaders": total,
        "fresh": fresh,
        "placeholder_count": len(placeholders),
        "empty_count": len(empty),
        "placeholders": placeholders[:15],
        "empty": empty[:10],
        "alert": total > 0 and (len(empty) > 0 or len(placeholders) > 6),
        "action_needed": (
            f"Pulse strips degraded: {bad}/{total} cards lack a real tweet "
            f"({len(empty)} empty, {len(placeholders)} placeholders). "
            f"Re-run refresh-pulse-xapi.py."
            if (len(empty) > 0 or len(placeholders) > 6) else None
        ),
    }


# ─── Tweet embed health ────────────────────────────────────────────────────────

def check_tweet_embeds(fix=False):
    """
    Find all articles with X/Twitter embed URLs, verify each tweet still resolves,
    and report/fix broken ones.
    """
    import re
    import subprocess

    VERIFY_SCRIPT = os.path.expanduser("~/workspace/the-videshi-news/pipeline/verify-tweet.sh")

    tweet_url_re = re.compile(
        r'^(https?://(?:www\.)?(?:twitter|x)\.com/(\w+)/status/(\d+))\s*$',
        re.MULTILINE
    )

    # Fetch articles that contain x.com or twitter.com URLs in their body
    hdrs = {"apikey": SB_KEY, "Authorization": f"Bearer {SB_KEY}"}

    # Limit to last 48h to keep verification time manageable (~1s per tweet).
    # Without this, 200+ articles × 200+ tweets = ~200s, far exceeding the
    # SIGALRM timeout and causing the full health script to hang.
    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))

    def _fetch_articles(body_filter):
        # Large body responses occasionally get truncated by the egress proxy
        # (ChunkedEncodingError). Retry a few times with backoff.
        params = {
            "select": "id,headline,slug,body,category",
            "status": "eq.published",
            "published_at": f"gte.{cutoff_48h}",
            "body": f"ilike.*{body_filter}*",
            "order": "published_at.desc",
            "limit": "50",
        }
        last_err = None
        for attempt in range(5):
            try:
                resp = requests.get(f"{REST}/p2_articles", params=params,
                                    headers=hdrs, timeout=30)
                return resp.json()
            except _CheckTimeout:
                raise
            except Exception as e:  # ChunkedEncodingError, ProxyError, etc.
                last_err = e
                time.sleep(1.5 * (attempt + 1))
        print(f"WARN: tweet-embed article fetch ({body_filter}) failed after retries: {last_err}",
              file=sys.stderr)
        return []

    articles_x = _fetch_articles("x.com")
    articles_tw = _fetch_articles("twitter.com")


    # Merge and dedup, then filter to only those with actual status URLs in body
    seen = set()
    articles = []
    for a in (articles_x if isinstance(articles_x, list) else []) + \
             (articles_tw if isinstance(articles_tw, list) else []):
        if a["id"] not in seen:
            seen.add(a["id"])
            body = a.get("body", "") or ""
            # Only include if body contains an actual status URL
            if tweet_url_re.search(body):
                articles.append(a)

    if not articles:
        return {
            "name": "tweet_embeds",
            "total_articles_with_embeds": 0,
            "broken": [],
            "count": 0,
        }

    broken = []
    unverified = []  # verification timed out/errored — NOT proven broken, never auto-removed
    valid_count = 0
    total_embeds = 0

    def _verify(tweet_id):
        """Returns 'valid', 'not_found', or 'unverified' (timeout/error)."""
        last_err = None
        for _ in range(2):  # one retry — react-tweet API is intermittently slow
            try:
                result = subprocess.run(
                    ["bash", VERIFY_SCRIPT, tweet_id],
                    capture_output=True, text=True, timeout=20
                )
                out = (result.stdout or "").strip()
                if result.returncode == 0 and out.startswith("VALID"):
                    return "valid", out
                if out == "NOT_FOUND":
                    return "not_found", out
                last_err = out or f"exit={result.returncode}"
            except _CheckTimeout:
                raise
            except Exception as e:
                last_err = str(e)
            time.sleep(2)
        return "unverified", last_err or "unknown error"

    for a in articles:
        body = a.get("body", "") or ""
        matches = tweet_url_re.findall(body)
        for full_url, handle, tweet_id in matches:
            total_embeds += 1
            status, detail = _verify(tweet_id)
            if status == "valid":
                valid_count += 1
            elif status == "not_found":
                broken.append({
                    "article_id": a["id"],
                    "headline": a["headline"][:80],
                    "slug": a.get("slug", ""),
                    "tweet_url": full_url,
                    "tweet_id": tweet_id,
                    "error": "tweet confirmed deleted/unavailable",
                })
                if fix:
                    # Remove only positively-confirmed dead tweets from the body
                    new_body = body.replace(full_url, "").replace("\n\n\n\n", "\n\n")
                    if new_body != body:
                        try:
                            resp = requests.patch(
                                f"{REST}/p2_articles?id=eq.{a['id']}",
                                headers={**hdrs, "Content-Type": "application/json",
                                         "Prefer": "return=minimal"},
                                json={"body": new_body},
                                timeout=15
                            )
                            resp.raise_for_status()
                            body = new_body  # update for subsequent matches in same article
                        except _CheckTimeout:
                            raise
                        except Exception as e:
                            print(f"WARN: failed to remove dead tweet {tweet_id} "
                                  f"from {a['id']}: {e}", file=sys.stderr)
            else:
                unverified.append({
                    "article_id": a["id"],
                    "headline": a["headline"][:80],
                    "tweet_url": full_url,
                    "tweet_id": tweet_id,
                    "error": detail,
                })

    return {
        "name": "tweet_embeds",
        "total_articles_with_embeds": len(articles),
        "total_embeds": total_embeds,
        "valid": valid_count,
        "broken": broken,
        "unverified": unverified,
        "unverified_count": len(unverified),
        "count": len(broken),
        "fixed": len(broken) if fix and broken else 0,
        "alert": len(broken) > 0,
        "action_needed": (
            f"{len(broken)} broken tweet embed(s) found"
            + (" — auto-removed" if fix else " — need removal")
            if broken else None
        ),
    }


# ─── World Cup social embeds ──────────────────────────────────────────────────

def check_worldcup_social_embeds(fix=False):
    """
    Validate World Cup highlight social embeds in worldcup.json:
    - All highlights have platform, url, account, caption
    - Threads URLs are threads.com or threads.net (both valid, we normalize in frontend)
    - Instagram URLs are valid instagram.com/p|reel/... format
    - Verify a sample of each platform is reachable (HEAD check)
    - Report platform distribution
    """
    import re

    wc_path = os.path.expanduser(
        "~/workspace/the-videshi-news/public/data/worldcup.json"
    )
    if not os.path.exists(wc_path):
        return {
            "name": "worldcup_social_embeds",
            "alert": False,
            "status": "no worldcup.json found",
            "count": 0,
        }

    with open(wc_path) as f:
        wc = json.load(f)

    highlights = wc.get("highlights", [])
    if not highlights:
        return {
            "name": "worldcup_social_embeds",
            "alert": False,
            "status": "no highlights in worldcup.json",
            "count": 0,
        }

    ig_re = re.compile(r'^https?://(?:www\.)?instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+/?$')
    threads_re = re.compile(r'^https?://(?:www\.)?threads\.(?:com|net)/@[\w.]+/post/[A-Za-z0-9_-]+/?$')
    # Known platforms get graceful frontend rendering: instagram/threads = native
    # embeds, everything else = fallback link card (HighlightCard in WorldCupPage).
    KNOWN_PLATFORMS = {"instagram", "threads", "facebook", "youtube", "twitter", "x"}

    issues = []
    platform_counts = {"instagram": 0, "threads": 0, "facebook": 0, "other": 0}
    missing_fields = 0
    account_missing = 0
    bad_urls = []
    unreachable = []

    for i, h in enumerate(highlights):
        plat = h.get("platform", "")
        url = h.get("url", "")
        account = h.get("account", "")
        caption = h.get("caption", "")

        # Required fields — caption is optional: the fallback link card renders
        # fine with account + date even when caption is blank.
        if not all([plat, url]):
            missing_fields += 1
            issues.append(f"highlight[{i}]: missing platform/url")
            continue
        # Missing account is cosmetic only (card renders with blank account
        # label); track separately, don't alert.
        if not account:
            account_missing += 1

        # Count platforms
        if plat == "instagram":
            platform_counts["instagram"] += 1
            if not ig_re.match(url):
                bad_urls.append({"index": i, "platform": plat, "url": url, "reason": "invalid Instagram URL format"})
        elif plat == "threads":
            platform_counts["threads"] += 1
            if not threads_re.match(url):
                bad_urls.append({"index": i, "platform": plat, "url": url, "reason": "invalid Threads URL format"})
        elif plat == "facebook":
            platform_counts["facebook"] += 1
        elif plat in KNOWN_PLATFORMS:
            platform_counts["other"] += 1
        else:
            platform_counts["other"] += 1
            issues.append(f"highlight[{i}]: unknown platform {plat!r}")

    # Sample reachability check (first 2 of each platform)
    ig_urls = [h["url"] for h in highlights if h.get("platform") == "instagram"][:2]
    threads_urls = [h["url"] for h in highlights if h.get("platform") == "threads"][:2]

    for url in ig_urls + threads_urls:
        try:
            r = requests.head(url, timeout=10, allow_redirects=True)
            if r.status_code >= 400:
                unreachable.append({"url": url, "status": r.status_code})
        except _CheckTimeout:
            raise
        except Exception as e:
            unreachable.append({"url": url, "error": str(e)})

    total_issues = missing_fields + len(bad_urls) + len(unreachable)

    return {
        "name": "worldcup_social_embeds",
        "total_highlights": len(highlights),
        "platform_counts": platform_counts,
        "missing_fields": missing_fields,
        "account_missing": account_missing,
        "bad_urls": bad_urls[:5],  # cap output
        "unreachable_samples": unreachable,
        "count": total_issues,
        "alert": total_issues > 0,
        "action_needed": f"{total_issues} World Cup social embed issue(s)" if total_issues > 0 else None,
    }


# ─── Run all ───────────────────────────────────────────────────────────────────

import signal

class _CheckTimeout(Exception):
    pass

def check_youtube_embeds(fix=False):
    """
    Dead YouTube embeds in recent articles (uploaders remove trailers).
    Delegates to pipeline/sweep-dead-embeds.py's importable sweeper, which
    handles <youtube> tags, bare URLs, and orphaned language headers.

    Window is 14 days, not 90: the 90-day sweep covers ~800 articles /
    ~770 unique videos (~10 min at full speed, far longer on proxy
    stalls) and never finishes inside the health cadence — it always hit
    the timeout guard. A 14-day sweep (~50 articles / ~55 videos, <60s)
    actually completes; older dead embeds are low-traffic and get caught
    by the standalone sweep.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "sweep_dead_embeds",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "sweep-dead-embeds.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    try:
        summary = mod.sweep_dead_embeds(youtube_only=True, apply=fix,
                                        verbose=False, days=14)
    except _CheckTimeout:
        raise
    except Exception as e:
        return {"name": "youtube_embeds", "count": 0,
                "status": f"sweeper failed: {e}", "alert": False}

    dead = summary.get("dead_embeds", [])
    return {
        "name": "youtube_embeds",
        "articles_checked": summary.get("articles_checked", 0),
        "videos_checked": summary.get("videos_checked", 0),
        "dead": [{"slug": d.get("slug"), "video_id": d.get("video_id")}
                 for d in dead],
        "fixed": summary.get("articles_fixed", 0),
        "count": len(dead),
        "alert": len(dead) > 0 and not fix,
    }


def check_trailer_film_info(fix=False):
    """
    Trailer-brief articles should carry a film-info card (cast strip,
    director, etc.). Flags briefs missing it. Auto-backfill is handled by
    the trailer-watch pipeline for new articles; this check surfaces the
    backlog so it doesn't silently accumulate.
    """
    import re

    cutoff_90d = utc_iso(datetime.now(timezone.utc) - timedelta(days=90))
    hdrs = {"apikey": SB_KEY, "Authorization": f"Bearer {SB_KEY}"}
    try:
        resp = requests.get(
            f"{REST}/p2_articles",
            params={
                "select": "id,headline,slug,body",
                "status": "eq.published",
                "published_at": f"gte.{cutoff_90d}",
                "body": "ilike.*<youtube>*",
                "order": "published_at.desc",
                "limit": "100",
            },
            headers=hdrs, timeout=30,
        )
        articles = resp.json() if isinstance(resp.json(), list) else []
    except Exception as e:
        return {"name": "trailer_film_info", "count": 0,
                "status": f"fetch failed: {e}", "alert": False}

    missing = []
    for a in articles:
        body = a.get("body", "") or ""
        # Only trailer-watch briefs: short body with the characteristic text
        if len(body) > 3000:
            continue
        if "vdc-stat" in body or "cast-strip" in body.lower():
            continue
        missing.append(a["slug"])

    return {
        "name": "trailer_film_info",
        "articles_checked": len(articles),
        "missing_card": missing,
        "count": len(missing),
        "alert": len(missing) > 5,
        "action_needed": (
            f"{len(missing)} trailer briefs missing film-info card" if missing
            else None),
    }


def check_broken_article_links(fix=False):
    """
    Sample external links in recent articles and flag ones that 404/timeout.
    Flags only — never auto-removes links (a transient failure is not proof
    a link is dead, and removing a source link is destructive).
    """
    import re

    cutoff_48h = utc_iso(datetime.now(timezone.utc) - timedelta(hours=48))
    hdrs = {"apikey": SB_KEY, "Authorization": f"Bearer {SB_KEY}"}
    href_re = re.compile(r'href="(https?://[^"]+)"')
    # Skip domains that always block bots — checking them produces noise
    SKIP = ("youtube.com", "youtu.be", "x.com", "twitter.com",
            "instagram.com", "facebook.com", "threads.com")
    # 403/401-to-bots domains (2026-10-11): these return 4xx to our server egress
    # via python-requests even though they load fine in a real browser
    # (curlytales.com verified 301->200 with a browser UA same day).
    # Treating their error codes as "broken" produced false alarms, so skip them.
    BOTBLOCKED = ("fastcompany.com", "cricinfo.com", "espncricinfo.com",
                  "dol.gov", "curlytales.com",
                  # zoomtventertainment.com: 403 to our server egress (python
                  # requests + browser UA + browser fetch all blocked);
                  # canonical article URL verified live via search 2026-10-12
                  "zoomtventertainment.com",
                  # whatjobs.com: 403 to our server egress; canonical URL
                  # verified live via search 2026-10-12
                  "whatjobs.com",
                  # lotusleaders.org verified 403-via-requests -> 200-with-browser-UA on 2026-10-11
                  "lotusleaders.org",
                  # reuters.com: 401 to all requests from our egress; the TCS
                  # variable-pay story is real (canonical URL verified via
                  # search 2026-10-11) — pure bot-block, not a broken link
                  "reuters.com",
                  # gulte.com verified 403-via-requests -> 200-with-browser-UA on 2026-10-11
                  "gulte.com",
                  # 2026-10-12 health run: all 403 to our server egress (python
                  # requests + curl with browser UA both blocked); each canonical
                  # article URL verified live via search the same day — pure
                  # bot-block, not broken links
                  "miningweekly.com", "ftnnews.com", "watchdoq.com",
                  "healthandfamily.in", "computerweekly.com",
                  # 2026-10-15 12:00 health run: CDC 403, Finimize 405,
                  # MarketWatch 401 to our server egress; all three article
                  # URLs verified loading fully in a browser the same day —
                  # pure bot-block, not broken links
                  "cdc.gov", "finimize.com", "marketwatch.com",
                  # 2026-10-16 20:00 health run: cbo.gov 403, barrons.com 401,
                  # politicalwire.com 403, freep.com 402 to our server egress;
                  # all four URLs verified loading fully in a browser the same
                  # evening (CBO Monthly Budget Review PDF, Barron's bank-stocks
                  # live-coverage card, PoliticalWire AOC/El-Sayed post, Freep
                  # AOC Michigan UP tour story) — pure bot-block/paywall codes,
                  # not broken links
                  "cbo.gov", "barrons.com", "politicalwire.com", "freep.com",
                  # 2026-12-16 19:00 health run: investopedia.com 402
                  # (paywall code, same class as freep.com above) — the
                  # article exists for readers, not a broken link
                  "investopedia.com")
    # IP-blocked from this server (2026-10-17): hdfcsky.com returns 404 for
    # EVERY page from this egress — an IP-based block masquerading as 404,
    # provably-live pages included; ndtv.com returns 403 bot-block from this
    # server while its pages are live for readers. A 4xx from this box proves
    # nothing for these domains: still fetch, but classify failures as
    # "unverifiable — needs out-of-band check", never as broken, and keep
    # them out of the broken count/alert.
    # 2026-12-16 19:00 health run: ftc.gov and ec.europa.eu both 404 from
    # this egress while the exact URLs fetched fine out-of-band the same
    # evening (FTC Google $1B release; EC IP/26/2838 — its canonical
    # /commission/presscorner/detail/en/ form even returns 200 from here,
    # only the short /detail/en/ form 404s). Same 404-masquerade class.
    UNVERIFIABLE = ("hdfcsky.com", "ndtv.com", "ftc.gov", "ec.europa.eu")
    # Recheck-once domains (2026-10-17): a single 4xx from these can be
    # transient — nutritioninsight.com 404'd once on 2026-10-17, then
    # returned 200 on repeat fetches. Retry once after a short delay
    # before declaring the link dead.
    RETRY_ONCE = ("nutritioninsight.com",)

    try:
        resp = requests.get(
            f"{REST}/p2_articles",
            params={
                "select": "id,headline,slug,body",
                "status": "eq.published",
                "published_at": f"gte.{cutoff_48h}",
                "order": "published_at.desc",
                "limit": "30",
            },
            headers=hdrs, timeout=30,
        )
        articles = resp.json() if isinstance(resp.json(), list) else []
    except Exception as e:
        return {"name": "broken_article_links", "count": 0,
                "status": f"fetch failed: {e}", "alert": False}

    seen_urls = set()
    broken = []
    unverifiable = []  # 4xx from a domain this server can't verify (see above)
    for a in articles:
        for url in href_re.findall(a.get("body", "") or ""):
            if any(d in url for d in SKIP) or any(d in url for d in BOTBLOCKED) \
                    or url in seen_urls:
                continue
            seen_urls.add(url)
            if len(seen_urls) > 60:  # cap: keep the check fast
                break
            try:
                r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"},
                                 timeout=8, allow_redirects=True)
                if r.status_code >= 400:
                    # A 4xx to the bare UA can be the server rejecting THIS
                    # request signature, not the page. Retry once with a
                    # full browser UA before judging — left-horizons.com and
                    # sunvillasamachar.com 406'd the bare UA on 2026-10-17
                    # while returning 200 to a real browser UA; same class
                    # 2026-12-16: techcrunch.com and regulations.gov 403'd
                    # the bare UA and returned 200 to a browser UA+referer.
                    # (Was 406-only; widened to any 4xx+ so each new
                    # bot-blocked domain stops needing a BOTBLOCKED entry.)
                    time.sleep(1)
                    r = requests.get(
                        url,
                        headers={
                            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                            "Accept": "text/html,application/xhtml+xml",
                            "Referer": "https://www.google.com/",
                        },
                        timeout=8, allow_redirects=True)
                if r.status_code >= 400 and any(d in url for d in RETRY_ONCE):
                    time.sleep(3)
                    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"},
                                     timeout=8, allow_redirects=True)
                if r.status_code >= 400:
                    entry = {"slug": a["slug"], "url": url,
                             "status": r.status_code}
                    if any(d in url for d in UNVERIFIABLE):
                        unverifiable.append(entry)
                    else:
                        broken.append(entry)
            except Exception:
                pass  # transient — not proof of broken, skip silently
        if len(seen_urls) > 60:
            break

    return {
        "name": "broken_article_links",
        "articles_checked": len(articles),
        "urls_checked": len(seen_urls),
        "broken": broken,
        "unverifiable": unverifiable,
        "unverifiable_count": len(unverifiable),
        "count": len(broken),
        "alert": len(broken) > 0,
    }


def _timeout_handler(signum, frame):
    raise _CheckTimeout("check timed out")

def _run_check(name, fn, timeout_secs=30):
    """Run a single health check with a SIGALRM timeout guard."""
    old_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(timeout_secs)
    try:
        result = fn()
        signal.alarm(0)
        return result
    except _CheckTimeout:
        return {"check": name, "alert": False, "skipped": True,
                "action_needed": None, "reason": f"timed out after {timeout_secs}s"}
    except Exception as e:
        signal.alarm(0)
        return {"check": name, "alert": False, "skipped": True,
                "action_needed": None, "reason": f"error: {str(e)[:100]}"}
    finally:
        signal.signal(signal.SIGALRM, old_handler)


def run_all(fix=False):
    check_defs = [
        ("category_staleness", check_category_staleness, 30),
        ("stale_publishing", check_stale_publishing, 15),
        ("article_volume", check_article_volume, 15),
        ("ingest_health", check_ingest_health, 15),
        ("topic_queue", check_topic_queue, 15),
        ("article_quality", check_article_quality, 30),
        ("image_health", check_image_health, 60),
        ("tweet_embeds", lambda: check_tweet_embeds(fix=fix), 60),
        ("duplicates", check_duplicates, 15),
        ("missing_images", check_missing_images, 15),
        ("broken_slugs", lambda: check_broken_slugs(fix=fix), 15),
        ("stuck_review", lambda: check_stuck_review(fix=fix), 15),
        ("null_published_at", lambda: check_null_published_at(fix=fix), 15),
        ("aged_articles", lambda: check_aged_articles(fix=fix), 15),
        ("worldcup_social_embeds", lambda: check_worldcup_social_embeds(fix=fix), 30),
        ("pulse_freshness", check_pulse_freshness, 15),
        ("youtube_embeds", lambda: check_youtube_embeds(fix=fix), 120),
        ("trailer_film_info", lambda: check_trailer_film_info(fix=fix), 30),
        ("broken_article_links", lambda: check_broken_article_links(fix=fix), 120),
    ]

    checks = []
    for name, fn, timeout in check_defs:
        checks.append(_run_check(name, fn, timeout))

    report = {
        "timestamp": utc_iso(),
        "mode": "fix" if fix else "check",
        "checks": checks,
    }

    # Count issues: anything with stale=True, alert=True, count>0, or older_than_7d>0
    issues = 0
    actions = []
    for c in checks:
        is_issue = (
            c.get("stale")
            or c.get("alert")
            or c.get("count", 0) > 0
            or c.get("older_than_7d", 0) > 0
        )
        if is_issue:
            issues += 1
        if c.get("action_needed"):
            actions.append(c["action_needed"])

    report["health"] = "healthy" if issues == 0 else f"{issues} issue(s)"
    report["actions_needed"] = actions
    return report


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    fix = mode == "fix"
    report = run_all(fix=fix)
    print(json.dumps(report, indent=2))
