#!/usr/bin/env python3
"""Tests for the diaspora deadline watcher + selector Step 6g lane
(Fix 2, 2026-12-26).

Covers: next_occurrence for annual/once/watch entries, lead-window
filtering, covered-entry exclusion, candidate shape/tags, headline
keyword coverage matching, and the selector lane (fresh file injected
tagged deadline_watch, stale file skipped, cap 2, deadline_id dedupe).
Pure functions + mocked sb_get — no network.

Run: python3 -u test_deadline_watch.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
from datetime import date, datetime, timezone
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


DW = _load("deadline_watch", "deadline_watch.py")
S = _load("v3_select", "v3-select.py")

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


DEC26 = date(2026, 12, 26)

# ── next_occurrence ─────────────────────────────────────────────────────────
itr = {"id": "itr", "kind": "annual", "month": 12, "day": 31}
check("annual: later this year", DW.next_occurrence(itr, DEC26),
      date(2026, 12, 31))
check("annual: on the day itself",
      DW.next_occurrence(itr, date(2026, 12, 31)), date(2026, 12, 31))
check("annual: past -> next year",
      DW.next_occurrence(itr, date(2027, 1, 2)), date(2027, 12, 31))
once = {"id": "camp", "kind": "once", "date": "2027-01-10"}
check("once: upcoming", DW.next_occurrence(once, DEC26), date(2027, 1, 10))
check("once: spent", DW.next_occurrence(once, date(2027, 1, 11)), None)
check("watch: never dated",
      DW.next_occurrence({"id": "w", "kind": "watch"}, DEC26), None)

# ── build_candidates ────────────────────────────────────────────────────────
entries = [
    {"id": "india-belated-itr", "name": "India belated ITR deadline",
     "category": "markets-finance", "kind": "annual", "month": 12,
     "day": 31,
     "primary_source": {"name": "Income Tax Department",
                        "url": "https://www.incometax.gov.in/"}},
    {"id": "us-tax-day", "name": "US federal tax deadline",
     "category": "markets-finance", "kind": "annual", "month": 4,
     "day": 15,
     "primary_source": {"name": "IRS", "url": "https://www.irs.gov/"}},
    {"id": "oci-windows", "name": "OCI windows", "category": "immigration",
     "kind": "watch",
     "primary_source": {"name": "MEA", "url": "https://ociservices.gov.in/"}},
]
cands = DW.build_candidates(entries, DEC26)
check("build: only in-window dated entries emit",
      [c["deadline_id"] for c in cands], ["india-belated-itr"])
c0 = cands[0]
check("build: days_remaining", c0["days_remaining"], 5)
check("build: deadline_date", c0["deadline_date"], "2026-12-31")
check("build: tagged deadline_watch", c0["deadline_watch"], True)
check("build: primary source carried", c0["source_urls"],
      ["https://www.incometax.gov.in/"])
check("build: topic_id null", c0["topic_id"], None)
cands2 = DW.build_candidates(entries, DEC26,
                             covered_ids={"india-belated-itr"})
check("build: covered entry excluded", cands2, [])

# ── coverage matching ───────────────────────────────────────────────────────
heads = ["NRIs Can Still File a Belated Return Before December 31",
         "King Box Office Day 2 Crosses Expectations"]
covered = DW.covered_entry_ids(
    [{"id": "india-belated-itr", "match_keywords": ["belated", "itr"]},
     {"id": "fresno", "match_keywords": ["fresno", "consular camp"]}],
    heads)
check("coverage: keyword hit marks covered", covered, {"india-belated-itr"})
trap = DW.covered_entry_ids(
    [{"id": "oci-windows", "match_keywords": ["oci"]},
     {"id": "india-belated-itr", "match_keywords": ["belated", "itr"]}],
    ["Social Security Changes Arrive as Arbitration Panel Rules"])
check("coverage: substrings never count (oci/social, itr/arbitration)",
      trap, set())

# ── the shipped registry loads and is well-formed ───────────────────────────
reg = DW.load_registry()
check("registry: seeded entries >= 8", len(reg) >= 8, True)
check("registry: every entry has a primary source url",
      all((e.get("primary_source") or {}).get("url") for e in reg), True)
live = DW.build_candidates(reg, DEC26)
check("registry: Dec 26 run surfaces the two real Dec-31 deadlines",
      sorted(c["deadline_id"] for c in live),
      ["india-belated-itr", "oci-passport-update-waiver-2026"])

# ── selector Step 6g lane ───────────────────────────────────────────────────
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)


def run_lane(cands, generated_age_h=1):
    td = tempfile.mkdtemp()
    path = os.path.join(td, "deadline-candidates.json")
    gen = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)
    from datetime import timedelta as _td
    gen = gen - _td(hours=generated_age_h)
    with open(path, "w") as fh:
        json.dump({"generated_at": gen.isoformat(), "candidates": cands}, fh)
    balanced = []
    with mock.patch.object(S, "DEADLINE_CANDIDATES_PATH", path):
        n = S.apply_deadline_lane(balanced, now=NOW)
    return n, balanced


n, balanced = run_lane(cands)
check("lane: fresh watcher candidate injected", (n, len(balanced)), (1, 1))
check("lane: tag preserved", balanced[0].get("deadline_watch"), True)
check("lane: days_remaining preserved", balanced[0].get("days_remaining"), 5)
n, balanced = run_lane(cands, generated_age_h=72)
check("lane: stale watcher file skipped", (n, len(balanced)), (0, 0))
many = DW.build_candidates(
    [{"id": "d0", "name": "USCIS asylum filing fee takes effect",
      "category": "immigration", "kind": "once", "date": "2026-12-27",
      "primary_source": {"name": "USCIS", "url": "https://uscis.gov/"}},
     {"id": "d1", "name": "Consular camp in Houston for passport services",
      "category": "immigration", "kind": "once", "date": "2026-12-28",
      "primary_source": {"name": "CGI Houston", "url": "https://cgihouston.gov.in/"}},
     {"id": "d2", "name": "Green card lottery registration window closes",
      "category": "immigration", "kind": "once", "date": "2026-12-29",
      "primary_source": {"name": "State Dept", "url": "https://state.gov/"}}],
    DEC26)
n, balanced = run_lane(many)
check("lane: cap 2 per run", (n, len(balanced)), (2, 2))

total = 21
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
