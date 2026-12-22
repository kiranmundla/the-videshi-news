#!/usr/bin/env python3
"""Regression tests for the v3-select.py Step 1 fail-loud fetch guard.

Built from the 2026-11-02 incident: twice in one day (08:25 and 12:25 PT)
the selector reported "0 pending topics" and overwrote the previous good
candidate file with an EMPTY one, exiting 0, while ~9,930 topics were
pending. Root cause: sb_get() returns None on a curl/JSON failure and a
dict on a PostgREST error body, and Step 1's paging loop treated both as
end-of-pages — a failed first page was indistinguishable from "no more
pages", so the empty branch clobbered the candidate file.

The fix (fetch_pending_topics + SB_GET_LAST_ERROR in v3-select.py):
  - a None or dict page in Step 1 is a FETCH ERROR — log endpoint, page
    offset and the recorded failure evidence, exit non-zero, and never
    call write_candidates;
  - only a completed full scan that truly returns zero topics may write
    an empty candidate file (exit 0);
  - sb_get records failure evidence (curl stderr / response body) in
    SB_GET_LAST_ERROR instead of discarding it.

All Supabase access is mocked — these tests never touch the network.

Run: python3 -u test_v3_select.py
"""
import importlib.util
import os
import sys
import types
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Hermetic import of v3-select.py:
# - dummy Supabase env so the module-level credential check doesn't exit
#   (and so sb_get unit tests build URLs from dummy values);
# - a stub social_registry so the module-level IG-handle builders don't
#   do a real DB fetch at import time.
os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")

_stub_registry = types.ModuleType("social_registry")
_stub_registry.load_registry = lambda: {}
_stub_registry.get_handle_name_map = lambda platform="instagram": {}
sys.modules["social_registry"] = _stub_registry

_spec = importlib.util.spec_from_file_location(
    "v3_select", os.path.join(HERE, "v3-select.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


CUTOFF = "2026-10-30T00:00:00Z"
COOLDOWN = "2026-11-02T00:00:00Z"


def make_topics(n, start=0):
    return [{"id": f"t{start + i}", "canonical_title": f"Topic {start + i}",
             "signal_count": 1, "status": "pending",
             "created_at": CUTOFF, "last_signal_at": CUTOFF}
            for i in range(n)]


def run_fetch(fake_sb_get):
    """Call fetch_pending_topics with a mocked sb_get.
    Returns (topics_or_None, exit_code_or_None)."""
    with mock.patch.object(S, "sb_get", fake_sb_get), \
            mock.patch.object(S, "TOPIC_FETCH_RETRY_DELAYS_S", (0, 0)):
        try:
            return S.fetch_pending_topics(CUTOFF, COOLDOWN), None
        except SystemExit as e:
            return None, e.code


print("── fetch_pending_topics: fetch errors are loud ──")

# (a) First page None (curl/JSON failure) → non-zero exit.
topics, code = run_fetch(lambda *a, **k: None)
check("(a) first page None exits non-zero", code not in (None, 0),
      f"code={code}")
check("(a) first page None returns no topics", topics is None)

# (b) First page PostgREST error dict → non-zero exit.
err_body = {"code": "57014", "message": "canceling statement due to statement timeout",
            "details": None, "hint": None}
topics, code = run_fetch(lambda *a, **k: err_body)
check("(b) first page error dict exits non-zero", code not in (None, 0),
      f"code={code}")
check("(b) first page error dict returns no topics", topics is None)

# A failure on a LATER page is also an error — a partial scan must not
# pass as a completed one.
pages = iter([make_topics(1000), None])
topics, code = run_fetch(lambda *a, **k: next(pages))
check("second page None exits non-zero (no partial scan)",
      code not in (None, 0), f"code={code}")

print("── fetch_pending_topics: genuine scans unchanged ──")

# (c) Genuine empty: completed scan, zero topics → returns [], no exit.
topics, code = run_fetch(lambda *a, **k: [])
check("(c) genuine empty scan returns []", topics == [] and code is None,
      f"topics={topics} code={code}")

# (d) Normal multi-page fetch → all topics, correct page offsets.
seen_ranges = []
_multi = [make_topics(1000), make_topics(3, start=1000)]


def fake_multi(endpoint, params=None, range_header=None):
    seen_ranges.append(range_header)
    return _multi[len(seen_ranges) - 1]


topics, code = run_fetch(fake_multi)
check("(d) multi-page fetch returns all 1003 topics",
      topics is not None and len(topics) == 1003 and code is None,
      f"len={len(topics) if topics else topics} code={code}")
check("(d) multi-page fetch requested offsets 0 and 1000",
      seen_ranges == ["0-999", "1000-1999"], f"ranges={seen_ranges}")

# Single short page → exactly one request, topics returned as before.
seen_ranges = []


def fake_single(endpoint, params=None, range_header=None):
    seen_ranges.append(range_header)
    return make_topics(7)


topics, code = run_fetch(fake_single)
check("single short page returns its 7 topics in one request",
      topics is not None and len(topics) == 7 and seen_ranges == ["0-999"],
      f"len={len(topics) if topics else topics} ranges={seen_ranges}")

print("── main(): error path never touches the candidate file ──")


def run_main(fake_sb_get):
    """Run main() with sb_get / acquire_lock / write_candidates mocked.
    Returns (exit_code_or_None, list_of_write_candidates_calls)."""
    writes = []
    with mock.patch.object(S, "sb_get", fake_sb_get), \
            mock.patch.object(S, "TOPIC_FETCH_RETRY_DELAYS_S", (0, 0)), \
            mock.patch.object(S, "acquire_lock", lambda: object()), \
            mock.patch.object(S, "write_candidates", writes.append):
        try:
            S.main()
            return None, writes
        except SystemExit as e:
            return e.code, writes


# (a-main) Fetch failure → non-zero exit AND candidate file untouched.
code, writes = run_main(lambda *a, **k: None)
check("(a) main exits non-zero on fetch failure", code not in (None, 0),
      f"code={code}")
check("(a) main does NOT call write_candidates on fetch failure",
      writes == [], f"writes={writes}")

# (b-main) Error dict → same.
code, writes = run_main(lambda *a, **k: err_body)
check("(b) main exits non-zero on error dict", code not in (None, 0),
      f"code={code}")
check("(b) main does NOT call write_candidates on error dict",
      writes == [], f"writes={writes}")

# (c-main) Genuine empty scan → empty candidate file written, clean return.
code, writes = run_main(lambda *a, **k: [])
check("(c) main returns cleanly on genuine empty scan", code is None,
      f"code={code}")
check("(c) main writes exactly one empty candidate file",
      len(writes) == 1 and writes[0].get("candidates") == [],
      f"writes={writes}")

print("── sb_get: failure evidence is captured ──")


def fake_run_factory(returncode=0, stdout="", stderr=""):
    def fake_run(cmd, **kwargs):
        return types.SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=stderr)
    return fake_run


# curl failure → None + evidence with kind/stderr.
with mock.patch.object(S.subprocess, "run",
                       fake_run_factory(28, "", "curl: (28) Operation timed out")):
    result = S.sb_get("p2_topics")
check("sb_get returns None on curl failure", result is None)
err = S.SB_GET_LAST_ERROR or {}
check("sb_get records curl evidence (kind + stderr)",
      err.get("kind") == "curl" and "Operation timed out" in err.get("detail", ""),
      f"err={err}")
check("sb_get evidence names the endpoint",
      err.get("endpoint") == "p2_topics", f"err={err}")

# PostgREST error body (curl exits 0) → dict returned + evidence recorded.
import json as _json
with mock.patch.object(S.subprocess, "run",
                       fake_run_factory(0, _json.dumps(err_body), "")):
    result = S.sb_get("p2_topics")
check("sb_get returns the error dict body", result == err_body)
err = S.SB_GET_LAST_ERROR or {}
check("sb_get records PostgREST error evidence",
      err.get("kind") == "postgrest_error" and "57014" in err.get("detail", ""),
      f"err={err}")

# Unparseable body → None + evidence.
with mock.patch.object(S.subprocess, "run",
                       fake_run_factory(0, "<html>proxy error</html>", "")):
    result = S.sb_get("p2_topics")
err = S.SB_GET_LAST_ERROR or {}
check("sb_get returns None + records evidence on unparseable body",
      result is None and err.get("kind") == "bad_json", f"err={err}")

# Success → list returned, evidence cleared.
with mock.patch.object(S.subprocess, "run",
                       fake_run_factory(0, _json.dumps([{"id": "t1"}]), "")):
    result = S.sb_get("p2_topics")
check("sb_get success returns rows and clears evidence",
      result == [{"id": "t1"}] and S.SB_GET_LAST_ERROR is None,
      f"result={result} err={S.SB_GET_LAST_ERROR}")

print("── starvation floor (Step 6c, Kiran 2026-12-16) ──")

from datetime import datetime, timedelta, timezone

F_NOW = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)


def cand(tid, cat, score):
    return {"topic_id": tid, "title": f"{cat} story {tid}",
            "category": cat, "llm_score": score, "signal_count": 1,
            "newest_signal": "2026-12-17T00:00:00Z"}


def last_pub(stale_hours_by_cat):
    """last_published map: given cats get the stated age; every other
    category is 1h old (fresh, inside every window)."""
    out = {}
    for cat in S.CATEGORY_FRESHNESS_HOURS:
        age = stale_hours_by_cat.get(cat, 1)
        out[cat] = F_NOW - timedelta(hours=age)
    return out


# (f1) Starved category whose best candidate is already in the list →
# marked as floor pick, list does not grow.
bal = [cand("n1", "news", 5), cand("l1", "lifestyle-health", 3)]
scored = list(bal)
out, notes, restored = S.apply_starvation_floor(
    bal, scored, set(), last_pub({"lifestyle-health": 332}), F_NOW)
pick = [c for c in out if c.get("floor_pick")]
check("(f1) in-list starved candidate is marked floor_pick",
      len(pick) == 1 and pick[0]["topic_id"] == "l1", f"pick={pick}")
check("(f1) floor_reason carries the staleness",
      pick and pick[0].get("floor_reason") == "category stale 332h",
      f"reason={pick[0].get('floor_reason') if pick else None}")
check("(f1) marking does not grow the list", len(out) == 2 and restored == [],
      f"len={len(out)} restored={restored}")

# (f2) Starved category cut ONLY by the per-cat cap → best cap-cut
# candidate is restored and marked; growth is exactly 1.
bal = [cand("n1", "news", 5)]
scored = [cand("n1", "news", 5), cand("f1", "food", 3), cand("f2", "food", 4)]
out, notes, restored = S.apply_starvation_floor(
    bal, scored, set(), last_pub({"food": 400}), F_NOW)
pick = [c for c in out if c.get("floor_pick")]
check("(f2) cap-cut candidate restored + marked",
      len(out) == 2 and restored == ["f2"], f"len={len(out)} restored={restored}")
check("(f2) restored pick is the highest-scoring eligible (f2, score 4)",
      len(pick) == 1 and pick[0]["topic_id"] == "f2", f"pick={pick}")

# (f3) Starved category whose only candidates were dedup-dropped →
# nothing reserved (dedup is a gate; the floor never resurrects it).
bal = [cand("n1", "news", 5)]
scored = [cand("n1", "news", 5), cand("t1", "travel", 4)]
out, notes, restored = S.apply_starvation_floor(
    bal, scored, {"t1"}, last_pub({"travel": 300}), F_NOW)
check("(f3) dedup-dropped candidate is NOT resurrected",
      len(out) == 1 and restored == [] and not any(c.get("floor_pick") for c in out),
      f"len={len(out)} restored={restored}")

# (f4) Starved category with no candidates at all → nothing reserved.
bal = [cand("n1", "news", 5)]
out, notes, restored = S.apply_starvation_floor(
    bal, list(bal), set(), last_pub({"food": 500}), F_NOW)
check("(f4) starved category with no qualifying candidate gets nothing",
      len(out) == 1 and restored == [] and not any(c.get("floor_pick") for c in out),
      f"len={len(out)} restored={restored}")
check("(f4) the no-candidate case is logged",
      any("no gate-passing candidate" in n for n in notes), f"notes={notes}")

# (f5) Fresh category → behavior unchanged (no marks, no growth) even
# though it has candidates in and out of the list.
bal = [cand("s1", "sports", 4)]
scored = [cand("s1", "sports", 4), cand("s2", "sports", 3)]
out, notes, restored = S.apply_starvation_floor(
    bal, scored, set(), last_pub({}), F_NOW)
check("(f5) fresh categories are untouched",
      len(out) == 1 and restored == [] and not any(c.get("floor_pick") for c in out)
      and notes == [],
      f"len={len(out)} restored={restored} notes={notes}")

# (f6) Never-published category counts as starved.
lp = last_pub({})
del lp["food"]
bal = [cand("f9", "food", 3)]
out, notes, restored = S.apply_starvation_floor(
    bal, list(bal), set(), lp, F_NOW)
pick = [c for c in out if c.get("floor_pick")]
check("(f6) never-published category is starved and gets marked",
      len(pick) == 1 and "never published" in pick[0].get("floor_reason", ""),
      f"pick={pick}")

# (f7) Window boundary: lifestyle-health at 100h is INSIDE its 168h
# window (not starved); food at 100h also inside 168h; news at 25h is
# OUTSIDE its 24h window (starved).
bal = [cand("l1", "lifestyle-health", 3), cand("n1", "news", 4)]
out, notes, restored = S.apply_starvation_floor(
    bal, list(bal), set(), last_pub({"lifestyle-health": 100, "news": 25}), F_NOW)
marked = {c["topic_id"] for c in out if c.get("floor_pick")}
check("(f7) per-category windows respected (lh 100h fresh, news 25h starved)",
      marked == {"n1"}, f"marked={marked}")

print("── fetch_pending_topics: 57014 statement-timeout retry (Phase 2 #9) ──")

ERR_57014 = {"code": "57014",
             "message": "canceling statement due to statement timeout",
             "details": None, "hint": None}
ERR_OTHER = {"code": "42501", "message": "permission denied",
             "details": None, "hint": None}


def run_fetch_nosleep(fake_sb_get):
    """run_fetch with the retry backoff zeroed so tests stay fast."""
    with mock.patch.object(S, "TOPIC_FETCH_RETRY_DELAYS_S", (0, 0)):
        return run_fetch(fake_sb_get)


# (g1) 57014 twice, then a good page → topics returned, no exit, 3 calls.
calls = []
_seq = [ERR_57014, ERR_57014, make_topics(5)]


def fake_flaky(endpoint, params=None, range_header=None):
    calls.append(range_header)
    return _seq[len(calls) - 1]


topics, code = run_fetch_nosleep(fake_flaky)
check("(g1) 57014 x2 then success returns the topics",
      topics is not None and len(topics) == 5 and code is None,
      f"len={len(topics) if topics else topics} code={code}")
check("(g1) retries hit the SAME page (offset 0-999 x3)",
      calls == ["0-999", "0-999", "0-999"], f"calls={calls}")

# (g2) Persistent 57014 → fail loud after exactly MAX attempts.
calls = []


def fake_always_57014(endpoint, params=None, range_header=None):
    calls.append(range_header)
    return ERR_57014


topics, code = run_fetch_nosleep(fake_always_57014)
check("(g2) persistent 57014 exits non-zero", code not in (None, 0),
      f"code={code}")
check("(g2) persistent 57014 returns no topics", topics is None)
check("(g2) persistent 57014 stops at TOPIC_FETCH_MAX_ATTEMPTS",
      len(calls) == S.TOPIC_FETCH_MAX_ATTEMPTS, f"calls={len(calls)}")

# (g3) A non-57014 error is NOT retried — immediate fail-loud, 1 call.
calls = []


def fake_other_err(endpoint, params=None, range_header=None):
    calls.append(range_header)
    return ERR_OTHER


topics, code = run_fetch_nosleep(fake_other_err)
check("(g3) non-57014 error exits non-zero without retrying",
      code not in (None, 0) and len(calls) == 1,
      f"code={code} calls={len(calls)}")

# (g4) Persistent 57014 through main(): candidate file untouched.
def run_main_nosleep(fake_sb_get):
    with mock.patch.object(S, "TOPIC_FETCH_RETRY_DELAYS_S", (0, 0)):
        return run_main(fake_sb_get)


code, writes = run_main_nosleep(lambda *a, **k: ERR_57014)
check("(g4) main exits non-zero on persistent 57014", code not in (None, 0),
      f"code={code}")
check("(g4) main does NOT call write_candidates on persistent 57014",
      writes == [], f"writes={writes}")

# (g5) _is_statement_timeout classification.
check("(g5) error dict with code 57014 is a statement timeout",
      S._is_statement_timeout(ERR_57014))
check("(g5) other error dicts are not statement timeouts",
      not S._is_statement_timeout(ERR_OTHER))
check("(g5) a good page (list) is not a statement timeout",
      not S._is_statement_timeout([]))

print()
if FAILURES:
    print(f"✗ {len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("✓ All v3-select fetch-guard + starvation-floor tests passed")
