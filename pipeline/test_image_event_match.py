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

# ══ Phase 1.5 fixes ══

# ── Fix 1: typed person checks ──
check("Prince Charles resolves as a verified person (registry: "
      "Charles III)", iem._entity_type_for_name("Prince Charles"),
      "person")
check("European Union is NOT typed as a person",
      iem._entity_type_for_name("European Union") == "person", False)
check("White House is NOT typed as a person",
      iem._entity_type_for_name("White House") == "person", False)
check("Federal Reserve is NOT typed as a person",
      iem._entity_type_for_name("Federal Reserve") == "person",
      False)
for _np in ("European Union", "White House", "Federal Reserve"):
    r = iem.classify_candidate(
        er, {"img_url": "https://x.example/np.jpg",
             "source_name": "commons_search",
             "title": _np + " official building",
             "width": 2000, "height": 1200}, MATCH_ARTICLE)
    check(f"'{_np}' in candidate text makes no person conflict",
          [c for c in r["conflicts"] if "person" in c], [])

# Stubbed live typing (registry-first; the stub replaces ONLY the
# live Wikidata step for names the registry does not know).
iem._ENTITY_TYPE_RESOLVER = lambda n: {
    "Antony Blinken": "person", "Worli Sea": None,
    "Birthday Parade": None, "Wiki Loves": None,
    "Adobe Inc": "company"}.get(n)
r = iem.classify_candidate(
    er, {"img_url": "https://x.example/blinken.jpg",
         "source_name": "commons_search",
         "title": "Antony Blinken farewell portrait",
         "width": 2000, "height": 1200}, MATCH_ARTICLE)
check("Wikidata-typed person (Blinken) still hard-conflicts",
      r["visual_class"], "unsuitable")
check("Blinken conflict names him",
      any("Antony Blinken" in c for c in r["conflicts"]), True)
for _np in ("Worli Sea", "Birthday Parade", "Wiki Loves"):
    r = iem.classify_candidate(
        er, {"img_url": "https://x.example/np2.jpg",
             "source_name": "commons_search",
             "title": _np + " Link at dusk" if _np == "Worli Sea"
             else _np + " celebration scene",
             "width": 2000, "height": 1200}, MATCH_ARTICLE)
    check(f"unresolved '{_np}' makes no person conflict",
          [c for c in r["conflicts"] if "person" in c], [])
    check(f"unresolved '{_np}' is an unverified mention in evidence",
          any("unverified" in e and _np in e
              for e in r["evidence"]), True)
iem._ENTITY_TYPE_RESOLVER = None
iem._clear_person_type_cache()

# ── Fix 2: successor/predecessor widening (the Chakravarthy case) ──
chakra = {
    "headline": ("Who Is Anil Chakravarthy? The Varanasi-Trained, "
                 "MIT-PhD Engineer Who Just Succeeded Shantanu "
                 "Narayen as Adobe's CEO"),
    "body": "Anil Chakravarthy was named chief executive on "
            "December 1, 2026.",
    "category": "technology",
    "published_at": "2026-12-20T09:00:00Z",
    "image_entities": ["Anil Chakravarthy", "Shantanu Narayen"],
}
er_c = iem.extract_event_record(chakra)
check("Chakravarthy headline: successor is an actor",
      any(a["name"] == "Anil Chakravarthy" for a in er_c["actors"]),
      True)
check("Chakravarthy headline: Narayen is a predecessor",
      any(p["name"] == "Shantanu Narayen"
          for p in er_c["predecessors"]), True)
check("predecessor from image_entities does NOT remain an actor",
      any(a["name"] == "Shantanu Narayen" for a in er_c["actors"]),
      False)
iem._ENTITY_TYPE_RESOLVER = lambda n: {"Adobe Inc": "company"}.get(n)
r = iem.classify_candidate(
    er_c, {"img_url": "https://upload.wikimedia.org/narayen.jpg",
           "source_name": "commons_search",
           "title": "Shantanu Narayen - the CEO of Adobe Inc.jpg",
           "width": 2000, "height": 1200}, chakra)
check("Narayen candidate hits the predecessor hard conflict",
      any("predecessor" in c for c in r["conflicts"]), True)
check("Narayen candidate is unsuitable", r["visual_class"],
      "unsuitable")
check("'Adobe Inc' (company-typed) makes no person conflict",
      any("Adobe Inc" in c and "person" in c
          for c in r["conflicts"]), False)
iem._ENTITY_TYPE_RESOLVER = None
iem._clear_person_type_cache()
# "takes over from" / "replaces" forms, mid-headline
for _h, _succ, _pred in (
        ("Board Names Meera Kapoor, Who Takes Over From Rajan Iyer "
         "Next Month", "Meera Kapoor", "Rajan Iyer"),
        ("Club Confirms Diego Santos Replaces Marco Ruiz as Coach",
         "Diego Santos", "Marco Ruiz")):
    _er = iem.extract_event_record(
        {"headline": _h, "body": "The change was announced on "
         "December 16, 2026.", "category": "news",
         "published_at": "2026-12-20T09:00:00Z"})
    check(f"widened successor form: {_succ} is the actor",
          any(a["name"] == _succ for a in _er["actors"]), True)
    check(f"widened successor form: {_pred} is the predecessor",
          any(p["name"] == _pred for p in _er["predecessors"]), True)

# ── Fix 3: surname-only actor resolution (Gill/Kohli) ──
gill = {
    "headline": ("Gill's 172 and Kohli's 107 Seal India's 2-1 ODI "
                 "Series Win Over Sri Lanka"),
    "body": "Shubman Gill scored 172 in Ahmedabad on "
            "December 19, 2026.",
    "category": "sports", "published_at": "2026-12-20T09:00:00Z",
    "image_entities": ["Sri Lanka"],
}
er_g = iem.extract_event_record(gill)
check("Gill surname resolves to Shubman Gill",
      any(a["name"] == "Shubman Gill" for a in er_g["actors"]), True)
check("Kohli surname resolves to Virat Kohli",
      any(a["name"] == "Virat Kohli" for a in er_g["actors"]), True)
r = iem.classify_candidate(
    er_g, {"img_url": "https://x.example/gill-hero.jpg",
           "source_name": "commons_search",
           "title": "Shubman Gill batting vs Sri Lanka ODI "
                    "Ahmedabad",
           "capture_date": "2026-12-19",
           "width": 2400, "height": 1350}, gill)
check("real Gill hero produces NO person conflict",
      [c for c in r["conflicts"] if "person" in c], [])
check("real Gill hero is not unsuitable", r["visual_class"],
      "exact_event")
check("ambiguous surname Sharma never resolves",
      iem._resolve_surname("Sharma"), None)
amb = {"headline": "Sharma Stars in Domestic Final",
       "body": "The domestic final was played on December 16, "
               "2026.",
       "category": "sports", "published_at": "2026-12-20T09:00:00Z"}
er_amb = iem.extract_event_record(amb)
check("ambiguous Sharma headline adds no registry Sharma actor",
      any(a["name"] == "Rohit Sharma" for a in er_amb["actors"]),
      False)

# ── Fix 4: event-date window guard ──
tariff = {
    "headline": "Trade Panel Announces New Tariffs",
    "body": ("The panel announced the tariffs on December 16, "
             "2026 after a long hearing. The duties take effect "
             "on January 5, 2027, officials said."),
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
}
check("lead event date beats a later effective date",
      iem.extract_event_record(tariff)["event_date_start"],
      "2026-12-16")
future_only = {
    "headline": "Trade Panel Announces New Tariffs",
    "body": ("The duties take effect on January 5, 2027, "
             "officials said, with no other date given."),
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
}
er_f = iem.extract_event_record(future_only)
check("only a future effective date -> event date null",
      er_f["event_date_start"], None)
check("only a future effective date -> precision unknown",
      er_f["date_precision"], "unknown")
headline_future = {
    "headline": "Tariffs Take Effect January 5, 2027",
    "body": "Officials confirmed the plan this week.",
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
}
check("headline-stated future date is exempt from the guard",
      iem.extract_event_record(headline_future)["event_date_start"],
      "2027-01-05")
_filler = ("The committee discussed the proposal at length and "
           "heard from many witnesses about the wider effects on "
           "trade and jobs across the country. " * 8)
freq = {
    "headline": "Panel Holds Hearing",
    "body": (_filler + " The hearing was held on December 10, "
             "2026. A follow-up on December 10, 2026 was set. An "
             "older reference mentioned March 3, 2026."),
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
}
check("most frequent body date wins outside the lead",
      iem.extract_event_record(freq)["event_date_start"],
      "2026-12-10")

# ── Fix 5: flight-identifier guard ──
deep = {
    "headline": "Air India Adds Toronto Service",
    "body": (("Travellers welcomed the news and bookings opened "
              "quickly for the winter season ahead with strong "
              "demand expected. " * 6)
             + " Officials recalled AI171 and the victims in a "
               "memorial note."),
    "category": "travel", "published_at": "2026-12-20T09:00:00Z",
}
check("AI171 deep in body boilerplate yields NO flight id",
      iem.extract_event_record(deep)["identifiers"].get("flight"),
      None)
noctx = {
    "headline": "Memorial Held for Crash Victims",
    "body": ("Residents gathered to remember AI171 and those "
             "lost, in a quiet ceremony at the community hall on "
             "Sunday evening."),
    "category": "news", "published_at": "2026-12-20T09:00:00Z",
}
check("flight code without flight context yields NO flight id",
      iem.extract_event_record(noctx)["identifiers"].get("flight"),
      None)
withctx = {
    "headline": "Air India Announces New Flight AI-202 From Delhi "
                "to Toronto",
    "body": "The airline said bookings are open.",
    "category": "travel", "published_at": "2026-12-20T09:00:00Z",
}
check("hyphenated flight code with context extracts normalized",
      iem.extract_event_record(withctx)["identifiers"].get("flight"),
      "AI202")

# ── Fix 6: upload_date is not a capture date ──
up_only = {"img_url": "https://x.example/rohit.jpg",
           "source_name": "commons_search",
           "title": "Rohit Sharma batting",
           "upload_date": "2015-01-01",
           "width": 2000, "height": 1200}
check("candidate with only upload_date has no capture date",
      iem._candidate_date(up_only), None)
r = iem.classify_candidate(er, up_only, MATCH_ARTICLE)
check("upload-only candidate scores 0 date points",
      r["components"]["date"], 0)
check("upload-only candidate has no date conflict",
      any("outside the event window" in c for c in r["conflicts"]),
      False)

total = N[0]
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
