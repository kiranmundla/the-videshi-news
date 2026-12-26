#!/usr/bin/env python3
"""Diaspora deadline watcher (Kiran, 2026-12-26).

The failure this fixes: deadline-shaped stories our readers must act
on — India's belated ITR window closing Dec 31, an OCI fee waiver
expiring the same day — never entered the pipeline at all. They live
on consulate / tax-department / agency channels as DATES, not news
events, and nothing in ingest or the selector treated "a deadline our
readers face is N days away" as a reason to surface a story.

Design (v1, deliberately small and deterministic — NO LLM calls):
  - pipeline/deadline-registry.json lists recurring deadline classes
    with their PRIMARY sources. 'annual' entries recur on a month/day;
    'once' entries are dated instances (e.g. an announced OCI window or
    a consular camp); 'watch' entries are classes with no fixed date —
    they document where dated instances come from and never emit.
  - For each dated entry the watcher computes days_remaining. Entries
    due within their lead window (default 14 days) that are NOT already
    covered by a recent published article become candidates.
  - Candidates are written to pipeline/.state/deadline-candidates.json
    in the exact candidate shape the selector lanes use, tagged
    deadline_watch with days_remaining; v3-select.py Step 6g injects
    them (cap 2/run). The writer still verifies the date and rules
    against the primary source (§3b) — the registry is the reminder,
    the primary document is the truth.
  - "Covered" = a p2_articles headline published in the last 45 days
    (in any category) containing one of the entry's match_keywords.

Runs daily via cron job videshi-deadline-watch. All Supabase access via
curl (urllib/requests fail through this host's proxy).

Usage: python3 -u deadline_watch.py [--date YYYY-MM-DD] [--dry-run]
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
REGISTRY_PATH = os.path.join(PIPELINE_DIR, "deadline-registry.json")
OUT_PATH = os.path.join(PIPELINE_DIR, ".state", "deadline-candidates.json")
DEFAULT_LEAD_DAYS = 14
COVERED_WINDOW_DAYS = 45


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def load_registry(path=REGISTRY_PATH):
    with open(path) as fh:
        data = json.load(fh)
    entries = data.get("entries", []) if isinstance(data, dict) else data
    return [e for e in entries if isinstance(e, dict) and e.get("id")]


def next_occurrence(entry, today):
    """The next date on which this entry's deadline falls, or None.

    annual: this year's month/day if it is today or later, else next
    year's. once: the stated date if today or later, else None (a past
    one-off is spent). watch / malformed: None.
    """
    kind = entry.get("kind")
    if kind == "annual":
        try:
            this_year = date(today.year, int(entry["month"]),
                             int(entry["day"]))
        except (KeyError, TypeError, ValueError):
            return None
        if this_year >= today:
            return this_year
        try:
            return date(today.year + 1, int(entry["month"]),
                        int(entry["day"]))
        except ValueError:
            return None
    if kind == "once":
        d = _parse_date(entry.get("date"))
        return d if d is not None and d >= today else None
    return None


def build_candidates(entries, today, covered_ids=frozenset()):
    """Pure core: candidate dicts for uncovered deadlines inside their
    lead window, soonest first. `covered_ids` = registry entry ids a
    recent published article already covers."""
    out = []
    for entry in entries:
        due = next_occurrence(entry, today)
        if due is None:
            continue
        days = (due - today).days
        lead = entry.get("lead_days", DEFAULT_LEAD_DAYS)
        if days > lead or entry["id"] in covered_ids:
            continue
        src = entry.get("primary_source") or {}
        src_name = src.get("name", "")
        src_url = src.get("url", "")
        name = entry.get("name", entry["id"])
        out.append({
            "topic_id": None,
            "title": name,
            "category": entry.get("category", "news"),
            "llm_score": 5,
            "coverage": "new",
            "description": (
                f"Deadline watch: {name} falls on "
                f"{due.isoformat()} — {days} day(s) away. Registry "
                f"entry '{entry['id']}' (primary source: "
                f"{src_name}). Verify the date and the rules against "
                f"the primary source before writing; a deadline claim "
                f"without the primary document is a HOLD (§3b)."),
            "event_date": due.isoformat(),
            "story_mode": "new_event",
            "new_development": "deadline",
            "source_urls": [src_url] if src_url else [],
            "all_signals": ([{"title": name, "url": src_url,
                              "source": src_name}] if src_url else []),
            "signal_count": 1 if src_url else 0,
            "source_diversity": 1 if src_url else 0,
            "source_types": ["official"],
            "ig_handles": [],
            "kids_relevant": False,
            "llm_reason": (f"Deadline registry '{entry['id']}': "
                           f"{days} day(s) to {due.isoformat()} — not "
                           f"LLM-scored."),
            "deadline_watch": True,
            "deadline_id": entry["id"],
            "deadline_date": due.isoformat(),
            "days_remaining": days,
        })
    out.sort(key=lambda c: c["days_remaining"])
    return out


# ── Coverage check (curl only) ──────────────────────────────────────────────

def _sb_env():
    env = {}
    p = os.path.expanduser("~/workspace/.env.supabase")
    if os.path.exists(p):
        with open(p) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", "")


def fetch_recent_headlines(days=COVERED_WINDOW_DAYS, today=None):
    """Headlines published in the last `days` days (all categories)."""
    sb, key = _sb_env()
    cutoff = ((today or date.today()) - timedelta(days=days)).isoformat()
    cmd = (["curl", "-sS", "--fail", "-G",
            f"{sb}/rest/v1/p2_articles",
            "--data-urlencode", "select=headline",
            "--data-urlencode", "status=eq.published",
            "--data-urlencode", f"published_at=gte.{cutoff}T00:00:00Z",
            "--data-urlencode", "order=published_at.desc",
            "--data-urlencode", "limit=1000",
            "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    rows = json.loads(r.stdout)
    return [row.get("headline", "") for row in rows]


def covered_entry_ids(entries, headlines):
    """Entry ids whose match_keywords appear in a recent headline.

    Matching is on WORD BOUNDARIES, never raw substrings: 'oci' must
    not match 'social' and 'itr' must not match 'arbitration' — a
    substring version of this check marked both real Dec 31, 2026
    deadlines 'covered' on its first live run.
    """
    lowered = [h.lower() for h in headlines]
    covered = set()
    for entry in entries:
        for kw in entry.get("match_keywords") or []:
            kw = kw.lower().strip()
            if not kw:
                continue
            pat = re.compile(r"\b" + re.escape(kw) + r"\b")
            if any(pat.search(h) for h in lowered):
                covered.add(entry["id"])
                break
    return covered


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="run as of YYYY-MM-DD (default today)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print candidates, write nothing")
    ap.add_argument("--registry", default=REGISTRY_PATH)
    ap.add_argument("--out", default=OUT_PATH)
    args = ap.parse_args(argv)

    today = _parse_date(args.date) or date.today()
    entries = load_registry(args.registry)
    try:
        headlines = fetch_recent_headlines(today=today)
        covered = covered_entry_ids(entries, headlines)
    except Exception as e:  # noqa: BLE001 — coverage unknown = treat as
        # uncovered is wrong (could duplicate a covered story); fail loud.
        print(f"DEADLINE WATCH ERROR: coverage check failed: "
              f"{type(e).__name__}: {e}")
        return 1
    candidates = build_candidates(entries, today, covered)
    now_iso = datetime.now(timezone.utc).isoformat()
    if not args.dry_run:
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        tmp = args.out + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"generated_at": now_iso, "as_of": today.isoformat(),
                       "candidates": candidates}, fh, indent=2)
        os.replace(tmp, args.out)
    for c in candidates:
        print(f"  ⏰ {c['deadline_id']}: {c['days_remaining']}d to "
              f"{c['deadline_date']} — {c['title']}")
    print(f"DEADLINE WATCH: {len(candidates)} uncovered deadline(s) "
          f"within lead window as of {today.isoformat()} "
          f"({len(covered)} covered, {len(entries)} registry entries)"
          + (" [dry run]" if args.dry_run else f" -> {args.out}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
