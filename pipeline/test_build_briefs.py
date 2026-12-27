#!/usr/bin/env python3
"""Tests for the Diaspora Briefs rail builder (2026-12-27).

Covers the pure core only — deadline card ordering + lead window,
covering-article linking, quarantine exclusion, deadline/article slug
dedupe, per-category cap, category priority order, price_compare and
checklist row extraction, hero image passthrough, brief trimming, and
the total cap. No network.

Run: python3 -u test_build_briefs.py
"""
import importlib.util
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BB = _load("build_briefs", "build_briefs.py")

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


TODAY = date(2026, 12, 27)

# ── deadline cards ──────────────────────────────────────────────────────────
ENTRIES = [
    {"id": "perm-comments", "name": "PERM comment deadline",
     "category": "immigration", "kind": "once", "date": "2027-01-19",
     "lead_days": 14, "match_keywords": ["eta-9089"],
     "notes": "Comments close soon. More detail follows here.",
     "primary_source": {"name": "Federal Register",
                        "url": "https://www.federalregister.gov/perm"}},
    {"id": "fresno-camp", "name": "Consular camp in Fresno",
     "category": "nri-world", "kind": "once", "date": "2027-01-10",
     "lead_days": 14, "match_keywords": ["fresno", "consular camp"],
     "notes": "Consular camp and open house in Fresno on Jan 10, 2027.",
     "primary_source": {"name": "CGI SF", "url": "https://www.cgisf.gov.in/"}},
    {"id": "oci-waiver", "name": "OCI passport-update late-fee waiver ends",
     "category": "immigration", "kind": "once", "date": "2026-12-31",
     "lead_days": 14, "match_keywords": ["late fee", "fee waiver"],
     "notes": "OCI cardholders could update details online without the "
              "US$25 late fee through Dec 31, 2026. The instance that "
              "exposed the missing watcher.",
     "primary_source": {"name": "OCI Services",
                        "url": "https://ociservices.gov.in/"}},
    {"id": "belated-itr", "name": "India belated ITR filing deadline",
     "category": "markets-finance", "kind": "annual", "month": 12,
     "day": 31, "lead_days": 14,
     "match_keywords": ["belated", "itr"],
     "notes": "Belated returns close Dec 31.",
     "primary_source": {"name": "Income Tax Dept",
                        "url": "https://www.incometax.gov.in/"}},
]
COVER_POOL = [
    {"slug": "india-belated-itr-deadline-december-31-2026",
     "headline": "India Belated ITR Filing Deadline Is December 31, 2026",
     "category": "markets-finance",
     "published_at": "2026-12-26T20:45:00Z"},
]
dcards = BB.build_deadline_cards(ENTRIES, TODAY, COVER_POOL)
check("deadline: out-of-lead entry excluded (23d > 14d)",
      [c["title"] for c in dcards if "PERM" in c["title"]], [])
check("deadline: ordered by days_left ascending",
      [c["days_left"] for c in dcards], [4, 4, 14])
itr_card = [c for c in dcards if "ITR" in c["title"]][0]
check("deadline: covered links to its article",
      itr_card["url"],
      "https://www.thevideshi.com/articles/"
      "india-belated-itr-deadline-december-31-2026")
check("deadline: covered kicker carries the article category",
      itr_card["kicker"], "DEADLINE · MARKETS-FINANCE")
oci_card = [c for c in dcards if "OCI" in c["title"]][0]
check("deadline: uncovered links to the primary source",
      oci_card["url"], "https://ociservices.gov.in/")
check("deadline: rows are Deadline + Days left",
      oci_card["rows"], [["Deadline", "Dec 31, 2026"], ["Days left", "4"]])
check("deadline: brief is the first sentence of notes",
      oci_card["brief"],
      "OCI cardholders could update details online without the "
      "US$25 late fee through Dec 31, 2026.")

# ── article cards ───────────────────────────────────────────────────────────
def art(slug, cat, when, **kw):
    base = {"slug": slug, "category": cat, "published_at": when,
            "headline": kw.get("headline", slug),
            "subheadline": kw.get("subheadline", ""),
            "key_takeaways": kw.get("key_takeaways", []),
            "data_cards": kw.get("data_cards"),
            "image_url": kw.get("image_url")}
    return base


ARTICLES = [
    art("sports-newer", "sports", "2026-12-27T09:00:00Z",
        key_takeaways=["Sports takeaway."]),
    art("immigration-older", "immigration", "2026-12-26T08:00:00Z",
        key_takeaways=["Immigration takeaway."]),
    art("immigration-2", "immigration", "2026-12-26T09:00:00Z"),
    art("immigration-3", "immigration", "2026-12-26T10:00:00Z"),
    art("flagged-one", "news", "2026-12-27T10:00:00Z"),
    art("india-belated-itr-deadline-december-31-2026", "markets-finance",
        "2026-12-26T20:45:00Z"),
]
acards = BB.build_article_cards(
    ARTICLES, flagged_slugs={"flagged-one"},
    used_slugs={"india-belated-itr-deadline-december-31-2026"})
slugs = [c["_slug"] for c in acards]
check("article: quarantined slug excluded", "flagged-one" in slugs, False)
check("article: deadline-linked slug deduped",
      "india-belated-itr-deadline-december-31-2026" in slugs, False)
check("article: per-category cap 2",
      len([s for s in slugs if s.startswith("immigration")]), 2)
check("article: category priority beats recency",
      slugs[0], "immigration-3")
check("article: within a category, newest first",
      slugs[:2], ["immigration-3", "immigration-2"])
check("article: brief prefers key_takeaways[0]",
      [c["brief"] for c in acards if c["_slug"] == "sports-newer"],
      ["Sports takeaway."])

# ── row extraction ──────────────────────────────────────────────────────────
pc = [{"type": "price_compare",
       "rows": [["Standard", "$1,050,000", "$1,250,000"],
                ["TEA", "$800,000", "$937,500"],
                ["Infra", "$800,000", "$937,500"],
                ["Extra", "x", "y"]]}]
check("rows: price_compare takes [first, last] x3",
      BB.extract_rows(pc),
      [["Standard", "$1,250,000"], ["TEA", "$937,500"],
       ["Infra", "$937,500"]])
cl = [{"type": "checklist",
       "items": [{"text": "Tracks", "note": "20"},
                 {"text": "No note here"},
                 {"text": "Eras", "note": "3"},
                 {"text": "Guests", "note": "1"},
                 {"text": "Overflow", "note": "9"}]}]
check("rows: checklist takes [text, note] x3, skips note-less",
      BB.extract_rows(cl),
      [["Tracks", "20"], ["Eras", "3"], ["Guests", "1"]])
check("rows: other card types yield []",
      BB.extract_rows([{"type": "key_dates", "dates": []}]), [])
check("rows: JSON-string data_cards parsed",
      BB.extract_rows('[{"type": "checklist", "items": '
                      '[{"text": "A", "note": "1"}]}]'), [["A", "1"]])

# ── hero image ──────────────────────────────────────────────────────────────
check("image: article hero kept (own host)",
      BB.hero_image("https://lbo.supabase.co/storage/x.jpg"),
      "https://lbo.supabase.co/storage/x.jpg")
check("image: article hero kept (third-party host)",
      BB.hero_image("https://img.etimg.com/thumb/x.jpg"),
      "https://img.etimg.com/thumb/x.jpg")
check("image: non-https dropped",
      BB.hero_image("http://img.etimg.com/thumb/x.jpg"), None)
check("image: missing url dropped", BB.hero_image(None), None)

# ── assembly cap ────────────────────────────────────────────────────────────
many_articles = BB.build_article_cards(
    [art(f"a-{i}", "news", f"2026-12-27T0{i}:00:00Z") for i in range(9)],
    flagged_slugs=set(), used_slugs=set())
# cap 2/category limits the fixture pool; pad with raw cards instead
many_articles = many_articles + [
    {"kind": "article", "kicker": "NEWS", "title": f"pad {i}", "brief": "",
     "rows": [], "url": "https://www.thevideshi.com/articles/x",
     "days_left": None, "category": "news", "image_url": None,
     "_slug": f"pad-{i}"} for i in range(9)]
final = BB.assemble(dcards, many_articles)
check("assemble: total cap 10", len(final), 10)
check("assemble: deadlines lead the rail",
      [c["kind"] for c in final[:3]], ["deadline"] * 3)
check("assemble: internal keys stripped",
      any(k.startswith("_") for c in final for k in c), False)

total = 24
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
