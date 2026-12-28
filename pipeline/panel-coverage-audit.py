#!/usr/bin/env python3
"""Panel coverage audit — source-panel pilot (Kiran, 2026-12-24).

Answers one question per day, per panel category: did the category's
source panel (pipeline/category-panels.json) publish anything in the
last 24h that The Videshi did NOT cover? Categories: immigration,
technology, entertainment (all live). Usage:
  python3 -u panel-coverage-audit.py [--category immigration] [--hours 24]

For each panel source it fetches recent items:
  - feed URL from p2_feed_sources (matched to the panel member by domain),
    parsed as RSS/Atom;
  - if that URL is an HTML listing rather than a feed (e.g. the USCIS
    newsroom), headline links are extracted from the page;
  - panel members with no feed row fall back to a known listing page
    (Fragomen has no public RSS — verified 2026-12-24, nine URL patterns
    404 and the insights listing is JS-rendered, so it normally yields
    zero extractable items and is reported as such, never silently).

Coverage = the item title matches, at Jaccard >= 0.35 on normalized title
tokens, either (a) a p2_articles headline published in the last 24h with
category=immigration, or (b) an immigration candidate in the current
selector output (pipeline/.state/v3-candidates.json).

Two additions (2026-12-24, from the sourcing critiques):
  - HEARTBEAT: a panel member from which zero items were extracted is
    flagged as a possible dead route — a silent feed/scrape failure
    looks identical to a quiet news day in the missed counts alone.
  - EXTERNAL LEG: a Google News RSS sweep of general category coverage
    is diffed against both our published articles and the panel items;
    headlines matching NEITHER are external misses — stories the whole
    panel missed (the panel audit alone cannot see those).

Output: JSON report + printed summary. Writes to
~/workspace/goals/immigration-source-panel-pilot/hidden_files/audit-YYYY-MM-DD.json
Also writes missed items to pipeline/.state/audit-misses.json for the
selector's Step 6f audit-miss lane (2026-12-26) — findings no longer die
in the report.
Exits 0 even when individual feeds fail — failures are logged per source.

Usage: python3 -u panel-coverage-audit.py [--category immigration] [--hours 24]
(the category may also be given positionally; flags work in any order)
All HTTP goes through curl (urllib/requests fail through this host's proxy).
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as urlquote

import argparse

# argparse, not a hand-rolled scan: the old loop treated the value
# after --hours as a positional category whenever --category came
# first ("--category immigration --hours 24" audited category "24"),
# and the bogus category then flowed into audit-misses.json (the
# selector's Step 6f lane now also defends against it). Flags must
# work in any order; the positional category form is kept for
# backwards compatibility, with --category winning when both given.
_parser = argparse.ArgumentParser(
    description="Panel coverage audit — what the panel carried "
                "that we did not.")
_parser.add_argument("category_positional", nargs="?", default=None,
                     help="category to audit (positional form)")
_parser.add_argument("--category", dest="category", default=None,
                     help="category to audit (flag form)")
_parser.add_argument("--hours", type=int, default=24,
                     help="lookback window in hours (default 24)")
_cli = _parser.parse_args(sys.argv[1:])
HOURS = _cli.hours
CATEGORY = _cli.category or _cli.category_positional or "immigration"

NOW = datetime.now(timezone.utc)
CUTOFF = NOW - timedelta(hours=HOURS)
MATCH_THRESHOLD = 0.35

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
PANELS_PATH = os.path.join(PIPELINE_DIR, "category-panels.json")
CANDIDATES_PATH = os.path.join(PIPELINE_DIR, ".state", "v3-candidates.json")
AUDIT_MISSES_PATH = os.path.join(PIPELINE_DIR, ".state", "audit-misses.json")
AUDIT_MISS_PRUNE_DAYS = 7
OUT_DIR = os.path.expanduser(
    "~/workspace/goals/immigration-source-panel-pilot/hidden_files")

# Listing pages for panel members that have no feed row in p2_feed_sources.
LISTING_FALLBACKS = {
    "fragomen.com": "https://www.fragomen.com/insights",
    "boxofficeindia.com": "https://boxofficeindia.com/",
}
# On HTML listing pages, only anchors under these path fragments count as
# story headlines (keeps nav/footer links out). Empty = accept any anchor.
LISTING_PATH_HINTS = {
    "uscis.gov": "/newsroom/news-releases/",
    "fragomen.com": "/insights/",
    "boxofficeindia.com": "",
}
NAV_TEXT_STOPLIST = {
    "read more", "learn more", "view all", "see all", "more news",
    "news releases", "back to top", "skip to main content",
}

# External-leg Google News queries per category (broad general coverage,
# not panel-shaped — that is the point of the benchmark).
EXTERNAL_QUERIES = {
    "immigration": "US immigration visa H-1B USCIS green card",
    "technology": "technology news AI startups",
    "entertainment": "Bollywood entertainment news films box office",
}

STOPWORDS = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "as", "by",
    "at", "from", "with", "or", "is", "are", "be", "it", "its", "this",
    "that", "after", "before", "over", "under", "about", "into", "new",
}


def load_env_file(path):
    env = {}
    try:
        with open(os.path.expanduser(path)) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


ENV = load_env_file("~/workspace/.env.supabase")
SUPABASE_URL = ENV.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = ENV.get("SUPABASE_SERVICE_ROLE_KEY", "")


def curl_fetch(url, timeout=30):
    """GET via curl. Returns (bytes, error_str)."""
    try:
        p = subprocess.run(
            ["curl", "-sSL", "-A", "TheVideshi/1.0", "--max-time",
             str(timeout), url],
            capture_output=True, timeout=timeout + 10)
        if p.returncode != 0:
            return None, f"curl exit {p.returncode}: {p.stderr.decode('utf-8', 'ignore')[:200]}"
        return p.stdout, None
    except Exception as e:  # noqa: BLE001 — audit must never die on one feed
        return None, f"{type(e).__name__}: {e}"


def sb_get(path, params):
    """Supabase PostgREST GET via curl. Returns parsed JSON or raises."""
    qs = "&".join(f"{k}={urlquote(str(v), safe=':,().')}"
                  for k, v in params.items())
    url = f"{SUPABASE_URL}/rest/v1/{path}?{qs}"
    p = subprocess.run(
        ["curl", "-sS", "--max-time", "30", url,
         "-H", f"apikey: {SUPABASE_KEY}",
         "-H", f"Authorization: Bearer {SUPABASE_KEY}"],
        capture_output=True, timeout=45)
    if p.returncode != 0:
        raise RuntimeError(f"curl exit {p.returncode}")
    return json.loads(p.stdout.decode("utf-8", "ignore"))


def parse_feed_items(raw):
    """Parse RSS/Atom bytes -> [{title, link, date}]. [] if not a feed."""
    items = []
    try:
        import feedparser
        parsed = feedparser.parse(raw)
        for e in parsed.entries or []:
            title = re.sub(r"\s+", " ", (e.get("title") or "")).strip()
            if not title:
                continue
            dt = None
            for key in ("published_parsed", "updated_parsed"):
                st = e.get(key)
                if st:
                    dt = datetime(*st[:6], tzinfo=timezone.utc)
                    break
            items.append({"title": title, "link": e.get("link", ""),
                          "date": dt})
        return items
    except ImportError:
        pass
    # Fallback: minimal regex extraction from RSS XML.
    try:
        text = raw.decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return []
    if "<item" not in text and "<entry" not in text:
        return []
    for block in re.findall(r"<(?:item|entry)[^>]*>(.*?)</(?:item|entry)>",
                             text, re.S):
        tm = re.search(r"<title[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>",
                       block, re.S)
        if not tm:
            continue
        title = re.sub(r"<[^>]+>", "", tm.group(1))
        title = re.sub(r"\s+", " ", title).strip()
        if title:
            items.append({"title": title, "link": "", "date": None})
    return items


# Per-domain listing sanity filters. Box Office India's homepage mixes
# genuine dated news headlines with all-time chart/table rows; only the
# dated headlines are news items.
LISTING_ITEM_FILTERS = {
    "boxofficeindia.com": re.compile(
        r"\d{1,2} (?:January|February|March|April|May|June|July|August|"
        r"September|October|November|December) 20\d\d"),
}


def parse_listing_items(raw, domain):
    """Extract headline links from an HTML listing page. [] if none found."""
    try:
        text = raw.decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return []
    hint = LISTING_PATH_HINTS.get(domain, "")
    item_filter = LISTING_ITEM_FILTERS.get(domain)
    items, seen = [], set()
    for href, inner in re.findall(
            r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', text, re.S):
        if hint and hint not in href:
            continue
        title = re.sub(r"<[^>]+>", " ", inner)
        title = re.sub(r"\s+", " ", title).strip()
        if len(title) < 25 or len(title) > 200:
            continue
        if item_filter and not item_filter.search(title):
            continue
        if title.lower() in NAV_TEXT_STOPLIST or title in seen:
            continue
        seen.add(title)
        link = href if href.startswith("http") else (
            f"https://www.{domain}{href}" if href.startswith("/")
            else href)
        items.append({"title": title, "link": link, "date": None})
    return items


def tokens(title):
    toks = re.findall(r"[a-z0-9]+", title.lower())
    return {t for t in toks if t not in STOPWORDS and len(t) > 1}


# ── Audit-miss hand-off to the selector (Step 6f, 2026-12-26) ──────────────
# Until now this audit's missed items died in the JSON report — the King
# re-cut story sat in the Variety feed this audit reads and never reached
# the writer. The audit now ALSO writes its important misses (panel items
# we did not cover + external-benchmark misses) to
# pipeline/.state/audit-misses.json; v3-select.py Step 6f injects fresh
# ones as audit_miss candidates so the writer sees them next run. The
# audit stays a pointer, never a source: injected candidates carry the
# originating source URL as one lead and still face the writer's full
# ≥2-source gate.

def _miss_key(item):
    topic = re.sub(r"\s+", " ", (item.get("topic") or "").lower()).strip()
    return f"{item.get('category', '')}|{topic}"


def merge_audit_misses(existing, new_items, now):
    """Merge new miss items into the tracked list. Pure function.

    Dedupe is by (category, normalized topic) — a story the audit keeps
    flagging across runs is tracked once, with its FIRST detected_at.
    Entries older than AUDIT_MISS_PRUNE_DAYS are pruned. Returns the
    merged list (existing order preserved, new items appended).
    """
    cutoff = now - timedelta(days=AUDIT_MISS_PRUNE_DAYS)
    merged, seen = [], set()
    for item in list(existing or []) + list(new_items or []):
        key = _miss_key(item)
        if not key or key in seen:
            continue
        try:
            detected = datetime.fromisoformat(
                str(item.get("detected_at", "")).replace("Z", "+00:00"))
        except ValueError:
            detected = None
        if detected is not None and detected < cutoff:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def write_audit_misses(new_items, path=AUDIT_MISSES_PATH, now=None):
    """Merge new_items into the audit-misses state file (atomic write).
    Returns (new_count, total_count)."""
    now = now or NOW
    existing = []
    try:
        with open(path) as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            existing = data.get("items", [])
        elif isinstance(data, list):
            existing = data
    except (OSError, ValueError):
        existing = []
    before = {_miss_key(i) for i in existing}
    merged = merge_audit_misses(existing, new_items, now)
    added = sum(1 for i in merged if _miss_key(i) not in before)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"version": 1, "updated_at": now.isoformat(),
                   "items": merged}, fh, indent=2)
    os.replace(tmp, path)
    return added, len(merged)


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def main():
    report = {
        "generated_at": NOW.isoformat(),
        "window_hours": HOURS,
        "match_threshold": MATCH_THRESHOLD,
        "category": CATEGORY,
        "sources": [],
        "errors": [],
    }

    # ── Panel definition ────────────────────────────────────────────────────
    try:
        with open(PANELS_PATH) as fh:
            panels = json.load(fh)
        panel = panels[CATEGORY]["sources"]
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"panels file unreadable: {e}")
        panel = []

    # ── Feed URLs from p2_feed_sources (match panel members by domain) ─────
    feed_rows = []
    try:
        feed_rows = sb_get("p2_feed_sources", {
            "select": "name,url,type,is_active",
            "is_active": "eq.true",
            "limit": "1000",
        })
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"p2_feed_sources fetch failed: {e}")

    # ── Coverage targets: published immigration articles (24h) ─────────────
    article_titles = []
    try:
        rows = sb_get("p2_articles", {
            "select": "headline,slug,published_at",
            "status": "eq.published",
            "category": f"eq.{CATEGORY}",
            "published_at": f"gte.{CUTOFF.isoformat()}",
            "order": "published_at.desc",
            "limit": "100",
        })
        article_titles = [r["headline"] for r in rows if r.get("headline")]
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"p2_articles fetch failed: {e}")

    # ── Coverage targets: current selector candidates (immigration) ────────
    candidate_titles = []
    try:
        with open(CANDIDATES_PATH) as fh:
            cand = json.load(fh)
        candidate_titles = [c["title"] for c in cand.get("candidates", [])
                            if c.get("category") == CATEGORY
                            and c.get("title")]
        report["candidates_file_timestamp"] = cand.get("timestamp")
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"candidates file unreadable: {e}")

    targets = ([("article", t) for t in article_titles] +
               [("candidate", t) for t in candidate_titles])
    target_tokens = [(kind, t, tokens(t)) for kind, t in targets]
    report["coverage_targets"] = {
        "articles_24h": len(article_titles),
        "candidates_current": len(candidate_titles),
    }

    # ── Fetch each panel source and score coverage ──────────────────────────
    total_items = covered_items = 0
    panel_item_titles = []
    for src in panel:
        channels = src.get("channels") or {}
        name = src.get("name", "")
        domain = (channels.get("domain") or src.get("domain") or "").lower()
        entry = {"name": name, "domain": domain, "fetch_status": "",
                 "feed_url": "", "items": [], "items_found": 0,
                 "items_extracted": 0, "heartbeat_zero": True,
                 "covered": 0, "missed": 0}
        # A domain may have several feed rows (e.g. TechCrunch main +
        # India tag feed, Pinkvilla's two feeds) — fetch and merge all.
        rows = [r for r in feed_rows
                if domain and domain in (r.get("url") or "").lower()]
        raw, fetch_err = None, None
        if rows:
            entry["feed_url"] = "; ".join(r["url"] for r in rows)
            blobs = []
            for r in rows:
                b, e = curl_fetch(r["url"])
                if b is not None:
                    blobs.append(b)
                elif fetch_err is None:
                    fetch_err = e
            if blobs:
                raw = blobs
            else:
                raw, fetch_err = None, fetch_err or "all feed rows failed"
        elif channels.get("rss"):
            # No active p2_feed_sources row (e.g. Sacnilk, Google Blog):
            # fall back to the rss channel recorded in the panel config.
            entry["feed_url"] = channels["rss"] + " (panel-config rss)"
            raw, fetch_err = curl_fetch(channels["rss"])
        elif domain in LISTING_FALLBACKS:
            entry["feed_url"] = LISTING_FALLBACKS[domain]
            raw, fetch_err = curl_fetch(entry["feed_url"])
        else:
            entry["fetch_status"] = "no feed row and no listing fallback"
            report["sources"].append(entry)
            continue
        if raw is None:
            entry["fetch_status"] = f"fetch failed: {fetch_err}"
            report["sources"].append(entry)
            continue

        if isinstance(raw, list):
            items = []
            for b in raw:
                items.extend(parse_feed_items(b))
            via = "feed"
            if not items:
                items = parse_listing_items(raw[0], domain)
                via = "html-listing"
        else:
            items = parse_feed_items(raw)
            via = "feed"
            if not items:
                items = parse_listing_items(raw, domain)
                via = "html-listing"
        if not items:
            entry["fetch_status"] = ("fetched OK but no items extractable "
                                     "(not a feed; listing JS-rendered or "
                                     "no headline links matched)")
            report["sources"].append(entry)
            continue

        _seen_titles = set()
        _deduped = []
        for it in items:
            key = re.sub(r"\s+", " ", it["title"].lower()).strip()
            if key not in _seen_titles:
                _seen_titles.add(key)
                _deduped.append(it)
        # Heartbeat counts everything extracted this run, before the
        # recency window — an all-old feed is alive; zero extracted is not.
        entry["items_extracted"] = len(_deduped)
        entry["heartbeat_zero"] = len(_deduped) == 0
        recent = [it for it in _deduped
                  if it["date"] is None or it["date"] >= CUTOFF]
        entry["fetch_status"] = f"ok via {via}"
        for it in recent:
            it_tokens = tokens(it["title"])
            best_kind, best_title, best_score = None, None, 0.0
            for kind, t, tt in target_tokens:
                s = jaccard(it_tokens, tt)
                if s > best_score:
                    best_kind, best_title, best_score = kind, t, s
            is_covered = best_score >= MATCH_THRESHOLD
            entry["items"].append({
                "title": it["title"],
                "link": it["link"],
                "date": it["date"].isoformat() if it["date"] else None,
                "covered": is_covered,
                "best_match_kind": best_kind if is_covered else None,
                "best_match_title": best_title if is_covered else None,
                "best_match_score": round(best_score, 3),
            })
            entry["items_found"] += 1
            total_items += 1
            panel_item_titles.append(it["title"])
            if is_covered:
                entry["covered"] += 1
                covered_items += 1
            else:
                entry["missed"] += 1
        report["sources"].append(entry)

    heartbeat_flags = [e["name"] for e in report["sources"]
                       if e.get("heartbeat_zero")]

    # ── External leg: Google News benchmark vs panel + published ───────────
    # Stories the whole panel missed are invisible to the panel audit;
    # diff general category coverage against BOTH our last-24h published
    # articles and the panel items. One RSS fetch, exit-0 on failure.
    external = {"query": EXTERNAL_QUERIES.get(
                    CATEGORY, f"{CATEGORY} news"),
                "items_checked": 0, "misses": 0, "miss_items": [],
                "status": ""}
    try:
        gnews_url = ("https://news.google.com/rss/search?q="
                     + urlquote(external["query"])
                     + "&hl=en-US&gl=US&ceid=US:en")
        raw_gn, gn_err = curl_fetch(gnews_url)
        if raw_gn is None:
            external["status"] = f"fetch failed: {gn_err}"
        else:
            gn_items = parse_feed_items(raw_gn)
            seen_ext = set()
            ext_targets = ([("article", t, tokens(t))
                            for t in article_titles] +
                           [("panel", t, tokens(t))
                            for t in panel_item_titles])
            checked = 0
            for it in gn_items:
                if checked >= 25:
                    break
                key = re.sub(r"\s+", " ", it["title"].lower()).strip()
                if not key or key in seen_ext:
                    continue
                seen_ext.add(key)
                checked += 1
                it_tokens = tokens(it["title"])
                best_kind, best_title, best_score = None, None, 0.0
                for kind, t, tt in ext_targets:
                    s = jaccard(it_tokens, tt)
                    if s > best_score:
                        best_kind, best_title, best_score = kind, t, s
                if best_score < MATCH_THRESHOLD:
                    external["miss_items"].append({
                        "title": it["title"],
                        "link": it["link"],
                        "date": (it["date"].isoformat()
                                 if it["date"] else None),
                        "best_match_kind": best_kind,
                        "best_match_title": best_title,
                        "best_match_score": round(best_score, 3),
                    })
            external["items_checked"] = checked
            external["misses"] = len(external["miss_items"])
            external["status"] = "ok"
    except Exception as e:  # noqa: BLE001 — benchmark must never kill audit
        external["status"] = f"error: {type(e).__name__}: {e}"
        report["errors"].append(f"external leg failed: {e}")
    report["external_benchmark"] = external

    report["summary"] = {
        "panel_items_24h": total_items,
        "covered": covered_items,
        "missed": total_items - covered_items,
        "heartbeat_flags": heartbeat_flags,
        "external_items_checked": external["items_checked"],
        "external_misses": (external["misses"]
                            if external["status"] == "ok" else None),
    }

    # ── Story-chain follow-ups: overdue beats (2026-12-25, report-only) ────
    # The panel audit answers "did we miss a story?"; this section
    # answers the twin question "did we miss what happened NEXT on a
    # story we already covered?" — open beats in the story-chain
    # register (pipeline/story_followups.py) overdue by more than 24h
    # with no published follow-up. The register is cross-category, so
    # this section runs identically under any --category. Report-only:
    # nothing is auto-published or auto-unpublished from here.
    followups = {"status": "", "overdue": [], "overdue_count": 0}
    try:
        sys.path.insert(0, PIPELINE_DIR)
        import story_followups as _sf
        _ov = _sf.overdue_beats(_sf.load_register(), now=NOW, hours=24)
        followups["overdue"] = _ov
        followups["overdue_count"] = len(_ov)
        followups["status"] = "ok"
    except Exception as e:  # noqa: BLE001 — section must never kill audit
        followups["status"] = f"error: {type(e).__name__}: {e}"
    report["story_followups"] = followups
    # Panel members are entities with channels (rss/domain/instagram/
    # threads/youtube/x) in category-panels.json. This pilot audits the
    # RSS/listing channels only — social channels are recorded, not audited.
    report["social_channels_note"] = (
        "Panel members' social channels (Instagram/Threads/YouTube/X) are "
        "recorded in category-panels.json but NOT audited in this pilot — "
        "coverage here is RSS/listing-based only.")

    # ── Audit-miss hand-off: write misses for the selector's Step 6f ───────
    # Panel items we did not cover + external-benchmark misses. Without
    # this, findings die in the report above (King re-cut, 2026-12-26).
    miss_items = []
    for e in report["sources"]:
        for it in e.get("items", []):
            if not it.get("covered"):
                miss_items.append({
                    "topic": it["title"],
                    "source_name": e.get("name", ""),
                    "source_url": it.get("link", ""),
                    "category": CATEGORY,
                    "detected_at": NOW.isoformat(),
                    "origin": "panel",
                })
    for m in external.get("miss_items", []):
        miss_items.append({
            "topic": m["title"],
            "source_name": "Google News benchmark",
            "source_url": m.get("link", ""),
            "category": CATEGORY,
            "detected_at": NOW.isoformat(),
            "origin": "external",
        })
    try:
        added, total_tracked = write_audit_misses(miss_items)
        report["audit_misses_written"] = {
            "new": added, "total_tracked": total_tracked,
            "path": AUDIT_MISSES_PATH}
    except Exception as e:  # noqa: BLE001 — hand-off must never kill audit
        report["errors"].append(f"audit-misses write failed: {e}")
        report["audit_misses_written"] = {"new": 0, "total_tracked": 0}

    # ── Write report + print summary ────────────────────────────────────────
    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(
        OUT_DIR, f"audit-{CATEGORY}-{datetime.now().strftime('%Y-%m-%d')}.json")
    with open(out_path, "w") as fh:
        json.dump(report, fh, indent=2)

    s = report["summary"]
    print(f"Panel coverage audit — {CATEGORY}, last {HOURS}h "
          f"(Jaccard ≥ {MATCH_THRESHOLD})")
    print(f"Coverage targets: {len(article_titles)} published articles, "
          f"{len(candidate_titles)} current candidates")
    for e in report["sources"]:
        print(f"  {e['name']}: {e['fetch_status']} — "
              f"{e['items_found']} items, {e['covered']} covered, "
              f"{e['missed']} missed")
        if e.get("heartbeat_zero"):
            print(f"    ⚠ HEARTBEAT: zero items extracted — possible "
                  f"dead route, not just a quiet day ({e['name']})")
        for it in e["items"]:
            if not it["covered"]:
                print(f"    ✗ MISSED: {it['title'][:100]}")
    print(f"TOTAL: {s['panel_items_24h']} panel items, "
          f"{s['covered']} covered, {s['missed']} missed")
    fu = report.get("story_followups") or {}
    if fu.get("status") == "ok":
        print(f"STORY FOLLOW-UPS: {fu['overdue_count']} beat(s) overdue "
              f"by >24h with no published follow-up")
        for r in fu["overdue"]:
            print(f"    ⏰ OVERDUE FOLLOW-UP: {r['entity']} — "
                  f"{r['beat_label']} (due {r['due_date']}, "
                  f"{r['days_overdue']}d overdue)")
    else:
        print(f"STORY FOLLOW-UPS: unavailable ({fu.get('status')})")
    if heartbeat_flags:
        print("HEARTBEAT flags (zero items extracted): "
              + ", ".join(heartbeat_flags))
    ext = report.get("external_benchmark") or {}
    if ext.get("status") == "ok":
        print(f"EXTERNAL: {ext['items_checked']} Google News headlines "
              f"checked, {ext['misses']} with no panel or published match")
        for m in ext["miss_items"][:5]:
            print(f"    ✗ EXTERNAL MISS: {m['title'][:100]}")
    else:
        print(f"EXTERNAL: benchmark unavailable ({ext.get('status')})")
    amw = report.get("audit_misses_written") or {}
    print(f"AUDIT MISSES: {amw.get('new', 0)} new miss item(s) written for "
          f"selector Step 6f ({amw.get('total_tracked', 0)} tracked) -> "
          f"{AUDIT_MISSES_PATH}")
    print(f"Note: {report['social_channels_note']}")
    if report["errors"]:
        print("Errors: " + "; ".join(report["errors"]))
    print(f"Report: {out_path}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 — audit failure must not break cron
        print(f"AUDIT FATAL (exiting 0 by design): {type(e).__name__}: {e}")
        sys.exit(0)
