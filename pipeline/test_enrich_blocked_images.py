#!/usr/bin/env python3
"""
test_enrich_blocked_images.py — regression test for the
2026-12-31 defect: enrich-articles.py's inline-image pass did
NOT respect image_backfill_blocked. It re-added inline images
to the LA28 Olympic cricket article
(india-usa-five-teams-direct-qualification-la28-olympic-cricket)
hours after the writer had intentionally nulled its hero and
set image_backfill_blocked=true. article_picture_pass.py
already skipped blocked articles (skip-blocked); the enricher
now does the same in every image-placing pass:

  * inline_candidates() excludes blocked articles entirely;
  * find_inline_images(image_backfill_blocked=True) is a hard
    stop that never consults the identity sourcer
    (defense in depth);
  * main() routes its inline candidate selection through
    inline_candidates and its hero passes through the
    image_backfill_blocked() guard.

Run: python3 test_enrich_blocked_images.py  (exit 0 = all pass)
"""
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
mod = SourceFileLoader(
    "enrich_articles",
    str(_HERE / "enrich-articles.py")).load_module()

FAILS = []


def check(name, cond, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def check_eq(name, got, want):
    check(name, got == want, f"got {got!r}, want {want!r}")


LONG_BODY = "<p>" + ("Olympic cricket qualification was "
                     "confirmed for Los Angeles. " * 60) + "</p>"

# The defect instance, shaped like the real article: hero
# intentionally nulled, flag set, body long enough to qualify.
LA28_BLOCKED = {
    "id": "00000000-0000-0000-0000-000000000028",
    "headline": "India, USA Among Five Teams With Direct "
                "Qualification for LA28 Olympic Cricket",
    "slug": "india-usa-five-teams-direct-qualification-"
            "la28-olympic-cricket",
    "category": "sports",
    "body": LONG_BODY,
    "image_url": None,
    "image_backfill_blocked": True,
}
UNBLOCKED_TWIN = {**LA28_BLOCKED, "id": "00000000-0000-0000-"
                    "0000-000000000029", "image_backfill_blocked": False}
SHORT_UNBLOCKED = {**UNBLOCKED_TWIN, "body": "<p>Too short.</p>"}

print("image_backfill_blocked() guard")
check("blocked article reads blocked",
      mod.image_backfill_blocked(LA28_BLOCKED) is True)
check("unblocked article reads unblocked",
      mod.image_backfill_blocked(UNBLOCKED_TWIN) is False)
check("missing flag reads unblocked (fail open on absence)",
      mod.image_backfill_blocked({"id": "x"}) is False)
check("None article reads unblocked",
      mod.image_backfill_blocked(None) is False)

print("inline_candidates() — the inline pass selection")
cands = mod.inline_candidates(
    [LA28_BLOCKED, UNBLOCKED_TWIN, SHORT_UNBLOCKED])
check_eq("blocked LA28 article is skipped by the inline pass",
         [c["slug"] for c in cands
          if c["image_backfill_blocked"]], [])
check("unblocked twin with a long body still qualifies",
      UNBLOCKED_TWIN in cands)
check("short unblocked article still fails the word floor",
      SHORT_UNBLOCKED not in cands)

print("find_inline_images() — hard stop, sourcer never consulted")
_orig_loader = mod._picture_pass_module


def _boom_loader():
    raise AssertionError(
        "picture pass consulted for a blocked article")


mod._picture_pass_module = _boom_loader
try:
    res = mod.find_inline_images(
        LA28_BLOCKED["headline"], LA28_BLOCKED["body"],
        category=LA28_BLOCKED["category"],
        article_id=LA28_BLOCKED["id"], slug=LA28_BLOCKED["slug"],
        image_backfill_blocked=True)
finally:
    mod._picture_pass_module = _orig_loader
check_eq("blocked article gets NO inline images", res, [])

print("main() wiring")
check("main routes inline selection through inline_candidates",
      "inline_candidates" in mod.main.__code__.co_names)
check("main consults the image_backfill_blocked guard",
      "image_backfill_blocked" in mod.main.__code__.co_names)

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {FAILS}")
    sys.exit(1)
print("ALL CHECKS PASSED")
