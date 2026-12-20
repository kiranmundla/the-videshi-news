#!/usr/bin/env python3
"""image_event_match.py — Phase 1 of the image-pipeline rebuild
(Master Brief §2 steps 1, 5, 6): event-record extraction and
candidate classification/scoring, SHADOW ONLY.

Two public functions:

  extract_event_record(article) -> dict
      The confirmed facts of the depicted event, derived from the
      article's own text (headline + body/summary). The event date
      comes from the body text ONLY — published_at is never used
      as the event date (it only supplies the year for a body date
      stated without one). No body date -> event dates are None
      with date_precision "unknown".

  classify_candidate(event_record, candidate, article) -> dict
      {visual_class, score, components, conflicts, evidence}
      visual_class in exact_event / same_event_other_moment /
      portrait / file_context / original_graphic / official_embed /
      unsuitable. Rubric (max 100): event identity 35, participants
      20, date 15, venue 10, action 10, provenance 5, usable crop 5.
      Unknown facts score 0. Hard conflicts (different named person,
      date outside the event window, different specific venue/place,
      identifier mismatch, namesake/confusable entity) force
      unsuitable regardless of score.

Deterministic by default. An optional LLM enrichment pass runs ONLY
when env VIDESHII_EVENT_LLM=1 (gpt-4o-mini via curl, the pipeline's
usual OpenAI pattern); it may only FILL fields the deterministic
pass left empty, never override them.

Candidate-side facts come only from metadata the sourcer already
collects (title / caption / alt / description / attribution /
person_name / source_name / upload_date / capture_date / width /
height / filename). No network fetches happen in the scoring path.
"""

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

LLM_CALL_COUNT = 0  # incremented by the optional LLM pass (tests/reporting)

# ── text helpers ───────────────────────────────────────────────────

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3,
    "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_RE = re.compile(
    r"\b(" + _MONTH_RE + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:\s*,?\s*(\d{4}))?", re.IGNORECASE)
_DATE_RE2 = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + _MONTH_RE + r")\.?"
    r"(?:\s*,?\s*(\d{4}))?", re.IGNORECASE)
_RANGE_SEP = re.compile(r"\s*(?:-|–|—|to)\s*$")

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "at", "in", "on", "for",
    "to", "with", "by", "as", "is", "was", "are", "were", "has",
    "have", "will", "from", "after", "over", "into", "says", "said",
    "new", "first", "india", "indian",  # handled contextually below
}


def _norm(s):
    return re.sub(r"\s+", " ", str(s or "").lower()).strip()


def _tokens(text):
    return [t for t in re.findall(r"[a-z0-9]+", _norm(text))
            if len(t) >= 3 and t not in _STOPWORDS]


def _name_tokens(name):
    return set(re.findall(r"[a-z0-9]+", _norm(name)))


def _names_match(a, b):
    """Loose person-name agreement: token sets equal, or one is a
    subset of the other with no token left over beyond initials."""
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return small <= big and all(len(t) > 1 for t in (big - small))


def _article_text(article):
    parts = [article.get("headline") or ""]
    for k in ("body", "content", "body_text", "summary",
              "description", "dek"):
        v = article.get(k)
        if isinstance(v, str) and v:
            parts.append(v)
    return "\n".join(parts)


def _strip_html(text):
    return re.sub(r"<[^>]+>", " ", str(text or ""))


# ── date extraction ────────────────────────────────────────────────

def _find_dates(text, default_year=None):
    """All explicit calendar dates in text, as date objects, in
    order of appearance. A date stated without a year takes
    default_year (the publication year — context, NOT the event
    date itself); with no year available it is skipped rather
    than guessed."""
    found = []
    spans = []
    for m in _DATE_RE.finditer(text):
        mon, day, yr = m.group(1), int(m.group(2)), m.group(3)
        y = int(yr) if yr else default_year
        if y:
            try:
                found.append(date(y, _MONTHS[mon.lower()], day))
                spans.append((m.start(), m.end()))
            except ValueError:
                pass
    for m in _DATE_RE2.finditer(text):
        if any(s <= m.start() < e for s, e in spans):
            continue
        day, mon, yr = int(m.group(1)), m.group(2), m.group(3)
        y = int(yr) if yr else default_year
        if y:
            try:
                found.append(date(y, _MONTHS[mon.lower()], day))
                spans.append((m.start(), m.end()))
            except ValueError:
                pass
    # Range detection: "December 16-18" / "Dec 16 – Dec 18, 2026"
    rng = None
    m = re.search(r"\b(" + _MONTH_RE + r")\.?\s+(\d{1,2})\s*(?:-|–|—)\s*"
                  r"(\d{1,2})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{4}))?",
                  text, re.IGNORECASE)
    if m:
        y = int(m.group(4)) if m.group(4) else default_year
        if y:
            try:
                rng = (date(y, _MONTHS[m.group(1).lower()],
                            int(m.group(2))),
                       date(y, _MONTHS[m.group(1).lower()],
                            int(m.group(3))))
            except ValueError:
                rng = None
    return found, rng


def _pub_year(article):
    p = article.get("published_at") or article.get("published") or ""
    m = re.search(r"(20\d{2})", str(p))
    return int(m.group(1)) if m else None


# ── entity / registry helpers ──────────────────────────────────────

def _registry_entries_for(name):
    try:
        import entity_resolve
        return entity_resolve._candidates(name) or []
    except Exception:
        return []


# ── typed person resolution (Phase 1.5 fix 1) ─────────────────────
# A capitalized two-word sequence in candidate text is NOT a person
# by shape alone ('European Union', 'White House', 'Federal
# Reserve', 'Worli Sea', 'Adobe Inc', 'Birthday Parade',
# 'Wiki Loves' all fired the old heuristic). A name counts as a
# depicted/named PERSON only when it is VERIFIED as a person:
# registry entry of type "person", or a live Wikidata resolution
# (entity_resolve.resolve) of type "person" whose item actually
# bears the queried name. Any other type, an ambiguous registry
# hit, or no resolution at all => NOT a person for the hard
# person-conflict (the name may still be reported as an unverified
# mention in evidence).
#
# Cost guard: resolution is memoized per unique name for the whole
# run, and the live Wikidata path runs ONLY when the registry has
# no entry at all for the name (registry-first).
_PERSON_TYPE_CACHE = {}

# Test seam: when set to a callable(name) -> type|None, it replaces
# the LIVE Wikidata step only (registry lookup still runs first).
_ENTITY_TYPE_RESOLVER = None


def _entity_type_for_name(name, context_text=""):
    """The verified entity type for `name` ('person', 'company',
    'place', ...) or None when nothing resolves. Memoized."""
    key = _norm(name)
    if not key:
        return None
    if key in _PERSON_TYPE_CACHE:
        return _PERSON_TYPE_CACHE[key]
    result = _entity_type_uncached(name, context_text)
    _PERSON_TYPE_CACHE[key] = result
    return result


def _entity_type_uncached(name, context_text=""):
    entries = _registry_entries_for(name)
    if entries:
        types = {(e.get("type") or "other") for e in entries}
        if types == {"person"}:
            return "person"
        if "person" not in types:
            return sorted(types)[0] if len(types) == 1 else "other"
        return None  # mixed person/non-person namesakes: ambiguous
    # Registry has no entry at all — only now may live resolution run.
    if _ENTITY_TYPE_RESOLVER is not None:
        try:
            return _ENTITY_TYPE_RESOLVER(name) or None
        except Exception:
            return None
    try:
        import entity_resolve
        res = entity_resolve.resolve(name, context_text)
    except Exception:
        return None
    if not res:
        return None
    # The live winner must actually BEAR the queried name (the
    # names_agree standard) before its type says anything about
    # this name — sitelink primacy alone once resolved unrelated
    # names to namesakes.
    try:
        if not entity_resolve.names_agree(
                name, res.get("name"), res.get("aliases")):
            return None
    except Exception:
        pass
    return res.get("type") or None


def _is_verified_person(name, context_text=""):
    return _entity_type_for_name(name, context_text) == "person"


def _clear_person_type_cache():
    _PERSON_TYPE_CACHE.clear()


# ── surname-only resolution (Phase 1.5 fix 3) ─────────────────────
# Headlines routinely name sportspeople by surname alone, often
# possessive ("Gill's 172 and Kohli's 107 ..."). A surname token
# resolves to a registry PERSON only when it is UNAMBIGUOUS: exactly
# one registry person carries it as the last token of their name or
# as a surname alias. Ambiguous surnames (Sharma, Singh, ...) never
# resolve.
_SURNAME_MAP = None


def _surname_map():
    global _SURNAME_MAP
    if _SURNAME_MAP is not None:
        return _SURNAME_MAP
    m = {}
    try:
        import entity_resolve
        reg = entity_resolve.load_registry()
    except Exception:
        reg = {}
    for ent in reg.get("entities", []) or []:
        if (ent.get("type") or "") != "person":
            continue
        canon = (ent.get("name") or "").strip()
        if not canon:
            continue
        surnames = set()
        surnames.add(re.sub(r"[^\w'-]", "", canon.split()[-1]).lower())
        for a in ent.get("aliases") or []:
            a = str(a or "").strip()
            if a:
                surnames.add(
                    re.sub(r"[^\w'-]", "", a.split()[-1]).lower())
        for s in surnames:
            if s and len(s) >= 3 and s not in _STOPWORDS:
                m.setdefault(s, set()).add(canon)
    _SURNAME_MAP = m
    return m


def _resolve_surname(token):
    """Canonical registry-person name for a surname token, or None
    when the surname is unknown or shared by multiple persons."""
    hits = _surname_map().get(_norm(token)) or set()
    return next(iter(hits)) if len(hits) == 1 else None


def _aliases_and_confusables(name):
    aliases, confusables = [], []
    for ent in _registry_entries_for(name):
        for a in ent.get("aliases") or []:
            if a and a not in aliases:
                aliases.append(a)
        for c in ent.get("confusables") or []:
            nm = c.get("name") if isinstance(c, dict) else c
            if nm and nm not in confusables:
                confusables.append(nm)
    return aliases, confusables


# ── event-record extraction ────────────────────────────────────────

_EVENT_TYPE_RULES = [
    ("match", r"\b(vs\.?|versus|odi|t20|test match|century|wicket|"
              r"innings|beat|defeated|won by|match)\b"),
    ("appointment", r"\b(appointed|named|takes over|succeeds|"
                    r"succeeded|replaces|new (ceo|chair|chief)|"
                    r"appointed as)\b"),
    ("policy_event", r"\b(bill|act|proposes|proposed|senate|visa|"
                     r"legislation|rule|regulation|tariff)\b"),
    ("performance", r"\b(concert|festival|performed|performance|"
                    r"on stage|recital|show)\b"),
    ("announcement", r"\b(announced|announces|launched|unveiled|"
                     r"revealed|introduced)\b"),
    ("profile", r"\b(profile|interview|in conversation)\b"),
]

_VENUE_WORDS = (r"(?:Stadium|Arena|Ground|Colosseum|Hall|Auditorium|"
                r"Theatre|Theater|Pavilion|Centre|Center|Park|Dome|"
                r"Oval|Garden|Gardens|Maidan|Bhavan|Campus|University|"
                r"Institute|IIT|Airport)")
_CITY_HINTS = [
    "Mumbai", "Delhi", "New Delhi", "Bengaluru", "Bangalore",
    "Chennai", "Kolkata", "Hyderabad", "Pune", "Ahmedabad", "Jaipur",
    "Lucknow", "Chandigarh", "Agra", "London", "New York",
    "Washington", "San Francisco", "Los Angeles", "Chicago",
    "Houston", "Dallas", "Seattle", "Boston", "Dubai", "Singapore",
    "Sydney", "Melbourne", "Toronto", "Paris", "Berlin", "Tokyo",
]
_COUNTRY_HINTS = ["India", "United States", "USA", "America",
                  "Britain", "England", "Australia", "Canada",
                  "Pakistan", "Sri Lanka", "Bangladesh", "Nepal"]


def _extract_place(text):
    venue = None
    m = re.search(r"\b((?:[A-Z][\w.'-]+ )*[A-Z][\w.'-]* ?" + _VENUE_WORDS
                  + r")\b", text)
    if m:
        venue = m.group(1).strip()
    m2 = re.search(r"\bat (?:the )?([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){0,3} "
                   + _VENUE_WORDS + r")", text)
    if m2:
        venue = m2.group(1).strip()
    city = None
    for c in _CITY_HINTS:
        if re.search(r"\b" + re.escape(c) + r"\b", text):
            city = c
            break
    country = None
    for c in _COUNTRY_HINTS:
        if re.search(r"\b" + re.escape(c) + r"\b", text):
            country = c
            break
    parts = [p for p in (venue, city, country) if p]
    place = ", ".join(dict.fromkeys(parts)) if parts else None
    return venue, city, country, place


def _extract_identifiers(text, headline):
    ids = {"match": None, "bill": None, "flight": None, "film": None,
           "season": None, "award": None}
    m = re.search(r"\bvs\.?\s+([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){0,2})",
                  headline + " " + text[:400])
    if m:
        ids["match"] = "vs " + m.group(1).strip()
    else:
        m = re.search(r"\bagainst ([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){0,2})",
                      headline + " " + text[:400])
        if m:
            ids["match"] = "vs " + m.group(1).strip()
    m = re.search(r"\b([A-Z][A-Za-z' -]*?(?:Act|Bill))\b", headline)
    if m:
        ids["bill"] = m.group(1).strip()
    # Flight identifiers (Phase 1.5 fix 5): the old full-body regex
    # harvested spurious codes from deep boilerplate (an unrelated
    # 'AI171' crash reference became several articles' flight id).
    # Scope: headline + first ~400 chars of body ONLY, and a
    # flight-context word must appear within ~80 chars of the code.
    # The hyphenated form 'AI-202' normalizes to 'AI202'.
    _flight_scope = headline + " " + text[:400]
    _FLIGHT_CTX = (r"flight|airline|airport|aircraft|route|nonstop|"
                   r"departure|arrival")
    for fm in re.finditer(r"\b([A-Z]{2})-?(\d{3,4})\b", _flight_scope):
        lo = max(0, fm.start() - 80)
        hi = min(len(_flight_scope), fm.end() + 80)
        if re.search(_FLIGHT_CTX, _flight_scope[lo:hi], re.IGNORECASE):
            ids["flight"] = fm.group(1) + fm.group(2)
            break
    m = re.search(r"\b(IPL|ODI|T20|Test|World Cup|Championship|League)"
                  r"\s+(20\d{2})\b", text)
    if m:
        ids["season"] = f"{m.group(1)} {m.group(2)}"
    m = re.search(r"\b(20\d{2})\s+(season|edition)\b", text, re.IGNORECASE)
    if m and not ids["season"]:
        ids["season"] = m.group(0)
    m = re.search(r"\b([A-Z][A-Za-z' -]*?(?:Award|Prize|Honour|Honor))\b",
                  headline)
    if m:
        ids["award"] = m.group(1).strip()
    return {k: v for k, v in ids.items() if v}


def extract_event_record(article, use_llm=None):
    """Build the event record from an article dict. See module
    docstring for the date discipline. `use_llm` defaults to the
    VIDESHII_EVENT_LLM env flag."""
    if not isinstance(article, dict):
        article = {}
    headline = article.get("headline") or ""
    text = _strip_html(_article_text(article))
    category = article.get("category") or ""

    # ── actors ──
    actors, seen = [], set()

    def _add_actor(name, role=None):
        name = re.sub(r"['’]s$", "", str(name or "").strip()).strip()
        if not name or len(name) < 3 or name.lower() in seen:
            return
        seen.add(name.lower())
        actors.append({"name": name, "role": role})

    predecessors = []
    # Successor patterns FIRST (Phase 1.5 fix 2, widened): the verb
    # may sit anywhere in the headline, not just anchored at its
    # start — "Who Is Anil Chakravarthy? The Varanasi-Trained,
    # MIT-PhD Engineer Who Just Succeeded Shantanu Narayen as
    # Adobe's CEO" must engage exactly like "X Succeeded Y as CEO".
    # The actor is the successor; the predecessor's photo is a hard
    # conflict. Successor = the "Who Is <Name>?" subject when the
    # headline has one, else the name immediately governing the
    # verb, else headline_person_name (added below).
    _NAME = r"[A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,2}?"
    _VERB = (r"(?:succeeds|succeeded|succeds|will succeed|to succeed|"
             r"succeed|takes over from|takes over|replaces|replaced)")
    successor_role = None
    vm = re.search(
        r"\b" + _VERB + r"\s+(" + _NAME + r")"
        r"(?:\s+as\s+([A-Z][\w.'-][\w.' -]{1,29}?))?"
        r"(?:[,.]|$|\s+(?:at|of|in|next|this|last)\b)",
        headline, re.IGNORECASE)
    if vm:
        predecessor_name = vm.group(1).strip()
        if vm.group(2):
            successor_role = vm.group(2).strip()
        successor = None
        who = re.search(r"^Who\s+Is\s+([A-Z][\w.'-]+"
                        r"(?: [A-Z][\w.'-]+){0,3}?)\s*[\?\.,]",
                        headline)
        if who:
            successor = who.group(1).strip()
        else:
            prefix = headline[:vm.start()]
            mw = re.search(r"([A-Z][\w.'-]+ [A-Z][\w.'-]+)"
                           r",\s+Who\s+$", prefix) or re.search(
                               r"([A-Z][\w.'-]+),\s+Who\s+$", prefix)
            if mw:
                # "<Name>, Who takes over from ..." — the name
                # before the relative pronoun governs the verb.
                successor = mw.group(1).strip()
            else:
                # The name immediately governing the verb is the
                # trailing capitalized name in the prefix (last
                # two tokens; a leading verb/org token among them
                # is dropped). A prefix ending in a relative
                # pronoun/adverb ("... Who Just <verb>") has NO
                # adjacent governing name — leave it to
                # headline_person_name rather than guessing.
                _GOV_STOP = {"confirms", "names", "announces",
                             "says", "said", "reports", "appoints",
                             "appointed", "hires", "hired", "club",
                             "board", "team", "the", "who", "just",
                             "he", "she"}
                words = re.findall(r"[A-Z][\w.'-]*", prefix)
                if words and words[-1].lower() not in _GOV_STOP:
                    cand = words[-2:] if len(words) >= 2 else words
                    if cand[0].lower() in _GOV_STOP and len(cand) == 2:
                        cand = cand[1:]
                    if cand and cand[0].lower() not in _GOV_STOP:
                        successor = " ".join(cand)
        if successor:
            _add_actor(successor, successor_role)
        predecessors.append({"name": predecessor_name,
                             "role": successor_role})

    try:
        import image_sourcer
        hp = image_sourcer.headline_person_name(headline)
    except Exception:
        hp = None
    if hp:
        _add_actor(hp)

    raw_entities = article.get("image_entities") or article.get("entities") or []
    entity_names = []
    for e in raw_entities:
        if isinstance(e, str) and e.strip():
            entity_names.append(e.strip())
            _add_actor(e)
        elif isinstance(e, dict) and e.get("name"):
            entity_names.append(str(e["name"]))
            _add_actor(e["name"], e.get("role"))

    # ── surname-only headline subjects (fix 3) ──
    # Tokens already part of a known actor's name are that actor's
    # given name / surname, not a surname-only reference to someone
    # else ("Mehta" in "Arjun Mehta" must not resolve to a
    # different registry Mehta).
    _actor_tokens = set()
    for a in actors:
        _actor_tokens |= _name_tokens(a["name"])
    for p in predecessors:
        _actor_tokens |= _name_tokens(p["name"])
    for tm in re.finditer(r"([A-Z][a-z]+)(?:['’]s)?(?![a-z])", headline):
        tok = tm.group(1)
        if tok in _NAME_STOP or tok.lower() in _STOPWORDS \
                or tok.lower() in _actor_tokens:
            continue
        canon = _resolve_surname(tok)
        if canon:
            _add_actor(canon, "headline subject")

    # A surname-only actor (from image_entities or the headline)
    # that uniquely resolves to a registry person becomes that
    # person; duplicates created by the rename are dropped.
    for a in actors:
        if len(a["name"].split()) == 1:
            canon = _resolve_surname(a["name"])
            if canon:
                a["name"] = canon
    _deduped, _seen_names = [], set()
    for a in actors:
        if a["name"].lower() in _seen_names:
            continue
        _seen_names.add(a["name"].lower())
        _deduped.append(a)
    actors[:] = _deduped

    # ── predecessor move (fix 2, second half) ──
    # A predecessor listed in image_entities must never remain an
    # actor: Narayen's photo matching him as an "actor" is exactly
    # the Chakravarthy trap.
    if predecessors:
        kept = []
        for a in actors:
            if any(_names_match(a["name"], p["name"])
                   for p in predecessors):
                continue
            kept.append(a)
        actors[:] = kept

    # ── event type ──
    event_type = "general"
    low = (headline + " " + text[:600]).lower()
    for etype, pat in _EVENT_TYPE_RULES:
        if re.search(pat, low):
            event_type = etype
            break
    if category in ("sports",) and event_type == "general":
        event_type = "match"
    if category in ("entertainment",) and event_type == "general":
        event_type = "performance"

    # ── dates (Phase 1.5 fix 4): headline > body lead > most
    # frequent body date; never published_at itself. The old
    # first-date-anywhere rule took incidental dates (a future
    # tariff effective date became one article's "event date").
    # Guard: a body date more than 2 days AFTER published_at is
    # an effective/future date, not the event — rejected unless
    # the HEADLINE itself states it.
    body_text = _strip_html(" ".join(
        str(article.get(k) or "") for k in
        ("body", "content", "body_text", "summary", "description", "dek")))
    pub = None
    _pm = re.search(r"(20\d{2})-(\d{2})-(\d{2})",
                    str(article.get("published_at")
                        or article.get("published") or ""))
    if _pm:
        try:
            pub = date(int(_pm.group(1)), int(_pm.group(2)),
                       int(_pm.group(3)))
        except ValueError:
            pub = None

    def _future(d):
        return bool(pub and (d - pub).days > 2)

    def _pick(text, headline_stated=False):
        """(start, end, precision) from one text slice, or None."""
        ds, rg = _find_dates(text, default_year=_pub_year(article))
        if rg and (headline_stated or not _future(rg[0])):
            return rg[0], rg[1], "range"
        ok = [d for d in ds if headline_stated or not _future(d)]
        if ok:
            return ok[0], ok[0], "day"
        return None

    picked = _pick(headline, headline_stated=True)
    if picked is None:
        picked = _pick(body_text[:600])
    if picked is None:
        # Most frequently mentioned qualifying body date wins;
        # ties break by first appearance.
        all_dates, _r = _find_dates(body_text,
                                    default_year=_pub_year(article))
        counts, order = {}, []
        for d in all_dates:
            if _future(d):
                continue
            if d not in counts:
                order.append(d)
            counts[d] = counts.get(d, 0) + 1
        if order:
            best = max(order, key=lambda d: counts[d])
            picked = (best, best, "day")
    if picked is None and body_text:
        picked = _pick(body_text)  # range-only body, guarded
    if picked:
        d_start, d_end, precision = picked
    else:
        d_start = d_end = None
        precision = "unknown"

    venue, city, country, place = _extract_place(headline + " " + body_text[:2000])

    organizer = None
    om = re.search(r"\borganised by ([A-Z][\w&.'-]+(?: [A-Z][\w&.'-]+){0,3})|"
                   r"\borganized by ([A-Z][\w&.'-]+(?: [A-Z][\w&.'-]+){0,3})",
                   body_text)
    if om:
        organizer = (om.group(1) or om.group(2) or "").strip() or None

    aliases, confusables = [], []
    for a in actors:
        al, cf = _aliases_and_confusables(a["name"])
        for x in al:
            if x not in aliases:
                aliases.append(x)
        for x in cf:
            if x not in confusables:
                confusables.append(x)

    record = {
        "event_type": event_type,
        "actors": actors,
        "predecessors": predecessors,
        "organizer": organizer,
        "venue": venue,
        "place": place,
        "city": city,
        "country": country,
        "event_date_start": d_start.isoformat() if d_start else None,
        "event_date_end": d_end.isoformat() if d_end else None,
        "date_precision": precision,
        "aliases": aliases,
        "confusables": confusables,
        "identifiers": _extract_identifiers(body_text, headline),
        "category": category,
        "headline": headline,
    }

    if use_llm is None:
        use_llm = os.environ.get("VIDESHII_EVENT_LLM") == "1"
    if use_llm:
        try:
            _llm_enrich(record, headline, body_text)
        except Exception:
            pass
    return record


def _llm_enrich(record, headline, body_text):
    """Optional LLM pass (VIDESHII_EVENT_LLM=1): fill ONLY fields
    the deterministic pass left empty. gpt-4o-mini via curl, the
    pipeline's standard OpenAI pattern. Never overrides."""
    global LLM_CALL_COUNT
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        # same env-file pattern other pipeline scripts use
        envf = os.path.expanduser("~/workspace/.env.openai")
        if os.path.exists(envf):
            for line in open(envf):
                if line.startswith("OPENAI_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key or not body_text:
        return
    payload = {
        "model": "gpt-4o-mini", "temperature": 0,
        "messages": [
            {"role": "system", "content":
             "Extract event facts from a news article. Respond ONLY "
             "as JSON: {\"organizer\": str|null, \"venue\": str|null, "
             "\"city\": str|null, \"event_type\": str|null}. Use null "
             "when not stated. Never guess."},
            {"role": "user", "content":
             (headline + "\n\n" + body_text[:1500])},
        ],
    }
    r = subprocess.run(
        ["curl", "-sS", "--max-time", "20",
         "https://api.openai.com/v1/chat/completions",
         "-H", f"Authorization: Bearer {key}",
         "-H", "Content-Type: application/json",
         "-d", json.dumps(payload)],
        capture_output=True, text=True, timeout=30)
    LLM_CALL_COUNT += 1
    data = json.loads(r.stdout)
    content = data["choices"][0]["message"]["content"].strip()
    content = re.sub(r"^```(?:json)?|```$", "", content,
                     flags=re.MULTILINE).strip()
    extra = json.loads(content)
    if not record.get("organizer") and extra.get("organizer"):
        record["organizer"] = extra["organizer"]
    if not record.get("venue") and extra.get("venue"):
        record["venue"] = extra["venue"]
    if not record.get("city") and extra.get("city"):
        record["city"] = extra["city"]
    if record.get("event_type") == "general" and extra.get("event_type"):
        record["event_type"] = extra["event_type"]


# ── candidate-side facts ───────────────────────────────────────────

_GENERIC_TOKENS = {
    "stock", "generic", "illustration", "file", "photo", "image",
    "rain", "street", "city", "skyline", "building", "office",
    "people", "crowd", "traffic", "weather", "monsoon", "sunset",
    "landscape", "aerial", "view", "background",
}
_NAME_STOP = {
    "The", "New", "File", "Image", "Photo", "Press", "Getty",
    "Wikimedia", "Commons", "United", "National", "General",
    "December", "January", "February", "March", "April", "May",
    "June", "July", "August", "September", "October", "November",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "Supreme", "Court", "High", "India",
    "Indian", "America", "American", "States",
    "Gardens", "Garden", "Stadium", "Arena", "Hall", "Park",
    "Dome", "Oval", "Ground", "Theatre", "Theater", "Pavilion",
    "Centre", "Center", "Airport", "University", "Institute",
}


def _candidate_text(candidate, skip=()):
    parts = []
    for k in ("title", "caption", "alt", "alt_text", "description",
              "attribution", "person_name", "file_name", "filename"):
        if k in skip:
            continue
        v = candidate.get(k)
        if isinstance(v, str) and v:
            parts.append(v)
    url = candidate.get("img_url") or candidate.get("url") or ""
    if url:
        base = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        parts.append(re.sub(r"[_-]+", " ", base))
    return " ".join(parts)


def _candidate_date(candidate):
    # Capture date ONLY (Phase 1.5 fix 6): an upload/creation
    # timestamp is NOT a capture date — a file uploaded in 2026
    # may depict 2015. upload_date stays on the candidate dict
    # for callers; the classifier must not read it as capture.
    for k in ("capture_date", "date_taken", "taken_at"):
        v = candidate.get(k)
        if v is None:
            continue
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, date):
            return v
        s = str(v)
        m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", s)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)),
                            int(m.group(3)))
            except ValueError:
                continue
        dates, _ = _find_dates(s, default_year=None)
        if dates:
            return dates[0]
    return None


def _extract_person_names(text):
    """Capitalized two-word name-like sequences in candidate text."""
    out = []
    for m in re.finditer(r"\b([A-Z][a-z]+) ([A-Z][a-z]+)\b", text or ""):
        a, b = m.group(1), m.group(2)
        if a in _NAME_STOP or b in _NAME_STOP:
            continue
        nm = f"{a} {b}"
        if nm not in out:
            out.append(nm)
    return out


def _candidate_persons(candidate, cand_text, verified_forms=(),
                       context_text=""):
    """Depicted/named persons in a candidate, TYPED (fix 1).

    The explicit `person_name` field (person_profile route) is a
    person by construction. A name extracted from candidate text
    counts only when it is verified as a person: it matches an
    event actor / alias / predecessor (`verified_forms`), or it
    resolves via the registry / Wikidata to type "person".
    Everything else extracted is returned separately by
    _candidate_person_mentions as an unverified mention — it must
    never produce the hard person-conflict."""
    persons = []
    pn = candidate.get("person_name")
    if pn:
        persons.append(str(pn))
    for nm in _extract_person_names(cand_text):
        if nm in persons:
            continue
        if any(_names_match(nm, f) for f in verified_forms) \
                or _is_verified_person(nm, context_text):
            persons.append(nm)
    return persons


def _candidate_person_mentions(candidate, cand_text, persons):
    """Extracted name-like sequences that did NOT verify as
    persons — evidence only, never conflicts."""
    return [nm for nm in _extract_person_names(cand_text)
            if nm not in persons]


def _parse_event_date(s):
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


# ── classification + scoring ───────────────────────────────────────

_CLASS_ORDER = {"exact_event": 0, "same_event_other_moment": 1,
                "portrait": 2, "file_context": 3,
                "original_graphic": 4, "official_embed": 5,
                "unsuitable": 6}
_TRUSTED_SOURCES = {"official", "official_source", "brand_official",
                    "person_profile", "person_cache", "wikimedia",
                    "wikipedia", "commons_search", "unsplash",
                    "pexels"}


def classify_candidate(event_record, candidate, article=None):
    """Score one candidate against the event record. See the
    module docstring for the rubric and hard-conflict rules."""
    er = event_record or {}
    cand = candidate or {}
    article = article or {}
    cand_text = _candidate_text(cand)
    cand_low = _norm(cand_text)
    source_name = cand.get("source_name") or cand.get("source") or ""
    conflicts, evidence = [], []
    components = {"event_identity": 0, "participants": 0, "date": 0,
                  "venue": 0, "action": 0, "provenance": 0,
                  "usable_crop": 0}

    actors = er.get("actors") or []
    actor_names = [a.get("name") for a in actors if a.get("name")]
    alias_set = list(er.get("aliases") or [])
    all_actor_forms = actor_names + alias_set
    predecessors = [p.get("name") for p in (er.get("predecessors") or [])
                    if p.get("name")]

    # ── candidate-side facts ──
    # Person extraction must NOT read the attribution field: it
    # carries the photographer's credit ("Photo: X via Wikimedia
    # Commons"), and a credit is provenance, not depiction — the
    # backtest corpus proved it blocks correct photos (and the
    # Diwan-i-Khas file) on the photographer's name alone.
    _cand_text_noattr = _candidate_text(cand, skip=("attribution",))
    cand_persons = _candidate_persons(
        cand, _cand_text_noattr,
        verified_forms=all_actor_forms + predecessors,
        context_text=(er.get("headline") or "") + " " + cand_text)
    _unverified = _candidate_person_mentions(
        cand, _cand_text_noattr, cand_persons)
    if _unverified:
        evidence.append(
            f"unverified name-like mentions (not verified persons, "
            f"no person conflict): {_unverified[:4]}")
    cand_date = _candidate_date(cand)
    ev_start = _parse_event_date(er.get("event_date_start"))
    ev_end = _parse_event_date(er.get("event_date_end")) or ev_start

    def actor_in(text_low, name):
        return _norm(name) in text_low

    matched_actors = [n for n in actor_names
                      if actor_in(cand_low, n)]
    matched_aliases = [n for n in alias_set
                       if actor_in(cand_low, n)]
    actor_matched = bool(matched_actors or matched_aliases)

    # ── HARD CONFLICT (a): different named person ──
    _id_vals = [str(v) for v in (er.get("identifiers") or {}).values() if v]
    _nonpersons = {_norm(v) for v in _id_vals}
    _nonpersons |= {_norm(c) for c in _COUNTRY_HINTS + _CITY_HINTS}
    foreign_persons = []
    for p in cand_persons:
        if any(_names_match(p, n) for n in all_actor_forms):
            continue
        if _norm(p) in _nonpersons or any(
                _norm(p) in np_ or np_ in _norm(p) for np_ in _nonpersons if np_):
            continue  # opponent / place / country named in the text
        if any(_names_match(p, n) for n in predecessors):
            conflicts.append(
                f"depicted person '{p}' is the predecessor, not the "
                f"event actor ({', '.join(actor_names) or 'unknown'})")
            continue
        # A person named in candidate text who is none of the actors
        foreign_persons.append(p)
    if foreign_persons and actor_names:
        conflicts.append(
            f"depicted/named person '{foreign_persons[0]}' is not an "
            f"event actor ({', '.join(actor_names)})")

    # ── HARD CONFLICT (b): date outside the event window ──
    date_known = bool(ev_start and cand_date)
    date_match = False
    if date_known:
        if ev_start <= cand_date <= ev_end:
            date_match = True
        else:
            conflicts.append(
                f"candidate date {cand_date.isoformat()} is outside "
                f"the event window "
                f"{ev_start.isoformat()}..{ev_end.isoformat()}")

    # ── HARD CONFLICT (c): different specific venue/place ──
    ev_city, ev_venue = er.get("city"), er.get("venue")
    cand_cities = [c for c in _CITY_HINTS
                   if re.search(r"\b" + re.escape(c) + r"\b", cand_text)]
    venue_match = False
    if ev_venue and _norm(ev_venue) in cand_low:
        venue_match = True
    if ev_city and ev_city in cand_cities:
        venue_match = True
    if ev_city and cand_cities and ev_city not in cand_cities:
        conflicts.append(
            f"candidate place '{cand_cities[0]}' differs from event "
            f"place '{ev_city}'")
    if ev_venue:
        vm = re.search(r"\b((?:[A-Z][\w.'-]+ )*[A-Z][\w.'-]* ?"
                       + _VENUE_WORDS + r")\b", cand_text)
        if vm and _norm(vm.group(1)) != _norm(ev_venue) \
                and _norm(ev_venue) not in cand_low:
            conflicts.append(
                f"candidate venue '{vm.group(1)}' differs from event "
                f"venue '{ev_venue}'")

    # ── HARD CONFLICT (d): identifier mismatch ──
    ids = er.get("identifiers") or {}
    ev_opp = None
    if ids.get("match"):
        ev_opp = ids["match"].replace("vs ", "").strip()
    cand_opp = None
    om = re.search(r"\bvs\.?\s+([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){0,2})",
                   cand_text)
    if om:
        cand_opp = om.group(1).strip()
    if ev_opp and cand_opp and _norm(ev_opp) != _norm(cand_opp) \
            and not _names_match(ev_opp, cand_opp):
        conflicts.append(
            f"opponent mismatch: candidate 'vs {cand_opp}' vs event "
            f"'vs {ev_opp}'")
    if ids.get("season"):
        sm = re.search(r"\b(IPL|ODI|T20|Test|World Cup|Championship|"
                       r"League)\s+(20\d{2})\b", cand_text)
        if sm and _norm(f"{sm.group(1)} {sm.group(2)}") != _norm(ids["season"]):
            conflicts.append(
                f"season mismatch: candidate '{sm.group(0)}' vs event "
                f"'{ids['season']}'")

    # ── HARD CONFLICT (e): namesake / confusable entity ──
    # US Supreme Court vs Indian Supreme Court is the canonical
    # case: the bare alias "Supreme Court" matches both registry
    # entries, and the US entry's confusable note names exactly
    # this trap.
    headline_ctx = _norm((article.get("headline") or "")
                         + " " + (er.get("headline") or ""))
    ev_is_indian_sc = (
        ("supreme court" in headline_ctx)
        and ("india" in headline_ctx or "indian" in headline_ctx
             or (er.get("country") == "India")))
    if ev_is_indian_sc and re.search(
            r"\b(u\.?s\.?|united states|scotus)\b[^.]{0,40}"
            r"supreme court|supreme court[^.]{0,40}"
            r"\b(washington|united states|america)\b", cand_low):
        conflicts.append(
            "namesake conflict: candidate depicts the US Supreme "
            "Court; the event is the Supreme Court of India")
    for cf in er.get("confusables") or []:
        cf_low = _norm(cf)
        if len(cf_low) > 8 and cf_low in cand_low and cf_low not in \
                [_norm(a) for a in all_actor_forms]:
            conflicts.append(
                f"candidate matches confusable entity '{cf}'")

    # ── SCORING (unknown facts = 0) ──
    # event identity (35): identifiers + headline keyword overlap
    id_points = 0
    if ids.get("match") and ev_opp and _norm(ev_opp) in cand_low:
        id_points += 15
        evidence.append(f"event_identity: opponent '{ev_opp}' in "
                        f"candidate text")
    if ids.get("season") and _norm(ids["season"]) in cand_low:
        id_points += 10
        evidence.append(f"event_identity: season '{ids['season']}' "
                        f"in candidate text")
    if ids.get("bill") and _norm(ids["bill"]) in cand_low:
        id_points += 15
        evidence.append(f"event_identity: bill '{ids['bill']}' in "
                        f"candidate text")
    headline_toks = set(_tokens(er.get("headline")
                                or article.get("headline") or ""))
    cand_toks = set(_tokens(cand_text))
    overlap = headline_toks & cand_toks
    if headline_toks:
        frac = len(overlap) / max(len(headline_toks), 1)
        id_points += round(20 * min(frac * 2, 1.0))
        evidence.append(
            f"event_identity: headline keyword overlap "
            f"{sorted(overlap)[:6]} ({frac:.0%} of headline tokens)")
    else:
        evidence.append("event_identity: no headline to compare (0)")
    components["event_identity"] = min(35, id_points)

    # participants (20)
    if actor_names:
        if actor_matched:
            hit = matched_actors or matched_aliases
            components["participants"] = round(
                20 * (len(set(matched_actors)) / len(actor_names))
                ) if matched_actors else 14
            evidence.append(f"participants: actor(s) {hit} named in "
                            f"candidate text")
        else:
            evidence.append(
                f"participants: no actor {actor_names} named in "
                f"candidate text (0)")
    else:
        evidence.append("participants: event has no named actors (0)")

    # date (15)
    if date_match:
        components["date"] = 15
        evidence.append(f"date: candidate date {cand_date} within "
                        f"event window {ev_start}..{ev_end}")
    elif not ev_start:
        evidence.append("date: event date unknown (0)")
    elif not cand_date:
        evidence.append("date: candidate date unknown (0)")
    else:
        evidence.append(f"date: candidate date {cand_date} outside "
                        f"event window (0, conflict)")

    # venue (10)
    if venue_match:
        components["venue"] = 10
        evidence.append(f"venue: event venue/place "
                        f"'{ev_venue or ev_city}' in candidate text")
    elif not (ev_venue or ev_city):
        evidence.append("venue: event venue unknown (0)")
    elif not cand_cities and _VENUE_WORDS and not re.search(
            _VENUE_WORDS, cand_text):
        evidence.append("venue: candidate names no venue/place (0)")
    else:
        evidence.append("venue: no venue/place match (0)")

    # action (10): event-type action words in candidate text
    _ACTION_WORDS = {
        "match": ["batting", "bowling", "century", "wicket", "playing",
                  "match", "scored", "innings"],
        "performance": ["performing", "on stage", "concert", "singing",
                        "playing", "performance"],
        "appointment": ["appointed", "appointment", "portrait",
                        "headshot"],
        "announcement": ["announcing", "launch", "unveiling",
                         "speaking", "addressing"],
        "policy_event": ["signing", "speaking", "session", "hearing",
                         "debate"],
    }
    words = _ACTION_WORDS.get(er.get("event_type") or "", [])
    hits = [w for w in words if w in cand_low]
    if hits:
        components["action"] = min(10, 5 * len(hits))
        evidence.append(f"action: {hits} in candidate text")
    else:
        evidence.append("action: no action words matched (0)")

    # provenance (5)
    if source_name in _TRUSTED_SOURCES:
        components["provenance"] = 5
        evidence.append(f"provenance: source '{source_name}' is a "
                        f"known route")
    elif cand.get("attribution"):
        components["provenance"] = 3
        evidence.append("provenance: attribution present, route "
                        "unrecognised")
    else:
        evidence.append("provenance: no attribution/route (0)")

    # usable crop (5)
    w = cand.get("width") or cand.get("img_w") or 0
    h = cand.get("height") or cand.get("img_h") or 0
    try:
        w, h = int(w), int(h)
    except Exception:
        w, h = 0, 0
    if w and h:
        pts = 3 if w >= 800 else 1
        aspect = w / h
        if 1.3 <= aspect <= 2.0:
            pts += 2
        components["usable_crop"] = min(5, pts)
        evidence.append(f"usable_crop: {w}x{h}")
    else:
        evidence.append("usable_crop: candidate dimensions unknown "
                        "(0) — sourcer only measures after download")

    score = sum(components.values())

    # ── CLASSIFICATION ──
    is_embed = source_name in ("official_embed", "youtube_thumbnail") \
        or bool(cand.get("is_embed"))
    is_graphic = bool(cand.get("is_graphic")) \
        or source_name == "original_graphic"
    is_portrait = source_name in ("person_profile", "person_cache") \
        or bool(cand.get("is_portrait")) \
        or (actor_matched and cand_persons
            and all(any(_names_match(p, n) for n in all_actor_forms)
                    for p in cand_persons)
            and len(cand_toks) <= 6)
    generic = source_name in ("pexels", "unsplash") \
        or bool(cand.get("is_generic")) \
        or (not actor_matched and not date_match and not venue_match
            and not (ids and any(_norm(str(v)) in cand_low
                                 for v in ids.values() if v)))

    if conflicts:
        visual_class = "unsuitable"
    elif is_graphic:
        visual_class = "original_graphic"
    elif is_embed:
        visual_class = "official_embed"
    elif is_portrait and actor_matched:
        visual_class = "portrait"
    elif generic:
        visual_class = "file_context"
    elif actor_matched and (date_match or components["event_identity"] >= 25):
        visual_class = "exact_event"
    elif actor_matched or components["event_identity"] >= 20:
        visual_class = "same_event_other_moment"
    else:
        visual_class = "file_context"

    if conflicts:
        evidence.append(f"CONFLICTS override score {score}: "
                        + "; ".join(conflicts))
    return {"visual_class": visual_class, "score": score,
            "components": components, "conflicts": conflicts,
            "evidence": evidence}


def shadow_choice(results):
    """Pick the file_key the new logic would choose as hero from
    classify results: highest-scoring non-unsuitable candidate,
    preferring exact_event > same_event_other_moment > portrait >
    file_context. `results` = [{file_key, source_name, result}].
    Unsplash candidates count ONLY when classified file_context
    (the adapter serves generic context, never event imagery)."""
    best, best_key = None, None
    for r in results:
        res = r["result"]
        if res["visual_class"] == "unsuitable":
            continue
        if r.get("source_name") == "unsplash" \
                and res["visual_class"] != "file_context":
            continue
        key = (_CLASS_ORDER.get(res["visual_class"], 9),
               -res["score"])
        if best_key is None or key < best_key:
            best, best_key = r, key
    return best["file_key"] if best else None
