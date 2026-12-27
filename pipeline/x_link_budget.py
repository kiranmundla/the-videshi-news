#!/usr/bin/env python3
"""Daily link-post budget for x-autopost.py — TEMPORARY THROTTLE.

Policy v3 normally gives each run's top pick the article link ($0.20);
with ~8 runs/day that is up to ~8 link posts/day. On 2026-12-27 Kiran
approved throttling link posts to ONE per calendar day through the end
of December (December spend was $20.05 of the $25 cap): the first run
of the day may give its top pick the link; every later run that day
posts everything plain ($0.015). Plain posting volume is unchanged.

The throttle is DATE-GATED: it is active only while today
(America/New_York) <= THROTTLE_UNTIL, i.e. through 2026-12-31. It
LIFTS AUTOMATICALLY on 2027-01-01 — no code change or manual removal
needed; from Jan 1 this module is inert and policy v3 applies as
before. (Leaving the module in place after the lift is harmless.)

Usage is tracked in pipeline/.state/x-link-budget.json, keyed by the
America/New_York calendar date, so it self-resets each day:
    {"date": "2026-12-27", "link_posts": 1}
Only SUCCESSFUL link-carrying posts are recorded (the caller records
after create_tweet succeeds), so a failed top pick does not burn the
day's one link.
"""

import json
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

# Last day (America/New_York) the 1-link-per-day throttle applies.
# The throttle lifts automatically the next day, 2027-01-01.
THROTTLE_UNTIL = date(2026, 12, 31)

NY_TZ = ZoneInfo("America/New_York")
DAILY_LINK_LIMIT = 1

_STATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    ".state", "x-link-budget.json")


def today_ny(now=None):
    """Current calendar date in America/New_York."""
    if now is None:
        now = datetime.now(NY_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=NY_TZ)
    return now.astimezone(NY_TZ).date()


def throttle_active(day=None):
    """True while the Dec-2026 throttle window is in effect."""
    if day is None:
        day = today_ny()
    return day <= THROTTLE_UNTIL


def _load_state(state_path):
    try:
        with open(state_path) as f:
            state = json.load(f)
        if isinstance(state, dict):
            return state
    except Exception:
        pass
    return {}


def link_posts_today(state_path=_STATE_PATH, day=None):
    """Link posts already recorded for `day` (0 if state is stale/absent)."""
    if day is None:
        day = today_ny()
    state = _load_state(state_path)
    if state.get("date") != day.isoformat():
        return 0  # state from another day — self-resetting
    try:
        return int(state.get("link_posts", 0))
    except (TypeError, ValueError):
        return 0


def link_allowed(state_path=_STATE_PATH, day=None):
    """May this run still give its top pick the article link?

    Always True once the throttle has lifted (2027-01-01+). During the
    throttle window, True only until DAILY_LINK_LIMIT link posts have
    been recorded for today.
    """
    if day is None:
        day = today_ny()
    if not throttle_active(day):
        return True
    return link_posts_today(state_path, day) < DAILY_LINK_LIMIT


def record_link_post(state_path=_STATE_PATH, day=None):
    """Record one successful link-carrying post for today.

    No-op once the throttle has lifted (nothing to budget against).
    Returns the new count for the day.
    """
    if day is None:
        day = today_ny()
    if not throttle_active(day):
        return link_posts_today(state_path, day)
    count = link_posts_today(state_path, day) + 1
    state = {"date": day.isoformat(), "link_posts": count}
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        tmp = state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, state_path)
    except Exception:
        pass  # a state-write failure must never break posting
    return count
