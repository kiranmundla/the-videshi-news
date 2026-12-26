#!/usr/bin/env python3
"""Tests for the audit-miss hand-off (Fix 1, 2026-12-26).

Covers: panel-coverage-audit's merge/write of .state/audit-misses.json
(dedupe by category+topic, first detected_at kept, >7d prune) and
v3-select.py's Step 6f lane (fresh <48h injection tagged audit_miss,
source URL carried, dedupe against published articles and same-run
candidates, cap 2/run, at most 2 injections per item, missing file
no-op). Supabase access is mocked — no network.

Run: python3 -u test_audit_miss_lane.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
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


AUDIT = _load("panel_coverage_audit", "panel-coverage-audit.py")
S = _load("v3_select", "v3-select.py")

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


NOW = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)


def miss(topic, source="Variety", url="https://variety.example/story",
         cat="entertainment", detected=None, origin="panel"):
    return {"topic": topic, "source_name": source, "source_url": url,
            "category": cat, "detected_at": (detected or NOW).isoformat(),
            "origin": origin}


# ── Audit side: merge semantics ─────────────────────────────────────────────
old = miss("Old story from last week", detected=NOW - timedelta(days=8))
kept = miss("King re-cut announced by makers", detected=NOW - timedelta(days=1))
dupe = miss("King re-cut announced by makers", detected=NOW)
merged = AUDIT.merge_audit_misses([old, kept], [dupe], NOW)
check("merge: >7d pruned, dupe not re-added",
      [m["topic"] for m in merged], ["King re-cut announced by makers"])
check("merge: first detected_at kept",
      merged[0]["detected_at"], kept["detected_at"])

with tempfile.TemporaryDirectory() as td:
    path = os.path.join(td, "audit-misses.json")
    added, total = AUDIT.write_audit_misses([kept], path=path, now=NOW)
    check("write: first write adds 1", (added, total), (1, 1))
    added2, total2 = AUDIT.write_audit_misses([dupe], path=path, now=NOW)
    check("write: same story again adds 0", (added2, total2), (0, 1))
    with open(path) as fh:
        data = json.load(fh)
    check("write: file shape", sorted(data.keys()),
          ["items", "updated_at", "version"])


# ── Selector side: Step 6f lane ─────────────────────────────────────────────
def run_lane(items, published=None, state=None):
    """Run apply_audit_miss_lane against a temp misses/state file with
    sb_get mocked. Returns (injected_count, balanced, state_dict)."""
    td = tempfile.mkdtemp()
    misses_path = os.path.join(td, "audit-misses.json")
    state_path = os.path.join(td, "injections.json")
    with open(misses_path, "w") as fh:
        json.dump({"version": 1, "items": items}, fh)
    if state is not None:
        with open(state_path, "w") as fh:
            json.dump(state, fh)
    balanced = []
    with mock.patch.object(S, "AUDIT_MISSES_PATH", misses_path), \
            mock.patch.object(S, "AUDIT_INJECT_STATE_PATH", state_path), \
            mock.patch.object(S, "DRY_RUN", False), \
            mock.patch.object(S, "sb_get",
                              lambda ep, params=None, range_header=None:
                              published or []):
        n = S.apply_audit_miss_lane(balanced, now=NOW)
    saved = {}
    if os.path.exists(state_path):
        with open(state_path) as fh:
            saved = json.load(fh)
    return n, balanced, saved


king = miss("King reportedly cut by 15 to 17 minutes with new VFX shots")
n, balanced, state = run_lane([king])
check("lane: fresh miss injected", n, 1)
cand = balanced[0] if balanced else {}
check("lane: tagged audit_miss", cand.get("audit_miss"), True)
check("lane: source URL carried", cand.get("source_urls"),
      ["https://variety.example/story"])
check("lane: signal carries source", cand.get("all_signals"),
      [{"title": king["topic"], "url": "https://variety.example/story",
        "source": "Variety"}])
check("lane: topic_id null (no topic write-back)", cand.get("topic_id"), None)
check("lane: injection state recorded",
      list(state.values())[0]["count"] if state else None, 1)

stale = miss("Three day old panel story", detected=NOW - timedelta(days=3))
n, balanced, _ = run_lane([stale])
check("lane: >48h miss not injected", (n, len(balanced)), (0, 0))

pub = [{"headline": "King Reportedly Cut by 15 to 17 Minutes With New VFX"}]
n, balanced, _ = run_lane([king], published=pub)
check("lane: already-published story skipped", (n, len(balanced)), (0, 0))

three = [miss("USCIS tightens asylum interview scheduling rules"),
         miss("Murthy warns of new H-1B site visit wave"),
         miss("Federal Register publishes fee schedule correction")]
three = [dict(m, category="immigration") for m in three]
n, balanced, _ = run_lane(three)
check("lane: cap 2 per run", (n, len(balanced)), (2, 2))

# Same item across three runs: injected on runs 1-2, expired on run 3.
state = None
counts = []
for _ in range(3):
    n, balanced, state = run_lane([king], state=state)
    counts.append(n)
check("lane: at most 2 injections per item", counts, [1, 1, 0])

with mock.patch.object(S, "AUDIT_MISSES_PATH",
                       "/nonexistent/audit-misses.json"):
    check("lane: missing file is a no-op", S.apply_audit_miss_lane([], now=NOW), 0)

bogus = miss("Some story under a bogus category", cat="24")
n, balanced, _ = run_lane([bogus])
check("lane: bogus category never injected", (n, len(balanced)), (0, 0))

mixed = [miss("Variety firehose item about a pop star"),
         miss("Variety firehose item about a streaming show"),
         miss("King revised version cuts deathbed scene",
              source="Bollywood Hungama",
              url="https://hungama.example/king-cut")]
n, balanced, _ = run_lane(mixed)
check("lane: per-source diversity in selection",
      [c.get("audit_miss_source") for c in balanced],
      ["Variety", "Bollywood Hungama"])

total = 17
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
