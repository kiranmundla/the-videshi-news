#!/usr/bin/env python3
"""V3 Selector — Topic-centric article candidate selection.

Topics are already clustered by v3-ingest.py. This selector:
  1. Loads pending V3 topics + their linked signals
  2. LLM scores: relevance, newsworthiness, coverage classification (new/update/duplicate)
  3. Event freshness gate — rejects stale events repackaged as new articles
  4. Per-category caps
  5. Outputs candidates JSON for the writer cron

Usage:
  python3 v3-select.py [--per-cat 3] [--out /tmp/v3-candidates.json] [--dry-run]
"""

import json, os, re, sys, time, subprocess, hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as urlquote
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl

# ── Options ───────────────────────────────────────────────────────────────────
PER_CAT_MAX = 3
OUT_PATH = "/tmp/v3-candidates.json"
DRY_RUN = False

for i, arg in enumerate(sys.argv[1:], 1):
    if arg == "--per-cat" and i < len(sys.argv) - 1:
        PER_CAT_MAX = int(sys.argv[i + 1])
    elif arg == "--out" and i < len(sys.argv) - 1:
        OUT_PATH = sys.argv[i + 1]
    elif arg == "--dry-run":
        DRY_RUN = True

NOW = datetime.now(timezone.utc)
NOW_ISO = NOW.isoformat()

# ── Durability: overlap lock + persistent candidate backup ────────────────────
# /tmp is wiped on VM restart, so candidates are ALSO written to a persistent
# backup path. The writer falls back to it if a fresh /tmp file isn't available.
STATE_DIR = os.path.expanduser("~/workspace/the-videshi-news/pipeline/.state")
PERSISTENT_OUT = os.path.join(STATE_DIR, "v3-candidates.json")
LOCK_PATH = os.path.join(STATE_DIR, "v3-select.lock")


def acquire_lock():
    """Non-blocking exclusive lock. Returns file handle, or None if held."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (IOError, OSError):
        fh.close()
        return None
    fh.write(f"{os.getpid()}\n{NOW_ISO}\n")
    fh.flush()
    return fh


def write_candidates(output):
    """Atomically write candidates to /tmp (primary) and persistent backup."""
    for path in (OUT_PATH, PERSISTENT_OUT):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(output, f, indent=2)
        os.replace(tmp_path, path)  # atomic — readers never see a partial file

# ── Supabase ──────────────────────────────────────────────────────────────────
def load_env(*paths):
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.exists(p):
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

load_env("~/workspace/.env.supabase", "~/workspace/.env.openai", "~/workspace/.env.google-ai")

SB_URL = os.environ.get("SUPABASE_URL", "")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")
GOOGLE_AI_KEY = os.environ.get("GOOGLE_AI_API_KEY", "")

if not SB_URL or not SB_KEY:
    print("ERROR: Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY")
    sys.exit(1)


# Evidence from the most recent sb_get failure. sb_get's return contract
# (None on fetch failure / dict on a PostgREST error body / list on success)
# cannot carry WHY a fetch failed, so the evidence (curl stderr, response
# body) is recorded here for callers that must distinguish "fetch error"
# from "no rows" — Step 1 does, see fetch_pending_topics().
SB_GET_LAST_ERROR = None


def _record_sb_error(endpoint, kind, detail):
    global SB_GET_LAST_ERROR
    SB_GET_LAST_ERROR = {"endpoint": endpoint, "kind": kind, "detail": detail}


def sb_get(endpoint, params=None, range_header=None):
    """GET from Supabase REST API.

    Returns the parsed JSON body (a list for row queries, a dict for a
    PostgREST error body), or None when the fetch itself failed. Failure
    evidence is recorded in SB_GET_LAST_ERROR instead of being discarded.
    """
    global SB_GET_LAST_ERROR
    SB_GET_LAST_ERROR = None
    url = f"{SB_URL}/rest/v1/{endpoint}"
    if params:
        qs = "&".join(f"{k}={urlquote(str(v), safe='.,()')}" for k, v in params.items())
        url = f"{url}?{qs}"
    headers = [
        "-H", f"apikey: {SB_KEY}",
        "-H", f"Authorization: Bearer {SB_KEY}",
    ]
    if range_header:
        headers += ["-H", f"Range: {range_header}"]
    cmd = ["curl", "-sS", "--max-time", "30", url] + headers
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    except subprocess.TimeoutExpired:
        _record_sb_error(endpoint, "timeout",
                         f"curl subprocess exceeded 35s (url: {url})")
        return None
    if r.returncode != 0:
        _record_sb_error(endpoint, "curl",
                         f"rc={r.returncode} stderr: {(r.stderr or '').strip()[:300]}")
        return None
    try:
        data = json.loads(r.stdout)
    except Exception:
        _record_sb_error(endpoint, "bad_json",
                         f"unparseable response body: {(r.stdout or '')[:300]}")
        return None
    if isinstance(data, dict) and ("message" in data or "code" in data):
        # PostgREST error body — curl still exits 0, so record it here or
        # the error is indistinguishable from a legitimate response.
        _record_sb_error(endpoint, "postgrest_error", json.dumps(data)[:300])
    return data


def sb_patch(endpoint, data, match_params):
    """PATCH rows in Supabase."""
    url = f"{SB_URL}/rest/v1/{endpoint}"
    qs = "&".join(f"{k}={urlquote(str(v), safe='.,()')}" for k, v in match_params.items())
    url = f"{url}?{qs}"
    payload = json.dumps(data)
    cmd = ["curl", "-sS", "--max-time", "20", "-X", "PATCH", url,
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}",
           "-H", "Content-Type: application/json",
           "-H", "Prefer: return=minimal",
           "-d", payload]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    return r.returncode == 0


# ── LLM helpers ───────────────────────────────────────────────────────────────
def llm_call(payload_dict, label="LLM call", timeout=50):
    """Call OpenAI API via curl. Returns (parsed_content, usage_dict, error_string)."""
    if not OPENAI_KEY:
        return None, None, "No API key"

    import tempfile
    payload = json.dumps(payload_dict)
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        tmp.write(payload)
        tmp_path = tmp.name

    try:
        cmd = [
            "curl", "-sS", "--max-time", str(timeout),
            "-X", "POST", "https://api.openai.com/v1/chat/completions",
            "-H", f"Authorization: Bearer {OPENAI_KEY}",
            "-H", "Content-Type: application/json",
            "-d", f"@{tmp_path}",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
        if r.returncode != 0:
            return None, None, f"curl error (rc={r.returncode})"

        data = json.loads(r.stdout)
        if "error" in data:
            return None, None, data["error"].get("message", str(data["error"]))

        usage = data.get("usage", {})
        content_str = data["choices"][0]["message"]["content"]
        content = json.loads(content_str)
        return content, usage, None
    except json.JSONDecodeError as e:
        return None, None, f"JSON parse error: {e}"
    except Exception as e:
        return None, None, str(e)
    finally:
        os.unlink(tmp_path)


def gemini_llm_call(messages_content, max_tokens=2000, label="Gemini call", timeout=60):
    """Fallback: Call Gemini 2.5 Flash via Google AI API. Returns (parsed_content, usage_dict, error_string)."""
    if not GOOGLE_AI_KEY:
        return None, None, "No Google AI API key"

    import tempfile
    payload = json.dumps({
        "contents": [{"parts": [{"text": messages_content}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": max_tokens,
            "temperature": 0,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    })
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        tmp.write(payload)
        tmp_path = tmp.name

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GOOGLE_AI_KEY}"
        cmd = [
            "curl", "-sS", "--max-time", str(timeout),
            "-X", "POST", url,
            "-H", "Content-Type: application/json",
            "-d", f"@{tmp_path}",
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
        if r.returncode != 0:
            return None, None, f"curl error (rc={r.returncode})"

        data = json.loads(r.stdout)
        if "error" in data:
            return None, None, data["error"].get("message", str(data["error"]))

        usage = data.get("usageMetadata", {})
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        content = json.loads(text)
        return content, usage, None
    except json.JSONDecodeError as e:
        return None, None, f"Gemini JSON parse error: {e}"
    except Exception as e:
        return None, None, f"Gemini error: {e}"
    finally:
        os.unlink(tmp_path)


# ── Category detection ────────────────────────────────────────────────────────
# Keyword-based fast pre-filter; LLM refines in scoring step
CATEGORY_PATTERNS = {
    "immigration": [
        r'\bh-?1b\b', r'\bgreen\s*card\b', r'\bvisa\b', r'\buscis\b', r'\bimmigration\b',
        r'\bdeport\b', r'\basylum\b', r'\beb-?\d\b', r'\bopt[\s,.\-;:)]', r'\bi-?\d{3}\b',
        r'\bcitizenship\b', r'\bnaturaliz', r'\bwork\s*permit\b', r'\bdaca\b',
    ],
    "technology": [
        r'\b(?:ai|artificial intelligence)\b', r'\btech\b', r'\bstartup\b', r'\bsoftware\b',
        r'\bgoogle\b', r'\bmicrosoft\b', r'\bapple\b(?!\s*(?:pie|sauce|cider|juice))',
        r'\bmeta\b(?!\s*(?:analysis|study))', r'\bnvidia\b', r'\bchip\b', r'\bsemiconductor\b',
        r'\bcyber\b', r'\brobot\b', r'\bcloud\b', r'\bdata\b', r'\bblockchain\b',
    ],
    "entertainment": [
        r'\bbollywood\b', r'\bhollywood\b', r'\bmovie\b', r'\bfilm\b', r'\bnetflix\b',
        r'\bdisney\b', r'\bstreaming\b', r'\bactor\b', r'\bactress\b', r'\bcelebrit',
        r'\bmusic\b', r'\balbum\b', r'\bconcert\b', r'\baward\b', r'\boscar\b',
        r'\bbox\s*office\b', r'\bott\b', r'\btrailer\b',
    ],
    "sports": [
        r'\bcricket\b', r'\bipl\b', r'\bworld\s*cup\b', r'\bfifa\b', r'\btennis\b',
        r'\bolympic\b', r'\bsoccer\b', r'\bfootball\b', r'\bnba\b', r'\bmlb\b',
        r'\bformula\s*1\b', r'\bf1\b', r'\bathlet\b', r'\btournament\b',
    ],
    "markets-finance": [
        r'\bstock\b', r'\bmarket\b', r'\bnasdaq\b', r'\bs&p\b', r'\bsensex\b',
        r'\bnifty\b', r'\bearning\b', r'\bipo\b', r'\bfed\b(?!\s*(?:up|ex))',
        r'\binflation\b', r'\binterest\s*rate\b', r'\brupee\b', r'\bdollar\b',
        r'\binvestor\b', r'\bwall\s*street\b', r'\bgdp\b',
    ],
    "food": [
        r'\bindian\s*(?:food|cuisine|recipe|restaurant|chef|dish|spice)\b',
        r'\bcurry\b', r'\bbiryani\b', r'\bmasala\b', r'\bdosa\b', r'\bsamosa\b',
        r'\bnaan\b', r'\btandoori\b', r'\bchutney\b', r'\bpaneer\b',
    ],
    "nri-world": [
        r'\bnri\b', r'\bdiaspora\b', r'\bindian.?american\b', r'\bindian.?origin\b',
        r'\bpio\b', r'\boci\b(?!\s*card)', r'\bexpat\b',
    ],
}

# Subject-rule guard for the keyword fallback (Kiran, 2026-10-16):
# a diaspora trigger word (NRI, diaspora, expat) must not pull an
# INDIA-SUBJECT story into nri-world — an Indian state name or an
# Indian government/institution marker means India is the actor.
# A person descriptor (Indian-American / Indian-origin) still wins:
# that marks a diaspora person in a foreign role → nri-world.
_INDIA_SUBJECT_MARKERS = [
    r'\bchief minister\b', r'\bprime minister\b', r'\blok sabha\b',
    r'\brajya sabha\b', r'\brbi\b', r'\bsebi\b', r'\bepfo\b', r'\baadhaar\b',
    r'\biit\b', r'\bnew delhi\b', r'\bmodi\b',
    r'\bandhra pradesh\b', r'\barunachal\b', r'\bassam\b', r'\bbihar\b',
    r'\bchhattisgarh\b', r'\bgujarat\b', r'\bharyana\b', r'\bhimachal\b',
    r'\bjharkhand\b', r'\bkarnataka\b', r'\bkerala\b', r'\bmadhya pradesh\b',
    r'\bmaharashtra\b', r'\bmanipur\b', r'\bmeghalaya\b', r'\bmizoram\b',
    r'\bnagaland\b', r'\bodisha\b', r'\bpunjab\b', r'\brajasthan\b',
    r'\bsikkim\b', r'\btamil nadu\b', r'\btelangana\b', r'\btripura\b',
    r'\buttar pradesh\b', r'\buttarakhand\b', r'\bwest bengal\b',
    r'\bjammu\b', r'\bkashmir\b', r'\bladakh\b', r'\bpuducherry\b',
]
_DIASPORA_PERSON_MARKERS = [r'\bindian.?american\b', r'\bindian.?origin\b']

def detect_category(title, description=""):
    """Fast keyword category detection. Returns best category or 'news'."""
    text = (title + " " + description).lower()
    scores = {}
    for cat, patterns in CATEGORY_PATTERNS.items():
        hits = sum(1 for p in patterns if re.search(p, text, re.IGNORECASE))
        if hits:
            scores[cat] = hits
    if scores:
        winner = max(scores, key=scores.get)
        if winner == "nri-world":
            person = any(re.search(p, text, re.IGNORECASE)
                         for p in _DIASPORA_PERSON_MARKERS)
            india_subject = any(re.search(p, text, re.IGNORECASE)
                                for p in _INDIA_SUBJECT_MARKERS)
            if india_subject and not person:
                return "news"
        return winner
    return "news"


# ── Category normalization (module-level so both LLM scorer and main can use) ──
_CAT_NORMALIZE = {
    "lifestyle": "lifestyle-health", "health": "lifestyle-health",
    "finance": "markets-finance", "markets": "markets-finance",
    "market": "markets-finance", "business": "markets-finance",
    "nri": "nri-world", "world": "nri-world",
    "tech": "technology", "cricket": "sports",
    "bollywood": "entertainment", "movies": "entertainment",
    "visa": "immigration", "h1b": "immigration",
}
_VALID_CATS = {"immigration","technology","news","entertainment","sports",
               "markets-finance","nri-world","food","travel","lifestyle-health"}


# ── Diaspora connection gate for entertainment/sports ─────────────────────────
# The LLM frequently ignores prompt instructions and gives score=5 to articles
# in entertainment/sports with zero Indian/diaspora connection. This post-LLM
# keyword gate enforces the editorial policy mechanically: if the headline +
# description lack any Indian/diaspora markers, the score is capped at 2
# (auto-rejected by the existing score < 3 floor).
#
# Cricket is treated as inherently diaspora-relevant per editorial policy.
# Articles with cricket-specific terms pass without needing "India" explicitly.

_DIASPORA_PATTERNS = [re.compile(p, re.IGNORECASE) for p in [
    # Countries & nationalities (word boundary avoids "Indiana")
    r'\bindia\b', r'\bindian\b', r'\bindians\b',
    r'\bpakistan', r'\bbangladesh', r'\bsri\s*lank', r'\bnepal',
    r'\bafghan',
    # Diaspora terms
    r'\bdiaspora\b', r'\bnri\b', r'\bdesi\b', r'\bsouth\s*asian',
    r'\bindo[- ]',
    # Currency / Indian amounts
    r'₹', r'\bcrore', r'\blakh', r'\brupee',
    # Film industries
    r'\bbollywood', r'\btollywood', r'\bkollywood', r'\bmollywood',
    # Indian languages (strong signal for entertainment)
    r'\bhindi\b', r'\btelugu\b', r'\btamil\b', r'\bmalayalam\b',
    r'\bkannada\b', r'\bmarathi\b', r'\bbhojpuri\b', r'\bpunjabi\b',
    # Major Indian cities
    r'\bmumbai\b', r'\bdelhi\b', r'\bkolkata\b', r'\bchennai\b',
    r'\bhyderabad\b', r'\bbengaluru\b', r'\bbangalore\b',
    r'\bpune\b', r'\bjaipur\b', r'\blucknow\b', r'\bahmedabad\b',
    r'\bkochi\b', r'\bgoa\b', r'\bsrinagar\b', r'\bchandigarh\b',
    # Indian sports bodies / leagues
    r'\bbcci\b', r'\bipl\b', r'\bisl\b', r'\bpkl\b',
    r'\bpro\s*kabaddi', r'\bdurand\s*cup', r'\branji\b',
    # Indian regulatory / cultural
    r'\bcbfc\b', r'\bdiwali\b', r'\bholi\b',
    # Multi-sport events where India competes
    r'\bcommonwealth\s*games\b', r'\bcwg\b', r'\basian\s*games\b',
]]

# Cricket is inherently relevant to Indian diaspora per editorial policy.
# These terms bypass the diaspora keyword check for sports articles.
_CRICKET_PATTERNS = [re.compile(p, re.IGNORECASE) for p in [
    r'\bcricket\b', r'\bicc\b', r'\bt20\b', r'\bodi\b',
    r'\bwicket', r'\bbowler', r'\bbatsman', r'\bbattes?man',
    r'\binnings\b', r'\blbw\b', r'\bstumps?\b',
    r'\btest\s*match', r'\btest\s*series',
    r'\brun\s*chase', r'\brun[- ]?rate',
    # Cricket leagues worldwide (Indian diaspora follows cricket globally)
    r'\bcpl\b', r'\bsa20\b', r'\bpsl\b', r'\bbbl\b', r'\blpl\b',
    r'\bthe\s*hundred\b', r'\bbig\s*bash\b',
    # Cricket-specific sources (if source name appears in title/text)
    r'\bcricinfo\b', r'\bcricbuzz\b', r'\bespncric',
]]


def _has_diaspora_connection(title, signals, category):
    """Check if a topic has Indian/diaspora connection.

    Applied as a mechanical gate to entertainment, sports, food, travel, and
    lifestyle-health — categories where the LLM over-scores stories with zero
    Indian connection. nri-world/immigration are diaspora by definition.

    For sports: also accepts cricket-specific terms (cricket is inherently
    relevant to Indian diaspora per editorial policy).

    Checks headline + all signal titles + longest signal description.
    Returns True if connection found, False if not.
    """
    # Build text to scan: headline + best description + all signal titles
    best_desc = ""
    signal_titles = []
    for s in signals:
        d = s.get("description", "")
        if d and len(d) > len(best_desc):
            best_desc = d
        st = s.get("title", "")
        if st:
            signal_titles.append(st)
    text = title + " " + best_desc + " " + " ".join(signal_titles)

    # Check diaspora patterns (applies to both entertainment and sports)
    for pat in _DIASPORA_PATTERNS:
        if pat.search(text):
            return True

    # For sports: also check cricket-specific terms
    if category == "sports":
        for pat in _CRICKET_PATTERNS:
            if pat.search(text):
                return True

    return False

# ── Instagram handle reference for LLM ────────────────────────────────────────
def _build_ig_handle_block():
    """Load IG handles + metadata from DB registry for injection into LLM prompt."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from social_registry import load_registry
    registry = load_registry()
    lines = []
    seen = set()
    for cat, data in registry.items():
        if cat.startswith("_") or not isinstance(data, dict):
            continue
        for group in ("persons", "organizations"):
            kind = "person" if group == "persons" else "org"
            for entry in data.get(group, []):
                ig = entry.get("instagram", "")
                name = entry.get("name", "")
                if not ig or ig in seen:
                    continue
                seen.add(ig)
                covers = entry.get("covers", "")
                meta = f"{name} ({kind}, {cat})"
                if covers:
                    meta += f" — {covers}"
                lines.append(f"@{ig}: {meta}")
    if not lines:
        return ""
    return "\n\nKNOWN INSTAGRAM HANDLES:\n" + "\n".join(lines) + "\n"

_IG_HANDLE_BLOCK = _build_ig_handle_block()

def _build_ig_name_lookup():
    """Build handle→full_name dict from DB registry for post-GPT name verification."""
    from social_registry import get_handle_name_map
    return get_handle_name_map("instagram")

_IG_NAME_LOOKUP = _build_ig_name_lookup()

def _verify_handle_name(handle, headline, handle_type="person"):
    """Reject person handles where the registry name doesn't match the headline.
    Returns True if the handle should be kept, False if rejected."""
    handle_clean = handle.lstrip("@").lower()
    if handle_clean not in _IG_NAME_LOOKUP:
        return True  # unknown handle, can't verify — keep it
    if handle_type != "person":
        return True  # only verify person handles (orgs are matched by topic)
    full_name = _IG_NAME_LOOKUP[handle_clean]
    name_parts = full_name.split()
    if len(name_parts) < 2:
        return True  # single-name person, can't do last-name check
    last_name = name_parts[-1].lower()
    headline_lower = headline.lower()
    # Check if last name appears in headline
    if last_name in headline_lower:
        return True
    # Also check full name
    if full_name.lower() in headline_lower:
        return True
    return False

# ── Event freshness: temporal cue detection (mechanical pre-scan) ─────────────
# Detects phrases in headline/description that indicate the article is about an
# old event (e.g. "announced in June", "meet the founder"). Results are fed as
# evidence to the LLM scoring call — no extra API cost.

_STALE_PATTERNS = [re.compile(p, re.IGNORECASE) for p in [
    r'\b(?:announced|agreed|signed|closed|launched|raised|acquired|invested|struck|sealed|secured|inked|clinched)\s+in\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)\b',
    r'\b(?:last|earlier)\s+(?:month|year|quarter|week)\b',
    r'\b(?:weeks|months)\s+ago\b',
    r'\bhad\s+(?:acquired|invested|raised|announced|agreed|signed|closed|launched)\b',
    r'\b(?:back\s+in|dating\s+back)\b',
]]

_PROFILE_PATTERNS = [re.compile(p, re.IGNORECASE) for p in [
    r'\b(?:meet|who\s+is|get\s+to\s+know)\b',
    r'\b(?:the\s+)?(?:story\s+behind|story\s+of|rise\s+of|journey\s+of)\b',
    r'\b(?:things?\s+(?:to|you\s+should)\s+know)\b',
    r'\b(?:everything\s+(?:you\s+need\s+to|to)\s+know)\b',
]]


def detect_temporal_cues(title, description=''):
    """Scan headline + description for stale-event and profile/retrospective cues.
    Returns (stale_cues: list[str], profile_cues: list[str])."""
    text = f"{title}. {description or ''}".lower()
    stale_cues = [m.group() for p in _STALE_PATTERNS for m in [p.search(text)] if m]
    profile_cues = [m.group() for p in _PROFILE_PATTERNS for m in [p.search(text)] if m]
    return stale_cues, profile_cues


# ── LLM scoring prompt ───────────────────────────────────────────────────────
LLM_PROMPT = """You are the editorial filter for The Videshi, a news site for the Indian diaspora — Indians living in the US, UK, Canada, and Australia.

Your readers are educated professionals who LIVE in these countries. They care about:
- India news, Indian culture, Bollywood, cricket, Indian politics & economy
- Immigration policy (H-1B, green cards, visa rules, deportation)
- Indian-origin people in tech, business, politics, sports, entertainment
- Major US/UK/global news that affects their daily lives — economy, wars, natural disasters, public health, major policy changes, elections
- Indian food, recipes, restaurants, chefs
- Travel relevant to diaspora (Air India, Indian destinations, visa-free countries for Indians)
- Bollywood AND Hollywood entertainment, streaming, celebrity news
- Health, wellness, yoga, Ayurveda, lifestyle with any Indian connection

They are NOT interested in:
- Hyper-local US news (local school board, yard sale, parking meters, small-town crime)
- Minor celebrity gossip with no Indian connection
- Niche bureaucratic/regulatory noise
- Promo codes, coupon roundups, deal listicles, affiliate marketing content

IMPORTANT: Be generous with food, travel, and lifestyle stories — if a story has ANY Indian connection, score it at least 3. For entertainment, require a clear Indian/diaspora connection (Bollywood, Indian-origin talent, India box office) — generic Western entertainment with no Indian link scores 1-2.

SCORING GUIDE (be strict — 5 is rare):
- 5: Breaking must-know news — major immigration policy change, Indian-origin person in global headlines, major India event affecting diaspora, critical public health/safety for US/UK
- 4: Very important — significant industry news with Indian angle, important cultural moment, notable NRI achievement, major market move
- 3: Important — interesting story with clear Indian/diaspora connection
- 2: Moderate — tangential Indian connection or minor story
- 1: Mild — barely relevant
A story about India's domestic car market, Indian college football recruits with no Indian heritage, or US-only local sports with no Indian connection should score 1-2, not 4-5. "Indiana" the US state is NOT the same as "India" the country.

CATEGORY RULES:
- technology = tech industry, startups, AI, cybersecurity, semiconductors, software, hardware. NOT consumer product comparisons, car reviews, or appliance roundups
- sports = stories with genuine Indian/cricket/diaspora connection. US college football, MLB, or NFL stories need a real Indian link (Indian-origin player, team with Indian sponsor) — don't score high just because a school has "Indian" in the name
- markets-finance = US/global markets first (FAANG, banks, Fed, macro). India markets (RBI, Sensex, IPOs) with diaspora investment angle
- entertainment = Bollywood, South Indian cinema, Indian-origin actors/directors/musicians, OTT content with Indian cast or themes, and major Hollywood ONLY when there is a genuine Indian/diaspora connection (Indian-origin star, India box office, Indian remake). Generic Hollywood, Western music acts, WWE/AEW wrestling, Western reality TV, and non-Indian celebrity gossip with zero Indian connection should score 1-2

COVERAGE CLASSIFICATION:
You will receive ALREADY PUBLISHED headlines. For each new topic, classify:
- "new" — Not yet covered. Write it.
- "update" — We published on this, BUT this has a MAJOR new development. Classify as "update" in these cases:
  * The OUTCOME of an anticipated event (e.g. we covered "set to launch" and now the launch SUCCEEDED or FAILED — that's an update, not a duplicate)
  * A major escalation, reversal, or result (court ruling after charges filed, death toll doubling, CEO resigning after investigation, election results after campaign coverage)
  * Any story where the published article was forward-looking/anticipatory and the new topic reports what actually happened
  The bar is HIGH for routine incremental updates, but OUTCOMES of anticipated events are always "update".
- "duplicate" — Already covered with no major new info. Even different wording/angle = duplicate if the SUBSTANCE is the same. DEFAULT when a published headline covers the same event AND neither is anticipatory vs outcome.
  CHECK THE "similar already-published" HEADLINES FIRST for every topic — they are the published stories most likely to cover the same event. Paraphrases count: "safety net" vs "grace period", "shot dead by stalker" vs "stalked for months, shot dead", "fixing Xbox" vs "executive now runs Xbox" are the SAME substance. When in doubt between "new" and "duplicate" on a similar-headline match, choose "duplicate".

WITHIN-BATCH duplicates: if two topics in this batch cover the same event, mark all but the most important as "duplicate".

CATEGORY ASSIGNMENT:
Also assign the best category for each topic:
immigration, technology, entertainment, sports, markets-finance, food, travel, lifestyle-health, nri-world, news

CATEGORY RULES — prevent common misclassification:
- THE SUBJECT RULE for "news" vs "nri-world" (Kiran's taxonomy, 2026-10-16): ask WHO the story is about — India itself, or the world outside India?
- "news" (the site's INDIA tab) = INDIA IS THE SUBJECT. The story happens in India, OR India / the Indian government / an Indian state government / Indian institutions (courts, RBI, ministries, IITs, Indian agencies) are the actor — wherever they act (Modi at the UN, Jaishankar in the UAE = news), OR India is the DIRECT OBJECT of a foreign action (US tariffs imposed ON India, sanctions ON India, a ruling against India = news). India merely having stakes in a foreign event does NOT make India the subject — a US election's implications for India is nri-world (the subject is the US election), and Indian victims in a foreign incident are nri-world unless an Indian authority is acting in the story. An Indian state government's policy is news even when its beneficiaries are NRIs (a Kerala CM's NRI-welfare policy = news — the actor is an Indian government).
- "nri-world" (the site's WORLD tab) = EVERYTHING OUTSIDE INDIA. Diaspora life abroad (Indian-origin people/communities in foreign countries, diaspora organizations, cultural identity abroad) AND general world news — US/global politics, wars not involving India, foreign crime/disasters — whether or not it touches India. A person of Indian origin acting in a FOREIGN role is nri-world (a US congresswoman of Indian origin = nri-world; she is a US official). A private Indian citizen abroad in a personal story (a crime victim, a jailed tourist) is nri-world; the Indian GOVERNMENT acting on their behalf (a minister announcing seafarers' rescue) is news.
- NOTHING defaults to "news". A big foreign story with no India subject is "nri-world", never "news" just because it is important. When in doubt between "news" and "nri-world", name the subject in your reason: if the subject is India/Indian-state actors, "news"; if the subject is a foreign actor, a diaspora person/community, or a foreign place, "nri-world".
- "box office" = entertainment (NOT immigration, even though it contains "office")
- "ICE" = immigration ONLY when referring to Immigration and Customs Enforcement. "ice cream", "icy conditions" = NOT immigration
- "OPT" = immigration ONLY when referring to Optional Practical Training. "opt out", "opted", "option" = NOT immigration
- "apple" = technology ONLY when referring to Apple Inc. "apple pie", "apple cider" = food
- "streaming" = entertainment for Netflix/Disney+/etc. "streaming data" = technology
- Do NOT classify by substring matches. Read the full headline meaning.

For each topic, provide:
1. "relevant": true/false
2. "score": 1-5 importance (5=breaking everyone-must-know, 4=very important, 3=important, 2=moderate, 1=mild)
3. "coverage": "new" | "update" | "duplicate"
4. "category": one of the categories above
5. "reason": 1-sentence explanation
6. "kids_relevant": true ONLY if the story is specifically about K-12 education, youth competitions (spelling bee, science olympiad, math competitions, robotics), Indian-American kids' achievements, or education policy directly affecting school-age children. NOT for: student visa/immigration news, college admissions, crime involving minors, or generic "student" mentions.
7. "ig_handles": array of objects for ALL Instagram handles directly connected to this story.
Each object: {"handle": "@x", "type": "person" or "org", "keywords": ["word1", "word2", "word3"]}
- type: "person" for individuals, "org" for everything else (companies, teams, leagues, govt bodies)
- keywords: 3-5 words likely to appear in that handle's IG caption about this topic (not news headline words)

WHO TO INCLUDE:
- People directly mentioned in or central to the story
- Organizations, teams, leagues, or brands directly involved
- Entities that would likely POST ABOUT this specific event (e.g. @premierleague for a football legend's death, @nasa for a space launch)

WHO TO EXCLUDE:
- Handles only thematically related ("article about CEOs" does NOT mean suggest random CEO handles)
- Handles with no direct connection to the specific story
- Do NOT match on partial name similarity — the person/org must be the SAME entity in the article (e.g. do NOT suggest @arvindkejriwal for an article about "Arvind Ramanathan")

Pick from KNOWN HANDLES when possible. The list is NOT exhaustive — suggest new handles if you are CERTAIN the person/org has an active IG and you know the exact handle. When in doubt, leave it out. Return up to 5, most relevant first. Return [] if none.

EVENT TIMING — CRITICAL:
For each topic, determine WHEN the underlying event actually occurred, not when the article was published.
- If the article says "announced in June" or "agreed last month" or "weeks ago", the event_date is that past date, NOT today.
- If the article is a profile ("meet the founder", "who is", "story behind"), story_mode is "retrospective" and event_date is when the original event occurred.
- If the article reports something happening TODAY or within the last 48 hours with no backward-looking language, event_date is null (same-day).
- A retrospective/profile with NO new development is NOT the same as breaking news, even if the person or company is highly relevant.

8. "event_date": ISO date or partial date ("2026-06-15", "2026-06", "2026-Q2") of when the lead event actually occurred. null if genuinely breaking/same-day news.
9. "story_mode": "new_event" | "major_update" | "retrospective" | "explainer" — classify the article's framing
10. "new_development": If story_mode is "major_update", one sentence describing what is specifically new. null otherwise.

Respond as JSON: {"results": [{"id": 1, "relevant": true, "coverage": "new", "score": 4, "category": "technology", "kids_relevant": false, "reason": "...", "ig_handles": [{"handle": "@sundarpichai", "type": "person", "keywords": ["google", "ceo", "ai"]}, {"handle": "@google", "type": "org", "keywords": ["google", "ai", "search"]}], "event_date": null, "story_mode": "new_event", "new_development": null},...]}\n"""

MERGE_PROMPT = """You are grouping news headlines that cover the SAME underlying story or event.

Two headlines cover the same story if they report on the same event, announcement, ruling, development,
or situation — even if worded completely differently.

Given the numbered headlines below, return groups of IDs that cover the SAME story.
Only group headlines you are CONFIDENT cover the same event. When in doubt, keep separate.

Return JSON: {"groups": [[1, 5], [3, 8, 12], ...]}
Headlines not in any group are unique stories. Empty groups array if no merges found.
"""


def llm_score_topics(topics_with_signals, recent_articles):
    """Batch-score topics via GPT-4o-mini. Returns dict of topic_index -> result."""
    if not topics_with_signals or (not OPENAI_KEY and not GOOGLE_AI_KEY):
        return {}

    # Build published context
    published_block = ""
    if recent_articles:
        pub_lines = [f"- {a.get('headline', '')}" for a in recent_articles[:150]]
        published_block = "\n\nALREADY PUBLISHED HEADLINES:\n" + "\n".join(pub_lines)

    BATCH_SIZE = 50
    all_results = {}
    total_cost = 0.0

    def score_batch(batch_start, batch):
        lines = []
        for i, t in enumerate(batch):
            title = t["canonical_title"]
            sig_count = t.get("signal_count", 1)
            source_count = len(set(s.get("source_name", "") for s in t.get("signals", [])))
            desc = ""
            for s in t.get("signals", []):
                if s.get("description") and len(s["description"]) > len(desc):
                    desc = s["description"]
            desc_part = f" | {desc[:150]}" if desc else ""
            line = f"{i+1}. {title[:120]}{desc_part} [signals: {sig_count}, sources: {source_count}]"
            # Pin the most similar already-published headlines so the LLM checks
            # the right candidates for duplicate/update instead of scanning 150.
            _sim = t.get("_similar_published") or []
            if _sim:
                line += " | similar already-published: " + " / ".join(f'"{h}"' for h in _sim)
            # Append temporal cue evidence if detected
            stale_cues, profile_cues = detect_temporal_cues(title, desc)
            if stale_cues or profile_cues:
                cue_parts = stale_cues + profile_cues
                line += f" [TEMPORAL CUES: {', '.join(repr(c) for c in cue_parts)}]"
            lines.append(line)

        payload = {
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": LLM_PROMPT + _IG_HANDLE_BLOCK + published_block + "\n\nTOPICS TO EVALUATE:\n" + "\n".join(lines)}],
            "response_format": {"type": "json_object"},
            "max_tokens": max(len(batch) * 130, 2000),
            "temperature": 0,
        }

        content, usage, error = llm_call(payload, label=f"score_{batch_start}", timeout=50)
        cost = 0
        if usage:
            cost = usage.get("prompt_tokens", 0) * 0.15 / 1_000_000 + usage.get("completion_tokens", 0) * 0.6 / 1_000_000

        if error:
            # Retry once
            time.sleep(2)
            content, usage2, error = llm_call(payload, label=f"score_{batch_start}_retry", timeout=60)
            if usage2:
                cost += usage2.get("prompt_tokens", 0) * 0.15 / 1_000_000 + usage2.get("completion_tokens", 0) * 0.6 / 1_000_000

        if error and GOOGLE_AI_KEY:
            # Fallback to Gemini 2.5 Flash
            gemini_prompt = payload["messages"][0]["content"]
            content, usage_g, error = gemini_llm_call(gemini_prompt, max_tokens=max(len(batch) * 130, 2000), label=f"gemini_score_{batch_start}", timeout=60)

        if error:
            return batch_start, {}, cost, error

        results = {}
        for item in content.get("results", []):
            if not isinstance(item, dict):
                continue  # malformed LLM item (e.g. bare string) — skip, never crash
            idx = item.get("id", 0) - 1
            if 0 <= idx < len(batch):
                global_idx = batch_start + idx
                coverage = item.get("coverage", "new")
                if item.get("duplicate", False) and coverage == "new":
                    coverage = "duplicate"
                # Normalize common LLM category mistakes
                raw_cat = item.get("category", "news")
                _CAT_NORMALIZE = {
                    "lifestyle": "lifestyle-health", "health": "lifestyle-health",
                    "finance": "markets-finance", "markets": "markets-finance",
                    "market": "markets-finance", "business": "markets-finance",
                    "nri": "nri-world", "world": "nri-world",
                    "tech": "technology", "cricket": "sports",
                    "bollywood": "entertainment", "movies": "entertainment",
                    "visa": "immigration", "h1b": "immigration",
                }
                _VALID_CATS = {"immigration","technology","news","entertainment","sports",
                               "markets-finance","nri-world","food","travel","lifestyle-health"}
                norm_cat = _CAT_NORMALIZE.get(raw_cat, raw_cat)
                if norm_cat not in _VALID_CATS:
                    norm_cat = "news"
                results[global_idx] = {
                    "relevant": item.get("relevant", True),
                    "coverage": coverage,
                    "score": item.get("score", 1) if item.get("relevant", True) else 0,
                    "category": norm_cat,
                    "reason": item.get("reason", ""),
                    "kids_relevant": item.get("kids_relevant", False),
                    "ig_handles": item.get("ig_handles", []),
                    "event_date": item.get("event_date"),
                    "story_mode": item.get("story_mode", "new_event"),
                    "new_development": item.get("new_development"),
                }
        return batch_start, results, cost, None

    batches = [(i, topics_with_signals[i:i+BATCH_SIZE]) for i in range(0, len(topics_with_signals), BATCH_SIZE)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(score_batch, start, batch) for start, batch in batches]
        done = 0
        for f in as_completed(futures):
            batch_start, results, cost, error = f.result()
            done += 1
            total_cost += cost
            if error:
                print(f"  ⚠ Batch {batch_start//BATCH_SIZE + 1}: {error}")
            else:
                all_results.update(results)
            if done % 5 == 0 or done == len(batches):
                print(f"  Progress: {done}/{len(batches)} batches (${total_cost:.4f})")

    print(f"  Total LLM scored: {len(all_results)}/{len(topics_with_signals)} (${total_cost:.4f})")
    return all_results


# ── Event freshness gate ──────────────────────────────────────────────────────
def apply_event_freshness_gate(llm_result, topic_title):
    """Reject stale events repackaged as new articles.

    Returns:
        'pass'         — genuinely new or can't determine, let through
        'reject_stale' — old event + retrospective/explainer + no new development
    """
    event_date_str = llm_result.get("event_date")
    story_mode = llm_result.get("story_mode", "new_event")
    new_dev = llm_result.get("new_development")

    # No event date or genuinely new event → pass
    if not event_date_str or story_mode == "new_event":
        return "pass"

    # Major update with an actual new development → always pass
    if story_mode == "major_update" and new_dev:
        return "pass"

    # Try to parse the event date
    try:
        import dateparser
        event_dt = dateparser.parse(str(event_date_str), settings={"PREFER_DATES_FROM": "past"})
    except Exception:
        event_dt = None

    if not event_dt:
        return "pass"

    age_days = (NOW - event_dt.replace(tzinfo=timezone.utc if event_dt.tzinfo is None else event_dt.tzinfo)).days

    # Old event (>14 days) + retrospective/explainer + no new development → reject
    if age_days > 14 and story_mode in ("retrospective", "explainer") and not new_dev:
        return "reject_stale"

    return "pass"


# ── Category starvation floor (Kiran, 2026-12-16) ────────────────────────────
# Freshness windows (hours) mirror the site monitor (videshi-site-monitor
# cron §8): a category whose newest published article is older than its
# window is STARVED. lifestyle-health was widened 72h→168h on 2026-11-14
# under the quality-first posture. (videshi-health.py still carries 72h
# for lifestyle-health — the monitor's 168h governs here.)
CATEGORY_FRESHNESS_HOURS = {
    "news": 24, "entertainment": 36, "sports": 48, "technology": 48,
    "markets-finance": 48, "nri-world": 48, "immigration": 72,
    "lifestyle-health": 168, "travel": 168, "food": 168,
}
MAX_FLOOR_ADDITIONS = 3  # candidate list may grow by ≤1 per starved category


def fetch_category_last_published():
    """Newest published_at per category from p2_articles (status=published).

    Reads the newest 1000 published rows — any category absent from that
    window is far beyond every freshness window anyway. Returns None when
    the fetch fails (the floor must never guess staleness from no data).
    """
    rows = sb_get("p2_articles", {
        "select": "category,published_at",
        "status": "eq.published",
        "order": "published_at.desc",
    }, range_header="0-999")
    if not isinstance(rows, list):
        return None
    last = {}
    for r in rows:
        cat = r.get("category")
        ts = r.get("published_at")
        if cat and ts and cat not in last:
            try:
                last[cat] = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            except ValueError:
                pass
    return last


def apply_starvation_floor(balanced, scored, dedup_dropped_ids, last_published, now):
    """Reserve one slot per starved category for its best gate-passing candidate.

    A category is starved when its newest published article is older than
    its CATEGORY_FRESHNESS_HOURS window (or it has never published). For
    each starved category (most stale first):
      - if the candidate list already carries the category, mark its
        highest-scoring candidate as the floor pick;
      - else, if a gate-passing candidate for the category was cut ONLY by
        the per-category caps, restore the highest-scoring one (at most
        MAX_FLOOR_ADDITIONS restorations);
      - else reserve nothing — the floor never forces a sub-gate story.
    Eligibility is strict: `scored` holds only candidates that passed every
    scoring gate (relevance, coverage, diaspora gate, score floor ≥3,
    event-freshness gate, hard/entity dedup), and ids in dedup_dropped_ids
    (cut by the final LLM dedup or the same-day dedup) are NOT eligible.

    Returns (balanced, notes, restored_ids). Mutates the picked candidate
    dicts (adds floor_pick/floor_reason); restored_ids' topic statuses are
    the caller's to flip back from "rejected" to "selected".
    """
    starved = []
    for cat, window in CATEGORY_FRESHNESS_HOURS.items():
        last = last_published.get(cat)
        hours = float("inf") if last is None else (now - last).total_seconds() / 3600.0
        if hours > window:
            starved.append((cat, hours, window))
    starved.sort(key=lambda x: x[1], reverse=True)

    balanced = list(balanced)
    in_balanced = {c["topic_id"] for c in balanced}
    notes = []
    restored = []
    for cat, hours, window in starved:
        if hours == float("inf"):
            reason = "category stale (never published)"
            stale_txt = "never published"
        else:
            reason = f"category stale {hours:.0f}h"
            stale_txt = f"{hours:.0f}h stale (window {window}h)"
        def _rank(c):
            return (c.get("llm_score", 1), c.get("newest_signal", ""),
                    c.get("signal_count", 1))

        existing = [c for c in balanced if c["category"] == cat]
        if existing:
            pick = max(existing, key=_rank)
            pick["floor_pick"] = True
            pick["floor_reason"] = reason
            notes.append(f"🌾 Floor pick [{cat}] ({stale_txt}): "
                         f"'{pick['title'][:70]}' (score {pick.get('llm_score')}) — already in list, marked")
            continue
        if len(restored) >= MAX_FLOOR_ADDITIONS:
            notes.append(f"🌾 Floor [{cat}] ({stale_txt}): addition cap "
                         f"({MAX_FLOOR_ADDITIONS}) reached — no slot reserved")
            continue
        eligible = [c for c in scored
                    if c["category"] == cat
                    and c["topic_id"] not in in_balanced
                    and c["topic_id"] not in dedup_dropped_ids]
        if eligible:
            pick = max(eligible, key=_rank)
            pick["floor_pick"] = True
            pick["floor_reason"] = reason
            balanced.append(pick)
            in_balanced.add(pick["topic_id"])
            restored.append(pick["topic_id"])
            notes.append(f"🌾 Floor pick [{cat}] ({stale_txt}): "
                         f"'{pick['title'][:70]}' (score {pick.get('llm_score')}) — restored from cap cut")
        else:
            notes.append(f"🌾 Floor [{cat}] ({stale_txt}): no gate-passing candidate this run — nothing reserved")
    return balanced, notes, restored


PANELS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "category-panels.json")


def apply_panel_picks(balanced):
    """Step 6d — source-panel lane (pilot: immigration, Kiran 2026-12-24).

    A category panel (pipeline/category-panels.json) names the authorities
    that don't miss anything in that beat — top specialist firms plus the
    official primary source. A panel member is an ENTITY with channels
    (rss/domain/instagram/threads/youtube/x); this lane matches on the
    entity's domain (against source_urls / all_signals URLs) OR on a
    signal's source name matching the member name. Candidates in a panel
    category matched to a panel member are the category's must-cover items:
    the highest-scoring ones, up to the panel's max_panel_picks_per_run,
    are marked panel_pick/panel_sources so the writer claims them before
    unmarked candidates — the same flag-only treatment as floor picks.
    This changes NO score, gate, cap, threshold, or list order; it only
    flags. A missing or unreadable panels file makes this a no-op.
    Mutates the picked candidate dicts; returns the count marked.
    """
    try:
        with open(PANELS_PATH) as fh:
            panels = json.load(fh)
    except (OSError, ValueError):
        return 0

    def _norm_name(s):
        return re.sub(r"[^a-z0-9]+", "", (s or "").lower())

    marked = 0
    for cat, cfg in panels.items():
        if cfg.get("mode") != "live":
            print(f"  Panel [{cat}]: mode={cfg.get('mode')!r} — lane "
                  f"inactive, not marking")
            continue
        sources = cfg.get("sources") or []
        if not sources:
            continue
        limit = cfg.get("max_panel_picks_per_run", 3)

        def _matched_names(c):
            urls = [u.lower() for u in (c.get("source_urls") or [])]
            urls += [(s.get("url") or "").lower()
                     for s in (c.get("all_signals") or [])]
            sig_names = [_norm_name(s.get("source"))
                         for s in (c.get("all_signals") or [])]
            names = []
            for src in sources:
                if src.get("panel_role") == "tipoff":
                    # Tip-off-only member (e.g. Fragomen, demoted 2026-12-24:
                    # no machine-readable feed, social-only monitoring):
                    # its channels stay tracked for coverage/audit, but it
                    # never earns a guaranteed panel_pick lane marking.
                    continue
                channels = src.get("channels") or {}
                dom = (channels.get("domain") or src.get("domain")
                       or "").lower()
                member = _norm_name(src.get("name"))
                hit = bool(dom) and any(dom in u for u in urls)
                if not hit and len(member) >= 4:
                    hit = any(sn and (sn == member or member in sn
                                      or sn in member)
                              for sn in sig_names)
                if hit:
                    names.append(src.get("name", dom))
            return names

        pool = []
        for c in balanced:
            if c.get("category") != cat:
                continue
            names = _matched_names(c)
            if names:
                pool.append((c, names))
        pool.sort(key=lambda cn: (cn[0].get("llm_score", 1),
                                  cn[0].get("newest_signal", ""),
                                  cn[0].get("signal_count", 1)),
                  reverse=True)
        for c, names in pool[:limit]:
            c["panel_pick"] = True
            c["panel_sources"] = names
            marked += 1
            print(f"  🏛 Panel pick [{cat}]: '{c['title'][:70]}' "
                  f"(score {c.get('llm_score')}) — via {', '.join(names)}")
    return marked


FOLLOWUP_PER_CAT_CAP = 2


def apply_followup_lane(balanced, now=None):
    """Step 6e — story-chain follow-up lane (Kiran, 2026-12-25).

    Open beats in the story-chain register (pipeline/story_followups.py)
    whose due date has arrived are INJECTED as priority candidates,
    carrying the entity, the beat type and the previous stage's slug, so
    the writer claims them first within their category — the register,
    not the news cycle, decides that a follow-up is owed (King's Dec 23
    advance-booking piece sat stale through release day because nothing
    was assigned to look for the review / Day 1 numbers). Additive
    only: no existing candidate's score, gate, cap or order changes;
    at most FOLLOWUP_PER_CAT_CAP injected candidates per category.
    A beat whose story was already published today (the writer may
    have covered it from a regular candidate, without the follow-up
    markers that close the beat) is skipped — see
    _followup_published_today.
    A missing or unreadable register makes this a no-op.
    Mutates `balanced`; returns the count injected.
    """
    try:
        import story_followups as sf
    except Exception:
        return 0
    try:
        reg = sf.load_register()
        due = sf.due_beats(reg, (now or NOW).date())
    except Exception:
        return 0
    injected = 0
    per_cat = {}
    today_tokens = None  # lazy: fetched only when a beat is due
    for entry, beat in due:
        cat = entry.get("category")
        if not cat or per_cat.get(cat, 0) >= FOLLOWUP_PER_CAT_CAP:
            continue
        label = sf.beat_label(beat["type"])
        if today_tokens is None:
            today_tokens = _published_today_tokens(now)
        if _followup_published_today(entry["entity"], label,
                                      today_tokens):
            print(f"  🔗 Follow-up [{cat}]: '{entry['entity']}' — "
                  f"{label} already published today, skipped")
            continue
        prev = sf.previous_stage(entry, beat["type"])
        prev_slug = prev.get("published_slug") if prev else None
        hint = sf.BEAT_HINTS.get(beat["type"], "")
        balanced.append({
            "topic_id": None,
            "title": f"{entry['entity']} — {label} (story follow-up)",
            "category": cat,
            "llm_score": 5,
            "coverage": "update",
            "description": (
                f"Story-chain follow-up owed for {entry['entity']}: "
                f"{label}, due {beat.get('due_date')}. Previous stage: "
                f"{prev_slug or 'none published yet'}. Write this beat "
                f"to the full standard and carry followup_of/"
                f"followup_beat in the article JSON (see "
                f"V3-WRITER-INSTRUCTIONS.md §3e1)."
                + (f" {hint}" if hint else "")),
            "event_date": beat.get("due_date"),
            "story_mode": "followup",
            "new_development": label,
            "source_urls": ([f"/articles/{prev_slug}"] if prev_slug
                            else []),
            "all_signals": [],
            "signal_count": 0,
            "source_diversity": 0,
            "source_types": [],
            "ig_handles": [],
            "kids_relevant": False,
            "llm_reason": ("Story-chain follow-up due "
                           f"{beat.get('due_date')} — registered beat, "
                           "not LLM-scored."),
            "followup_pick": True,
            "followup_entity": entry["entity"],
            "followup_beat": beat["type"],
            "followup_due_date": beat.get("due_date"),
            "previous_slug": prev_slug,
        })
        per_cat[cat] = per_cat.get(cat, 0) + 1
        injected += 1
        print(f"  🔗 Follow-up [{cat}]: '{entry['entity']}' — {label} "
              f"(due {beat.get('due_date')}, previous: "
              f"{prev_slug or '—'})")
    return injected


SITE_CATEGORIES = {
    "news", "immigration", "technology", "entertainment", "sports",
    "markets-finance", "nri-world", "food", "travel", "lifestyle-health",
}

AUDIT_MISS_CAP = 2
AUDIT_MISS_MAX_AGE_HOURS = 48
AUDIT_MISS_MAX_INJECTIONS = 2
AUDIT_MISS_PUBLISHED_WINDOW_DAYS = 7
AUDIT_MISSES_PATH = os.path.join(STATE_DIR, "audit-misses.json")
AUDIT_INJECT_STATE_PATH = os.path.join(STATE_DIR, "audit-miss-injections.json")
AUDIT_MATCH_THRESHOLD = 0.35  # same Jaccard bar the audit itself uses

_AUDIT_STOPWORDS = {
    "the", "a", "an", "of", "for", "to", "in", "on", "and", "as", "by",
    "at", "from", "with", "or", "is", "are", "be", "it", "its", "this",
    "that", "after", "before", "over", "under", "about", "into", "new",
}


def _audit_tokens(title):
    toks = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {t for t in toks if t not in _AUDIT_STOPWORDS and len(t) > 1}


def _audit_jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _published_today_tokens(now=None):
    """Token sets of every headline published TODAY (UTC calendar
    day of `now`), across ALL categories — the same-day re-serve
    guard shared by the injection lanes (Steps 6e/6f/6g).

    The lanes inject from state computed earlier in the day (the
    audit's misses file, the deadline watcher's candidate file, the
    story-chain register). When the writer has already published the
    story that same day — from any lane or a regular candidate —
    re-injecting it wastes a priority slot: the downstream dedup
    catches it, but the slot is gone (2026-12-27: the Fresno
    consular-camp deadline, published in the morning, was re-served
    to the evening run from the stale watcher file). Each lane's own
    dedupe only sees its own paperwork, never the day's actual
    output; this check does. Returns [] when the fetch fails — the
    guard must never take the selector down, and the lanes' existing
    dedupes still apply.
    """
    now = now or NOW
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = sb_get("p2_articles", {
        "select": "headline",
        "status": "eq.published",
        "published_at": f"gte.{day_start.isoformat()}",
        "order": "published_at.desc",
        "limit": "300",
    })
    if not isinstance(rows, list):
        return []
    return [_audit_tokens(r.get("headline", "")) for r in rows]


def _matches_published_today(toks, today_tokens):
    """Title-token Jaccard match against today's published
    headlines (same AUDIT_MATCH_THRESHOLD bar as the other dedupes)."""
    return any(_audit_jaccard(toks, pt) >= AUDIT_MATCH_THRESHOLD
               for pt in today_tokens)


def _followup_published_today(entity, label, today_tokens):
    """Same-day guard for the follow-up lane, whose candidate
    titles are synthetic ('<entity> — <label> (story follow-up)')
    and cannot Jaccard-match a real headline. A beat counts as
    already published today when a headline from today names the
    entity (all its tokens) and at least half the beat label's
    tokens — the review and the Day 1 numbers for the same film
    stay distinguishable by their label tokens."""
    etoks = _audit_tokens(entity)
    ltoks = _audit_tokens(label)
    if not etoks or not ltoks or not today_tokens:
        return False
    for pt in today_tokens:
        if etoks <= pt and 2 * len(ltoks & pt) >= len(ltoks):
            return True
    return False


def _audit_miss_key(item):
    raw = (f"{item.get('category', '')}|"
           f"{re.sub(r'[^a-z0-9]+', ' ', (item.get('topic') or '').lower()).strip()}")
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def apply_audit_miss_lane(balanced, now=None):
    """Step 6f — audit-miss lane (Kiran, 2026-12-26).

    The daily panel coverage audit (panel-coverage-audit.py) finds
    stories the panel or the external benchmark carried that we did
    NOT cover, and writes them to pipeline/.state/audit-misses.json.
    Until this lane existed those findings died in the audit report —
    the King re-cut story sat in the audit's Variety feed and never
    reached the writer. Fresh (<48h) misses are INJECTED here as
    candidates tagged audit_miss, at most AUDIT_MISS_CAP per run,
    carrying the originating source URL as one lead — the audit is a
    pointer, not a source, and the writer's ≥2-source gate and full
    checklist apply unchanged. An item is injected at most
    AUDIT_MISS_MAX_INJECTIONS times (tracked in
    .state/audit-miss-injections.json), then it expires. Items that
    match an article published in the last 7 days (the audit's own
    Jaccard ≥ 0.35 title match) or a candidate already in this run are
    skipped. Additive only: no existing candidate's score, gate, cap
    or order changes. A missing/unreadable misses file is a no-op.
    Mutates `balanced`; returns the count injected.
    """
    now = now or NOW
    try:
        with open(AUDIT_MISSES_PATH) as fh:
            data = json.load(fh)
        items = data.get("items", []) if isinstance(data, dict) else data
    except (OSError, ValueError):
        return 0
    if not isinstance(items, list) or not items:
        return 0

    state = {}
    try:
        with open(AUDIT_INJECT_STATE_PATH) as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            state = loaded
    except (OSError, ValueError):
        state = {}

    fresh = []
    for item in items:
        if not isinstance(item, dict) or not item.get("topic"):
            continue
        if item.get("category") not in SITE_CATEGORIES:
            # Defensive: a mis-invoked audit run (e.g. its known
            # --category/--hours arg collision) can write misses under
            # a bogus category — those must never reach the writer.
            continue
        try:
            detected = datetime.fromisoformat(
                str(item.get("detected_at", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if detected.tzinfo is None:
            detected = detected.replace(tzinfo=timezone.utc)
        age_h = (now - detected).total_seconds() / 3600.0
        if age_h < 0 or age_h > AUDIT_MISS_MAX_AGE_HOURS:
            continue
        key = _audit_miss_key(item)
        if state.get(key, {}).get("count", 0) >= AUDIT_MISS_MAX_INJECTIONS:
            continue
        fresh.append((detected, key, item))
    if not fresh:
        return 0
    fresh.sort(key=lambda t: t[0], reverse=True)

    # Published-headline token sets per category (dedupe target).
    pub_cache = {}

    def _published_tokens(cat):
        if cat in pub_cache:
            return pub_cache[cat]
        cutoff = (now - timedelta(days=AUDIT_MISS_PUBLISHED_WINDOW_DAYS)
                  ).isoformat()
        rows = sb_get("p2_articles", {
            "select": "headline",
            "status": "eq.published",
            "category": f"eq.{cat}",
            "published_at": f"gte.{cutoff}",
            "order": "published_at.desc",
            "limit": "200",
        })
        toks = ([_audit_tokens(r.get("headline", "")) for r in rows]
                if isinstance(rows, list) else [])
        pub_cache[cat] = toks
        return toks

    balanced_tokens = [_audit_tokens(c.get("title", "")) for c in balanced]
    # Same-day guard (2026-12-28): the 7-day check above is
    # per-category; a story published TODAY under a different
    # category than the miss's would slip past it. Check today's
    # headlines across all categories too.
    today_tokens = _published_today_tokens(now)

    # Selection order: freshest first, but at most one item per source
    # per run in the first pass — a single panel member's firehose
    # (e.g. Variety's general-entertainment feed) must not crowd out
    # the other sources' misses; a second pass fills any free slot.
    ordered, deferred = [], []
    seen_sources = set()
    for entry_tuple in fresh:
        src = (entry_tuple[2].get("source_name") or "").lower()
        if src and src in seen_sources:
            deferred.append(entry_tuple)
        else:
            seen_sources.add(src)
            ordered.append(entry_tuple)
    ordered.extend(deferred)

    injected = 0
    state_changed = False
    for detected, key, item in ordered:
        if injected >= AUDIT_MISS_CAP:
            break
        cat = item.get("category") or ""
        topic = item["topic"]
        toks = _audit_tokens(topic)
        if any(_audit_jaccard(toks, pt) >= AUDIT_MATCH_THRESHOLD
               for pt in _published_tokens(cat)):
            print(f"  🔍 Audit miss [{cat}] already covered, skipped: "
                  f"'{topic[:70]}'")
            continue
        if _matches_published_today(toks, today_tokens):
            print(f"  🔍 Audit miss [{cat}] already published today, "
                  f"skipped: '{topic[:70]}'")
            continue
        if any(_audit_jaccard(toks, bt) >= AUDIT_MATCH_THRESHOLD
               for bt in balanced_tokens):
            print(f"  🔍 Audit miss [{cat}] already a candidate this "
                  f"run, skipped: '{topic[:70]}'")
            continue
        src_name = item.get("source_name", "")
        src_url = item.get("source_url", "")
        balanced.append({
            "topic_id": None,
            "title": topic,
            "category": cat,
            "llm_score": 5,
            "coverage": "new",
            "description": (
                f"Panel coverage audit found this story via "
                f"{src_name or 'a panel source'} that we have not "
                f"covered: {topic}. The audit is a pointer, not a "
                f"source — research the story fresh; the audit source "
                f"URL is one lead and the ≥2-source gate applies as "
                f"usual."),
            "event_date": detected.date().isoformat(),
            "story_mode": "new_event",
            "new_development": "audit miss",
            "source_urls": [src_url] if src_url else [],
            "all_signals": ([{"title": topic, "url": src_url,
                              "source": src_name}] if src_url else []),
            "signal_count": 1 if src_url else 0,
            "source_diversity": 1 if src_url else 0,
            "source_types": ["audit"],
            "ig_handles": [],
            "kids_relevant": False,
            "llm_reason": (f"Panel coverage audit miss via "
                           f"{src_name or 'panel'} (detected "
                           f"{detected.date().isoformat()}) — not "
                           f"LLM-scored."),
            "audit_miss": True,
            "audit_miss_source": src_name,
            "audit_miss_url": src_url,
            "audit_miss_detected_at": item.get("detected_at"),
            "audit_miss_key": key,
        })
        balanced_tokens.append(toks)
        entry = state.setdefault(key, {"count": 0})
        entry["count"] = entry.get("count", 0) + 1
        entry["topic"] = topic
        entry["last_injected_at"] = now.isoformat()
        state_changed = True
        injected += 1
        print(f"  🔍 Audit-miss [{cat}]: '{topic[:70]}' "
              f"(via {src_name or 'panel'}, injection "
              f"{entry['count']}/{AUDIT_MISS_MAX_INJECTIONS})")

    if state_changed and not DRY_RUN:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = AUDIT_INJECT_STATE_PATH + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(state, fh, indent=2)
            os.replace(tmp, AUDIT_INJECT_STATE_PATH)
        except OSError as e:
            print(f"  ⚠ Audit-miss injection state save failed: {e}")
    return injected


DEADLINE_CAP = 2
DEADLINE_FILE_MAX_AGE_HOURS = 36
DEADLINE_CANDIDATES_PATH = os.path.join(STATE_DIR, "deadline-candidates.json")


def apply_deadline_lane(balanced, now=None):
    """Step 6g — diaspora deadline lane (Kiran, 2026-12-26).

    pipeline/deadline_watch.py (daily cron videshi-deadline-watch)
    computes uncovered diaspora deadlines ≤14 days out from
    pipeline/deadline-registry.json and writes ready-made candidates
    to .state/deadline-candidates.json, tagged deadline_watch with
    days_remaining. This lane injects them (cap DEADLINE_CAP per run)
    when the watcher file is fresh (<36h). Deadline stories previously
    never entered the pipeline at all — the Dec 31, 2026 belated-ITR
    and OCI-waiver deadlines were both surfaced by the Muse Feed, not
    by us. The candidate carries the PRIMARY source URL; the writer
    verifies the date and rules against it and the usual gates apply
    unchanged. Deduped against candidates already in this run by
    deadline_id and by title match, and against today's published
    headlines (the same-day guard — the watcher file predates the
    day's writing). Additive only. A missing, stale or
    unreadable watcher file is a no-op. Mutates `balanced`; returns
    the count injected.
    """
    now = now or NOW
    try:
        with open(DEADLINE_CANDIDATES_PATH) as fh:
            data = json.load(fh)
        generated = datetime.fromisoformat(
            str(data.get("generated_at", "")).replace("Z", "+00:00"))
        if generated.tzinfo is None:
            generated = generated.replace(tzinfo=timezone.utc)
        age_h = (now - generated).total_seconds() / 3600.0
        if age_h < 0 or age_h > DEADLINE_FILE_MAX_AGE_HOURS:
            print(f"  Deadline file stale ({age_h:.0f}h old) — lane skipped")
            return 0
        cands = data.get("candidates", [])
    except (OSError, ValueError):
        return 0

    have_ids = {c.get("deadline_id") for c in balanced
                if c.get("deadline_id")}
    balanced_tokens = [_audit_tokens(c.get("title", "")) for c in balanced]
    # Same-day guard (2026-12-28): the watcher file is computed
    # once a day, so a deadline the writer already published this
    # morning would be re-served to every later run (2026-12-27:
    # the Fresno consular camp). Check today's published headlines
    # before injecting.
    today_tokens = _published_today_tokens(now)
    injected = 0
    for cand in cands:
        if injected >= DEADLINE_CAP:
            break
        if not isinstance(cand, dict) or not cand.get("deadline_watch"):
            continue
        if cand.get("deadline_id") in have_ids:
            continue
        if cand.get("category") not in SITE_CATEGORIES:
            continue
        toks = _audit_tokens(cand.get("title", ""))
        if any(_audit_jaccard(toks, bt) >= AUDIT_MATCH_THRESHOLD
               for bt in balanced_tokens):
            print(f"  ⏰ Deadline '{cand.get('title', '')[:70]}' "
                  f"already a candidate this run, skipped")
            continue
        if _matches_published_today(toks, today_tokens):
            print(f"  ⏰ Deadline '{cand.get('title', '')[:70]}' "
                  f"already published today, skipped")
            continue
        balanced.append(cand)
        balanced_tokens.append(toks)
        have_ids.add(cand.get("deadline_id"))
        injected += 1
        print(f"  ⏰ Deadline [{cand.get('category')}]: "
              f"'{cand.get('title', '')[:70]}' "
              f"({cand.get('days_remaining')}d to "
              f"{cand.get('deadline_date')})")
    return injected


# ── Step 1: pending-topic fetch (fail-loud) ───────────────────────────────────
# 57014 = Postgres statement timeout. The p2_topics pending scan
# (~10k rows) intermittently dies on it (Dec 20–22 2026: every first
# attempt in several runs, recovered only by a manual relaunch). A
# 57014 is transient — the same query usually succeeds seconds later —
# so retry the SAME page with backoff before failing loud. All other
# fetch errors keep the immediate fail-loud behaviour, and if every
# retry still hits 57014 the run exits non-zero WITHOUT writing
# candidates, exactly as before. (The deeper fix is a DB-side index /
# query-plan change for the pending-topics scan — proposed, not
# applied here; this retry is the cheap in-script mitigation.)
TOPIC_FETCH_MAX_ATTEMPTS = 3
TOPIC_FETCH_RETRY_DELAYS_S = (20, 45)  # before attempts 2 and 3


def _is_statement_timeout(page) -> bool:
    """True iff the failed page was a PostgREST 57014 statement timeout."""
    if isinstance(page, dict) and str(page.get("code")) == "57014":
        return True
    err = SB_GET_LAST_ERROR or {}
    return "57014" in str(err.get("detail", ""))


def fetch_pending_topics(topic_cutoff, eval_cooldown):
    """Page through ALL pending V3 topics.

    A failed page (sb_get → None) or a PostgREST error body (dict) is a
    FETCH ERROR, not end-of-pages: log the endpoint, the page offset and
    the recorded failure evidence, then exit non-zero WITHOUT writing
    candidates, so the previous candidate file (tmp + persistent backup)
    survives a transient fetch failure. One exception (2026-12-22,
    Phase 2 #9): a 57014 statement timeout retries the same page with
    backoff (TOPIC_FETCH_RETRY_DELAYS_S) first — it is transient, and
    only a page that still fails after all retries fails loud.

    (2026-11-02: a swallowed fetch error made the selector report "0
    pending topics" and overwrite good candidates with an empty file —
    twice in one day, while ~9,930 topics were pending.)

    Only a scan that pages through to a short final page returns. An
    empty return then genuinely means zero pending topics, and the
    caller may write an empty candidate file.
    """
    topics = []
    offset = 0
    while True:
        params = {
            "select": "id,canonical_title,signal_count,status,created_at,last_signal_at",
            "last_signal_at": f"gte.{topic_cutoff}",
            "status": "eq.pending",
            "or": f"(evaluated_at.is.null,evaluated_at.lt.{eval_cooldown})",
            "order": "last_signal_at.desc",
        }
        page = sb_get("p2_topics", params,
                      range_header=f"{offset}-{offset+999}")
        # Retry ONLY 57014 statement timeouts, same page, with backoff.
        attempt = 1
        while (page is None or isinstance(page, dict)) \
                and _is_statement_timeout(page) \
                and attempt < TOPIC_FETCH_MAX_ATTEMPTS:
            delay = TOPIC_FETCH_RETRY_DELAYS_S[
                min(attempt - 1, len(TOPIC_FETCH_RETRY_DELAYS_S) - 1)]
            print(f"  ↻ p2_topics page at offset {offset}: statement "
                  f"timeout (57014), attempt {attempt} failed — "
                  f"retrying in {delay}s")
            time.sleep(delay)
            page = sb_get("p2_topics", params,
                          range_header=f"{offset}-{offset+999}")
            attempt += 1
        if page is None or isinstance(page, dict):
            err = SB_GET_LAST_ERROR or {}
            print(f"  ✗ FETCH ERROR loading pending topics from p2_topics "
                  f"at offset {offset}: kind={err.get('kind', 'unknown')} "
                  f"detail={err.get('detail', '(no evidence captured)')}")
            print("  Aborting WITHOUT writing candidates — previous "
                  "candidate file left untouched.")
            sys.exit(1)
        topics.extend(page)
        if len(page) < 1000:
            break
        offset += 1000
    return topics


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    t0 = time.time()

    # Overlap lock: a second concurrent selector run would double-score topics
    # and double-burn LLM budget. Exit 2 so callers can distinguish "locked".
    lock_fh = acquire_lock()
    if lock_fh is None:
        print("Another v3-select.py instance is already running — exiting (locked).")
        sys.exit(2)

    print(f"\n{'='*60}")
    print(f"Pipeline V3 Selector — {NOW.strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"  Per-category max: {PER_CAT_MAX}")
    print(f"  Dry run: {DRY_RUN}")
    print(f"{'='*60}")

    # ── Step 1: Load pending V3 topics ────────────────────────────────────────
    TOPIC_WINDOW_DAYS = 3
    topic_cutoff = (datetime.now(timezone.utc) - timedelta(days=TOPIC_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Cooldown: skip topics evaluated in the last 6 hours to avoid re-scoring too soon,
    # but re-evaluate older pending topics that were selected but never written.
    eval_cooldown = (datetime.now(timezone.utc) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"\n── Step 1: Loading pending V3 topics (last {TOPIC_WINDOW_DAYS}d) ──")
    # Fail-loud: a fetch error exits non-zero inside fetch_pending_topics
    # and never reaches write_candidates. Reaching the empty branch below
    # therefore means a completed scan that genuinely found zero topics.
    topics = fetch_pending_topics(topic_cutoff, eval_cooldown)

    print(f"  Found {len(topics)} pending topics (window: {topic_cutoff})")
    if not topics:
        print("  Nothing to do.")
        write_candidates({"candidates": [], "timestamp": NOW_ISO})
        return

    # ── Step 2: Load signals for each topic ───────────────────────────────────
    print(f"\n── Step 2: Loading signals for topics ──")
    topic_ids = [t["id"] for t in topics]

    # Batch-load signals for all topics at once
    all_signals = []
    # PostgREST in filter: topic_id=in.(id1,id2,...)
    # Chunk topic IDs to avoid URL length limits
    CHUNK = 300
    for i in range(0, len(topic_ids), CHUNK):
        chunk_ids = topic_ids[i:i+CHUNK]
        id_list = ",".join(chunk_ids)
        page = sb_get("p2_signals", {
            "select": "id,title,original_url,topic_id,source_type,source_name,published_at,description",
            "topic_id": f"in.({id_list})",
            "order": "published_at.desc",
        }, range_header="0-4999")
        if page and isinstance(page, list):
            all_signals.extend(page)

    # Group signals by topic_id
    signals_by_topic = {}
    for sig in all_signals:
        tid = sig.get("topic_id")
        if tid:
            signals_by_topic.setdefault(tid, []).append(sig)

    # Attach signals to topics
    for t in topics:
        t["signals"] = signals_by_topic.get(t["id"], [])

    sig_counts = [len(t["signals"]) for t in topics]
    print(f"  Total signals loaded: {len(all_signals)}")
    print(f"  Topics with signals: {sum(1 for c in sig_counts if c > 0)}/{len(topics)}")
    print(f"  Signal distribution: min={min(sig_counts)}, max={max(sig_counts)}, avg={sum(sig_counts)/len(sig_counts):.1f}")

    # ── Step 3: Load recent published articles for dedup ──────────────────────
    # Three layers:
    #  a) 14-day window sent to LLM for detailed new/update/duplicate classification
    #  b) 30-day headline keyword check to catch stories that resurface after weeks
    #  c) Published topic titles — catches same canonical story resurfacing across runs
    print(f"\n── Step 3: Loading recent articles for dedup ──")
    cutoff_14d = (NOW - timedelta(days=14)).isoformat()
    recent_articles = sb_get("p2_articles", {
        "select": "headline,category,published_at",
        "created_at": f"gte.{cutoff_14d}",
        "status": "eq.published",
        "order": "created_at.desc",
    }, range_header="0-1199")
    if not recent_articles or isinstance(recent_articles, dict):
        recent_articles = []
    print(f"  Recent articles (14d): {len(recent_articles)}")

    # Layer b: fast headline keyword check against 60-day window (extended from 30d)
    # Only loads the EXTRA articles beyond 14d, and only adds those matching a topic
    cutoff_60d = (NOW - timedelta(days=60)).isoformat()
    older_articles = sb_get("p2_articles", {
        "select": "headline,category,published_at",
        "created_at": f"gte.{cutoff_60d}",
        "status": "eq.published",
        "order": "created_at.desc",
    }, range_header="1200-3999")
    if not older_articles or isinstance(older_articles, dict):
        older_articles = []

    _dedup_stop = {"the","and","for","with","from","that","this","will","has","have",
                   "been","after","about","over","says","said","more","than","also",
                   "new","india","indian","how","why","what","when","where","who",
                   "could","would","first","last","may","get","set","into","most"}

    if older_articles and topics:
        # Find older headlines that share distinctive keywords with incoming topics
        # Only check topics WITH signals (others are auto-rejected in Step 4)
        added = 0
        _recent_headline_set = {(a.get("headline") or "").lower() for a in recent_articles}
        # Pre-compute older article word sets once
        _older_parsed = []
        for oa in older_articles:
            h_lower = (oa.get("headline") or "").lower()
            if h_lower in _recent_headline_set:
                continue  # already in dedup context
            h_words = frozenset(re.findall(r'[a-z]{3,}', h_lower)) - _dedup_stop
            h_distinctive = frozenset(w for w in h_words if len(w) >= 6)
            _older_parsed.append((oa, h_words, h_distinctive, h_lower))
        topics_with_sigs = [t for t in topics if t.get("signals")]
        for t in topics_with_sigs:
            t_title = (t.get("canonical_title") or "").lower()
            t_words = frozenset(re.findall(r'[a-z]{3,}', t_title)) - _dedup_stop
            if len(t_words) < 2:
                continue
            # Distinctive words = 6+ chars (proper nouns, specific terms)
            t_distinctive = frozenset(w for w in t_words if len(w) >= 6)
            for oa, h_words, h_distinctive, h_lower in _older_parsed:
                overlap = t_words & h_words
                distinctive_overlap = t_distinctive & h_distinctive
                # Match if 3+ total keyword overlap OR 2+ distinctive (6+ char) overlap
                if (len(overlap) >= 3 or len(distinctive_overlap) >= 2) and h_lower not in _recent_headline_set:
                    recent_articles.append(oa)
                    _recent_headline_set.add(h_lower)
                    added += 1
        if added:
            print(f"  + {added} older headline(s) matched by keyword (60d)")

    # Layer c: Published topic titles from p2_topics (catches same canonical story)
    cutoff_30d = (NOW - timedelta(days=30)).isoformat()
    published_topics = sb_get("p2_topics", {
        "select": "canonical_title",
        "status": "eq.published",
        "updated_at": f"gte.{cutoff_30d}",
    }, range_header="0-499")
    if published_topics and not isinstance(published_topics, dict):
        topic_headlines = [{"headline": t.get("canonical_title", ""), "category": "unknown", "published_at": ""}
                          for t in published_topics if t.get("canonical_title")]
        # Add to dedup context (LLM will see these as already-published)
        existing_headlines = {a.get("headline", "").lower() for a in recent_articles}
        added_topics = 0
        for th in topic_headlines:
            if th["headline"].lower() not in existing_headlines:
                recent_articles.append(th)
                existing_headlines.add(th["headline"].lower())
                added_topics += 1
        if added_topics:
            print(f"  + {added_topics} published topic title(s) added to dedup context")

    print(f"  Total dedup context: {len(recent_articles)} headlines")

    # ── Step 3b: Hard dedup — reject topics whose title closely matches an already-published headline ──
    # This catches cases the LLM misses (same story resurfacing with near-identical wording)
    # Pre-compute published headline bases and word sets ONCE for O(n+m) instead of O(n*m) regex calls
    topic_statuses = {}  # topic_id -> status to write back
    _pub_titles_lower = {(a.get("headline") or "").lower().strip() for a in recent_articles}
    _strip_src_re = re.compile(r'\s*[-–—]\s*[a-z0-9 ]{2,30}$')
    _pub_bases = set()  # stripped base strings for exact match
    _pub_word_sets = []  # list of (pub_base, frozenset_of_words) for overlap check
    for pub in _pub_titles_lower:
        pub_base = _strip_src_re.sub('', pub).strip()
        if pub_base:
            _pub_bases.add(pub_base)
            p_words = frozenset(re.findall(r'[a-z]{3,}', pub_base)) - _dedup_stop
            if p_words:
                _pub_word_sets.append(p_words)

    # ── Step 3b-ii: Entity-aware dedup ──
    # Extract 2-word NAME pairs from headlines. Headlines are title-cased, so every word
    # is capitalized — we can't use capitalization to find entities. Instead, we require
    # BOTH words to NOT be common English words (dictionary + suffix check). Only genuinely
    # distinctive name-like pairs survive: "Anil Menon", "Lamine Yamal", "Virat Kohli".
    # Common word pairs like "Profit Surges", "Weather Forecasts" are filtered.
    # Recall losses (e.g. "Taylor Swift" where "swift" is common) are acceptable —
    # the LLM dedup in Step 4 catches those.
    _source_suffix_re2 = re.compile(r'\s*[-–—|]\s*[A-Z][\w\s.&\'-]{2,40}$')
    _cap_word_re = re.compile(r'\b[A-Z][a-z]+\b')

    # Common English words — if EITHER word in a pair is here, the pair is not a name.
    _COMMON_ENGLISH = frozenset("""
        a about above across act add after again against age ago ahead aid aim air
        all allow along also always among amount an and another answer any appear
        apply area arm around arrive art as ask at away back bad bag bank bar base
        be bear beat become bed been before begin behind believe below best better
        between beyond big bill bit black block blow blue board body bomb bond book
        boom boost born both bottom box boy brain brand break bring broad brought
        brown budget build burn bus business busy but buy by call came camp can cap
        car care carry case cash cast catch cause cell center central chain chair
        chance change charge check chief child choice choose church city civil claim
        class clean clear climb close club coach coal cold collect color come common
        company compare complete concern condition consider contain control cool
        copy core cost could count country couple course court cover crash create
        crew crime cross crowd cry cup current cut daily damage dance danger dark
        data date daughter day dead deal dear death debate decide decline deep
        defend degree demand deny design despite detail develop die difficult
        dinner direction discover discuss disease doctor does dog dollar done door
        double doubt down draw dream drink drive drop drug dry during duty each
        early earn earth ease east easy eat edge effect effort eight either elect
        else emerge end enemy energy enjoy enough enter entire error especially
        even evening event ever every evidence evil exactly example except
        executive exist expect experience expert explain eye face fact fail fair
        fall family far fast father fear federal feed feel few field fight figure
        fill final finally financial find fine finger finish fire firm first fish
        fit five fix flat floor fly follow food foot for force foreign forget form
        former forward found four free fresh friend from front full fund future gain
        game garden gas gate gather gave general get girl give glad glass go goal
        goes gold golden gone good got govern grace grand green grew ground group
        grow growth guard guess guide gun guy had hair half hall hand hang happen
        happy hard has hat have he head health hear heart heat heavy help her here
        high hill him his hit hold hole home hope hot hotel hour house how huge
        human hundred hung hunt hurt husband idea if image impact important in
        include increase indeed industry information inside instead interest into
        invest iron island issue it its job join joint judge jump just keen keep key
        kick kid kill kind king kitchen knew knock know labor lack lady laid land
        language large last late later laugh launch law lay lead leader learn least
        leave left legal less let letter level lie life lift light like likely limit
        line link list listen little live local long look lord lose loss lost lot
        loud love low lower luck lunch machine made main major make male man manage
        many march mark market mass master match matter may maybe me meal mean
        measure media medical meet member memory men mention middle might military
        million mind minister minor minute miss model modern moment money month
        more morning most mother mount mouth move much murder music must my name
        nation national natural near nearly necessary need network never new news
        next nice night nine no none nor normal north not note nothing notice now
        number occur of off offer office officer official often oh oil old on once
        one only onto open operation opportunity option or order other our out
        outside over own pace page paid pain pair paper park part particular
        partner party pass past path patient pattern pay peace people per percent
        perform perhaps period person phase phone pick piece place plan plant play
        player please plus point police policy political poor popular position
        possible post pound power practice prepare present president pressure
        pretty prevent price prime private probably problem produce product
        program project promise protect prove provide public pull purpose push
        put quality quarter question quick quickly quiet quite race raise range
        rate rather reach read ready real reality reason receive record red reduce
        region relate release remain remember remove report represent require
        research resource respond rest result return reveal right ring rise risk
        road rock role roll room round route row rule run rush safe said sale same
        save saw say scene school science score season seat second section security
        see seek seem sell send senior sense series serious serve service set
        settle seven several shake shall shape share she ship shock shoot short
        shot should shoulder shout show shut side sign significant similar simple
        since sing single sir sister sit site situation six size skill skin small
        smile so social society soldier some son song soon sort sound source south
        southern space speak special specific speech spend sport spot spread
        spring square staff stage stand standard star start state station stay
        step stick still stock stop store story straight strategy street strike
        strong structure student study stuff style subject success such suddenly
        suffer suggest summer sun support sure surface surprise sweet system table
        take talk target task tax teach team technology tell ten tend term test than
        thank that the their them then there these they thing think third this
        those though thought three through throw thus tie till time tiny to today
        together told tomorrow tonight too tool top total touch tough toward town
        track trade traditional train travel treat tree trial trip trouble true
        trust truth try turn tv two type under understand union unit united until
        up upon urban us use used usual valley value various very victim view
        village violence visit voice vote wait walk wall want war watch water way
        we weapon wear weather week weight well went were west western what whatever
        when where whether which while white who whole whom whose why wide wife
        wild will win wind window wish with within without woman wonder wood word
        work worker world worry worst worth would write wrong yard yeah year yes
        yet you young your youth zero
        alert allege amid american announce annual arab are award bail beef billion
        boot brew brief broker byte cabinet cafe canal cargo cent cheap chicken chinese
        coal coffee column confirm crew crude cyber defeat deliver deploy
        diesel dispute draft drone eager earlier elect elite emerge enact exert
        export extend extract fake fare ferry fiber fleet flour forge former
        fossil forecast fraud grill halt harvest herb hover immune import inquiry
        intact intern invest juice kerosene kidney laser lease lever lodge
        luxury maple margin merge metro mill mortar niche offset olive
        orchid onset orbit otter outlook oxide panel pasta patent pepper
        petrol pier plunge portray portrait portfolio pose potential probe profit
        protein pulse quota radar rally reactor refine reform regime relay revenue
        relief render renew rescue resort retire resume reveal ribbon rival roster
        rubber runway salon salute san sanction savor scandal sea secular seize
        saudi sensor sheriff shrimp siege silk silver sketch solar solemn sonar
        spectrum spice spiral stagger static statue steer strand summit surge
        super surplus suspend symptom tariff tender terrain textile tobacco
        token torture transit trauma treaty troop trophy tunnel turmoil
        tutor ultimate umbrella undergo unrest unveil upgrade uphold upset
        vaccine venture verdict veteran video vigor vintage viral wafer wheat widow
        yield
    """.split())

    # Suffixes that mark common English words (verb forms, abstract nouns, adjectives).
    # Any word ≥5 chars ending in these is treated as common, catching words the
    # dictionary misses. Names almost never have these endings.
    _COMMON_SUFFIXES = ('ing', 'tion', 'sion', 'ment', 'ness', 'ence', 'ance',
                        'ity', 'ous', 'ious', 'ive', 'ful', 'less', 'ally',
                        'ble', 'ical', 'ular', 'ated', 'ized', 'ling', 'ship')

    def _is_common_word(w: str) -> bool:
        """Check if lowercased word is common English (not a name)."""
        if w in _COMMON_ENGLISH:
            return True
        if len(w) >= 5 and w.endswith(_COMMON_SUFFIXES):
            return True
        # Inflection stemming: strip 1-3 trailing chars and check if stem is common.
        # Handles plurals (scores→score), past tense (crashed→crash, named→name),
        # comparatives (louder→loud), 3rd person (grows→grow), double-consonant
        # forms (spotted→spot via strip-3). Minimum stem length 4 to avoid
        # false matches on short roots (menon→men, sonam→son, sundar→sun).
        if len(w) >= 4 and w[:-1] in _COMMON_ENGLISH:
            return True
        if len(w) >= 6 and w[:-2] in _COMMON_ENGLISH:
            return True
        if len(w) >= 7 and w[:-3] in _COMMON_ENGLISH:
            return True
        return False

    def _extract_named_entities(headline_original: str) -> frozenset:
        """Extract 2-word name pairs: adjacent capitalized words where BOTH are uncommon."""
        h = _source_suffix_re2.sub('', headline_original).strip()
        words = _cap_word_re.findall(h)
        pairs = set()
        for i in range(len(words) - 1):
            a_low, b_low = words[i].lower(), words[i + 1].lower()
            # Skip if either word is a common English word
            if _is_common_word(a_low) or _is_common_word(b_low):
                continue
            # Check adjacency in original text
            a_end = h.find(words[i]) + len(words[i])
            b_start = h.find(words[i + 1], a_end)
            between = h[a_end:b_start]
            if between.strip() == "" and len(between) <= 2:
                pair = f"{a_low} {b_low}"
                if len(pair) >= 7:  # at least 3+3+space
                    pairs.add(pair)
        return frozenset(pairs)

    # We need the original-case headlines for entity extraction
    _pub_headlines_original = [(a.get("headline") or "") for a in recent_articles]
    _pub_entity_sets = [_extract_named_entities(h) for h in _pub_headlines_original]



    _hard_dedup_count = 0
    _entity_dedup_count = 0
    _skipped_no_signals = 0
    for t in topics:
        # Skip topics without signals — they'll be auto-rejected in Step 4 anyway.
        # This avoids the expensive O(n×m) word-overlap loop on 12K+ dead topics.
        if not t.get("signals"):
            _skipped_no_signals += 1
            continue
        t_title = (t.get("canonical_title") or "").lower().strip()
        t_base = _strip_src_re.sub('', t_title).strip()
        if not t_base:
            continue
        # Exact match after stripping source
        if t_base in _pub_bases:
            topic_statuses[t["id"]] = "rejected"
            _hard_dedup_count += 1
            continue
        # High word overlap (>=80% of words match)
        t_words = frozenset(re.findall(r'[a-z]{3,}', t_base)) - _dedup_stop
        if not t_words:
            continue
        _matched = False
        for p_words in _pub_word_sets:
            overlap = len(t_words & p_words) / min(len(t_words), len(p_words))
            if overlap >= 0.8:
                topic_statuses[t["id"]] = "rejected"
                _hard_dedup_count += 1
                _matched = True
                break
        if _matched:
            continue

        # Entity-aware dedup: extract multi-word named entities from the ORIGINAL-case topic title
        # Since we only extract multi-word entities now, any shared entity IS a person/org name match
        t_title_orig = t.get("canonical_title") or ""
        t_ents = _extract_named_entities(t_title_orig)
        if t_ents:
            for i, p_ents in enumerate(_pub_entity_sets):
                if not p_ents:
                    continue
                shared_ents = t_ents & p_ents
                # A shared multi-word entity (person/org name) = same story
                # e.g. "Anil Menon", "Uday Ruddarraju", "Galaxy Watch", "Avengers Doomsday"
                if shared_ents:
                    topic_statuses[t["id"]] = "rejected"
                    _entity_dedup_count += 1
                    print(f"    Entity dedup: '{t_title_orig[:80]}' ↔ '{_pub_headlines_original[i][:80]}' (shared: {shared_ents})")
                    break
    if _skipped_no_signals:
        print(f"  Skipped dedup: {_skipped_no_signals} topics (no signals, will be auto-rejected)")
    if _hard_dedup_count:
        print(f"  Hard dedup rejected: {_hard_dedup_count} topics (title match with published)")
    if _entity_dedup_count:
        print(f"  Entity dedup rejected: {_entity_dedup_count} topics (named entity overlap with published)")

    # ── Step 3b-iii: Similar-published shortlist for the LLM ──
    # The LLM compares each topic against ~150 published headlines in one batch,
    # and paraphrase-duplicates slip through (e.g. "60-Day H-1B Safety Net" vs
    # "H-1B Grace-Period Repeal" share zero content words). Retrieve the top-3
    # most similar published headlines per topic and pin them to the topic line
    # so the LLM checks the right candidates instead of scanning all 150.
    # Recall-oriented: the LLM still makes the final duplicate/update/new call.
    # Tokenizer keeps alphanumeric tokens (h1b, t20i, u17) — highly distinctive
    # in this domain but dropped by the [a-z]-only regex used above.
    _sim_hyphen_re = re.compile(r'(?<=[a-z0-9])-(?=[a-z0-9])')
    def _sim_tokens(text):
        norm = _sim_hyphen_re.sub('', (text or '').lower())
        return frozenset(re.findall(r'[a-z0-9]{3,}', norm)) - _dedup_stop
    def _sim_distinctive(tokens):
        return frozenset(w for w in tokens if len(w) >= 6)
    _pub_sim = []
    for _h in _pub_headlines_original:
        _pt = _sim_tokens(_h)
        _pub_sim.append((_pt, _sim_distinctive(_pt)))
    _SIM_TOP_K = 3
    _shortlisted = 0
    for t in topics:
        if not t.get("signals") or topic_statuses.get(t["id"]) == "rejected":
            continue
        t_title_orig = t.get("canonical_title") or ""
        # Pool tokens from the canonical title PLUS all signal titles: an
        # individual signal often names entities the canonical title drops
        # (e.g. canonical "Indian-origin CEO ... fixing Xbox" vs a signal
        # naming "Asha Sharma").
        _sig_text = " ".join((s.get("title") or "") for s in t.get("signals", []))
        t_toks = _sim_tokens(t_title_orig + " " + _sig_text[:600])
        if not t_toks:
            continue
        t_dist = _sim_distinctive(t_toks)
        t_ents = _extract_named_entities(t_title_orig)
        scored = []
        for i, (p_toks, p_dist) in enumerate(_pub_sim):
            if not p_toks:
                continue
            s = (len(t_toks & p_toks) + 2 * len(t_dist & p_dist)
                 + 3 * len(t_ents & _pub_entity_sets[i]))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        t["_similar_published"] = [_pub_headlines_original[i][:110] for _, i in scored[:_SIM_TOP_K]]
        if t["_similar_published"]:
            _shortlisted += 1
    print(f"  Similar-published shortlists attached for {_shortlisted} topics ({_SIM_TOP_K} each)")

    # ── Step 4: LLM scoring + classification ──────────────────────────────────
    # Only LLM-score topics that have loaded signals AND weren't hard-deduped
    topics_with_loaded_signals = [t for t in topics if t.get("signals") and topic_statuses.get(t["id"]) != "rejected"]
    topics_without_signals = [t for t in topics if not t.get("signals") and topic_statuses.get(t["id"]) != "rejected"]

    # ── Backlog cap: limit topics scored per run to stay within timeout ──
    # After an ingest gap, thousands of topics can queue up. Scoring all of them
    # via LLM would exceed the writer cron's timeout window. Cap at 500 topics,
    # prioritized by signal count (more corroboration = more newsworthy) then
    # recency. Unscored topics stay pending and get picked up in the next run.
    MAX_TOPICS_TO_SCORE = 500
    if len(topics_with_loaded_signals) > MAX_TOPICS_TO_SCORE:
        topics_with_loaded_signals.sort(
            key=lambda t: (t.get("signal_count", 1), t.get("last_signal_at", "")),
            reverse=True
        )
        deferred_topics = topics_with_loaded_signals[MAX_TOPICS_TO_SCORE:]
        topics_with_loaded_signals = topics_with_loaded_signals[:MAX_TOPICS_TO_SCORE]
        print(f"\n  ⚠ Backlog cap: scoring top {MAX_TOPICS_TO_SCORE} of {MAX_TOPICS_TO_SCORE + len(deferred_topics)} topics (by signal count + recency)")
        print(f"    Deferred {len(deferred_topics)} lower-priority topics to next run")

    print(f"\n── Step 4: LLM scoring + coverage classification ──")
    print(f"  Topics with loaded signals: {len(topics_with_loaded_signals)} (scoring)")
    print(f"  Topics without signals: {len(topics_without_signals)} (auto-rejecting)")
    llm_results = llm_score_topics(topics_with_loaded_signals, recent_articles)

    # ── Checkpoint: bank scoring progress IMMEDIATELY ─────────────────────────
    # If this run is killed after this point (timeout, VM restart, worker
    # backgrounding), the next run will NOT re-score these topics. Without
    # this, every killed run leaves its work unmarked and the next run has to
    # redo all the LLM scoring — the fail→retry→fail cycle that was stalling
    # the writer. Topics that got no LLM result stay unmarked for retry.
    if llm_results and not DRY_RUN:
        scored_ids = [topics_with_loaded_signals[i]["id"] for i in llm_results.keys()
                      if 0 <= i < len(topics_with_loaded_signals)]
        if scored_ids:
            ckpt_t0 = time.time()
            for i in range(0, len(scored_ids), 50):
                chunk = scored_ids[i:i + 50]
                sb_patch("p2_topics", {"evaluated_at": NOW_ISO},
                         {"id": f"in.({','.join(chunk)})"})
            print(f"  Checkpoint: banked evaluated_at for {len(scored_ids)} scored topics "
                  f"({time.time() - ckpt_t0:.1f}s)")

    scored = []
    stats = {"new": 0, "update": 0, "duplicate": 0, "irrelevant": 0, "no_result": 0}

    # Auto-reject topics without signals
    for t in topics_without_signals:
        topic_statuses[t["id"]] = "rejected"

    for i, t in enumerate(topics_with_loaded_signals):
        llm = llm_results.get(i)
        if llm:
            if not llm["relevant"]:
                stats["irrelevant"] += 1
                topic_statuses[t["id"]] = "rejected"
                continue
            coverage = llm.get("coverage", "new")
            if coverage == "duplicate":
                stats["duplicate"] += 1
                topic_statuses[t["id"]] = "rejected"
                continue
            # ── Diaspora gate for entertainment/sports/food/travel/lifestyle ──
            # LLM scoring ignores prompt instructions and gives high scores to
            # stories with zero Indian connection (seen in entertainment, sports,
            # food, and lifestyle-health). Enforce mechanically: no diaspora
            # keywords → cap at 2 → caught by the score floor below.
            _gate_cat = _CAT_NORMALIZE.get(llm.get("category", "news"), llm.get("category", "news"))
            if _gate_cat in ("entertainment", "sports", "food", "travel", "lifestyle-health") and llm.get("score", 1) >= 3:
                if not _has_diaspora_connection(t["canonical_title"], t.get("signals", []), _gate_cat):
                    _old_score = llm["score"]
                    llm["score"] = 2  # cap at 2 → caught by score floor below
                    stats["diaspora_filtered"] = stats.get("diaspora_filtered", 0) + 1
                    print(f"    ⚠ Diaspora gate [{_gate_cat}]: '{t['canonical_title'][:80]}' score {_old_score}→2 (no Indian/diaspora keywords)")

            # Minimum score floor — reject score 1-2 (weak/no diaspora connection)
            if llm.get("score", 1) < 3:
                stats["low_score"] = stats.get("low_score", 0) + 1
                topic_statuses[t["id"]] = "rejected"
                continue

            # ── Event freshness gate ──
            # Reject stale events repackaged as new (e.g. "meet the founder" profiles
            # about events that happened weeks/months ago). Runs after LLM scoring so
            # we have event_date, story_mode, and new_development from the LLM.
            freshness_verdict = apply_event_freshness_gate(llm, t["canonical_title"])
            if freshness_verdict == "reject_stale":
                stats["stale_event"] = stats.get("stale_event", 0) + 1
                topic_statuses[t["id"]] = "rejected"
                print(f"    ⏳ Stale-event gate: rejected \"{t['canonical_title'][:80]}\" "
                      f"(event_date={llm.get('event_date')}, story_mode={llm.get('story_mode')}, "
                      f"new_development={llm.get('new_development')})")
                continue

            stats[coverage] = stats.get(coverage, 0) + 1

            # Build candidate
            signals = t.get("signals", [])
            source_urls = []
            seen_urls = set()
            for s in signals:
                u = s.get("original_url", "")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    source_urls.append(u)

            best_desc = ""
            for s in signals:
                d = s.get("description", "")
                if d and len(d) > len(best_desc):
                    best_desc = d

            sources = set()
            source_types = set()
            for s in signals:
                sources.add(s.get("source_name") or s.get("source_type", "rss"))
                source_types.add(s.get("source_type", "rss"))

            # Freshness
            try:
                newest = max(s.get("published_at") or s.get("fetched_at", "") for s in signals) if signals else NOW_ISO
            except:
                newest = NOW_ISO

            _raw_cat2 = llm.get("category", detect_category(t["canonical_title"]))
            _norm_cat2 = _CAT_NORMALIZE.get(_raw_cat2, _raw_cat2)
            if _norm_cat2 not in _VALID_CATS:
                _norm_cat2 = "news"

            scored.append({
                "topic_id": t["id"],
                "title": t["canonical_title"],
                "description": best_desc,
                "category": _norm_cat2,
                "signal_count": t.get("signal_count", 1),
                "source_diversity": len(sources),
                "source_types": list(source_types),
                "newest_signal": newest,
                "source_urls": source_urls[:8],
                "all_signals": [{"title": s["title"], "url": s["original_url"], "source": s.get("source_name", "")} for s in signals[:10]],
                "llm_score": llm["score"],
                "llm_reason": llm["reason"],
                "coverage": coverage,
                "ig_handles": [h for h in llm.get("ig_handles", []) if _verify_handle_name(h.get("handle", ""), t["canonical_title"], h.get("type", "person"))],
                "kids_relevant": llm.get("kids_relevant", False),
                "event_date": llm.get("event_date"),
                "story_mode": llm.get("story_mode", "new_event"),
                "new_development": llm.get("new_development"),
            })
            topic_statuses[t["id"]] = "selected"
        else:
            stats["no_result"] += 1
            topic_statuses[t["id"]] = "pending"  # leave for next run

    print(f"  Classification: {stats['new']} new, {stats['update']} updates, {stats['duplicate']} duplicates, {stats['irrelevant']} irrelevant, {stats.get('low_score', 0)} low-score rejected, {stats.get('diaspora_filtered', 0)} diaspora-filtered, {stats.get('stale_event', 0)} stale-event rejected, {stats['no_result']} unscored")

    # Sort by score desc, then freshness, then signal count
    scored.sort(key=lambda x: (x.get("llm_score", 1), x["newest_signal"], x["signal_count"]), reverse=True)

    # ── Step 5: Per-category caps ─────────────────────────────────────────────
    print(f"\n── Step 5: Per-category caps ──")
    CAT_LIMITS = {"news": 5, "immigration": 5}
    balanced = []
    cat_counts = {}
    capped_ids = []
    for c in scored:
        cat = c["category"]
        cat_max = CAT_LIMITS.get(cat, PER_CAT_MAX)
        cat_counts.setdefault(cat, 0)
        if cat_counts[cat] < cat_max:
            balanced.append(c)
            cat_counts[cat] += 1
        else:
            capped_ids.append(c["topic_id"])
            topic_statuses[c["topic_id"]] = "rejected"

    # ── Step 5b: News starvation note (NO re-tagging) ────────────────────────
    # This guard used to promote the best nri-world candidate to "news"
    # when no news candidates were selected. Removed 2026-10-16: under
    # the subject rule (see CATEGORY RULES) a World story relabelled as
    # India corrupts the tabs — the exact mix-up Kiran flagged. An empty
    # news slate is reported, never papered over with a foreign story.
    if cat_counts.get("news", 0) == 0:
        print("  ⚠ No news candidates selected this run (no re-tagging — subject rule)")

    # ── Step 6: Final LLM dedup on capped candidates ─────────────────────────
    _dedup_dropped_ids = set()  # Steps 6/6b drops — the Step 6c floor must never resurrect these
    if len(balanced) > 1 and (OPENAI_KEY or GOOGLE_AI_KEY):
        print(f"\n── Step 6: Final LLM dedup ({len(balanced)} candidates) ──")
        survivor_titles = [c["title"][:120] for c in balanced]
        lines = [f"{i+1}. {t}" for i, t in enumerate(survivor_titles)]
        dedup_payload = {
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": MERGE_PROMPT + "\n\nHeadlines:\n" + "\n".join(lines)}],
            "response_format": {"type": "json_object"},
            "max_tokens": 1000,
            "temperature": 0,
        }
        content, usage, error = llm_call(dedup_payload, label="final_dedup")
        if error and GOOGLE_AI_KEY:
            dedup_prompt = dedup_payload["messages"][0]["content"]
            content, usage, error = gemini_llm_call(dedup_prompt, max_tokens=1000, label="gemini_final_dedup")
        if not error and content:
            groups = content.get("groups", [])
            drop_indices = set()
            for g in groups:
                if isinstance(g, list) and len(g) >= 2:
                    sorted_g = sorted(g)
                    best_in_group = max((idx-1 for idx in sorted_g if 0 <= idx-1 < len(balanced)),
                                       key=lambda i: balanced[i].get("llm_score", 0), default=None)
                    for idx in sorted_g:
                        idx0 = idx - 1
                        if 0 <= idx0 < len(balanced) and idx0 != best_in_group:
                            drop_indices.add(idx0)
                            topic_statuses[balanced[idx0]["topic_id"]] = "rejected"
            if drop_indices:
                for di in drop_indices:
                    _dedup_dropped_ids.add(balanced[di]["topic_id"])
                print(f"  Dropping {len(drop_indices)} cross-candidate duplicates")
                for di in sorted(drop_indices):
                    print(f"    ✗ {balanced[di]['title'][:80]}")
                balanced = [c for i, c in enumerate(balanced) if i not in drop_indices]
            else:
                print(f"  No cross-candidate duplicates found")
        elif error:
            print(f"  ⚠ Final dedup failed: {error}")
    else:
        print(f"\n── Step 6: Final LLM dedup — skipped (≤1 candidate) ──")

    # ── Step 6b: Deterministic same-day dedup (safety net) ────────────────────
    # The LLM sometimes misses paraphrase-duplicates against today's published
    # headlines (e.g. an "Asian Games cricket preview" topic vs the already-live
    # "India vs Pakistan Asian Games Final: Predicted XIs"). As a final guard,
    # drop candidates whose token overlap with any headline published in the
    # last 24h reaches 50%+, unless the LLM classified it as an "update"
    # (a genuine new development on a covered story is kept).
    if balanced:
        _cutoff_24h = (NOW - timedelta(days=1)).isoformat()
        _pub_24h = [a.get("headline", "") for a in recent_articles
                    if (a.get("published_at") or "") >= _cutoff_24h]
        _pub_24h_sim = [(_sim_tokens(h), _sim_distinctive(_sim_tokens(h))) for h in _pub_24h]
        _sameday_dropped = 0
        _kept = []
        for c in balanced:
            if c.get("coverage") == "update":
                _kept.append(c)
                continue
            c_toks = _sim_tokens(c.get("title", ""))
            _dup = False
            _c_ents = _extract_named_entities(c.get("title", ""))
            for _h, (_p_toks, _p_dist) in zip(_pub_24h, _pub_24h_sim):
                if not _p_toks or not c_toks:
                    continue
                _overlap = len(c_toks & _p_toks) / min(len(c_toks), len(_p_toks))
                _shared_ents = _c_ents & _extract_named_entities(_h)
                if _overlap >= 0.5 or (_shared_ents and _overlap >= 0.35):
                    _dup = True
                    print(f"    ⏭ Same-day dedup: '{c['title'][:80]}' ↔ '{_h[:80]}' (overlap {_overlap:.0%})")
                    break
            if _dup:
                topic_statuses[c["topic_id"]] = "rejected"
                _dedup_dropped_ids.add(c["topic_id"])
                _sameday_dropped += 1
            else:
                _kept.append(c)
        if _sameday_dropped:
            print(f"  Same-day dedup dropped {_sameday_dropped} candidate(s)")
        balanced = _kept

    # ── Step 6c: Category starvation floor (Kiran, 2026-12-16) ────────────────
    # A starved category (newest article older than its site-monitor
    # freshness window) gets ONE reserved slot: its highest-scoring
    # candidate that passed every gate above, marked floor_pick so the
    # writer takes it first. The floor never resurrects a dedup drop and
    # never forces a sub-gate story — when no candidate qualifies, the
    # category simply gets nothing this run.
    print(f"\n── Step 6c: Category starvation floor ──")
    _last_pub = fetch_category_last_published()
    if _last_pub is None:
        print("  ⚠ Could not load last-published times — floor skipped (staleness is never guessed)")
    else:
        balanced, _floor_notes, _restored_ids = apply_starvation_floor(
            balanced, scored, _dedup_dropped_ids, _last_pub, NOW)
        for _n in _floor_notes:
            print(f"  {_n}")
        for _tid in _restored_ids:
            topic_statuses[_tid] = "selected"  # undo the Step 5 cap rejection
        if not _floor_notes:
            print("  No starved categories — floor inactive")

    # ── Step 6d: Source-panel lane (pilot: immigration, Kiran 2026-12-24) ────
    # Flag-only marking: candidates in a panel category whose signals come
    # from a panel source get panel_pick so the writer claims them first
    # (like floor picks). No score, gate, cap, or ordering changes — the
    # panel guarantees the slot, never a lower bar. See apply_panel_picks.
    print(f"\n── Step 6d: Source-panel lane ──")
    _panel_marked = apply_panel_picks(balanced)
    print(f"  Panel picks marked: {_panel_marked}")

    # ── Step 6e: Story-chain follow-up lane (Kiran, 2026-12-25) ─────────────
    # Due beats from the story-chain register are injected as priority
    # candidates (followup_pick) so the writer claims them first in
    # their category. Additive only — no score, gate, cap or ordering
    # change for topic candidates. See apply_followup_lane.
    print(f"\n── Step 6e: Story-chain follow-up lane ──")
    _followup_injected = apply_followup_lane(balanced)
    print(f"  Follow-up candidates injected: {_followup_injected}")

    # ── Step 6f: Audit-miss lane (Kiran, 2026-12-26) ────────────────────────
    # Fresh important misses from the daily panel coverage audit
    # (.state/audit-misses.json) are injected as audit_miss candidates so
    # audit findings reach the writer instead of dying in the report.
    # Additive only — the audit is a pointer, the ≥2-source gate is
    # unchanged. See apply_audit_miss_lane.
    print(f"\n── Step 6f: Audit-miss lane ──")
    _audit_injected = apply_audit_miss_lane(balanced)
    print(f"  Audit-miss candidates injected: {_audit_injected}")

    # ── Step 6g: Diaspora deadline lane (Kiran, 2026-12-26) ────────────────
    # Uncovered deadlines ≤14 days out, pre-computed by deadline_watch.py
    # into .state/deadline-candidates.json, are injected as
    # deadline_watch candidates. Additive only — the writer verifies
    # the date against the primary source and the usual gates apply.
    # See apply_deadline_lane.
    print(f"\n── Step 6g: Deadline lane ──")
    _deadline_injected = apply_deadline_lane(balanced)
    print(f"  Deadline candidates injected: {_deadline_injected}")

    # ── Write candidates JSON FIRST (before DB updates, so timeout doesn't lose them) ──
    output = {
        "timestamp": NOW_ISO,
        "total_topics_evaluated": len(topics),
        "candidates": balanced,
    }
    write_candidates(output)
    print(f"  Wrote {len(balanced)} candidates -> {OUT_PATH} (+ persistent backup)")

    # ── Step 7: Batch-update topic statuses ───────────────────────────────────
    print(f"\n── Step 7: Updating topic statuses ──")
    if not DRY_RUN:
        # Group topic IDs by target status
        selected_ids = [tid for tid, st in topic_statuses.items() if st == "selected"]
        rejected_ids = [tid for tid, st in topic_statuses.items() if st == "rejected"]

        updated = 0
        # Batch PATCH rejected topics (chunks of 50 IDs to avoid URL length limits)
        PATCH_CHUNK = 50
        for i in range(0, len(rejected_ids), PATCH_CHUNK):
            chunk = rejected_ids[i:i+PATCH_CHUNK]
            id_list = ",".join(chunk)
            sb_patch("p2_topics", {"status": "rejected", "evaluated_at": NOW_ISO},
                     {"id": f"in.({id_list})"})
            updated += len(chunk)

        # Batch PATCH selected topics (just set evaluated_at, keep status pending for writer)
        for i in range(0, len(selected_ids), PATCH_CHUNK):
            chunk = selected_ids[i:i+PATCH_CHUNK]
            id_list = ",".join(chunk)
            sb_patch("p2_topics", {"evaluated_at": NOW_ISO},
                     {"id": f"in.({id_list})"})
            updated += len(chunk)

        # Save ig_handles per selected topic (each topic has different handles)
        ig_saved = 0
        for c in balanced:
            handles = c.get("ig_handles", [])
            if handles:
                sb_patch("p2_topics", {"ig_handles": json.dumps(handles)},
                         {"id": f"eq.{c['topic_id']}"})
                ig_saved += 1

        print(f"  Updated {updated} topics (selected: {len(selected_ids)}, rejected: {len(rejected_ids)}, ig_handles: {ig_saved})")
    else:
        print(f"  [DRY RUN] Would update {len(topic_statuses)} topics")

    # (candidates JSON already written before Step 7)

    elapsed = time.time() - t0
    print(f"\n{'='*60}")
    print(f"CANDIDATES: {len(balanced)} stories selected")
    for i, c in enumerate(balanced, 1):
        score = c.get("llm_score", "?")
        stars = "⭐" * score if isinstance(score, int) else "?"
        coverage_tag = f" [UPDATE]" if c.get("coverage") == "update" else ""
        if c.get("floor_pick"):
            coverage_tag += f" [FLOOR: {c.get('floor_reason', '')}]"
        if c.get("panel_pick"):
            coverage_tag += f" [PANEL: {', '.join(c.get('panel_sources', []))}]"
        if c.get("followup_pick"):
            coverage_tag += (f" [FOLLOW-UP: {c.get('followup_entity')} — "
                             f"{c.get('followup_beat')}]")
        if c.get("audit_miss"):
            coverage_tag += f" [AUDIT MISS: {c.get('audit_miss_source', '')}]"
        if c.get("deadline_watch"):
            coverage_tag += (f" [DEADLINE: {c.get('days_remaining')}d "
                             f"left]")
        print(f"  {i}. [{c['category']}]{coverage_tag} {c['title'][:70]}")
        print(f"     Score: {stars} ({score}) | Signals: {c['signal_count']} | Sources: {c['source_diversity']}")
        if c.get("llm_reason"):
            print(f"     Reason: {c['llm_reason'][:80]}")
        if c.get("ig_handles"):
            handles_str = ", ".join(
                h["handle"] + f" ({h['type']})" if isinstance(h, dict) else h
                for h in c["ig_handles"]
            )
            print(f"     IG: {handles_str}")
    print(f"\n  Output: {OUT_PATH}")
    print(f"  Time: {elapsed:.1f}s")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    # Exit codes: 0 = success, 1 = error, 2 = another instance holds the lock.
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print(f"\nFATAL: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    sys.exit(0)
