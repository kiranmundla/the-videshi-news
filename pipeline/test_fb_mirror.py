#!/usr/bin/env python3
"""Tests for the Facebook daily mirror selection logic (trial,
2026-12-26). Pure fixtures — no network, no posting.

Covers: the 48h freshness window (in/out/unparseable), the flag
quarantine skip, the article_post kind filter, category-priority
ordering, the 2/day total cap, the 1/category/day cap, the caps as
reduced by posts already made today, and text trimming that never
loses the headline or the "Read the full story:" link.

Run: python3 -u test_fb_mirror.py
"""
import importlib.util
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FM = _load("fb_mirror", "fb_mirror.py")

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


NOW = datetime(2026, 12, 26, 19, 0, tzinfo=timezone.utc)


def entry(slug, hours_ago, kind="article_post"):
    return {"slug": slug, "kind": kind,
            "created_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
            "text": f"Headline {slug}\n\nBody.\n\nRead the full story: "
                    f"https://www.thevideshi.com/articles/{slug}"}


# --- 48h window ------------------------------------------------------------
sel = FM.select_entries(
    [entry("fresh-1h", 1), entry("fresh-47h", 47), entry("stale-49h", 49),
     entry("stale-100h", 100)],
    {"fresh-1h": "news", "fresh-47h": "sports",
     "stale-49h": "news", "stale-100h": "news"},
    set(), NOW, [])
slugs = [e["slug"] for e in sel]
check("window keeps 1h-old entry", "fresh-1h" in slugs)
check("window keeps 47h-old entry", "fresh-47h" in slugs)
check("window drops 49h-old entry", "stale-49h" not in slugs)
check("window drops 100h-old entry", "stale-100h" not in slugs)

bad = entry("bad-ts", 1)
bad["created_at"] = "not-a-date"
sel = FM.select_entries([bad], {"bad-ts": "news"}, set(), NOW, [])
check("unparseable created_at is skipped", sel == [])

future = entry("future", -2)
sel = FM.select_entries([future], {"future": "news"}, set(), NOW, [])
check("future-dated entry is skipped", sel == [])

# --- quarantine + kind ------------------------------------------------------
sel = FM.select_entries(
    [entry("flagged-one", 1), entry("clean-one", 1),
     entry("reel-kind", 1, kind="reel")],
    {"flagged-one": "news", "clean-one": "sports", "reel-kind": "news"},
    {"flagged-one"}, NOW, [])
slugs = [e["slug"] for e in sel]
check("quarantined slug is skipped", "flagged-one" not in slugs)
check("clean slug survives quarantine filter", "clean-one" in slugs)
check("non-article_post kind is skipped", "reel-kind" not in slugs)

# --- ordering: category priority beats recency ------------------------------
sel = FM.select_entries(
    [entry("ent-newer", 1), entry("imm-older", 5)],
    {"ent-newer": "entertainment", "imm-older": "immigration"},
    set(), NOW, [])
check("immigration outranks newer entertainment",
      [e["slug"] for e in sel] == ["imm-older", "ent-newer"])

# --- caps -------------------------------------------------------------------
sel = FM.select_entries(
    [entry("imm-a", 1), entry("imm-b", 2), entry("imm-c", 3)],
    {"imm-a": "immigration", "imm-b": "immigration",
     "imm-c": "immigration"},
    set(), NOW, [])
check("1-per-category cap holds within a run", len(sel) == 1)

sel = FM.select_entries(
    [entry("a", 1), entry("b", 2), entry("c", 3), entry("d", 4)],
    {"a": "immigration", "b": "entertainment", "c": "sports",
     "d": "news"},
    set(), NOW, [])
check("2-per-day total cap holds", len(sel) == 2)

sel = FM.select_entries(
    [entry("a", 1), entry("b", 2)],
    {"a": "immigration", "b": "entertainment"},
    set(), NOW,
    [{"slug": "x", "category": "sports", "status": "posted"},
     {"slug": "y", "category": "news", "status": "posted"}])
check("cap already used up today -> nothing selected", sel == [])

sel = FM.select_entries(
    [entry("imm-new", 1), entry("ent-new", 1)],
    {"imm-new": "immigration", "ent-new": "entertainment"},
    set(), NOW,
    [{"slug": "x", "category": "immigration", "status": "posted"}])
check("today's immigration post blocks immigration, leaves 1 slot",
      [e["slug"] for e in sel] == ["ent-new"])

# --- unknown category sorts last, still eligible ----------------------------
sel = FM.select_entries(
    [entry("unknown-cat", 1), entry("known-cat", 3)],
    {"known-cat": "travel"},
    set(), NOW, [])
check("unknown category sorts after known priority categories",
      [e["slug"] for e in sel] == ["known-cat", "unknown-cat"])

# --- trim_text ---------------------------------------------------------------
long_body = "word " * 400
long_text = ("Big Headline Here\n\n" + long_body +
             "\n\nRead the full story: https://www.thevideshi.com/articles/x"
             "\n\n#TheVideshi #News")
out = FM.trim_text(long_text)
check("trimmed text fits the 1024 limit", len(out) <= 1024)
check("trim keeps the headline", out.startswith("Big Headline Here"))
check("trim keeps the full-story link",
      "Read the full story: https://www.thevideshi.com/articles/x" in out)

short = "Short headline\n\nSmall body.\n\nRead the full story: https://x"
check("short text passes through unchanged", FM.trim_text(short) == short)

# --- held entries (Kiran-held, e.g. rights-unverified image) ------------------
_held = entry("held-story", 3)
_held["held"] = True
sel = FM.select_entries(
    [_held, entry("free-story", 1)],
    {"held-story": "news", "free-story": "news"},
    set(), NOW, [])
check("held entry is never mirrored", [e["slug"] for e in sel] == ["free-story"])

print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
