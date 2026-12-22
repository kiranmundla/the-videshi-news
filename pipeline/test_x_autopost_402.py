#!/usr/bin/env python3
"""Tests for the x-autopost.py HTTP 402 fail-fast (Phase 2 hardening #3).

Before: when X credits were depleted, every post attempt failed 402 and
the script kept trying (30s waits between posts) until the 1500s cron
timeout killed it (EXIT 124); worker agents stopped it by hand.

After: the first 402-class error aborts the run cleanly — one
X_AUTOPOST_ABORT line, no tweeted_at stamps for unposted articles, exit
code 4 (x_errors.EXIT_CREDITS_DEPLETED). Non-402 errors keep the old
per-post behaviour.

x-autopost.py is a top-level script (loads env files + fetches at
import), so the error classification lives in the pure helper module
x_errors.py and is tested directly; the abort semantics are tested
against a harness that mirrors the post loop's structure, and the
wiring into x-autopost.py is asserted at source level.

Run: python3 -u test_x_autopost_402.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from x_errors import EXIT_CREDITS_DEPLETED, is_credits_depleted_error

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeHTTPError(Exception):
    """Mimics tweepy.errors.HTTPException: message + .response."""

    def __init__(self, msg, status_code=None):
        super().__init__(msg)
        self.response = FakeResponse(status_code) if status_code else None


print("── classifier: 402-class errors abort ──")
check("status_code 402 on response aborts",
      is_credits_depleted_error(FakeHTTPError("boom", 402)))
check("'402 Payment Required' message aborts",
      is_credits_depleted_error(
          FakeHTTPError("402 Payment Required: CreditsDepleted")))
check("'credits are depleted' message aborts",
      is_credits_depleted_error(FakeHTTPError("Your credits are depleted")))
check("exit code is the distinct 4", EXIT_CREDITS_DEPLETED == 4)

print("── classifier: other errors do NOT abort ──")
check("429 rate limit does not abort",
      not is_credits_depleted_error(FakeHTTPError("429 Too Many Requests", 429)))
check("network error does not abort",
      not is_credits_depleted_error(ConnectionError("Connection reset")))
check("403 content error does not abort",
      not is_credits_depleted_error(
          FakeHTTPError("403 Forbidden: duplicate content", 403)))
check("unrelated numeric code does not abort",
      not is_credits_depleted_error(FakeHTTPError("error 40204 in payload")))
check("None does not abort", not is_credits_depleted_error(None))


def run_loop(post_errors):
    """Mirror of the x-autopost post loop's control flow: post, stamp on
    success only; on exception, abort (exit 4) iff credits-depleted,
    else record failure and continue. Returns (exit_code, stamped)."""
    stamped = []
    for i, err in enumerate(post_errors):
        try:
            if err is not None:
                raise err
            stamped.append(i)  # the success path is the ONLY stamping path
        except Exception as e:
            if is_credits_depleted_error(e):
                return EXIT_CREDITS_DEPLETED, stamped
            continue
    return 0, stamped


print("── abort semantics ──")
code, stamped = run_loop([FakeHTTPError("402 Payment Required", 402), None, None])
check("402 on first post aborts with exit 4", code == 4, f"code={code}")
check("402 on first post stamps nothing", stamped == [], f"stamped={stamped}")

code, stamped = run_loop([None, FakeHTTPError("402 Payment Required", 402), None])
check("402 mid-run aborts with exit 4", code == 4, f"code={code}")
check("earlier successful post keeps its stamp", stamped == [0],
      f"stamped={stamped}")

code, stamped = run_loop([FakeHTTPError("429 Too Many Requests", 429), None])
check("non-402 error does not abort (run completes, exit 0)",
      code == 0, f"code={code}")
check("non-402 failure stamps nothing, later post still stamps",
      stamped == [1], f"stamped={stamped}")

print("── wiring in x-autopost.py ──")
src = open(os.path.join(HERE, "x-autopost.py"), encoding="utf-8").read()
check("x-autopost imports the classifier",
      "from x_errors import is_credits_depleted_error" in src)
check("x-autopost logs the abort line",
      "X_AUTOPOST_ABORT: credits depleted (402)" in src)
check("x-autopost exits with EXIT_CREDITS_DEPLETED on 402",
      "sys.exit(EXIT_CREDITS_DEPLETED)" in src)
check("abort check sits in the post loop's exception handler",
      src.index("is_credits_depleted_error(e)")
      > src.index("tweet_resp = client.create_tweet"))

print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAILURES: {FAILURES}'}")
sys.exit(1 if FAILURES else 0)
