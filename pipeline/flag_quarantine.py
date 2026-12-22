#!/usr/bin/env python3
"""
Flag quarantine for The Videshi pipeline (Phase 2 hardening, 2026-12-22).

The article reviewer (review-articles.py, every 2h) scores published
articles; anything whose MOST RECENT review score is < 5/10 is
"flagged" — it stays live on the site while awaiting Kiran's
pull-or-clean decision, but it must NOT be amplified downstream
(newsletter, WhatsApp digest, FB/Threads staging, reel distribution).
Those paths kept re-selecting flagged articles (2026-12-21/22: the
newsletter and WhatsApp digest shipped flagged stories; FB reel
drafts for flagged articles re-staged every run). This module is the
single source of truth they all consult.

State: pipeline/.state/flagged-articles.json
  {slug: {"score": <latest score>, "flagged_at": "YYYY-MM-DD",
          "report_file": "review-YYYYMMDD-HHMM.json",
          "article_id": <uuid or null>, "cleared": false}, ...}

Built by refresh() from pipeline/reports/review-*.json. Report
schema (verified 2026-12-22): a JSON list of
  {"id": ..., "slug": ..., "llm_review": {"quality_score": N, ...}}
— but the extractor also tolerates dict-shaped reports, top-level
score/quality_score fields, and llm_review stored as a string repr.

An article stops being flagged when a LATER report scores it >= 5
(its entry is dropped on the next refresh) or when its slug is
listed in pipeline/.state/flagged-articles-manual-clear.json
(a JSON list of slugs; {"slugs": [...]} also accepted).

API:
  is_flagged(slug=None, article_id=None) -> bool
  flagged_slugs() -> set
  refresh() -> dict (the rebuilt state)
  filter_unflagged(rows, log=print, context="") -> kept rows

is_flagged()/flagged_slugs() refresh lazily when the state file is
older than the newest review report, so consumers never need to
manage the refresh themselves. review-articles.py also calls
refresh() at the end of each run.

CLI:
  python3 -u flag_quarantine.py refresh      # rebuild + summary
  python3 -u flag_quarantine.py check <slug> # exit 0 clear, 3 flagged
"""
import ast
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORTS_DIR = os.path.join(PIPELINE_DIR, "reports")
STATE_DIR = os.path.join(PIPELINE_DIR, ".state")
STATE_FILE = os.path.join(STATE_DIR, "flagged-articles.json")
MANUAL_CLEAR_FILE = os.path.join(
    STATE_DIR, "flagged-articles-manual-clear.json")

FLAG_THRESHOLD = 5  # most-recent review score < 5 => flagged

_REPORT_NAME_RE = re.compile(r"(\d{4})(\d{2})(\d{2})[-_](\d{2})(\d{2})")


# ── report parsing ──────────────────────────────────────────────────

def _report_files():
    """Review report paths in chronological order (filenames carry
    the run timestamp, so a basename sort is chronological)."""
    files = glob.glob(os.path.join(REPORTS_DIR, "review-*.json"))
    return sorted(files, key=os.path.basename)


def _report_date(path):
    """ISO date (YYYY-MM-DD) of a report: from its filename when it
    carries a timestamp, else the file mtime."""
    m = _REPORT_NAME_RE.search(os.path.basename(path))
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    try:
        ts = os.path.getmtime(path)
        return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
    except OSError:
        return datetime.now(timezone.utc).date().isoformat()


def _coerce_review(value):
    """llm_review may be a dict or a string repr of one."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        for loader in (json.loads, ast.literal_eval):
            try:
                parsed = loader(value)
            except Exception:
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


def _extract_score(item):
    """Best-effort quality score from one review-report item."""
    if not isinstance(item, dict):
        return None
    for key in ("score", "quality_score"):
        value = item.get(key)
        if isinstance(value, (int, float)):
            return value
    for key in ("llm_review", "review"):
        review = _coerce_review(item.get(key))
        for sub in ("quality_score", "score"):
            value = review.get(sub)
            if isinstance(value, (int, float)):
                return value
    return None


def _iter_items(data):
    """Yield review items from a report payload of any known shape."""
    if isinstance(data, list):
        yield from (i for i in data if isinstance(i, dict))
    elif isinstance(data, dict):
        for key in ("articles", "reviews", "results", "items", "reports"):
            value = data.get(key)
            if isinstance(value, list):
                yield from (i for i in value if isinstance(i, dict))
                return
        # Last resort: a single-article dict.
        if _extract_score(data) is not None:
            yield data


def _manual_clears():
    """Slugs cleared by hand via the manual-clear file (if present)."""
    try:
        with open(MANUAL_CLEAR_FILE) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return set()
    if isinstance(data, list):
        return {str(s) for s in data if s}
    if isinstance(data, dict):
        slugs = data.get("slugs")
        if isinstance(slugs, list):
            return {str(s) for s in slugs if s}
        return {str(k) for k in data if k}
    return set()


# ── state build / load ──────────────────────────────────────────────

def refresh():
    """Rebuild flagged-articles.json from all review reports.

    Latest score per slug wins (reports are scanned oldest to
    newest); a slug is in the state only while its latest score is
    < FLAG_THRESHOLD and it is not manually cleared. Idempotent.
    Returns the state dict."""
    latest = {}  # slug -> {score, flagged_at, report_file, article_id}
    for path in _report_files():
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue  # a corrupt/partial report never blocks the rest
        report_file = os.path.basename(path)
        report_date = _report_date(path)
        for item in _iter_items(data):
            slug = item.get("slug")
            if not slug:
                continue  # state is keyed by slug; id rides along
            score = _extract_score(item)
            if score is None:
                continue
            latest[slug] = {
                "score": score,
                "flagged_at": report_date,
                "report_file": report_file,
                "article_id": item.get("id"),
            }
    manual = _manual_clears()
    state = {}
    for slug, info in latest.items():
        if info["score"] >= FLAG_THRESHOLD:
            continue  # cleared by a later review at/above threshold
        if slug in manual:
            continue  # cleared by hand
        state[slug] = {
            "score": info["score"],
            "flagged_at": info["flagged_at"],
            "report_file": info["report_file"],
            "article_id": info["article_id"],
            "cleared": False,
        }
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + f".tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE_FILE)
    return state


def _load_state():
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _ensure_fresh():
    """Refresh lazily when the state file is older than the newest
    review report (or missing). Returns the current state."""
    try:
        state_mtime = os.path.getmtime(STATE_FILE)
    except OSError:
        return refresh()
    newest_report = 0.0
    for path in _report_files():
        try:
            newest_report = max(newest_report, os.path.getmtime(path))
        except OSError:
            pass
    if newest_report > state_mtime:
        return refresh()
    return _load_state()


# ── public API ──────────────────────────────────────────────────────

def flagged_slugs():
    """Set of currently flagged slugs."""
    return set(_ensure_fresh().keys())


def is_flagged(slug=None, article_id=None):
    """True when the article (by slug and/or p2_articles id) is
    flagged: most recent review score < 5 and not cleared."""
    if not slug and not article_id:
        return False
    state = _ensure_fresh()
    if slug and slug in state:
        return True
    if article_id:
        wanted = str(article_id)
        for entry in state.values():
            if entry.get("article_id") and str(entry["article_id"]) == wanted:
                return True
    return False


def filter_unflagged(rows, log=print, context=""):
    """Drop flagged rows (dicts with slug/id) from a selection list,
    logging each skip. Returns the kept rows, order preserved."""
    kept = []
    for row in rows or []:
        if not isinstance(row, dict):
            kept.append(row)
            continue
        slug = row.get("slug") or row.get("article_slug")
        if is_flagged(slug=slug, article_id=row.get("id")):
            if log:
                where = f"{context} " if context else ""
                log(f"SKIP {where}flagged score<5: {slug}")
            continue
        kept.append(row)
    return kept


# ── CLI ─────────────────────────────────────────────────────────────

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "refresh":
        state = refresh()
        print(f"Flag quarantine refreshed: {len(state)} flagged article(s)")
        for slug in sorted(state):
            entry = state[slug]
            print(f"  {slug} — score {entry['score']}/10 "
                  f"({entry['report_file']}, {entry['flagged_at']})")
        return 0
    if len(argv) == 2 and argv[0] == "check":
        slug = argv[1]
        if is_flagged(slug=slug):
            entry = _load_state().get(slug, {})
            print(f"FLAGGED: {slug} — score {entry.get('score')}/10 "
                  f"({entry.get('report_file')})")
            return 3
        print(f"CLEAR: {slug}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
