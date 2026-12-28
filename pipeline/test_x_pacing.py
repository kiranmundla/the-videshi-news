#!/usr/bin/env python3
"""Tests for the x-autopost run-budget pacing guard (x_pacing.py).

Before: the cron wrapper's `timeout 1500` killed long runs
MID-SLEEP — the 2026-12-07 run log ends "Waiting 30s..." -> EXIT
124 — truncating the inter-post sleep and stranding the rest of
the queue with no summary. After: the run keeps its own budget
(x_pacing.RUN_BUDGET_S, inside the wrapper's 1500s) and stops
cleanly BEFORE a sleep that would not fit, so every sleep that
starts runs its full 30s and unposted articles wait for the
next run.

x-autopost.py is a top-level script (loads env files + fetches at
import), so the decision lives in the pure helper x_pacing.py and
is tested directly; the wiring into x-autopost.py is asserted at
source level (same pattern as test_x_autopost_402.py).

Run: python3 -u test_x_pacing.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import x_pacing

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


print("── budget decision ──")
check("early in the run: keep posting",
      not x_pacing.should_stop_for_budget(0))
check("mid run with room for sleep + post: keep posting",
      not x_pacing.should_stop_for_budget(1200))
check("sleep + post exactly at budget: keep posting",
      not x_pacing.should_stop_for_budget(
          x_pacing.RUN_BUDGET_S - x_pacing.SLEEP_S
          - x_pacing.POST_ALLOWANCE_S))
check("one second past the fit point: stop before the sleep",
      x_pacing.should_stop_for_budget(
          x_pacing.RUN_BUDGET_S - x_pacing.SLEEP_S
          - x_pacing.POST_ALLOWANCE_S + 1))
check("at the wrapper's 1500s kill line: definitely stopped",
      x_pacing.should_stop_for_budget(1499))
check("run budget sits safely inside the wrapper timeout",
      x_pacing.RUN_BUDGET_S < 1500)

print("── wiring into x-autopost.py ──")
src = open(os.path.join(HERE, "x-autopost.py")).read()
check("x-autopost imports x_pacing", "import x_pacing" in src)
check("budget is consulted before the pacing sleep",
      src.index("should_stop_for_budget")
      < src.index('print("  Waiting 30s...")'))
check("the 30s pacing sleep itself is unchanged",
      "time.sleep(30)" in src)
check("run clock starts before the post loop",
      src.index("RUN_STARTED = time.monotonic()")
      < src.index("for i, article in enumerate(articles):"))

print()
if FAILURES:
    print(f"FAILURES: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
