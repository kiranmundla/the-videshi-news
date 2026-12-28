#!/usr/bin/env python3
"""
Eventbrite event scraper for The Videshi.
Scrapes Eventbrite search results via __SERVER_DATA__ embedded JSON.
Searches by US state (all 50 + DC) for full national coverage.

Usage:
  python3 scrape-eventbrite.py              # Today's rotation (~8 states)
  python3 scrape-eventbrite.py --day 0      # Explicit rotation day
  python3 scrape-eventbrite.py --all        # All 51 states (full sweep)
  python3 scrape-eventbrite.py --state texas # Single state test
  python3 scrape-eventbrite.py --dry-run    # Don't insert into DB
"""

import os, sys, json, re, time, hashlib, argparse, traceback, subprocess
from datetime import datetime, date
from urllib.parse import quote

# ── Supabase ──────────────────────────────────────────────────────────────
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

def supabase_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }

def supabase_post(table, rows):
    """Upsert rows, merging updates on conflict."""
    import subprocess
    url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict=source,source_id"
    payload = json.dumps(rows)
    cmd = [
        "curl", "-s", "-w", "\nHTTP_CODE: %{http_code}",
        "-X", "POST", url,
        "-H", f"apikey: {SUPABASE_KEY}",
        "-H", f"Authorization: Bearer {SUPABASE_KEY}",
        "-H", "Content-Type: application/json",
        "-H", "Prefer: return=minimal,resolution=merge-duplicates",
        "-d", payload,
    ]
    r = None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        # Never log `cmd`: the traceback/args stringify the Supabase key.
        print("    ⚠ Supabase upsert timed out after 30s (key redacted from log)", flush=True)
        return False
    except Exception as e:
        print(f"    ⚠ Supabase upsert failed: {type(e).__name__}", flush=True)
        return False
    out = r.stdout.strip()
    # Extract HTTP status code from the tail "HTTP_CODE: NNN"
    code = ""
    if "HTTP_CODE: " in out:
        code = out.split("HTTP_CODE: ")[-1].strip()
    if code not in ("200", "201"):
        # Log the response body (everything before the HTTP_CODE line)
        body = out.split("\nHTTP_CODE:")[0].strip() if "\nHTTP_CODE:" in out else out
        print(f"    ⚠ Insert returned HTTP {code}: {body[:200]}", flush=True)
    return code in ("200", "201")

def get_existing_fingerprints():
    """Fetch ALL content_fingerprints from events table (cross-source)."""
    from event_dedup import get_all_fingerprints
    return get_all_fingerprints()

# ── 50 US states + DC ─────────────────────────────────────────────────────
STATES = [
    {"slug": "alabama", "abbr": "AL"},
    {"slug": "alaska", "abbr": "AK"},
    {"slug": "arizona", "abbr": "AZ"},
    {"slug": "arkansas", "abbr": "AR"},
    {"slug": "california", "abbr": "CA"},
    {"slug": "colorado", "abbr": "CO"},
    {"slug": "connecticut", "abbr": "CT"},
    {"slug": "delaware", "abbr": "DE"},
    {"slug": "florida", "abbr": "FL"},
    {"slug": "georgia", "abbr": "GA"},
    {"slug": "hawaii", "abbr": "HI"},
    {"slug": "idaho", "abbr": "ID"},
    {"slug": "illinois", "abbr": "IL"},
    {"slug": "indiana", "abbr": "IN"},
    {"slug": "iowa", "abbr": "IA"},
    {"slug": "kansas", "abbr": "KS"},
    {"slug": "kentucky", "abbr": "KY"},
    {"slug": "louisiana", "abbr": "LA"},
    {"slug": "maine", "abbr": "ME"},
    {"slug": "maryland", "abbr": "MD"},
    {"slug": "massachusetts", "abbr": "MA"},
    {"slug": "michigan", "abbr": "MI"},
    {"slug": "minnesota", "abbr": "MN"},
    {"slug": "mississippi", "abbr": "MS"},
    {"slug": "missouri", "abbr": "MO"},
    {"slug": "montana", "abbr": "MT"},
    {"slug": "nebraska", "abbr": "NE"},
    {"slug": "nevada", "abbr": "NV"},
    {"slug": "new-hampshire", "abbr": "NH"},
    {"slug": "new-jersey", "abbr": "NJ"},
    {"slug": "new-mexico", "abbr": "NM"},
    {"slug": "new-york", "abbr": "NY"},
    {"slug": "north-carolina", "abbr": "NC"},
    {"slug": "north-dakota", "abbr": "ND"},
    {"slug": "ohio", "abbr": "OH"},
    {"slug": "oklahoma", "abbr": "OK"},
    {"slug": "oregon", "abbr": "OR"},
    {"slug": "pennsylvania", "abbr": "PA"},
    {"slug": "rhode-island", "abbr": "RI"},
    {"slug": "south-carolina", "abbr": "SC"},
    {"slug": "south-dakota", "abbr": "SD"},
    {"slug": "tennessee", "abbr": "TN"},
    {"slug": "texas", "abbr": "TX"},
    {"slug": "utah", "abbr": "UT"},
    {"slug": "vermont", "abbr": "VT"},
    {"slug": "virginia", "abbr": "VA"},
    {"slug": "washington", "abbr": "WA"},
    {"slug": "west-virginia", "abbr": "WV"},
    {"slug": "wisconsin", "abbr": "WI"},
    {"slug": "wyoming", "abbr": "WY"},
    {"slug": "district-of-columbia", "abbr": "DC"},
]

# Search terms — expanded 2026-10-09 per Kiran: comprehensive diaspora coverage.
# Principle: if a desi person would plausibly search for it, we cover it.
SEARCH_TERMS = [
    # Core (original)
    "indian", "desi", "bollywood",
    # Festivals & melas
    "diwali", "diwali-mela", "holi", "holi-festival", "navratri",
    "garba", "dandiya", "dandiya-night", "garba-night",
    "onam", "pongal", "ugadi", "vaisakhi", "lohri", "eid-mela",
    # Regional culture
    "punjabi", "tamil", "telugu", "bengali", "gujarati", "marathi",
    "kannada", "malayalam",
    # Music & dance
    "bhangra", "bhangra-competition", "kathak", "bharatanatyam",
    "carnatic", "hindustani", "qawwali", "sufi", "sufi-night",
    "kirtan", "bhajan", "mushaira", "urdu-poetry",
    # Nightlife
    "desi-night", "bollywood-night", "desi-party", "desi-dj",
    # Food
    "indian-food-festival", "chaat-festival", "mango-festival",
    "biryani-festival",
    # Film
    "indian-film-festival", "bollywood-movie",
    # Weddings & matrimonial
    "indian-wedding-expo", "desi-bridal", "south-asian-wedding",
    # Sports
    "cricket", "cricket-tournament", "tennis-ball-cricket",
    "badminton-tournament", "kabaddi", "volleyball-tournament",
    # Wellness
    "yoga", "meditation", "ayurveda", "ayurveda-expo",
    # Community & civic
    "india-day-parade", "independence-day-india",
    # Professional & educational
    "immigration-workshop", "h1b-seminar", "green-card-workshop",
    "real-estate-seminar", "investment-seminar",
    # Exhibitions & Roadshows (2026-10-18) — touring merchants: Dubai/India
    # property expos, jewelry exhibitions, bridal shows
    "dubai-property", "india-property-expo", "nri-property-show",
    "property-roadshow", "jewelry-exhibition", "jewellery-exhibition",
    "bridal-expo",
    # Literary
    "indian-author", "jaipur-literature",
]

# ── Relevance filter ─────────────────────────────────────────────────────
# Events matching these keywords in title are likely Indian/South Asian diaspora
RELEVANCE_KEYWORDS = {
    "indian", "india", "bollywood", "desi", "hindi", "tamil", "telugu",
    "bengali", "gujarati", "punjabi", "marathi", "kannada", "malayalam",
    "south asian", "bhangra", "garba", "dandiya", "navratri", "diwali",
    "holi", "ganesh", "durga", "puja", "pongal", "onam", "eid",
    "biryani", "curry", "naan", "chapati", "samosa", "chai",
    "ayurveda", "vedic", "mandir", "temple",
    "sitar", "tabla", "raga", "carnatic", "hindustani", "kathak",
    "bharatanatyam", "kuchipudi", "odissi", "classical dance",
    "cricket", "kabaddi", "ipl",
    "diaspora", "nri", "dosa", "idli", "masala",
    "rangoli", "mehndi", "henna", "sangeet", "mehendi",
    "independence day", "republic day",
    "ghoshal", "pathak", "kumar", "khan", "sharma", "patel",
    "arijit", "atif", "badshah", "neha kakkar", "shreya",
    "chinmaya", "isha", "art of living", "iskcon", "baps",
    "swami", "guru", "pandit", "kirtan", "bhajan",
    # Added 2026-10-09: comprehensive diaspora coverage
    "mushaira", "urdu", "sufi", "mela", "dandiya night", "garba night",
    "food festival", "chaat", "mango festival",
    "wedding expo", "bridal show", "matrimonial",
    "film festival", "indian cinema",
    "tennis ball cricket", "badminton", "volleyball tournament",
    "india day", "parade",
    "immigration", "h-1b", "h1b", "green card", "visa workshop",
    "investment seminar", "real estate seminar",
    # Added 2026-10-18: Exhibitions & Roadshows — touring merchants
    "dubai property", "property expo", "property roadshow",
    "jewelry exhibition", "jewellery exhibition", "bridal expo",
    "damac", "emaar", "sobha",
    "literature festival", "book reading", "author talk",
    "dj night", "club night", "desi party",
    "vaisakhi", "lohri", "ugadi",
}

# Weak terms (2026-10-18, tightened same day): generic wellness vocabulary
# is NOT a diaspora signal on its own — bare "yoga"/"meditation" searches
# return every class in a state, and generic listings pass if these terms
# alone count as relevance (same hole fixed in scrape-allevents.py). A
# title built on a weak term passes ONLY with a diaspora signal in the
# TITLE itself or a recognized Indian-org signal. Description text can no
# longer rescue it: the first version of this rule still scanned
# title+summary together, and generic rows leaked through incidental
# description substrings — "desi" inside "designed", a metaphorical
# "temple".
WEAK_RELEVANCE_KEYWORDS = {"yoga", "meditation", "wellness", "pilates"}
WEAK_TERM_SIGNALS = RELEVANCE_KEYWORDS | {"hindu", "mantra"}

# Recognized Indian-org / tradition signals: a weak-term event carried by
# one of these is a diaspora event even if its title is generic ("Sunrise
# Yoga" hosted by ISKCON). Searched over title + summary.
ORG_SIGNALS = [
    "iskcon", "baps", "chinmaya", "art of living", "brahma kumaris",
    "ashram",
    "raja yoga", "rajayoga", "kundalini", "sivananda", "sahaja yoga",
    "isha foundation", "isha yoga", "sri sathya sai", "sai baba",
    "hindu temple", "hindu mandir", "hindu society", "hindu cultural",
    "hindu sangam", "vishwa hindu", "mandir", "ramakrishna mission",
    "vivekananda vedanta", "sadhguru", "sri sri ravi shankar",
    "india cultural center", "indian cultural center",
    "cultural center of india", "hindu temple of",
]

# Short keywords that collide with ordinary English as substrings —
# "desi" in "designed", "holi" in "holiday", "chai" in "chair", "ipl" in
# "diploma", "dosa" in "dosage". These match on word boundaries only,
# everywhere the gate checks them.
_BOUNDARY_KEYWORDS = {"desi", "holi", "chai", "eid", "ipl", "dosa", "isha", "naan"}


def _kw_hit(kw: str, text: str) -> bool:
    if kw in _BOUNDARY_KEYWORDS:
        return re.search(r"\b" + re.escape(kw) + r"\b", text) is not None
    return kw in text


def _any_hit(keywords, text: str) -> bool:
    return any(_kw_hit(kw, text) for kw in keywords)


def is_relevant(event_name: str, event_summary: str = "") -> bool:
    """Check if event is likely Indian/South Asian diaspora related."""
    t = (event_name or "").lower()
    text = t + " " + (event_summary or "").lower()
    # Weak-term title: diaspora signal must be in the TITLE, or a
    # recognized Indian org must carry the event. Incidental summary
    # keywords never rescue a generic wellness title.
    if any(w in t for w in WEAK_RELEVANCE_KEYWORDS):
        if _any_hit(WEAK_TERM_SIGNALS, t):
            return True
        return _any_hit(ORG_SIGNALS, text)
    if _any_hit(RELEVANCE_KEYWORDS, text):
        return True
    # Weak term only in the summary: same bar — an org signal must
    # carry it; summary keywords alone are not enough.
    if any(w in text for w in WEAK_RELEVANCE_KEYWORDS):
        return _any_hit(ORG_SIGNALS, text)
    return False


# ── HTML parsing ──────────────────────────────────────────────────────────

def extract_server_data(html: str) -> dict:
    """Extract __SERVER_DATA__ JSON from Eventbrite page HTML."""
    start = html.find("window.__SERVER_DATA__")
    if start < 0:
        return {}
    eq_pos = html.find("=", start)
    brace_start = html.find("{", eq_pos)
    if brace_start < 0:
        return {}
    # Balanced brace counting
    depth = 0
    end = brace_start
    for i in range(brace_start, len(html)):
        if html[i] == "{":
            depth += 1
        elif html[i] == "}":
            depth -= 1
        if depth == 0:
            end = i
            break
    try:
        return json.loads(html[brace_start : end + 1])
    except json.JSONDecodeError:
        return {}


def fetch_page(state_slug: str, term: str, page: int = 1) -> tuple:
    """Fetch one page of Eventbrite search results for a state.
    Returns (events_list, total_count, page_count).
    """
    import subprocess

    # URL term mapping
    if term == "indian":
        url_term = "indian-events"
    elif term == "desi":
        url_term = "desi-events"
    elif term == "bollywood":
        url_term = "bollywood"
    else:
        url_term = f"{term}-events"

    url = f"https://www.eventbrite.com/d/united-states--{state_slug}/{url_term}/"
    if page > 1:
        url += f"?page={page}"

    cmd = [
        "curl", "-s", "-L", "--max-time", "20",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "-H", "Accept: text/html,application/xhtml+xml",
        "-H", "Accept-Language: en-US,en;q=0.9",
        url,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        # A stalled curl must never hang or kill the run (2026-12-28):
        # treat it as an empty page; the caller moves to the next term.
        print(f"    ⚠ Eventbrite fetch timed out ({state_slug}/{term} p{page}) — skipping page", flush=True)
        return [], 0, 0
    except Exception as e:
        print(f"    ⚠ Eventbrite fetch failed ({state_slug}/{term} p{page}): {type(e).__name__} — skipping page", flush=True)
        return [], 0, 0
    if r.returncode != 0 or not r.stdout:
        return [], 0, 0

    data = extract_server_data(r.stdout)
    if not data:
        return [], 0, 0

    search_data = data.get("search_data", {})
    events_data = search_data.get("events", {})
    pagination = events_data.get("pagination", {})
    results = events_data.get("results", [])

    total = pagination.get("object_count", 0)
    page_count = pagination.get("page_count", 0)

    return results, total, page_count


def make_slug(title: str, city: str, start_date: str, event_id: str) -> str:
    """Generate a unique slug for the event."""
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
    city_slug = re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-")
    # Append date + last 6 of event_id for uniqueness
    date_part = start_date.replace("-", "") if start_date else ""
    id_suffix = event_id[-6:] if event_id else ""
    slug = f"{base}-{city_slug}-{date_part}-{id_suffix}".strip("-")
    return slug[:120]


from event_dedup import content_fingerprint


def map_category(tags: list) -> str:
    """Map Eventbrite tags to our event categories.
    Allowed DB values: Comedy, Community, Competition, Cultural, Dance,
    Festival, Food, Music, Religious, Sports, Entertainment, Education,
    Exhibitions & Roadshows (title-matched in roadshow_category), Other
    """
    tag_names = {t.get("display_name", "").lower() for t in (tags or [])}
    if tag_names & {"music", "concert", "performing arts", "dj / dance"}:
        return "Music"
    if tag_names & {"food & drink", "food"}:
        return "Food"
    if tag_names & {"community & culture", "community", "historic"}:
        return "Community"
    if tag_names & {"religion & spirituality", "spirituality"}:
        return "Religious"
    if tag_names & {"health & wellness", "yoga", "fitness"}:
        return "Cultural"
    if tag_names & {"business", "professional", "networking", "career"}:
        return "Community"
    if tag_names & {"family & education", "family", "kids", "education"}:
        return "Education"
    if tag_names & {"arts", "film & media", "visual arts"}:
        return "Entertainment"
    if tag_names & {"science & technology", "tech"}:
        return "Education"
    if tag_names & {"sports & fitness", "sports"}:
        return "Sports"
    if tag_names & {"charity & causes", "charity"}:
        return "Community"
    if tag_names & {"comedy"}:
        return "Comedy"
    if tag_names & {"dance"}:
        return "Dance"
    if tag_names & {"festival"}:
        return "Festival"
    return "Cultural"  # default for Indian events


# Exhibitions & Roadshows (2026-10-18): touring merchants — Dubai/India
# property expos, jewelry exhibitions, bridal shows — are categorized by
# title, not Eventbrite tags (a property roadshow carries "business" tags
# and would otherwise land in Community).
ROADSHOW_TITLE_TERMS = (
    "roadshow", "property expo", "property show", "property exhibition",
    "real estate expo", "jewellery exhibition", "jewelry exhibition",
    "jewellery expo", "jewelry expo", "bridal expo", "bridal show",
    "wedding expo",
)


def roadshow_category(name: str) -> str | None:
    t = (name or "").lower()
    if any(term in t for term in ROADSHOW_TITLE_TERMS):
        return "Exhibitions & Roadshows"
    return None


def parse_event(e: dict, state_abbr: str) -> dict | None:
    """Convert an Eventbrite event object to our events table row."""
    name = e.get("name", "").strip()
    if not name:
        return None

    summary = e.get("summary", "") or ""
    event_id = str(e.get("id", ""))

    # Relevance check
    if not is_relevant(name, summary):
        return None

    start_date = e.get("start_date", "")
    if not start_date:
        return None  # date is NOT NULL in DB; skip dateless events
    start_time = e.get("start_time", "")
    end_date = e.get("end_date", "")

    # Venue
    venue = e.get("primary_venue") or {}
    venue_name = venue.get("name", "")
    addr = venue.get("address", {}) or {}
    street_address = addr.get("address_1", "")
    zip_code = addr.get("postal_code", "")
    event_city = addr.get("city", "")
    event_state = addr.get("region", state_abbr)
    lat = addr.get("latitude")
    lng = addr.get("longitude")

    # Image
    image = e.get("image") or {}
    image_url = ""
    if image:
        sizes = image.get("image_sizes", {})
        image_url = sizes.get("medium") or sizes.get("small") or image.get("url", "")

    # URL
    url = e.get("url", "")

    # Price
    is_free = e.get("is_free")
    price_range = "Free" if is_free else ""

    # Organizer
    organizer = ""
    primary_org = e.get("primary_organizer") or {}
    if primary_org:
        organizer = primary_org.get("name", "")

    slug = make_slug(name, event_city or "unknown", start_date, event_id)
    fp = content_fingerprint(name, start_date, event_city or "unknown")
    category = roadshow_category(name) or map_category(e.get("tags", []))

    # Full description from search data (often empty; backfill script enriches later)
    full_desc = (e.get("full_description") or "").strip()

    row = {
        "title": name[:300],
        "date": start_date or None,
        "time": start_time or None,
        "end_date": end_date or None,
        "venue_name": venue_name[:300] if venue_name else None,
        "city": event_city or None,
        "state": event_state or None,
        "category": category,
        "description": summary[:2000] if summary else None,
        "long_description": full_desc[:5000] if full_desc else None,
        "image_url": image_url or None,
        "ticket_url": url or None,
        "source": "eventbrite",
        "source_id": event_id,
        "price_range": price_range or None,
        "organizer": organizer[:300] if organizer else None,
        "slug": slug,
        "latitude": float(lat) if lat else None,
        "longitude": float(lng) if lng else None,
        "content_fingerprint": fp,
        "street_address": street_address[:300] if street_address else None,
        "zip_code": zip_code[:20] if zip_code else None,
    }
    return row


def scrape_state_terms(state: dict, existing_fps: set):
    """Yield (term, events) for each search term in one US state.

    Incremental by design (2026-12-28): the caller enriches + upserts
    each term's events before the next term is scraped, so a timeout or
    kill mid-state keeps everything already found. Previously the whole
    state was accumulated in memory and inserted only after the state
    finished — and slow Eventbrite responses through the proxy could
    burn the weekly sweep's entire 1200s budget inside the FIRST state
    (Dec 21 + Dec 28 sweeps saved zero Eventbrite events).
    """
    state_slug = state["slug"]
    state_abbr = state["abbr"]

    seen_ids = set()  # Dedupe across search terms

    for term in SEARCH_TERMS:
        term_events = []
        try:
            # Fetch page 1
            results, total, page_count = fetch_page(state_slug, term)
            if results:
                for e in results:
                    eid = str(e.get("id", ""))
                    if eid in seen_ids:
                        continue
                    seen_ids.add(eid)
                    row = parse_event(e, state_abbr)
                    if row and row["content_fingerprint"] not in existing_fps:
                        term_events.append(row)

                # Fetch remaining pages (max 5 pages = 100 events per term)
                for pg in range(2, min(page_count + 1, 6)):
                    time.sleep(1.0)
                    results, _, _ = fetch_page(state_slug, term, page=pg)
                    for e in results:
                        eid = str(e.get("id", ""))
                        if eid in seen_ids:
                            continue
                        seen_ids.add(eid)
                        row = parse_event(e, state_abbr)
                        if row and row["content_fingerprint"] not in existing_fps:
                            term_events.append(row)
            else:
                time.sleep(0.5)
        except Exception as ex:
            # One bad term must never kill the state — log and move on.
            print(f"    ⚠ {state_abbr} term \"{term}\" failed: {type(ex).__name__}: {ex} — skipping term", flush=True)
            term_events = []

        yield term, term_events

        time.sleep(1.0)  # Rate limit between terms


# ── Detail page enrichment ─────────────────────────────────────────────────

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def strip_html(html_text):
    """Convert HTML to plain text, preserving paragraph breaks."""
    if not html_text:
        return ""
    text = re.sub(r'<br\s*/?>', '\n', html_text)
    text = re.sub(r'</p>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = text.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
    text = text.replace('&#39;', "'").replace('&quot;', '"').replace('&nbsp;', ' ')
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n', '\n\n', text)
    return text.strip()


def enrich_from_detail_page(event: dict) -> dict:
    """Visit event's Eventbrite page to extract full description + address from JSON-LD."""
    url = event.get("ticket_url", "")
    if not url:
        return event

    try:
        r = subprocess.run(
            ["curl", "-s", "-L", "--max-time", "15",
             "-H", f"User-Agent: {UA}",
             "-H", "Accept: text/html",
             url],
            capture_output=True, text=True, timeout=25
        )
        if r.returncode != 0 or not r.stdout or len(r.stdout) < 1000:
            return event
        html = r.stdout
    except Exception:
        return event

    # 1. JSON-LD for description + address
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.DOTALL):
        try:
            data = json.loads(block)
            if isinstance(data, list):
                data = data[0] if data else {}
            if "Event" not in str(data.get("@type", "")):
                continue
            # Description
            desc = data.get("description", "")
            if desc and len(desc) > 100:
                cleaned = strip_html(desc)
                if len(cleaned) > len(event.get("long_description") or ""):
                    event["long_description"] = cleaned[:5000]
            # Address
            loc = data.get("location", {})
            if isinstance(loc, dict):
                addr = loc.get("address", {})
                if isinstance(addr, dict):
                    street = addr.get("streetAddress", "")
                    postal = addr.get("postalCode", "")
                    if street and not event.get("street_address"):
                        event["street_address"] = street[:300]
                    if postal and not event.get("zip_code"):
                        event["zip_code"] = postal[:20]
            break
        except (json.JSONDecodeError, KeyError):
            continue

    # 2. __SERVER_DATA__ for richer description if JSON-LD didn't have one
    if not event.get("long_description"):
        start = html.find("window.__SERVER_DATA__")
        if start >= 0:
            eq_pos = html.find("=", start)
            brace_start = html.find("{", eq_pos)
            if brace_start >= 0:
                depth = 0
                end = brace_start
                for i in range(brace_start, min(len(html), brace_start + 500000)):
                    if html[i] == "{": depth += 1
                    elif html[i] == "}": depth -= 1
                    if depth == 0:
                        end = i
                        break
                try:
                    server_data = json.loads(html[brace_start:end + 1])
                    components = server_data.get("components", {})
                    for path_key in ["eventDescription", "listing_event"]:
                        if path_key in components:
                            comp = components[path_key]
                            desc = comp.get("description", {})
                            if isinstance(desc, dict):
                                html_desc = desc.get("html", "") or desc.get("text", "")
                            else:
                                html_desc = str(desc) if desc else ""
                            if html_desc and len(html_desc) > 100:
                                cleaned = strip_html(html_desc)
                                if len(cleaned) > len(event.get("long_description") or ""):
                                    event["long_description"] = cleaned[:5000]
                            break
                except (json.JSONDecodeError, KeyError):
                    pass

    return event


def enrich_events(events: list) -> list:
    """Enrich a list of events with detail page data."""
    if not events:
        return events
    enriched = 0
    for i, ev in enumerate(events):
        needs_desc = not ev.get("long_description") or len(ev.get("long_description", "")) < 100
        needs_addr = not ev.get("street_address")
        if needs_desc or needs_addr:
            ev = enrich_from_detail_page(ev)
            events[i] = ev
            got_desc = bool(ev.get("long_description") and len(ev["long_description"]) > 100)
            got_addr = bool(ev.get("street_address"))
            if got_desc or got_addr:
                enriched += 1
            time.sleep(0.5)  # Rate limit
    if enriched:
        print(f"  📝 Enriched {enriched}/{len(events)} events from detail pages")
    return events


# ── Main ──────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Scrape Eventbrite for Indian diaspora events (state-level)")
    parser.add_argument("--day", type=int, default=None, help="Rotation day (0-6)")
    parser.add_argument("--all", action="store_true", help="Scrape all 51 states")
    parser.add_argument("--state", type=str, default=None, help="Single state slug (e.g. texas, new-york)")
    parser.add_argument("--dry-run", action="store_true", help="Don't insert into DB")
    args = parser.parse_args()

    if not SUPABASE_URL or not SUPABASE_KEY:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
        sys.exit(1)

    # Determine which states to scrape
    if args.state:
        states = [s for s in STATES if s["slug"] == args.state]
        if not states:
            print(f"ERROR: State '{args.state}' not found. Available: {', '.join(s['slug'] for s in STATES)}")
            sys.exit(1)
    elif args.all:
        states = STATES
    else:
        # Daily rotation: ~8 states per day, full cycle in 7 days
        rotation_day = args.day if args.day is not None else date.today().toordinal() % 7
        chunk_size = len(STATES) // 7  # 51 // 7 = 7
        start_idx = rotation_day * chunk_size
        end_idx = start_idx + chunk_size if rotation_day < 6 else len(STATES)
        states = STATES[start_idx:end_idx]
        print(f"Rotation day {rotation_day}: states {start_idx}-{end_idx-1} ({len(states)} states)")

    # Fetch existing fingerprints to avoid duplicates
    existing_fps = get_existing_fingerprints()
    print(f"Existing Eventbrite fingerprints: {len(existing_fps)}")

    total_found = 0
    total_new = 0
    total_inserted = 0
    errors = []

    for state in states:
        try:
            state_new = 0
            state_sample = []
            # Incremental per-term save (2026-12-28): enrich + rehost +
            # upsert each search term's events as soon as that term
            # finishes, instead of after the whole state. A kill/timeout
            # mid-state now keeps every term already saved. Upserts merge
            # on (source, source_id), so reruns stay idempotent.
            for term, events in scrape_state_terms(state, existing_fps):
                if not events:
                    continue
                # Enrich events with full descriptions + addresses from detail pages
                events = enrich_events(events)
                # Re-host images into our storage at insert (2026-11-11 weekly
                # audit: the Nov 9 Eventbrite batch landed 60+ hotlinked
                # img.evbuc.com URLs because this scraper never called the
                # rehost helper and rehost-event-images.py has no scheduled
                # caller). rehost_image returns the original URL on ANY
                # failure, so this can never blank or break an image.
                if not args.dry_run:
                    try:
                        from event_image_rehost import rehost_image
                        for ev in events:
                            if ev.get("image_url"):
                                ev["image_url"] = rehost_image(ev["image_url"])
                    except Exception as e:
                        print(f"  ⚠ image rehost skipped ({e})", flush=True)
                state_new += len(events)
                total_found += len(events)

                if args.dry_run:
                    state_sample.extend(events)
                else:
                    # Insert in batches of 20
                    for i in range(0, len(events), 20):
                        batch = events[i : i + 20]
                        ok = supabase_post("events", batch)
                        if ok:
                            total_inserted += len(batch)
                            # Add fingerprints to avoid cross-state dupes
                            for ev in batch:
                                existing_fps.add(ev["content_fingerprint"])
                        else:
                            errors.append(f"{state['abbr']}/{term}: batch insert failed")
                    print(f"  💾 {state['abbr']} term \"{term}\": {len(events)} new events saved (state total {state_new}, run total inserted {total_inserted})", flush=True)

            total_new += state_new
            if state_new and not args.dry_run:
                print(f"  ✅ {state['abbr']} ({state['slug']}): {state_new} new events inserted")
            elif state_new and args.dry_run:
                print(f"  🔍 {state['abbr']} ({state['slug']}): {state_new} new events (dry-run)")
                for ev in state_sample[:3]:
                    print(f"      → {ev['title'][:50]} | {ev['date']} | {ev['city']}, {ev['state']}")
            else:
                print(f"  ⬚ {state['abbr']} ({state['slug']}): no new events")

            time.sleep(1.5)  # Rate limit between states

        except Exception as ex:
            errors.append(f"{state['abbr']}: {ex}")
            print(f"  ❌ {state['abbr']} ({state['slug']}): {ex}")
            traceback.print_exc()

    # Summary
    print(f"\n{'='*50}")
    print(f"Eventbrite scrape complete")
    print(f"  States scraped: {len(states)}")
    print(f"  New events found: {total_new}")
    print(f"  Events inserted: {total_inserted}")
    if errors:
        print(f"  Errors: {len(errors)}")
        for e in errors:
            print(f"    - {e}")


if __name__ == "__main__":
    main()
