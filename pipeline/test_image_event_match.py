#!/usr/bin/env python3
"""Tests for image_event_match.py (Phase 1 shadow matching).

Covers the brief §2 rules that failed in production: unknown facts
score 0, hard conflicts override any score, event date is never
the publication date, namesakes (US vs Indian Supreme Court), the
successor trap, generic stock is file_context (never exact_event),
and a correct-actor portrait with an unknown date stays a portrait.
Plain asserts in the style of test_event_categorize.py.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAILURES = []
N = [0]


def check(name, got, want):
    N[0] += 1
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


def load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(
        mod_name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


iem = load("image_event_match", "image_event_match.py")
uns = load("unsplash_source", "unsplash_source.py")

MATCH_ARTICLE = {
    "headline": "Rohit Sharma Hits Century as India Beat Sri Lanka",
    "body": ("Rohit Sharma scored a century against Sri Lanka on "
             "December 16, 2026 at Eden Gardens in Kolkata, as India "
             "won the ODI match by six wickets."),
    "category": "sports",
    "published_at": "2026-12-20T09:00:00Z",
    "image_entities": ["Rohit Sharma"],
}

# ── Event record: event date from body, NOT publication date ──
er = iem.extract_event_record(MATCH_ARTICLE)
check("event date is the Dec 16 match, not the Dec 20 publication",
      er["event_date_start"], "2026-12-16")
check("event date precision", er["date_precision"], "day")
check("match actor extracted", er["actors"][0]["name"], "Rohit Sharma")
check("match opponent identifier", er["identifiers"].get("match"),
      "vs Sri Lanka")

# ── Unknown fact = 0 points ──
plain = {"headline": "Local Bakery Opens New Outlet",
         "body": "A local bakery opened a new outlet this week.",
         "category": "food", "published_at": "2026-12-20T09:00:00Z"}
er_plain = iem.extract_event_record(plain)
check("no body date -> event date null", er_plain["event_date_start"], None)
check("no body date -> precision unknown", er_plain["date_precision"],
      "unknown")
r = iem.classify_candidate(er_plain,
                           {"img_url": "https://x.example/a.jpg",
                            "source_name": "other"}, plain)
check("unknown event date scores 0 date points",
      r["components"]["date"], 0)
check("unknown venue scores 0 venue points",
      r["components"]["venue"], 0)

# ── Hard conflict overrides a high score ──
high_but_wrong = {
    "img_url": "https://upload.wikimedia.org/kohli.jpg",
    "source_name": "commons_search",
    "title": ("Virat Kohli batting century vs Sri Lanka, "
              "December 16, 2026, Eden Gardens, Kolkata, ODI match "
              "innings"),
    "capture_date": "2026-12-16", "width": 2400, "height": 1350,
}
r = iem.classify_candidate(er, high_but_wrong, MATCH_ARTICLE)
check("wrong-person candidate is unsuitable despite keyword match",
      r["visual_class"], "unsuitable")
check("wrong-person conflict is listed",
      any("Virat Kohli" in c for c in r["conflicts"]), True)
check("wrong-person candidate still scored (score does not save it)",
      r["score"] > 30, True)

# ── The right photo of the same match is exact_event ──
right = dict(high_but_wrong)
right["title"] = ("Rohit Sharma batting century vs Sri Lanka, "
                  "December 16, 2026, Eden Gardens, Kolkata, ODI "
                  "match innings")
r = iem.classify_candidate(er, right, MATCH_ARTICLE)
check("correct match photo is exact_event", r["visual_class"],
      "exact_event")
check("correct match photo has no conflicts", r["conflicts"], [])
check("date component full marks on window match",
      r["components"]["date"], 15)

# ── Date separation: a Dec 18 photo of a DIFFERENT match ──
other_match = {
    "img_url": "https://upload.wikimedia.org/other.jpg",
    "source_name": "commons_search",
    "title": "Rohit Sharma vs Australia, December 18, 2026",
    "capture_date": "2026-12-18", "width": 2000, "height": 1200,
}
r = iem.classify_candidate(er, other_match, MATCH_ARTICLE)
check("different-date different-match photo is unsuitable",
      r["visual_class"], "unsuitable")
check("date-window conflict is listed",
      any("outside the event window" in c for c in r["conflicts"]),
      True)

# ── Namesake: US Supreme Court vs Indian Supreme Court ──
sc_article = {
    "headline": "Supreme Court of India Rules on Sambhal Case",
    "body": ("The Supreme Court of India ruled on the Sambhal case "
             "in New Delhi, India."),
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
    "image_entities": ["Supreme Court"],
}
er_sc = iem.extract_event_record(sc_article)
r = iem.classify_candidate(
    er_sc,
    {"img_url": "https://upload.wikimedia.org/USSupremeCourt.jpg",
     "source_name": "commons_search",
     "title": "U.S. Supreme Court Building, Washington",
     "width": 2000, "height": 1200}, sc_article)
check("US Supreme Court photo for an Indian SC event is unsuitable",
      r["visual_class"], "unsuitable")
check("namesake conflict is listed",
      any("namesake" in c for c in r["conflicts"]), True)

# ── Successor trap: photo of the predecessor conflicts ──
succ_article = {
    "headline": "Arjun Mehta Succeeded Priya Nair as CEO of TechCorp",
    "body": "Arjun Mehta took over as CEO of TechCorp this week.",
    "category": "technology",
    "published_at": "2026-12-20T09:00:00Z",
}
er_s = iem.extract_event_record(succ_article)
check("successor is the actor", er_s["actors"][0]["name"],
      "Arjun Mehta")
check("predecessor is recorded separately",
      er_s["predecessors"][0]["name"], "Priya Nair")
r = iem.classify_candidate(
    er_s,
    {"img_url": "https://x.example/nair.jpg",
     "source_name": "person_profile", "person_name": "Priya Nair",
     "title": "Priya Nair portrait", "width": 1200, "height": 1500},
    succ_article)
check("predecessor photo is unsuitable", r["visual_class"],
      "unsuitable")
check("predecessor conflict is listed",
      any("predecessor" in c for c in r["conflicts"]), True)

# ── Generic stock -> file_context, never exact_event ──
r = iem.classify_candidate(
    er_plain,
    {"img_url": "https://images.pexels.com/rain.jpg",
     "source_name": "pexels",
     "alt": "Monsoon rain over a city street",
     "width": 2000, "height": 1200}, plain)
check("generic stock is file_context", r["visual_class"],
      "file_context")

# ── Portrait of the correct actor, unknown date ──
sikka = {
    "headline": "Vishal Sikka Sees Enormous AI Opportunity",
    "body": ("Vishal Sikka spoke about the AI opportunity and said "
             "Indian universities worry him."),
    "category": "technology",
    "published_at": "2026-12-20T09:00:00Z",
    "image_entities": ["Vishal Sikka"],
}
er_v = iem.extract_event_record(sikka)
r = iem.classify_candidate(
    er_v,
    {"img_url": "https://x.example/sikka.jpg",
     "source_name": "person_profile", "person_name": "Vishal Sikka",
     "width": 1200, "height": 1500}, sikka)
check("correct-actor portrait is portrait class",
      r["visual_class"], "portrait")
check("portrait with unknown date scores 0 date points",
      r["components"]["date"], 0)
check("portrait with unknown date is NOT unsuitable",
      r["conflicts"], [])

# ── Unsplash hard gating (no network on refusal) ──
cand, reason = uns.fetch_unsplash_image("monsoon rain street",
                                        event_record=er_v)
check("unsplash refuses a named-person event", cand, None)
check("unsplash refusal gives a reason",
      bool(reason) and "named person" in reason, True)

# ── shadow_choice prefers exact_event over portrait ──
res_exact = iem.classify_candidate(er, right, MATCH_ARTICLE)
res_port = iem.classify_candidate(er_v, {
    "img_url": "https://x.example/sikka.jpg",
    "source_name": "person_profile", "person_name": "Vishal Sikka",
    "width": 1200, "height": 1500}, sikka)
pick = iem.shadow_choice([
    {"file_key": "sikka.jpg", "source_name": "person_profile",
     "result": res_port},
    {"file_key": "rohit.jpg", "source_name": "commons_search",
     "result": res_exact},
])
check("shadow_choice prefers exact_event over portrait", pick,
      "rohit.jpg")

total = N[0]
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
