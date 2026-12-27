#!/usr/bin/env python3
"""Tests for the x-autopost link-post throttle (x_link_budget.py).

Kiran 2026-12-27: through 2026-12-31, at most ONE link-carrying X post
($0.20) per calendar day (America/New_York) — the first run's top pick;
later runs post everything plain. The throttle must lift automatically
on 2027-01-01 with no code change.

Run: python3 -u test_x_link_budget.py
"""
import json
import os
import sys
import tempfile
from datetime import date, datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import x_link_budget as lb

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


NY = ZoneInfo("America/New_York")
DEC27 = date(2026, 12, 27)
DEC31 = date(2026, 12, 31)
JAN1 = date(2027, 1, 1)

print("── throttle window (date gate) ──")
check("THROTTLE_UNTIL is 2026-12-31", lb.THROTTLE_UNTIL == DEC31)
check("active on Dec 27", lb.throttle_active(DEC27))
check("active on Dec 31 (last day)", lb.throttle_active(DEC31))
check("lifted on Jan 1 2027", not lb.throttle_active(JAN1))
check("lifted mid-January", not lb.throttle_active(date(2027, 1, 15)))

print("── today_ny uses America/New_York ──")
# 2026-12-27T04:30Z is still Dec 26 in New York (EST, UTC-5).
check("04:30Z Dec 27 is Dec 26 in NY",
      lb.today_ny(datetime(2026, 12, 27, 4, 30, tzinfo=ZoneInfo("UTC"))) == date(2026, 12, 26))
check("05:30Z Dec 27 is Dec 27 in NY",
      lb.today_ny(datetime(2026, 12, 27, 5, 30, tzinfo=ZoneInfo("UTC"))) == DEC27)

with tempfile.TemporaryDirectory() as td:
    state = os.path.join(td, ".state", "x-link-budget.json")

    print("── during throttle: 1 link per day ──")
    check("fresh state allows the day's link", lb.link_allowed(state, DEC27))
    check("fresh state counts 0", lb.link_posts_today(state, DEC27) == 0)
    n = lb.record_link_post(state, DEC27)
    check("record returns 1", n == 1, f"n={n}")
    check("state file written date-keyed",
          json.load(open(state)) == {"date": "2026-12-27", "link_posts": 1})
    check("second link same day is blocked", not lb.link_allowed(state, DEC27))
    lb.record_link_post(state, DEC27)
    check("extra records keep it blocked", not lb.link_allowed(state, DEC27))

    print("── self-reset next day ──")
    check("Dec 28 starts fresh (count 0)", lb.link_posts_today(state, date(2026, 12, 28)) == 0)
    check("Dec 28 link allowed", lb.link_allowed(state, date(2026, 12, 28)))
    check("Dec 31 still throttled after a same-day record",
          lb.record_link_post(state, DEC31) == 1 and not lb.link_allowed(state, DEC31))

    print("── after the lift: budget is inert ──")
    check("Jan 1 link allowed despite Dec 31 usage", lb.link_allowed(state, JAN1))
    before = lb.link_posts_today(state, JAN1)
    lb.record_link_post(state, JAN1)
    check("Jan 1 record is a no-op (still allowed, count unchanged)",
          lb.link_allowed(state, JAN1) and lb.link_posts_today(state, JAN1) == before)

    print("── corrupt state fails open to a fresh day, never crashes ──")
    with open(state, "w") as f:
        f.write("{not json")
    check("corrupt state counts 0", lb.link_posts_today(state, DEC27) == 0)
    check("corrupt state allows link during throttle", lb.link_allowed(state, DEC27))

print("── wiring in x-autopost.py ──")
src = open(os.path.join(HERE, "x-autopost.py"), encoding="utf-8").read()
check("x-autopost imports x_link_budget", "import x_link_budget" in src)
check("top-pick decision consults the budget",
      "with_link = (i == 0) and x_link_budget.link_allowed()" in src)
check("budget recorded only in the success path (after create_tweet)",
      src.index("x_link_budget.record_link_post()")
      > src.index("tweet_resp = client.create_tweet"))
check("budget guard untouched",
      "x_spend.over_budget()" in src)
check("quarantine gate untouched",
      "flag_quarantine.is_flagged" in src)

print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAILURES: {FAILURES}'}")
sys.exit(1 if FAILURES else 0)
