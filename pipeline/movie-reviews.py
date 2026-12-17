#!/usr/bin/env python3
"""
movie-reviews.py — Friday movie review roundup automation.

Reads now-in-theaters.json for movies opening this week, searches for critic
reviews, synthesizes a review roundup article per movie via GPT-4o-mini, and
publishes directly to Supabase. Runs article-polish.py and enrich-on-publish.py
on each inserted article.

Designed to run Friday mornings. Indian reviews are already out by then due to
the timezone gap, and US Thursday night press screenings have posted.

Run: python3 -u pipeline/movie-reviews.py [--dry-run]
Uses curl for all HTTP calls (no requests/urllib for external APIs).
"""
import json, os, re, sys, subprocess, tempfile, time, hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parent.parent
THEATERS_JSON = REPO / "public" / "data" / "now-in-theaters.json"

DRY_RUN = "--dry-run" in sys.argv

# --regenerate "Movie Title": delete the title's existing published
# review, then run the normal flow restricted to that title. Exists
# for repairing defective reviews in place (same slug regenerates).
REGENERATE = None
if "--regenerate" in sys.argv:
    _i = sys.argv.index("--regenerate")
    if _i + 1 < len(sys.argv):
        REGENERATE = sys.argv[_i + 1]

NOW = datetime.now(timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")

# ── Env loading ───────────────────────────────────────────────────────────────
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

load_env("~/workspace/.env.supabase", "~/workspace/.env.openai")

SB_URL = os.environ.get("SUPABASE_URL", "")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")

if not SB_URL or not SB_KEY:
    print("ERROR: Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY")
    sys.exit(1)

SB_HOST = SB_URL.replace("https://", "")
UA = "TheVideshi/1.0 (https://thevideshi.com; editorial)"


# ── curl helpers ──────────────────────────────────────────────────────────────
def curl_get(url, headers=None, timeout=15):
    """GET via curl. Returns (status_code, body_text)."""
    cmd = ["curl", "-sS", "-w", "\n%{http_code}", "--max-time", str(timeout), url]
    if headers:
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        if r.returncode != 0:
            return 0, ""
        lines = r.stdout.rsplit("\n", 1)
        if len(lines) == 2:
            body, code = lines
            return int(code), body
        return 0, r.stdout
    except Exception as e:
        print(f"  ⚠ curl_get error: {e}")
        return 0, ""


def curl_post_json(url, data, headers=None, timeout=60):
    """POST JSON via curl. Returns parsed JSON or None."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        json.dump(data, tmp, ensure_ascii=False)
        tmp_path = tmp.name

    cmd = [
        "curl", "-sS", "--max-time", str(timeout),
        "-X", "POST", url,
        "-H", "Content-Type: application/json",
        "-d", f"@{tmp_path}",
    ]
    if headers:
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
        os.unlink(tmp_path)
        if r.returncode != 0:
            return None
        return json.loads(r.stdout)
    except Exception as e:
        print(f"  ⚠ curl_post error: {e}")
        try:
            os.unlink(tmp_path)
        except:
            pass
        return None


def sb_get(endpoint, params=None):
    """GET from Supabase REST API."""
    url = f"{SB_URL}/rest/v1/{endpoint}"
    if params:
        qs = "&".join(f"{k}={quote(str(v), safe='.,()')}" for k, v in params.items())
        url = f"{url}?{qs}"
    code, body = curl_get(url, headers={
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
    }, timeout=15)
    if code != 200 or not body:
        return None
    try:
        return json.loads(body)
    except:
        return None


def sb_insert(table, data):
    """INSERT into Supabase. Returns inserted row (with id) or None."""
    url = f"{SB_URL}/rest/v1/{table}"
    result = curl_post_json(url, data, headers={
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Prefer": "return=representation",
    }, timeout=20)
    return result


def sb_delete(table, row_id):
    """DELETE one row by id. Used only by --regenerate (repair flow)."""
    url = f"{SB_URL}/rest/v1/{table}?id=eq.{row_id}"
    r = subprocess.run(
        ["curl", "-s", "-X", "DELETE", url,
         "-H", f"apikey: {SB_KEY}",
         "-H", f"Authorization: Bearer {SB_KEY}"],
        capture_output=True, text=True, timeout=30)
    return r.returncode == 0


def find_published_review_rows(movie_title):
    """Published review rows matching a movie title (same matching
    rule as already_reviewed, but returns the rows)."""
    results = sb_get("p2_articles", {
        "select": "id,headline,slug",
        "status": "eq.published",
        "slug": "like.*review*",
        "limit": "50",
    })
    if not results or not isinstance(results, list):
        return []
    title_words = [w for w in movie_title.lower().split()
                   if len(w) > 2 and w not in ('the', 'and', 'for')]
    rows = []
    for r in results:
        slug = (r.get("slug") or "").lower()
        headline = (r.get("headline") or "").lower()
        word_matches = sum(1 for w in title_words if w in slug or w in headline)
        if word_matches >= min(2, len(title_words)):
            rows.append(r)
    return rows


# ── Web search ────────────────────────────────────────────────────────────────
def web_search(query, timeout=15):
    """Search via DuckDuckGo HTML and extract result snippets."""
    encoded_q = quote(query)
    url = f"https://html.duckduckgo.com/html/?q={encoded_q}"
    code, body = curl_get(url, headers={"User-Agent": UA}, timeout=timeout)
    if code != 200 or not body:
        return ""
    # Strip HTML tags, keep text
    text = re.sub(r'<script[^>]*>.*?</script>', '', body, flags=re.DOTALL)
    text = re.sub(r'<style[^>]*>.*?</style>', '', body, flags=re.DOTALL)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:6000]


def search_reviews(movie_title, year, is_indian=False, language=""):
    """Search the web for critic reviews of a movie. Returns combined text."""
    queries = [
        f"{movie_title} {year} movie review",
        f"{movie_title} critic reviews ratings",
        f"{movie_title} {year} Rotten Tomatoes review",
    ]
    if is_indian:
        queries.append(f"{movie_title} review India critics")
        if language and language != "English":
            queries.append(f"{movie_title} {language} movie review {year}")

    all_text = []
    for q in queries:
        print(f"    🔍 {q}")
        result = web_search(q)
        if result:
            all_text.append(f"[Search: {q}]\n{result}")
        time.sleep(0.5)

    return "\n\n".join(all_text)


# ── Step 1: Find opening movies ──────────────────────────────────────────────
def find_opening_movies():
    """Read now-in-theaters.json and find movies opening today/this week."""
    if not THEATERS_JSON.exists():
        print("  ❌ now-in-theaters.json not found")
        return []

    data = json.loads(THEATERS_JSON.read_text())
    movies = data.get("movies", [])
    if not movies:
        print("  No movies in theater data")
        return []

    today_dt = NOW.date()
    yesterday_dt = (NOW - timedelta(days=1)).date()
    # Also include tomorrow for Thursday night releases when running Friday
    tomorrow_dt = (NOW + timedelta(days=1)).date()

    opening = []
    for m in movies:
        release_str = m.get("release_date", "")
        status = m.get("status", "")

        # Match by status or by date
        is_opening = status == "opening"

        if release_str:
            try:
                release_dt = datetime.strptime(release_str, "%Y-%m-%d").date()
                if release_dt in (today_dt, yesterday_dt, tomorrow_dt):
                    is_opening = True
                elif yesterday_dt - timedelta(days=6) <= release_dt < yesterday_dt:
                    # Catch-up (added 2026-10-16): a film released earlier
                    # this week that was missing from the roster on its
                    # release day must still get its review once the roster
                    # is repaired. This is exactly how Jailer 2 (opened
                    # Thu 2026-10-15 while absent from now-in-theaters.json)
                    # slipped past the ±1-day window. already_reviewed()
                    # in Step 2 remains the guard against re-reviewing
                    # films already covered.
                    is_opening = True
            except ValueError:
                pass

        if is_opening:
            opening.append(m)

    return opening


# ── Step 2: Dedup check ──────────────────────────────────────────────────────
def already_reviewed(movie_title):
    """Check if we already published a review roundup for this movie."""
    # Build a slug-style search from the movie title
    title_slug = re.sub(r'[^a-z0-9\s-]', '', movie_title.lower())
    title_slug = re.sub(r'\s+', '-', title_slug.strip())
    # Search by slug containing the movie's slug AND "review"
    results = sb_get("p2_articles", {
        "select": "id,headline,slug",
        "status": "eq.published",
        "slug": f"like.*review*",
        "limit": "50",
    })

    if not results or not isinstance(results, list):
        return False

    # Check if any result's slug contains the movie name
    # Use first 2-3 significant words from movie title for matching
    title_words = [w for w in movie_title.lower().split() if len(w) > 2 and w not in ('the', 'and', 'for')]
    for r in results:
        slug = (r.get("slug") or "").lower()
        headline = (r.get("headline") or "").lower()
        # Match if at least 2 distinctive title words appear in slug or headline
        word_matches = sum(1 for w in title_words if w in slug or w in headline)
        if word_matches >= min(2, len(title_words)):
            print(f"    ⏭ Already reviewed: {r.get('headline')}")
            return True

    return False


# ── Step 3: GPT-4o-mini review synthesis ─────────────────────────────────────
def _synthesize_call(movies_with_reviews, extra_instruction=""):
    """
    One GPT-4o-mini call for the given movies. Callers pass ONE movie
    at a time (see synthesize_reviews): batching several films into a
    single call with a shared token cap produced 172-word stubs
    against the 700–900-word format bar (2026-10-16, Jailer 2).
    Returns list of article dicts.
    """
    if not OPENAI_KEY:
        print("  ❌ No OPENAI_API_KEY")
        return []

    # Build the prompt with all movies' review data
    movies_section = []
    for i, (movie, review_text) in enumerate(movies_with_reviews, 1):
        title = movie.get("title", "Unknown")
        director = movie.get("director", "")
        genre = movie.get("genre", "")
        language = movie.get("language", "English")
        is_indian = movie.get("is_indian", False)
        cast = movie.get("cast", [])
        cast_str = ", ".join(cast[:5]) if cast else "unknown cast"

        movies_section.append(f"""
--- MOVIE {i}: {title} ---
Director: {director}
Genre: {genre}
Language: {language}
Cast: {cast_str}
Indian film: {is_indian}

CRITIC REVIEWS FOUND:
{review_text[:8000]}
""")

    movies_block = "\n".join(movies_section)

    prompt = f"""You are The Videshi's film desk, writing movie reviews for a news site for the Indian diaspora in the US, UK, Canada, and Australia.

Today is {NOW.strftime('%B %d, %Y')}. These movies are opening in theaters this week.

For EACH movie below, write a SYNTHESIZED review in The Videshi's own voice (Kiran's steer, 2026-11-15). The critic reviews in the research material are your evidence base — read them closely, weigh where they agree and where they split, and then write OUR review: a single editorial voice that renders judgment directly, the way a staff critic does. The article must NOT read as a digest of other outlets' opinions. The reader should finish feeling they understand the movie and whether it is worth their evening — not who else reviewed it.

VOICE RULES (hard):
- Write judgments directly: "Suriya is the film's engine, loosest and funniest in years" — never scaffolded as "Critics have noted…", "Reviewers praise…", "According to The Hindu…", "X lauds…".
- Do NOT name any outlet or critic anywhere in the body, the headline, the subheadline, or the takeaways. No direct quotes from reviews. (The outlets are still listed in the "sources" field — that is where attribution lives.)
- No vote-counting: never state how many reviews were read, an average of other outlets' scores, or an Indian-vs-Western split. Where the evidence genuinely splits, write the split as the film's own divisiveness: "the second half is where the film loses part of its audience".
- Grounding is unchanged and absolute: every evaluative claim must trace to the review material provided. Never invent a scene, a line of dialogue, a performance detail, or a first-person viewing experience ("in the theatre…", "we watched…"). If the material doesn't establish it, don't write it.
- The star rating and category ratings remain The Videshi's editorial synthesis of that evidence (rendered as "THE VIDESHI RATING") — they are ours, stated plainly, never attributed to a consensus count.

ARTICLE FORMAT:
Each article should be HTML with this structure:
1. Opening: 2-3 paragraphs. What kind of film is this, what is the director attempting, and our verdict up front — where it soars, where it stumbles. Make the reader feel they understand the film without having seen it.
2. Rating card data (returned as JSON fields, rendered by the frontend as "THE VIDESHI RATING"):
   - star_rating: overall rating out of 5 (half-star increments like 3.5)
   - category_ratings: exactly these four keys — "Story", "Direction", "Climax", "Performances" — each out of 5 (half-star increments), based on what the evidence says about each aspect
   - rating_consensus: The Videshi's verdict in our voice, 1-2 sentences. No mention of critics, reviews, or counts.
   Word budget per section: Opening 150-200 words; "What works" 220-300; "What doesn't" 130-180; "Should you watch it?" 100-140. Total 700-900 words. A draft under 600 words is a failed draft and will be rejected — write to the full budget in one pass.
3. Body sections (narrative prose with specific examples, not bullet fragments):
   - "<h2>What works</h2>" — 2-3 paragraphs with SPECIFICS drawn from the evidence: which performance, which stretch, which technical achievement, and why they land.
   - "<h2>What doesn't</h2>" — 1-2 paragraphs, honest even for good films. The actual weakness — pacing in the second half? A climax that doesn't land? Be concrete.
   - "<h2>Should you watch it?</h2>" — 1 paragraph: who this film is for, who should skip it, and the practical facts (in cinemas now, runtime, language and subtitles).

For Indian films, weave in the diaspora angle — subtitled/dubbed availability where the material establishes it, cultural context a second-generation viewer may need, how it compares to the director's/star's previous work.

CRITICAL RULES:
- SOURCES: "sources" MUST list at least 2 DISTINCT outlets with the real URLs of the actual review pages from the search results (different pages — the same URL twice counts once, and an outlet's homepage is not a source). List EVERY review you actually drew on. If the search results contain fewer than 2 real review sources for a movie, return it with "skip": true and a skip_reason instead of writing the review.
- NEVER fabricate a quote, a scene, or a detail. Everything evaluative traces to the review material.
- Include the Rotten Tomatoes or Metacritic score ONLY if found in search results. NEVER invent a score.
- STAR RATING: Provide your own overall star_rating (out of 5, half-star increments like 3.5) synthesized from the evidence you found. This is The Videshi's editorial rating — not copied from any single source, and never described in the article as an average of others.
- CATEGORY RATINGS: Rate exactly these four categories out of 5 (half-star increments): Story, Direction, Climax, Performances. Base each on what the evidence specifically says about that aspect.
- Tone: professional film critic — narrative, specific, vivid, decisive. Full paragraphs. NEVER write in dry bullet-fragment style.
- Do NOT use generic AI phrases like "In conclusion", "Overall, this film", "It remains to be seen", "Whether you're a fan of..."
- NEVER put the rating JSON (star_rating, category_ratings) in the body_html. Return ratings ONLY as the top-level JSON fields. The body should contain only the article prose.
- Word count: 700-900 words per article. These are full reviews, not summaries.
- Tags should include movie title, director, lead actors, genre, and language if not English.

Return JSON:
{{
  "articles": [
    {{
      "title": "Movie Title",
      "headline": "Engaging review headline in our voice (e.g. 'Mirzapur: The Movie Review — Ali Fazal's Swan Song Packs a Punch')",
      "subheadline": "One sentence verdict in our voice",
      "slug": "movie-title-review-roundup-critics",
      "body_html": "Full article HTML using the bullet structure described above",
      "key_takeaways": ["3-5 bullet points stating our key judgments, in our voice"],
      "sources": [{{"name": "Outlet Name", "url": "https://actual-url-from-search-results"}}],
      "star_rating": 3.5,
      "category_ratings": {{"Story": 3.5, "Direction": 3.5, "Climax": 4.0, "Performances": 4.0}},
      "rating_consensus": "The Videshi verdict in our voice (e.g. 'A bruising finale face-off and a gripping courtroom stretch carry the film past its slow first half. 3.5 stars.')",
      "tags": ["tag1", "tag2", "tag3"],
      "is_indian": true/false,
      "cast": ["Actor 1", "Actor 2"],
      "director": "Director Name",
      "diaspora_angle": "Why diaspora audiences should care — 1-2 sentences"
    }}
  ]
}}

If search results contain too little review data for a movie (no actual reviews found), return it with "skip": true and "skip_reason": "explanation".

{extra_instruction}
MOVIES AND THEIR REVIEW DATA:
{movies_block}
"""

    payload = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "max_tokens": 4500,
        "temperature": 0.3,
    }

    print("  🤖 Calling GPT-4o-mini for review synthesis...")
    result = curl_post_json(
        "https://api.openai.com/v1/chat/completions",
        payload,
        headers={"Authorization": f"Bearer {OPENAI_KEY}"},
        timeout=90,
    )

    if not result:
        print("  ❌ GPT call failed")
        return []

    if "error" in result:
        print(f"  ❌ GPT error: {result['error'].get('message', str(result['error']))}")
        return []

    usage = result.get("usage", {})
    cost = usage.get("prompt_tokens", 0) * 0.15 / 1_000_000 + usage.get("completion_tokens", 0) * 0.6 / 1_000_000
    print(f"  💰 GPT cost: ${cost:.4f} ({usage.get('prompt_tokens', 0)} in, {usage.get('completion_tokens', 0)} out)")

    try:
        content = json.loads(result["choices"][0]["message"]["content"])
        articles = content.get("articles", [])
        print(f"  ✅ Got {len(articles)} review articles from GPT")
        return articles
    except (json.JSONDecodeError, KeyError, IndexError) as e:
        print(f"  ❌ Failed to parse GPT response: {e}")
        return []


# Minimum publishable length. The format bar (Kiran, 2026-10-09) is
# 700–900 words; 600 is the floor below which a "review" is a stub.
MIN_REVIEW_WORDS = 600

def _word_count(html):
    text = re.sub(r"<[^>]+>", " ", html or "")
    return len(text.split())

_VOICE_PATTERNS = [
    r"\bcritics\b[^.]{0,40}\b(say|said|note|noted|praise|praised|agree|"
    r"agreed|call|called|describe|described|feel|point|pointed)\b",
    r"\breviewers\b[^.]{0,40}\b(say|said|note|noted|praise|praised|"
    r"agree|agreed)\b",
    r"\baccording to\b",
    r"\bthe consensus\b",
    r"\bacross \d+ (published )?reviews\b",
    r"\baverage rating of\b",
    r"\b\d+ (published )?reviews\b[^.]{0,30}\baverage\b",
]


def _voice_violations(article: dict) -> list[str]:
    """Deterministic voice gate (Kiran, 2026-11-15): the review
    must read as The Videshi's own synthesized judgment, not a
    digest of third-party opinions. Flags critic-scaffolding
    phrasing anywhere reader-facing (headline, subheadline,
    takeaways, verdict, body) and any sourced outlet's name
    appearing in the prose. Sources stay listed in the sources
    field — attribution lives there, not in the text."""
    parts = [article.get("headline", ""),
             article.get("subheadline", ""),
             article.get("rating_consensus", ""),
             " ".join(article.get("key_takeaways") or []),
             re.sub(r"<[^>]+>", " ", article.get("body_html", ""))]
    text = " ".join(parts)
    hits = []
    for pat in _VOICE_PATTERNS:
        m = re.search(pat, text, re.I)
        if m:
            hits.append(f"phrasing: '{m.group(0)[:60]}'")
    for src in article.get("sources") or []:
        name = (src.get("name") or "").strip()
        if len(name) >= 4 and re.search(
                r"\b" + re.escape(name) + r"\b", text, re.I):
            hits.append(f"outlet named in prose: '{name}'")
    return hits


def synthesize_reviews(movies_with_reviews):
    """
    Per-film synthesis with a length floor. Each movie gets its OWN
    GPT call (a shared batched call starved every article — the
    2026-10-16 Jailer 2 run produced 172-word stubs against the
    700–900-word bar). A draft under MIN_REVIEW_WORDS is retried
    once with an explicit expansion instruction; a draft still
    under the floor is returned as a skip — a missing review is
    better than a thin one, and the next run retries the film.
    Returns a list aligned 1:1 with movies_with_reviews.
    """
    articles = []
    for movie, review_text in movies_with_reviews:
        title = movie.get("title", "Unknown")
        got = _synthesize_call([(movie, review_text)])
        article = got[0] if got else {
            "title": title, "skip": True,
            "skip_reason": "synthesis call returned nothing",
        }
        if not article.get("skip"):
            words = _word_count(article.get("body_html", ""))
            print(f"    📝 {title}: draft {words} words")
            for attempt in (1, 2):
                if words >= MIN_REVIEW_WORDS:
                    break
                note = (
                    f"IMPORTANT: A previous draft of the {title} review came out at "
                    f"only {words} words. That is a stub, not a review, and it will "
                    f"be rejected. Write the FULL 700–900 words, hitting every "
                    f"section budget: Opening 150-200 words; What works 220-300; "
                    f"What doesn't 130-180; Should you watch it? 100-140. Expand "
                    f"with specific detail — performances, scenes, comparisons — "
                    f"drawn only from the review data below, in The Videshi's own "
                    f"voice: no outlet or critic names, no 'critics say' phrasing."
                )
                got = _synthesize_call([(movie, review_text)],
                                       extra_instruction=note)
                if got and not got[0].get("skip"):
                    article = got[0]
                    words = _word_count(article.get("body_html", ""))
                    print(f"    📝 {title}: retry {attempt} draft {words} words")
            if words < MIN_REVIEW_WORDS:
                article = {
                    "title": title, "skip": True,
                    "skip_reason": (f"synthesis under length floor after "
                                    f"retries ({words} words < {MIN_REVIEW_WORDS})"),
                }
        if not article.get("skip"):
            # Voice gate: one corrective retry, then hold — a
            # review that reads as a third-party digest does not
            # publish (Kiran, 2026-11-15).
            violations = _voice_violations(article)
            if violations:
                print(f"    🗣 {title}: voice violations: "
                      f"{'; '.join(violations[:4])}")
                note = (
                    "IMPORTANT: A previous draft of the " + title +
                    " review read as a digest of other outlets' "
                    "opinions. Rewrite it fully in The Videshi's "
                    "own voice: render every judgment directly, "
                    "name NO outlet or critic anywhere, use no "
                    "'critics say / reviewers praise / according "
                    "to / the consensus' phrasing, and state no "
                    "review counts or averages of others' scores. "
                    "Violations found: " + "; ".join(violations[:4]))
                got = _synthesize_call([(movie, review_text)],
                                       extra_instruction=note)
                if got and not got[0].get("skip"):
                    article = got[0]
                    violations = _voice_violations(article)
            if violations:
                article = {
                    "title": title, "skip": True,
                    "skip_reason": ("voice gate: reads as a "
                                    "third-party digest after "
                                    "retry (" +
                                    "; ".join(violations[:3]) +
                                    ")"),
                }
                print(f"    🚫 {title}: held by voice gate")
        articles.append(article)
    return articles


# ── Step 4: Publish to Supabase ──────────────────────────────────────────────
def make_slug_unique(base_slug):
    """Ensure slug is unique by checking Supabase."""
    existing = sb_get("p2_articles", {
        "select": "id",
        "slug": f"eq.{base_slug}",
        "limit": "1",
    })
    if existing and isinstance(existing, list) and len(existing) > 0:
        # Append date to make unique
        return f"{base_slug}-{NOW.strftime('%Y%m%d')}"
    return base_slug


def _pg_text_array(items):
    """Convert a Python list to Postgres text[] literal: {"item1","item2"}.
    PostgREST needs this format for array columns — json.dumps produces
    JSON arrays which Postgres rejects with 'malformed array literal'."""
    if not items:
        return "{}"
    escaped = []
    for item in items:
        s = str(item).replace('\\', '\\\\').replace('"', '\\"')
        escaped.append(f'"{s}"')
    return "{" + ",".join(escaped) + "}"


def publish_article(article_data, movie_data):
    """Insert a review article into Supabase. Returns article ID or None."""
    if article_data.get("skip"):
        print(f"    ⏭ Skipping: {article_data.get('skip_reason', 'insufficient reviews')}")
        return None

    slug = make_slug_unique(article_data.get("slug", "review"))
    headline = article_data.get("headline", "")
    body_html = article_data.get("body_html", "")
    subheadline = article_data.get("subheadline", "")
    key_takeaways = article_data.get("key_takeaways", [])
    tags = article_data.get("tags", [])
    diaspora_angle = article_data.get("diaspora_angle", "")

    # Sources: normalize to {name, url} dicts (the corpus-canonical
    # format) and enforce the ≥2-source publish gate (Kiran, 2026-10-14).
    # A review synthesized from a single outlet is held, not published —
    # supply more review sources or skip the film. Never pad.
    import source_gate
    sources = source_gate.valid_sources(article_data.get("sources", []))
    if len(sources) < source_gate.MIN_SOURCES:
        print(f"    🚫 REFUSING to publish review '{headline}': "
              f"{len(sources)} valid source(s), need >={source_gate.MIN_SOURCES} "
              f"(≥2-source gate). Widen the review search or skip this film.")
        return None

    # Hero resolution (2026-10-31, film_hero.py): the roster poster
    # is a Wikipedia fair-use file, often ~283px wide — it must not
    # ship as a full-width hero. film_hero applies the one rule:
    # poster >=800px ships; below the floor, the gated official
    # trailer's maxres still ships (honest caption); otherwise no
    # hero (fail-closed). The Udta Teer review shipped the 283x354
    # poster and rendered blurry — Kiran flagged it from his phone.
    import film_hero
    _hero = film_hero.resolve_film_hero(
        movie_data, {"slug": slug, "headline": headline})
    poster_url = _hero["image_url"] or ""
    image_caption = None
    if _hero["hero_kind"] == "trailer_still":
        image_caption = _hero["image_caption"]
        print(f"    🎞 Hero: trailer still ({_hero['reason']})")
    elif _hero["hero_kind"] == "none" and movie_data.get("poster_url"):
        print(f"    🎞 Hero: none ({_hero['reason']})")
    if poster_url and _hero["hero_kind"] == "poster":
        director = article_data.get("director", movie_data.get("director", ""))
        title = article_data.get("title", movie_data.get("title", ""))
        if director:
            image_caption = f"'{title}' directed by {director}, now in theaters."
        else:
            image_caption = f"'{title}', now in theaters."

    # Build the article body with key-takeaways div prepended
    kt_html = ""
    if key_takeaways:
        items = "".join(f"<li>{kt}</li>" for kt in key_takeaways)
        kt_html = f'<div class="key-takeaways"><ul>{items}</ul></div>\n\n'

    full_body = kt_html + body_html

    # Build ratings data card for the movie review
    star_rating = article_data.get("star_rating")
    category_ratings = article_data.get("category_ratings", {})
    rating_consensus = article_data.get("rating_consensus")

    # Fallback: the LLM sometimes embeds the rating JSON inside body_html
    # instead of returning top-level fields (seen 2026-10-09: Daayra/Bad Apples/Vibe).
    # Extract it, and strip the raw JSON from the body so readers never see it.
    # NOTE: the finder must not cross nested braces (category_ratings is a nested
    # object), so it only matches up to the "star_rating" key; braces are then
    # balanced outward from the match start.
    if not star_rating and body_html:
        emb = re.search(r'\{[^{}]*"star_rating"\s*:', body_html)
        if emb:
            try:
                # Reconstruct a parseable object from the matched blob by
                # balancing braces outward from the match start.
                start = emb.start()
                depth = 0
                end = start
                for i, ch in enumerate(body_html[start:]):
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            end = start + i + 1
                            break
                blob = json.loads(body_html[start:end])
                star_rating = blob.get("star_rating")
                category_ratings = blob.get("category_ratings", {}) or {}
                rating_consensus = blob.get("rating_consensus")
                # Strip the JSON plus any surrounding "Rating Card Data:" label and <pre> tags
                # so readers never see raw JSON in the article body.
                pre_start = start
                # Look backwards for <pre> tag and "Rating Card Data" label
                label_match = re.search(r'<p>\s*Rating Card Data:\s*</p>\s*<pre>\s*$', body_html[:start])
                if label_match:
                    pre_start = label_match.start()
                else:
                    pre_match = re.search(r'<pre>\s*$', body_html[:start])
                    if pre_match:
                        pre_start = pre_match.start()
                post_end = end
                post_match = re.match(r'\s*</pre>', body_html[end:])
                if post_match:
                    post_end = end + post_match.end()
                body_html = body_html[:pre_start] + body_html[post_end:]
                full_body = kt_html + body_html
                print(f"    ⚠️ Recovered embedded rating JSON from body (star_rating={star_rating})")
            except (json.JSONDecodeError, ValueError) as e:
                print(f"    ⚠️ Found embedded rating-like JSON but failed to parse: {e}")

    if not star_rating:
        raise RuntimeError(
            f"REFUSING to publish review '{headline}': no star_rating from LLM "
            "(neither top-level nor embedded in body). Fix the prompt/parsing instead of "
            "publishing a review without its rating card."
        )
    review_ratings = [{
        "type": "movie_review_ratings",
        "star_rating": star_rating,
        "category_ratings": category_ratings,
        "rating_consensus": rating_consensus,
    }]

    # In-body source-link guarantee (content audit, 2026-12-15; this
    # path added 2026-12-16): same rule as v3-insert-article.py. The
    # Ganesh review shipped with its >=2 sources only in metadata and
    # zero links in the body, because this path never called the
    # linker. `sources` above is already the gate-valid list; only
    # those real sources are linked, nothing is invented. See
    # pipeline/body_source_links.py.
    import body_source_links
    full_body, _links_changed, _link_report = \
        body_source_links.ensure_body_source_links(full_body, sources)
    if _links_changed:
        print(f"    In-body source links added: "
              f"anchored={_link_report['anchored']} "
              f"footer={_link_report['footer']}")

    row = {
        "headline": headline,
        "slug": slug,
        "body": full_body,
        "subheadline": subheadline,
        "category": "entertainment",
        "vertical": "entertainment",
        "status": "published",
        "sources": sources,
        "diaspora_angle": diaspora_angle,
        "score_total": 0,
        "is_editorial": True,
        "key_takeaways": key_takeaways,
        "tags": tags,
        "image_url": poster_url if poster_url else None,
        "image_caption": image_caption,
        "data_cards": review_ratings,
        "published_at": NOW.isoformat(),
        "created_at": NOW.isoformat(),
    }

    # Rung 0 intent (image rebuild, 2026-10-30) — records only.
    # See image_ledger.py.
    try:
        import image_ledger
        for _k, _v in image_ledger.intent_columns(row).items():
            row[_k] = _v
    except Exception:
        pass

    # Remove None values
    row = {k: v for k, v in row.items() if v is not None}

    if DRY_RUN:
        print(f"    📋 [DRY RUN] Would insert: {headline}")
        print(f"       Slug: {slug}")
        print(f"       Sources: {len(sources)}")
        print(f"       Tags: {tags}")
        return "dry-run-id"

    result = sb_insert("p2_articles", row)
    if result and isinstance(result, list) and len(result) > 0:
        article_id = result[0].get("id")
        print(f"    ✅ Published: {headline}")
        print(f"       ID: {article_id}")
        print(f"       Slug: {slug}")
        # Rung 0 provenance: the review poster is a placement.
        if row.get("image_url"):
            try:
                import image_ledger
                image_ledger.record_provenance(
                    article_id=article_id, slug=slug, surface="hero",
                    producer="movie-reviews",
                    source_route=image_ledger.route_for_url(
                        row["image_url"]),
                    image_url=row["image_url"],
                    attribution=row.get("image_caption"))
            except Exception:
                pass
        return article_id
    else:
        print(f"    ❌ Failed to insert: {headline}")
        if result:
            print(f"       Response: {json.dumps(result)[:200]}")
        return None


# ── Step 5: Post-processing ──────────────────────────────────────────────────
def run_polish(article_id):
    """Run article-polish.py on an article."""
    if DRY_RUN:
        print(f"    📋 [DRY RUN] Would polish: {article_id}")
        return

    print(f"    🔧 Running article-polish.py...")
    cmd = [
        "python3", "-u",
        str(REPO / "pipeline" / "article-polish.py"),
        "--article-id", article_id,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                          cwd=str(REPO / "pipeline"))
        if r.returncode == 0:
            print(f"    ✅ Polish complete")
        else:
            print(f"    ⚠ Polish exited {r.returncode}: {r.stderr[:200]}")
    except Exception as e:
        print(f"    ⚠ Polish error: {e}")


def run_enrich(article_id):
    """Run enrich-on-publish.py on an article."""
    if DRY_RUN:
        print(f"    📋 [DRY RUN] Would enrich: {article_id}")
        return

    print(f"    🔧 Running enrich-on-publish.py...")
    cmd = [
        "python3", "-u",
        str(REPO / "pipeline" / "enrich-on-publish.py"),
        "--article-ids", article_id,
        "--apply",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          cwd=str(REPO / "pipeline"))
        if r.returncode == 0:
            print(f"    ✅ Enrich complete")
        else:
            print(f"    ⚠ Enrich exited {r.returncode}: {r.stderr[:200]}")
    except Exception as e:
        print(f"    ⚠ Enrich error: {e}")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    t0 = time.time()

    print(f"\n{'='*60}")
    print(f"Movie Review Roundup — {NOW.strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"  Dry run: {DRY_RUN}")
    print(f"{'='*60}")

    # Step 1: Find opening movies
    print(f"\n── Step 1: Finding opening movies ──")
    opening = find_opening_movies()
    if not opening:
        print("  No movies opening today/this week. Nothing to do.")
        return

    for m in opening:
        indian_flag = " 🇮🇳" if m.get("is_indian") else ""
        print(f"  🎬 {m['title']} ({m.get('release_date', '?')}){indian_flag} — {m.get('genre', '')}")

    # ── Regenerate mode: restrict to one title, delete its old review ──
    if REGENERATE:
        opening = [m for m in opening
                   if m["title"].lower() == REGENERATE.lower()]
        if not opening:
            print(f"  ❌ --regenerate: '{REGENERATE}' is not in the current opening window")
            return
        for r in find_published_review_rows(REGENERATE):
            if DRY_RUN:
                print(f"    📋 [DRY RUN] Would delete existing review: {r.get('slug')}")
            elif sb_delete("p2_articles", r["id"]):
                print(f"    🗑 Deleted existing review: {r.get('slug')}")
            else:
                print(f"    ❌ Failed to delete existing review: {r.get('slug')}")
                return

    # Step 2: Dedup check
    print(f"\n── Step 2: Checking for existing reviews ──")
    movies_to_review = []
    for m in opening:
        if already_reviewed(m["title"]):
            continue
        movies_to_review.append(m)

    if not movies_to_review:
        print("  All opening movies already reviewed. Nothing to do.")
        return

    print(f"  Movies to review: {len(movies_to_review)}")

    # Step 3: Search for reviews
    print(f"\n── Step 3: Searching for critic reviews ──")
    movies_with_reviews = []
    for m in movies_to_review:
        title = m["title"]
        year = m.get("year", NOW.year)
        is_indian = m.get("is_indian", False)
        language = m.get("language", "")
        print(f"\n  📰 Searching reviews for: {title}")
        review_text = search_reviews(title, year, is_indian, language)
        if review_text:
            print(f"    Found {len(review_text)} chars of review data")
            movies_with_reviews.append((m, review_text))
        else:
            print(f"    ⚠ No review data found for {title}")

    if not movies_with_reviews:
        print("\n  No review data found for any movie. Nothing to publish.")
        return

    # Step 4: GPT synthesis
    print(f"\n── Step 4: Synthesizing review articles ──")
    articles = synthesize_reviews(movies_with_reviews)

    if not articles:
        print("  No articles generated.")
        return

    # Step 5: Publish
    print(f"\n── Step 5: Publishing articles ──")
    published_ids = []
    published_slugs = {}  # movie_slug -> review_article_slug
    for article, (movie, _) in zip(articles, movies_with_reviews):
        print(f"\n  Publishing: {article.get('headline', article.get('title', '?'))}")
        article_id = publish_article(article, movie)
        if article_id and article_id != "dry-run-id":
            published_ids.append(article_id)
            movie_slug = movie.get("slug", "")
            review_slug = article.get("slug", "")
            if movie_slug and review_slug:
                published_slugs[movie_slug] = review_slug

    # Step 6: Post-processing
    if published_ids:
        print(f"\n── Step 6: Post-processing ({len(published_ids)} articles) ──")
        for aid in published_ids:
            run_polish(aid)
            run_enrich(aid)

    # Step 7: Link review slugs into now-in-theaters.json
    if published_slugs and not DRY_RUN:
        print(f"\n── Step 7: Linking review slugs into theater data ──")
        theater_path = REPO / "public" / "data" / "now-in-theaters.json"
        try:
            with open(theater_path) as f:
                theater_data = json.load(f)
            updated = 0
            for m in theater_data.get("movies", []):
                ms = m.get("slug", "")
                if ms in published_slugs:
                    m["review_slug"] = published_slugs[ms]
                    updated += 1
                    print(f"    ✅ {ms} → {published_slugs[ms]}")
            if updated:
                with open(theater_path, "w") as f:
                    json.dump(theater_data, f, indent=2, ensure_ascii=False)
                print(f"    Updated {updated} movies in now-in-theaters.json")
        except Exception as e:
            print(f"    ⚠ Failed to update theater JSON: {e}")

    # Summary
    elapsed = time.time() - t0
    print(f"\n{'='*60}")
    print(f"✅ Movie Review Roundup Complete")
    print(f"   Opening movies found: {len(opening)}")
    print(f"   Reviews searched: {len(movies_with_reviews)}")
    print(f"   Articles published: {len(published_ids)}")
    print(f"   Elapsed: {elapsed:.1f}s")
    if DRY_RUN:
        print(f"   ⚠ DRY RUN — nothing was actually published")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
