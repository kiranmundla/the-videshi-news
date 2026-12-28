#!/usr/bin/env python3
"""Tests for the automated Threads poster's selection/partition
logic. Pure fixtures — no network, no posting, no queue writes.

Covers: quarantine skip (stays queued), held skip (stays queued),
skip-list drop (removed), non-Threads entries kept aside, eligible
ordering, and the attempted-but-unverified handling (verified live
-> done; profile unreadable or post absent -> park, never re-post).

Run: python3 -u test_threads_auto.py
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TA = _load("threads_auto", "threads_auto.py")

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


def entry(slug, channel="threads", **kw):
    e = {"id": f"q-{slug}", "channel": channel, "kind": "article_post",
         "slug": slug, "headline": f"Headline {slug}",
         "created_at": "2026-12-26T10:00:00-08:00"}
    e.update(kw)
    return e


SKIP = {"skip-me"}
FLAGGED = {"flagged-one"}

# --- partition --------------------------------------------------------------
parts = TA.partition_entries(
    [entry("clean-1"), entry("flagged-one"), entry("held-one", held=True),
     entry("skip-me"), entry("fb-one", channel="facebook"),
     entry("clean-2"), entry("unver-one", unverified=True)],
    FLAGGED, SKIP)

check("clean entries are eligible, in queue order",
      [e["slug"] for e in parts["eligible"]] == ["clean-1", "clean-2"])
keep_slugs = [e["slug"] for e in parts["keep"]]
check("quarantined entry is kept (stays queued)",
      "flagged-one" in keep_slugs)
check("held entry is kept (stays queued)", "held-one" in keep_slugs)
check("non-Threads entry is kept aside", "fb-one" in keep_slugs)
check("skip-listed entry is dropped, not kept",
      [e["slug"] for e in parts["dropped"]] == ["skip-me"]
      and "skip-me" not in keep_slugs)
check("unverified entry is in its own bucket, never eligible",
      [e["slug"] for e in parts["unverified"]] == ["unver-one"]
      and "unver-one" not in [e["slug"] for e in parts["eligible"]])

# skip-list wins over every other state
parts = TA.partition_entries(
    [entry("skip-me", held=True), entry("skip-me", unverified=True)],
    FLAGGED, SKIP)
check("skip-list beats held and unverified states",
      len(parts["dropped"]) == 2 and not parts["keep"]
      and not parts["unverified"])

# --- skip reasons -------------------------------------------------------------
check("held reason reported",
      TA.skip_reason(entry("x", held=True), FLAGGED) == "held")
check("quarantine reason reported",
      TA.skip_reason(entry("flagged-one"), FLAGGED) == "flag_quarantined")

# --- unverified outcomes ------------------------------------------------------
oci = entry("oci-story", unverified=True)
posts_with = [{"text": "OCI update https://www.thevideshi.com/articles/"
                       "oci-story — details",
               "permalink": "https://www.threads.net/t/abc"}]
posts_without = [{"text": "Some other post entirely",
                  "permalink": "https://www.threads.net/t/xyz"}]

check("unverified + article URL on profile -> live",
      TA.unverified_outcome(oci, posts_with) == "live")
check("unverified + slug in a permalink -> live",
      TA.unverified_outcome(
          oci, [{"text": "", "permalink":
                 "https://www.threads.net/@the.videshi/post/oci-story"}])
      == "live")
check("unverified + profile readable, post absent -> park",
      TA.unverified_outcome(oci, posts_without) == "park")
check("unverified + profile unreadable (None) -> park",
      TA.unverified_outcome(oci, None) == "park")
check("unverified + empty profile -> park",
      TA.unverified_outcome(oci, []) == "park")

# --- flush output parsing -----------------------------------------------------
eligible = [entry("clean-1"), entry("clean-2"), entry("clean-3")]
flush_out = (
    "Flushing 3 queued item(s) in created order.\n"
    "Publishing: [threads/article_post] Headline clean-1\n"
    "  ✓ [threads/article_post] Headline clean-1 -> 18134406793849200\n"
    "Publishing: [threads/article_post] Headline clean-2\n"
    "\nSTOPPED at: [threads/article_post] Headline clean-2\n"
)
posted, stopped = TA.parse_flush_output(flush_out, eligible)
check("flush success line parsed to slug + post id",
      posted == [("clean-1", "18134406793849200")])
check("flush stop line parsed to the halted slug", stopped == "clean-2")

posted, stopped = TA.parse_flush_output(
    "Already published per ledger — dropped: "
    "[threads/article_post] Headline clean-3\n", eligible)
check("already-published line counts as done",
      posted == [("clean-3", "already-published")] and stopped is None)

# --- continue-on-unverified: splitting a halted batch -------------------------
batch = [entry("first"), entry("stuck"), entry("later-1"),
         entry("later-2")]
park, rest = TA.after_stop(batch, {"first"}, "stuck")
check("halted entry is the one parked",
      park is not None and park["slug"] == "stuck")
check("entries after the halt stay eligible for a resumed flush",
      [e["slug"] for e in rest] == ["later-1", "later-2"])
park, rest = TA.after_stop(batch, {"first", "stuck"}, "later-2")
check("halt at a later entry parks it, earlier unattempted remain",
      park is not None and park["slug"] == "later-2"
      and [e["slug"] for e in rest] == ["later-1"])
park, rest = TA.after_stop(batch, set(), None)
check("unidentifiable stop parks nothing and resumes nothing",
      park is None and rest == [])
park, rest = TA.after_stop(batch, set(), "not-in-batch")
check("stop slug outside the batch is unidentifiable",
      park is None and rest == [])

# --- flush attempt capture ------------------------------------------------------
rec = TA.flush_attempt_record(1, "flush stdout", "flush stderr", batch)
check("flush attempt record keeps exit status and raw output",
      rec["action"] == "flush_run" and rec["returncode"] == 1
      and rec["stdout"] == "flush stdout"
      and rec["stderr"] == "flush stderr"
      and rec["batch_slugs"] == ["first", "stuck", "later-1",
                                 "later-2"])
check("error excerpt keeps the tail where the error lives",
      TA.error_excerpt("x" * 3000 + "REAL ERROR", "", limit=100)
      .endswith("REAL ERROR"))
check("short output is excerpted whole",
      TA.error_excerpt("out", "err") == "outerr")

# --- run summary ------------------------------------------------------------------
summary = TA.build_summary(
    [("first", "1812")],
    [entry("stuck")],
    [(entry("held-one", held=True), "held"),
     (entry("flagged-one"), "flag_quarantined")],
    [entry("skip-me")],
    [entry("unver-one")])
check("summary separates posted / parked / skipped / dropped / done",
      summary["posted"] == ["first"]
      and summary["parked_unverified"] == ["stuck"]
      and summary["skipped"] == [
          {"slug": "held-one", "reason": "held"},
          {"slug": "flagged-one", "reason": "flag_quarantined"}]
      and summary["dropped_skip_list"] == ["skip-me"]
      and summary["verified_done"] == ["unver-one"])

# --- flush recap duplication: each post recorded once -----------------------
# The flush prints every success line twice (inline as it publishes,
# then again in its end-of-run recap). parse_flush_output must record
# each post once, or the run's POSTED lines double (2026-12-27).
dup_out = (
    "Flushing 2 queued item(s) in created order.\n"
    "Publishing: [threads/article_post] Headline clean-1\n"
    "  ✓ [threads/article_post] Headline clean-1 -> 18134406793849201\n"
    "Publishing: [threads/article_post] Headline clean-2\n"
    "  ✓ [threads/article_post] Headline clean-2 -> 18134406793849202\n"
    "\nFlush complete: 2 published, queue empty.\n"
    "  ✓ [threads/article_post] Headline clean-1 -> 18134406793849201\n"
    "  ✓ [threads/article_post] Headline clean-2 -> 18134406793849202\n"
)
posted, stopped = TA.parse_flush_output(dup_out, eligible)
check("flush recap lines do not double-count posts",
      posted == [("clean-1", "18134406793849201"),
                 ("clean-2", "18134406793849202")] and stopped is None)

print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
