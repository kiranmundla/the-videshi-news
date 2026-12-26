#!/usr/bin/env python3
"""Tests for the story-chain follow-up register (2026-12-25).

Covers: film-template beat generation from a release date, policy
template anchors + fallbacks, due-beat surfacing, beat-done marking,
previous-stage resolution, registration idempotency, and update-line /
back-link idempotency. Pure functions only — no DB, temp register file.
"""
import os
import sys
from datetime import date, datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import story_followups as sf

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


# ── Film template beat generation (King: released Thu 2026-12-24) ──────────
beats = sf.build_beats("film", {"release_date": "2026-12-24"})
by_type = {b["type"]: b for b in beats}
check("film: beat order",
      [b["type"] for b in beats],
      ["advance_bookings", "review", "day1_boxoffice",
       "first_weekend_boxoffice", "post_release_developments",
       "milestone", "ott_release"])
check("film: advance due = release-3d", by_type["advance_bookings"]["due_date"],
      "2026-12-21")
check("film: review due = release day", by_type["review"]["due_date"],
      "2026-12-24")
check("film: day1 due = release+1d", by_type["day1_boxoffice"]["due_date"],
      "2026-12-25")
check("film: weekend due = release+4d",
      by_type["first_weekend_boxoffice"]["due_date"], "2026-12-28")
check("film: developments due = release+2d",
      by_type["post_release_developments"]["due_date"], "2026-12-26")
check("film: developments window is 10d",
      sf.BEAT_WINDOWS.get("post_release_developments"), 10)
check("film: milestone has no fixed due", by_type["milestone"]["due_date"],
      None)
check("film: ott has no fixed due", by_type["ott_release"]["due_date"], None)
check("film: all beats start open",
      {b["status"] for b in beats}, {"open"})

# ── Policy template (announced 2026-12-17, effective 2027-01-01) ───────────
pbeats = sf.build_beats("policy", {"announcement_date": "2026-12-17",
                                   "effective_date": "2027-01-01"})
pby = {b["type"]: b for b in pbeats}
check("policy: announcement due", pby["announcement"]["due_date"],
      "2026-12-17")
check("policy: primary doc due +2d", pby["primary_document"]["due_date"],
      "2026-12-19")
check("policy: adoption due +7d", pby["agency_adoption"]["due_date"],
      "2026-12-24")
check("policy: effective due = stated date",
      pby["effective_date"]["due_date"], "2027-01-01")
check("policy: deadline reminder = effective-7d",
      pby["deadline_reminder"]["due_date"], "2026-12-25")

# Policy fallbacks when no effective date is known yet.
pbeats2 = sf.build_beats("policy", {"announcement_date": "2026-12-17"})
pby2 = {b["type"]: b for b in pbeats2}
check("policy: effective fallback = announcement+30d",
      pby2["effective_date"]["due_date"], "2027-01-16")
check("policy: reminder fallback = announcement+23d",
      pby2["deadline_reminder"]["due_date"], "2027-01-09")

# ── Due surfacing + beat-done marking ───────────────────────────────────────
reg = {"version": 1, "entities": []}
entry = sf.register_chain(reg, "King", "entertainment", "film",
                          {"release_date": "2026-12-24"},
                          current_beat="advance_bookings",
                          current_slug="king-advance-bookings",
                          current_headline="King Advance Bookings")
dec26 = date(2026, 12, 26)
due = {(e["entity"], b["type"]) for e, b in sf.due_beats(reg, dec26)}
check("due on Dec 26: review + day1 + developments", due,
      {("King", "review"), ("King", "day1_boxoffice"),
       ("King", "post_release_developments")})
check("advance beat closed by registration",
      sf.find_entry(reg, "King")["beats"][0]["status"], "done")
check("weekend beat not due yet on Dec 26",
      sf.effective_status(by_type["first_weekend_boxoffice"], dec26)
      if False else sf.effective_status(
          [b for b in entry["beats"]
           if b["type"] == "first_weekend_boxoffice"][0], dec26),
      "open")
check("contingent beat never due",
      sf.effective_status([b for b in entry["beats"]
                           if b["type"] == "milestone"][0], dec26),
      "open")

prev = sf.previous_stage(entry, "review")
check("previous stage of review = advance piece",
      prev["published_slug"] if prev else None, "king-advance-bookings")

beat = sf.mark_beat_done(reg, "King", "review", "king-review",
                         "King Review")
check("mark-done returns the beat", beat["published_slug"], "king-review")
due_after = {(e["entity"], b["type"]) for e, b in sf.due_beats(reg, dec26)}
check("due after review closes: day1 + developments", due_after,
      {("King", "day1_boxoffice"), ("King", "post_release_developments")})
prev2 = sf.previous_stage(entry, "day1_boxoffice")
check("previous stage of day1 = review",
      prev2["published_slug"] if prev2 else None, "king-review")
check("mark-done on unknown entity returns None",
      sf.mark_beat_done(reg, "Nope", "review", "x"), None)

# ── Registration idempotency ────────────────────────────────────────────────
n_beats_before = len(entry["beats"])
sf.register_chain(reg, "king", "entertainment", "film",
                  {"release_date": "2026-12-24"})
check("re-register: still one entity", len(reg["entities"]), 1)
check("re-register: beats not duplicated",
      len(sf.find_entry(reg, "King")["beats"]), n_beats_before)
check("re-register: done beats stay done",
      [b for b in sf.find_entry(reg, "King")["beats"]
       if b["type"] == "review"][0]["status"], "done")

# ── Overdue computation ─────────────────────────────────────────────────────
ov = sf.overdue_beats(reg, now=datetime(2026, 12, 27, 12, 0,
                                          tzinfo=timezone.utc), hours=24)
check("overdue >24h on Dec 27: day1 + developments",
      [(r["entity"], r["beat"]) for r in ov],
      [("King", "day1_boxoffice"), ("King", "post_release_developments")])
check("overdue days value", ov[0]["days_overdue"], 2.5)

# ── Developments beat window: due through due+10d, then expired ───────────
reg2 = {"version": 1, "entities": []}
e2 = sf.register_chain(reg2, "Test Film", "entertainment", "film",
                       {"release_date": "2026-12-24"})
for bt in ("advance_bookings", "review", "day1_boxoffice",
           "first_weekend_boxoffice"):
    sf.mark_beat_done(reg2, "Test Film", bt, f"test-{bt}", "t")
dev_beat = [b for b in e2["beats"]
            if b["type"] == "post_release_developments"][0]
check("developments: due at window edge (due+10d)",
      sf.effective_status(dev_beat, date(2027, 1, 5)), "due")
check("developments: expired after window (due+11d)",
      sf.effective_status(dev_beat, date(2027, 1, 6)), "expired")
check("developments: not in due_beats after window",
      {(e["entity"], b["type"]) for e, b in sf.due_beats(reg2, date(2027, 1, 6))},
      set())
check("developments: not overdue after window",
      sf.overdue_beats(reg2, now=datetime(2027, 1, 20, tzinfo=timezone.utc),
                       hours=24),
      [])
check("developments: previous stage = weekend piece",
      sf.previous_stage(e2, "post_release_developments")["published_slug"],
      "test-first_weekend_boxoffice")

# ── Update line / back-link idempotency ─────────────────────────────────────
body = '<div class="key-takeaways"><ul><li>x</li></ul></div>\n<p>Body.</p>'
b1, changed1 = sf.apply_update_line(body, "king-review", "King Review",
                                    when=date(2026, 12, 26))
check("update line added once",
      (changed1, b1.count('data-followup-update="')), (True, 1))
check("update line is at the top", b1.startswith('<div class="followup-update"'),
      True)
check("update line carries the date", "Update Dec 26:" in b1, True)
check("update line links the new slug",
      'href="/articles/king-review"' in b1, True)
b2, changed2 = sf.apply_update_line(b1, "king-review", "King Review",
                                    when=date(2026, 12, 26))
check("update line idempotent on re-run", (changed2, b2 == b1), (False, True))

nb, c1 = sf.apply_backlink("<p>New piece.</p>", "king-advance-bookings",
                           "King Advance Bookings")
nb2, c2 = sf.apply_backlink(nb, "king-advance-bookings",
                            "King Advance Bookings")
check("back-link added once, idempotent",
      (c1, c2, nb2.count('data-followup-backlink="')), (True, False, 1))
check("back-link points at previous slug",
      'href="/articles/king-advance-bookings"' in nb, True)

# ── Article-JSON hook parsing ───────────────────────────────────────────────
check("parse followup_of (flat)",
      sf.parse_followup_of({"followup_of": "King",
                            "followup_beat": "review"}),
      ("King", "review"))
check("parse followup_of (object)",
      sf.parse_followup_of({"followup_of": {"entity": "King",
                                            "beat": "review"}}),
      ("King", "review"))
check("parse followup_of (absent)", sf.parse_followup_of({}), None)
check("parse followup_of (missing beat)",
      sf.parse_followup_of({"followup_of": "King"}), None)

total = 47
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
