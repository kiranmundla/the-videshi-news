#!/usr/bin/env python3
"""Tests for the selector's same-day re-serve guard (2026-12-28).

The injection lanes (Step 6e follow-ups, 6f audit misses, 6g
deadlines) inject from state computed earlier in the day. When the
writer had already published the story that same day, the lanes
re-served it and wasted a priority slot (2026-12-27: the Fresno
consular-camp deadline, published in the morning, was re-served to
the evening run from the stale watcher file). Each lane now checks
today's published headlines before injecting.

The sb_get mock deliberately returns [] for the audit lane's
per-category 7-day query, so a block in these tests can only come
from the new same-day guard. Supabase access is mocked — no network.

Run: python3 -u test_selector_same_day_guard.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")

_stub_registry = types.ModuleType("social_registry")
_stub_registry.load_registry = lambda: {}
_stub_registry.get_handle_name_map = lambda platform="instagram": {}
sys.modules["social_registry"] = _stub_registry


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = _load("v3_select", "v3-select.py")

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


NOW = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)  # evening run
FRESNO_HEADLINE = ("Indian Consulate Brings Passport and OCI "
                   "Services to Fresno on January 10")
TODAY = [{"headline": FRESNO_HEADLINE},
         {"headline": "King first weekend box office: India net "
                      "crosses 160 crore in three days"}]


def sb_get_today(ep, params=None, range_header=None):
    """Today's published headlines for the same-day query; [] for
    the audit lane's per-category 7-day query."""
    if params and "category" in params:
        return []
    return TODAY


# ── helper: fail-open ───────────────────────────────────────────────────────
with mock.patch.object(S, "sb_get", lambda *a, **k: None):
    check("guard fails open when the published fetch fails",
          S._published_today_tokens(NOW) == [])

# ── Step 6f: audit-miss lane ────────────────────────────────────────────────
def run_audit_lane(items):
    td = tempfile.mkdtemp()
    misses_path = os.path.join(td, "audit-misses.json")
    state_path = os.path.join(td, "injections.json")
    with open(misses_path, "w") as fh:
        json.dump({"version": 1, "items": items}, fh)
    balanced = []
    with mock.patch.object(S, "AUDIT_MISSES_PATH", misses_path), \
            mock.patch.object(S, "AUDIT_INJECT_STATE_PATH", state_path), \
            mock.patch.object(S, "DRY_RUN", False), \
            mock.patch.object(S, "sb_get", sb_get_today):
        n = S.apply_audit_miss_lane(balanced, now=NOW)
    return n, balanced


def miss(topic, cat="immigration"):
    return {"topic": topic, "source_name": "USCIS",
            "source_url": "https://uscis.example/story",
            "category": cat, "detected_at": NOW.isoformat(),
            "origin": "panel"}


fresno_miss = miss("Indian consulate consular camp in Fresno on "
                   "January 10 for passport and OCI services")
n, balanced = run_audit_lane([fresno_miss])
check("6f: miss published this morning is not re-injected",
      (n, len(balanced)) == (0, 0))

fresh_miss = miss("USCIS tightens asylum interview scheduling rules")
n, balanced = run_audit_lane([fresh_miss])
check("6f: genuinely fresh miss still injects",
      (n, len(balanced)) == (1, 1))

# ── Step 6g: deadline lane ──────────────────────────────────────────────────
def run_deadline_lane(cands):
    td = tempfile.mkdtemp()
    path = os.path.join(td, "deadline-candidates.json")
    with open(path, "w") as fh:
        json.dump({"generated_at": NOW.isoformat(),
                   "candidates": cands}, fh)
    balanced = []
    with mock.patch.object(S, "DEADLINE_CANDIDATES_PATH", path), \
            mock.patch.object(S, "sb_get", sb_get_today):
        n = S.apply_deadline_lane(balanced, now=NOW)
    return n, balanced


def deadline_cand(title, did, cat="immigration"):
    return {"deadline_watch": True, "deadline_id": did,
            "category": cat, "title": title,
            "days_remaining": 4, "deadline_date": "2026-12-31"}


fresno_cand = deadline_cand(
    "Indian consulate consular camp in Fresno on January 10 "
    "for passport and OCI services", "fresno-camp")
itr_cand = deadline_cand(
    "Belated ITR filing deadline December 31 for NRIs", "itr-2026")
n, balanced = run_deadline_lane([fresno_cand, itr_cand])
check("6g: deadline published this morning is not re-injected",
      n == 1 and [c.get("deadline_id") for c in balanced] == ["itr-2026"])

# ── Step 6e: story-followup lane ────────────────────────────────────────────
sf_stub = types.ModuleType("story_followups")
sf_stub.load_register = lambda: {}
sf_stub.BEAT_HINTS = {}
sf_stub.previous_stage = lambda entry, beat_type: None
_LABELS = {"first_weekend_boxoffice": "First weekend box office",
           "review": "Review"}
sf_stub.beat_label = lambda t: _LABELS[t]
_KING = {"entity": "King", "category": "entertainment"}
sf_stub.due_beats = lambda reg, today: [
    (_KING, {"type": "first_weekend_boxoffice",
             "due_date": "2026-12-27"}),
    (_KING, {"type": "review", "due_date": "2026-12-27"}),
]
with mock.patch.dict(sys.modules, {"story_followups": sf_stub}), \
        mock.patch.object(S, "sb_get", sb_get_today):
    balanced = []
    n = S.apply_followup_lane(balanced, now=NOW)
check("6e: beat published today is skipped, the other beat injects",
      n == 1 and [c.get("followup_beat") for c in balanced] == ["review"])

print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
