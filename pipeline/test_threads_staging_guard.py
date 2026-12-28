#!/usr/bin/env python3
"""Tests for the threads-autopost staging guard: a slug with a
parked / attempted-unverified Threads record must never be re-staged
(the parked attempt may secretly have landed — a fresh entry would
double-post it; Fresno, 2026-12-27), while clean slugs and slugs
whose park was later resolved still stage normally.

Pure fixtures in a temp state dir — no network, no real queue
writes. Run: python3 -u test_threads_staging_guard.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TA = _load("threads_autopost", "threads-autopost.py")
import social_queue  # noqa: E402  (same module object TA uses)

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


def write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)


TMP = tempfile.mkdtemp(prefix="threads-staging-guard-")
QUEUE = os.path.join(TMP, "social-publish-queue.json")

SLUGS = ["parked-one", "logged-one", "resolved-one", "clean-one"]

# --- fixture state -----------------------------------------------------------
write_json(os.path.join(TMP, "fb-posted.json"),
           {"posted_slugs": SLUGS})
write_json(os.path.join(TMP, "threads-posted.json"),
           {"posted_slugs": [], "pending_slugs": [],
            "abandoned_slugs": [], "pending_since": {}, "post_ids": {}})
write_json(os.path.join(TMP, "threads-parked.json"),
           {"entries": [{"channel": "threads", "kind": "article_post",
                         "slug": "parked-one", "id": "q-parked1",
                         "unverified": True,
                         "parked_reason": "profile_unverifiable"}]})
write_json(os.path.join(TMP, "threads-auto-log.json"), [
    {"ts": "2026-12-27T10:00:00+00:00", "action": "flush_stopped",
     "slug": "logged-one",
     "detail": "publish attempted, outcome unconfirmed; entry parked "
               "as unverified"},
    {"ts": "2026-12-27T11:00:00+00:00", "action": "parked_unverified",
     "slug": "resolved-one", "detail": "profile_unverifiable"},
    {"ts": "2026-12-28T01:00:00+00:00",
     "action": "parked_resolved_superseded", "slug": "resolved-one",
     "detail": "deliberate replacement entry staged by hand"},
])
write_json(QUEUE, {"entries": []})

# --- point the modules at the fixtures ---------------------------------------
TA.FB_STATE = os.path.join(TMP, "fb-posted.json")
TA.FB_PARKED = os.path.join(TMP, "no-such-fb-parked.json")
TA.STATE_FILE = os.path.join(TMP, "threads-posted.json")
TA.PARKED_FILE = os.path.join(TMP, "threads-parked.json")
TA.AUTO_LOG_FILE = os.path.join(TMP, "threads-auto-log.json")
TA.DRY_RUN = False
TA.flag_quarantine.is_flagged = lambda slug=None, **kw: False
social_queue.QUEUE_FILE = QUEUE
social_queue.LOCK_FILE = QUEUE + ".lock"

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def fake_fetch_articles(slugs):
    return {s: {"slug": s, "headline": f"Headline {s}",
                "subheadline": "", "category": "news", "tags": [],
                "image_url": None, "published_at": NOW}
            for s in slugs}


TA.fetch_articles = fake_fetch_articles

# --- the guard itself ---------------------------------------------------------
blocked = TA.parked_unverified_slugs()
check("parked-file slug is blocked", "parked-one" in blocked)
check("parked-file reason names the parked file",
      "threads-parked.json" in blocked.get("parked-one", ""))
check("log-only parked slug is blocked", "logged-one" in blocked)
check("log reason names the auto log",
      "threads-auto-log" in blocked.get("logged-one", ""))
check("resolved park no longer blocks", "resolved-one" not in blocked)
check("clean slug is not blocked", "clean-one" not in blocked)

# An unverified entry still sitting in the queue also blocks.
write_json(QUEUE, {"entries": [
    {"id": "q-unver1", "channel": "threads", "kind": "article_post",
     "slug": "queue-one", "unverified": True}]})
blocked_q = TA.parked_unverified_slugs()
check("unverified queue entry blocks its slug",
      blocked_q.get("queue-one", "").startswith("unverified entry"))
write_json(QUEUE, {"entries": []})

# --- staging end to end -------------------------------------------------------
out = io.StringIO()
with contextlib.redirect_stdout(out):
    TA.stage_main()
printed = out.getvalue()

staged = {e["slug"] for e in social_queue.load_entries()
          if e.get("channel") == "threads"}
check("parked slug is NOT re-staged", "parked-one" not in staged)
check("log-parked slug is NOT re-staged", "logged-one" not in staged)
check("clean slug stages normally", "clean-one" in staged)
check("resolved slug stages normally", "resolved-one" in staged)
check("skip for parked slug is logged with reason",
      "SKIP parked-unverified: parked-one" in printed
      and "threads-parked.json" in printed)
check("skip for log-parked slug is logged with reason",
      "SKIP parked-unverified: logged-one" in printed
      and "threads-auto-log" in printed)

print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
