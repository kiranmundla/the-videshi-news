#!/usr/bin/env python3
"""
Pre-build static JSON feeds for The Videshi homepage and article pages.

Fetches published articles from Supabase, transforms them to match the
front-end Article type (same shape as mapRow in src/lib/articles.ts),
and writes:
  - public/data/homepage-feed.json  (all homepage sections in one file)
  - public/data/articles/{slug}.json  (individual article detail pages)

This eliminates 14+ Supabase API round-trips on homepage load and 1 per
article page, letting Vercel serve everything from its CDN.
"""

import json
import os
import sys
import re
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import time
import requests

# ── Resilient HTTP ────────────────────────────────────────────────────
# Python requests/urllib cannot traverse this box's proxy reliably
# (ReadTimeout / ProxyError on Supabase), so all HTTP goes through a curl
# subprocess shim that mimics the small slice of requests.Response the
# callers use (status_code / json() / raise_for_status()).
# The large Supabase fetches occasionally die mid-stream on transient proxy
# drops or brief 5xx — retry with backoff instead of failing the rebuild.


class _CurlResponse:
    def __init__(self, body, code):
        self._body = body
        try:
            self.status_code = int(code)
        except (TypeError, ValueError):
            self.status_code = 0

    def json(self):
        return json.loads(self._body) if self._body.strip() else {}

    @property
    def text(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self._body[:200]}")


def _curl_get(get_url: str, *, headers: dict, params: dict | None = None,
              timeout: int = 60) -> _CurlResponse:
    if params:
        get_url = get_url + ("&" if "?" in get_url else "?") + urlencode(params)
    cmd = ["curl", "-sS", "--max-time", str(timeout), get_url,
           "-w", "\n%{http_code}"]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
    body, _, code = r.stdout.rpartition("\n")
    return _CurlResponse(body, code.strip())
def _get_with_retry(get_url: str, *, headers: dict, params: dict | None = None,
                    attempts: int = 5, base_delay: float = 1.5) -> _CurlResponse:
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            resp = _curl_get(get_url, headers=headers, params=params, timeout=60)
            # Retry on transient server-side errors, rate limits, and
            # curl-level failures (http_code 000); return everything else
            # (including 4xx) to the caller to handle as before.
            if resp.status_code >= 500 or resp.status_code == 429 or resp.status_code == 0:
                last_exc = RuntimeError(f"HTTP {resp.status_code}")
                if attempt < attempts:
                    time.sleep(base_delay * attempt)
                    continue
            return resp
        except (subprocess.TimeoutExpired, OSError) as e:
            last_exc = e
            if attempt < attempts:
                time.sleep(base_delay * attempt)
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("unreachable retry state")

# ── Config ────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "public" / "data"
ARTICLES_DIR = DATA_DIR / "articles"
CATEGORY_DIR = DATA_DIR / "category"
PAGE_SIZE_CAT = 18  # fallback to wider window if fewer than this in 72h
HOMEPAGE_FEED = DATA_DIR / "homepage-feed.json"

# ── IG embed captions ──────────────────────────────────────────────
# Articles carry IG embeds as bare URLs; the post's caption lives
# only in the pipeline-local embed cache. Bake {shortcode: {handle,
# caption}} into each article JSON so the frontend can caption the
# embed with the author's own words (SocialEmbed already renders a
# caption when given one). The cache file is not committed; when it
# is absent the index is empty and articles ship without captions.
_IG_CAPTION_INDEX = None
_IG_URL_RE = re.compile(r"instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)")


def _ig_caption_index():
    global _IG_CAPTION_INDEX
    if _IG_CAPTION_INDEX is not None:
        return _IG_CAPTION_INDEX
    _IG_CAPTION_INDEX = {}
    try:
        cache_path = Path(__file__).parent / "cache" / "embed_cache.json"
        cache = json.loads(cache_path.read_text())
        for handle, entry in (cache.get("ig") or {}).items():
            for post in (entry or {}).get("posts") or []:
                sc = post.get("shortCode")
                cap = " ".join((post.get("caption") or "").split())
                if sc and cap:
                    _IG_CAPTION_INDEX[sc] = {
                        "handle": handle,
                        "caption": cap[:177] + "…" if len(cap) > 180 else cap,
                    }
    except Exception:
        pass
    return _IG_CAPTION_INDEX


def embed_captions_for(row):
    idx = _ig_caption_index()
    if not idx:
        return None
    out = {}
    for sc in set(_IG_URL_RE.findall(row.get("body") or "")):
        if sc in idx:
            out[sc] = idx[sc]
    return out or None

# Supabase columns to fetch (mirrors P2_COLS in articles.ts)
P2_COLS = (
    "id,slug,headline,subheadline,body,vertical,category,status,"
    "is_featured,published_at,event_at,created_at,sources,diaspora_angle,tags,"
    "image_url,image_attribution,image_caption,gallery_images,social_embeds,score_total,"
    "newsworthiness,diaspora_impact,prominence,article_type,"
    "google_cluster_size,signal_count,focal_x,focal_y,llm_score,data_cards,"
    "topic_id,image_entities"
)
# Lightweight version without body (for homepage/category feeds where body is stripped anyway)
P2_COLS_NO_BODY = (
    "id,slug,headline,subheadline,vertical,category,status,"
    "is_featured,published_at,event_at,created_at,sources,diaspora_angle,tags,"
    "image_url,image_attribution,image_caption,gallery_images,social_embeds,score_total,"
    "newsworthiness,diaspora_impact,prominence,article_type,"
    "google_cluster_size,signal_count,focal_x,focal_y,llm_score,data_cards,"
    "topic_id,image_entities"
)

# Homepage section config (mirrors Index.tsx constants)
INDIA_NEWS = {"slug": "news", "limit": 18}
WORLD_NEWS = {"slug": "nri-world", "limit": 12}
CATEGORY_SECTIONS = [
    {"slug": "immigration", "limit": 12},
    {"slug": "markets-finance", "limit": 12},
    {"slug": "sports", "limit": 12},
    {"slug": "technology", "limit": 12},
    {"slug": "entertainment", "limit": 12},
    {"slug": "lifestyle-health", "limit": 12},
    {"slug": "food", "limit": 12},
    {"slug": "travel", "limit": 12},
]
CAROUSEL_CATEGORIES = ["immigration", "news", "entertainment", "sports", "technology", "markets-finance"]

MAX_ARTICLE_PAGES = 5000  # Pre-build individual article JSONs for all published articles


# ── Supabase helpers ──────────────────────────────────────────────────

def load_env():
    """Load Supabase creds from env file."""
    env_path = Path.home() / "workspace" / ".env.supabase"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_ANON_KEY")
    if not url or not key:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY required", file=sys.stderr)
        sys.exit(1)
    return url, key


def fetch_all_published(url: str, key: str, include_body: bool = True,
                        since: str | None = None) -> list[dict]:
    """Fetch published articles from Supabase, newest first.
    
    If include_body=False, fetches without body text (much faster for listings).
    If since is set (ISO timestamp), only fetches articles published after that date.
    """
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    all_rows = []
    offset = 0
    batch = 500
    cols = P2_COLS if include_body else P2_COLS_NO_BODY

    while True:
        params = {
            "select": cols,
            "status": "eq.published",
            "order": "published_at.desc,id.asc",
            "offset": str(offset),
            "limit": str(batch),
        }
        if since:
            params["published_at"] = f"gte.{since}"
        resp = _get_with_retry(f"{url}/rest/v1/p2_articles", headers=headers, params=params)
        resp.raise_for_status()
        rows = resp.json()
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < batch:
            break
        offset += batch

    print(f"  Fetched {len(all_rows)} published articles from Supabase"
          f" ({'with' if include_body else 'without'} body"
          f"{f', since {since[:10]}' if since else ''})")
    return all_rows


def fetch_table(url: str, key: str, table: str, order: str = "id.asc",
                filters: dict | None = None, select: str = "*") -> list[dict]:
    """Generic paginated fetch from any Supabase table."""
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    all_rows = []
    offset = 0
    batch = 500

    while True:
        params: dict = {
            "select": select,
            "order": order,
            "offset": str(offset),
            "limit": str(batch),
        }
        if filters:
            params.update(filters)
        resp = _get_with_retry(f"{url}/rest/v1/{table}", headers=headers, params=params)
        resp.raise_for_status()
        rows = resp.json()
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < batch:
            break
        offset += batch

    return all_rows


def fetch_article_stamps(url: str, key: str) -> list[dict]:
    """Fetch id/slug/updated_at for every published article (cheap — used
    to find older articles edited since their JSON was last written)."""
    return fetch_table(url, key, "p2_articles", order="id.asc",
                       filters={"status": "eq.published"},
                       select="id,slug,updated_at")


def _parse_ts(ts) -> datetime | None:
    """Parse a Supabase timestamp to an aware UTC datetime (None if bad)."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def select_stale_article_ids(stamps: list[dict], articles_dir: Path,
                             recent_ids: set) -> list[str]:
    """IDs of published articles outside the recent window whose JSON must
    be rebuilt: the DB row was updated after the JSON file was last
    written (updated_at > file mtime), or the JSON file is missing
    entirely. Without this, late edits to older articles (reviewer hero
    nulls, enrichments, merges) update Supabase but never reach the site.
    Articles in recent_ids are excluded — the recent fetch covers them."""
    stale = []
    for s in stamps:
        aid = s.get("id")
        slug = s.get("slug")
        if not aid or aid in recent_ids:
            continue
        if not slug or slug == aid:
            continue
        path = articles_dir / f"{slug}.json"
        if not path.exists():
            stale.append(aid)
            continue
        upd = _parse_ts(s.get("updated_at"))
        if upd is not None and upd.timestamp() > path.stat().st_mtime:
            stale.append(aid)
    return stale


def fetch_articles_by_ids(url: str, key: str, ids: list[str]) -> list[dict]:
    """Fetch full rows (with body) for specific article IDs, chunked so
    the PostgREST `in.(...)` URL stays a sane length."""
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    rows: list[dict] = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        params = {
            "select": P2_COLS,
            "status": "eq.published",
            "id": "in.(" + ",".join(chunk) + ")",
        }
        resp = _get_with_retry(f"{url}/rest/v1/p2_articles",
                               headers=headers, params=params)
        resp.raise_for_status()
        rows.extend(resp.json())
    return rows


# ── Transform (mirrors mapRow in articles.ts) ────────────────────────

def parse_sources(raw) -> list | None:
    """Parse sources array, matching parseSources() in articles.ts."""
    if not raw or not isinstance(raw, list):
        return None
    result = []
    for s in raw:
        if isinstance(s, str):
            result.append({"label": s})
        elif isinstance(s, dict):
            url_val = str(s["url"]) if s.get("url") else None
            label = s.get("name") or s.get("label") or s.get("title") or url_val or "Source"
            entry = {"label": label}
            if url_val:
                entry["url"] = url_val
            result.append(entry)
    return result if result else None


def parse_gallery_images(raw) -> list | None:
    """Parse gallery_images array, matching parseGalleryImages() in articles.ts."""
    if not raw or not isinstance(raw, list) or len(raw) == 0:
        return None
    return [
        {"url": item["url"], "caption": item.get("caption", "")}
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("url"), str)
    ]


def derive_excerpt(subheadline: str | None, body: str) -> str:
    """Derive excerpt, matching deriveExcerpt() in articles.ts."""
    if subheadline and subheadline.strip():
        return subheadline.strip()
    plain = re.sub(r"[#*_>`~\-]+", "", (body or "")).strip()
    if not plain:
        return ""
    return plain[:217].rstrip() + "…" if len(plain) > 220 else plain


def _compute_display_score(row: dict) -> float:
    """Compute display score from newsworthiness + prominence + diaspora + freshness.
    Falls back to legacy score_total when new columns are NULL.
    """
    nw = row.get("newsworthiness")
    di = row.get("diaspora_impact")
    prom = row.get("prominence")

    # If new scores aren't populated yet, fall back to legacy score_total + freshness
    # so unscored recent articles still outrank scored stale ones
    if nw is None and di is None:
        base = float(row.get("score_total") or 0)
        # Add freshness for unscored articles so today's content isn't buried
        pub = row.get("published_at") or row.get("created_at", "")
        age_freshness = 0.0
        if pub:
            try:
                pub_dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                hours_old = (datetime.now(timezone.utc) - pub_dt).total_seconds() / 3600
                # 40 points decaying over 24 hours — ensures a fresh unscored article
                # (40pts) outranks a day-old scored one (score_total typically 30-50)
                age_freshness = 40.0 * max(0.0, 1.0 - hours_old / 24.0)
            except (ValueError, TypeError):
                pass
        llm = row.get("llm_score") or 0
        return base + age_freshness + llm * 5.0

    nw = nw or 15  # default mid-range
    di = di or 10
    prom = prom or 8

    # Freshness decay: 30 points, decays to 0 over 16 hours
    # Steeper curve so newer articles overtake older high-scored ones within hours
    pub = row.get("published_at") or row.get("created_at", "")
    freshness = 0.0
    if pub:
        try:
            pub_dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
            hours_old = (datetime.now(timezone.utc) - pub_dt).total_seconds() / 3600
            freshness = 30.0 * max(0.0, 1.0 - hours_old / 16.0)
        except (ValueError, TypeError):
            freshness = 0.0

    # Breaking news bonus: high newsworthiness + fresh = extra boost
    breaking_bonus = 0.0
    if nw >= 24 and freshness >= 18:  # newsworthiness 24+ and < ~3h old
        breaking_bonus = 15.0

    # Follow-up penalty: deprioritize articles covering already-reported topics
    followup_penalty = 0.0
    article_type = row.get("article_type") or "breaking"
    if article_type in ("follow-up", "analysis"):
        followup_penalty = -15.0

    # LLM importance boost: 0-25 points based on llm_score (0-5)
    llm = row.get("llm_score") or 0
    llm_boost = llm * 5.0  # score 5 = 25pts, score 3 = 15pts

    return nw + prom + di + freshness + breaking_bonus + followup_penalty + llm_boost


def map_row(row: dict) -> dict:
    """Transform a Supabase p2_articles row to the front-end Article shape."""
    return {
        "id": row["id"],
        "slug": row.get("slug") or row["id"],
        "title": row.get("headline", ""),
        "excerpt": derive_excerpt(row.get("subheadline"), row.get("body", "")),
        "body": row.get("body") or "",
        "category": row.get("category") or row.get("vertical") or "",
        "hero_image_url": row.get("image_url") or "",
        "image_caption": row.get("image_caption"),
        "image_credit": row.get("image_attribution"),
        "gallery_images": parse_gallery_images(row.get("gallery_images")),
        "published_at": row.get("published_at") or row.get("created_at", ""),
        "created_at": row.get("created_at", ""),
        "status": "published" if row.get("status") == "published" else "draft",
        "sources": parse_sources(row.get("sources")),
        "nri_angle": row.get("diaspora_angle"),
        "article_type": row.get("article_type") or "breaking",
        "tags": row.get("tags") if isinstance(row.get("tags"), list) else None,
        "author": "Diaspora Desk",
        "featured_score": _compute_display_score(row),
        "is_pinned_featured": bool(row.get("is_featured")),
        "pinned_until": None,
        "event_at": row.get("event_at"),
        "focal_x": row.get("focal_x", 0.5),
        "focal_y": row.get("focal_y", 0.5),
        "social_embeds": row.get("social_embeds") or [],
        "embed_captions": embed_captions_for(row),
        "data_cards": row.get("data_cards"),
        # Canonical reading time, computed here when the row carries a body
        # (per-article JSONs ship it; ArticlePage prefers it over recomputing).
        "reading_time": compute_reading_time(row.get("body")) if row.get("body") else None,
    }


def compute_reading_time(body) -> int:
    """Canonical reading time in minutes — the ONE calculation every surface
    uses. Mirrors readingTime() in src/lib/articles.ts exactly: JSON-block
    bodies contribute only their text/content fields, markdown punctuation
    is stripped, 225 wpm, round-half-up (JS Math.round semantics — Python's
    round() does banker's rounding and must not be used here)."""
    import math
    text = (body or "").strip()
    if text.startswith("["):
        try:
            blocks = json.loads(text)
            if isinstance(blocks, list):
                text = " ".join(
                    (b.get("text") or b.get("content") or "")
                    for b in blocks if isinstance(b, dict))
        except Exception:
            pass
    text = re.sub(r'[#*_>`~{}\[\]\\-]+', '', text).strip()
    words = len(text.split())
    return max(1, math.floor(words / 225 + 0.5))


def article_without_body(a: dict) -> dict:
    """Return article dict without body (for homepage feed, saves size).

    reading_time: prefer the value stamped on the article dict (main()
    stamps it from a with-body fetch via compute_reading_time). The listing
    rows behind the homepage/category feeds are fetched WITHOUT body for
    speed — computing from the (absent) body here is what shipped
    reading_time=1 on every card while the article page showed the real
    value from the body (reader report, 2026-12-20)."""
    out = {k: v for k, v in a.items() if k != "body"}
    out.pop("embed_captions", None)  # only the article page renders embeds
    out["reading_time"] = (
        a.get("reading_time")
        or (compute_reading_time(a["body"]) if a.get("body") else 1)
    )
    return out


# ── Subject-based related articles (baked into article JSONs) ────────
# The ArticlePage bottom "Read More" rail used to be fed at runtime by
# getRelatedArticles() = same category + recency only, while the strict
# subject/intent relevance filter (related_coverage.qualifies) was only
# applied to the in-body block baked at insert time — a split brain
# (enrichment audit 2026-12-16, §4). Fix: run the SAME selection the
# insert-time path runs (related_coverage.find_related's candidate
# gathering + ranking + qualifies() filter, thresholds untouched) at
# feed-build time over the already-fetched article pool, and bake the
# surviving articles into each article JSON as `related_articles`
# (same stub shape as homepage-feed entries). The frontend renders the
# baked list and falls back to the runtime category+recency query only
# when the baked list is empty/missing (older JSONs not yet rebuilt).

_RELATED_DAYS = 14        # candidate window, mirrors find_related(days=14)
_RELATED_LIMIT = 3        # mirrors find_related(limit=3)
_RELATED_EVAL_POOL = 12   # mirrors related_coverage._EVAL_POOL


def _related_token_df(pool_rows: list[dict]):
    """(df, n) headline-token document frequency over the last
    _RELATED_DAYS of published headlines — the same table
    related_coverage._token_df() builds from the DB, computed here
    from the pool this run already fetched. Passed into qualifies()
    via its df/df_n injection point."""
    import related_coverage as rc
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=_RELATED_DAYS)).isoformat()
    df: dict[str, int] = {}
    n = 0
    for r in pool_rows:
        if (r.get("published_at") or "") >= cutoff:
            n += 1
            for t in rc.headline_tokens(r.get("headline")):
                df[t] = df.get(t, 0) + 1
    return df, n


def compute_related_stubs(source_rows: list[dict], pool_rows: list[dict],
                          full_by_id: dict, story_by_article: dict,
                          articles_by_storyline: dict,
                          stub_by_id: dict) -> dict:
    """{source_article_id: [stub, ...]} — subject-matched related
    articles for each source row, selected exactly as
    related_coverage.find_related selects them (storyline > shared
    tags > same category > recency ranking over a tag/category
    candidate pool, then the qualifies() hard filter; fewer than the
    limit — including zero — when fewer qualify, never backfilled).

    source_rows: full DB rows (with body) for the articles being baked.
    pool_rows: lightweight DB rows for ALL published articles.
    full_by_id: id -> full DB row, used for shortlisted candidates when
    available (the filter reads body-derived context); candidates not
    present fall back to their lightweight pool row.
    stub_by_id: id -> baked article stub (article_without_body shape).
    """
    import related_coverage as rc

    since = (datetime.now(timezone.utc)
             - timedelta(days=_RELATED_DAYS)).isoformat()
    recent_pool = [r for r in pool_rows
                   if (r.get("published_at") or "") >= since]
    by_tag: dict[str, list[dict]] = {}
    by_cat: dict[str, list[dict]] = {}
    for r in recent_pool:  # pool arrives newest-first; order preserved
        for t in (r.get("tags") or []):
            if t:
                by_tag.setdefault(t.lower(), []).append(r)
        by_cat.setdefault(r.get("category") or "", []).append(r)

    df, df_n = _related_token_df(pool_rows)

    # Memoize the filter's per-article key extraction for this run.
    # qualifies() re-derives _entity_keys/_strong_tokens for every pair
    # it tests; both are pure functions of (article, df table), so
    # caching them by article id changes speed only, never verdicts.
    _orig_keys, _orig_strong = rc._entity_keys, rc._strong_tokens
    _key_cache: dict[str, tuple] = {}
    _strong_cache: dict[str, set] = {}

    def _cached_keys(article, df=None, df_n=0):
        k = article.get("id")
        if k is None:
            return _orig_keys(article, df=df, df_n=df_n)
        if k not in _key_cache:
            _key_cache[k] = _orig_keys(article, df=df, df_n=df_n)
        return _key_cache[k]

    def _cached_strong(article, df_, n):
        k = article.get("id")
        if k is None:
            return _orig_strong(article, df_, n)
        if k not in _strong_cache:
            _strong_cache[k] = _orig_strong(article, df_, n)
        return _strong_cache[k]

    rc._entity_keys = _cached_keys
    rc._strong_tokens = _cached_strong
    try:
        return _compute_related_stubs(source_rows, recent_pool, by_tag,
                                      by_cat, full_by_id, story_by_article,
                                      articles_by_storyline, stub_by_id,
                                      df, df_n)
    finally:
        rc._entity_keys = _orig_keys
        rc._strong_tokens = _orig_strong


def _compute_related_stubs(source_rows: list[dict], recent_pool: list[dict],
                           by_tag: dict, by_cat: dict, full_by_id: dict,
                           story_by_article: dict,
                           articles_by_storyline: dict, stub_by_id: dict,
                           df, df_n) -> dict:
    import related_coverage as rc

    out: dict[str, list[dict]] = {}
    for src in source_rows:
        src_id = src.get("id")
        if not src_id:
            continue
        category = src.get("category")
        tags = [t for t in (src.get("tags") or []) if t]
        tag_set = {t.lower() for t in tags}

        my_storylines = story_by_article.get(src_id, set())
        storyline_ids = set()
        for sid in my_storylines:
            storyline_ids |= articles_by_storyline.get(sid, set())
        storyline_ids.discard(src_id)

        # Candidate gathering — mirrors find_related steps 2+3.
        candidates: dict[str, dict] = {}
        for t in list(tag_set)[:6]:
            for r in by_tag.get(t, [])[:10]:
                if r["id"] != src_id:
                    candidates[r["id"]] = r
        for r in by_cat.get(category or "", [])[:30]:
            if r["id"] != src_id:
                candidates.setdefault(r["id"], r)
        if not candidates:
            out[src_id] = []
            continue

        # Ranking — mirrors find_related step 4 pre-filter scoring.
        scored = []
        for c in candidates.values():
            score = 0
            if c["id"] in storyline_ids:
                score += 100
            ctags = {(t or "").lower() for t in (c.get("tags") or [])}
            score += 10 * len(tag_set & ctags)
            if (c.get("category") or "") == (category or ""):
                score += 5
            scored.append((score, c.get("published_at") or "", c))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

        shortlist = [c for _, _, c in scored[:_RELATED_EVAL_POOL]]
        seen_ids = {c["id"] for c in shortlist}
        for _, _, c in scored[_RELATED_EVAL_POOL:]:
            if c["id"] in storyline_ids and c["id"] not in seen_ids:
                shortlist.append(c)
                seen_ids.add(c["id"])

        picked = []
        for c in shortlist:
            cand = full_by_id.get(c["id"], c)
            ok, _route = rc.qualifies(
                src, cand, df=df, df_n=df_n,
                same_storyline=c["id"] in storyline_ids)
            if ok:
                stub = stub_by_id.get(c["id"])
                if stub is not None:
                    picked.append(stub)
            if len(picked) >= _RELATED_LIMIT:
                break
        out[src_id] = picked
    return out


def fetch_editorial(url: str, key: str) -> dict | None:
    """Fetch the latest is_editorial=true article from Supabase."""
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    resp = _get_with_retry(
        f"{url}/rest/v1/p2_articles",
        headers=headers,
        params={
            "select": P2_COLS_NO_BODY,
            "status": "eq.published",
            "is_editorial": "eq.true",
            "order": "published_at.desc",
            "limit": "1",
        },
    )
    if resp.status_code != 200:
        return None
    rows = resp.json()
    if not rows:
        return None
    return map_row(rows[0])


# ── Homepage feed builder ─────────────────────────────────────────────

def build_homepage_feed(articles: list[dict], url: str = "", key: str = "") -> dict:
    """Build the homepage-feed.json structure."""
    now = datetime.now(timezone.utc)
    since_72h = (now - timedelta(hours=72)).isoformat()
    since_7d = (now - timedelta(days=7)).isoformat()
    since_45d = (now - timedelta(days=45)).isoformat()

    # Flag quarantine (Kiran, 2026-12-26): articles whose latest review
    # scored <5/10 stay live at their URLs but must not be amplified on
    # the homepage — exclude them from featured, carousel, Just In and
    # the category rails (every surface this builder produces). Same
    # gate the newsletter / WhatsApp / X / Threads paths consult via
    # flag_quarantine.py; the homepage feed was the one surface it never
    # covered (Dec 26: two flagged pieces held carousel slots and a
    # third led a category rail). Fail-open with a warning, matching the
    # storyline fetch below — a broken gate must not blank the homepage.
    try:
        import flag_quarantine
        _flagged_slugs = flag_quarantine.flagged_slugs()
    except Exception as e:
        print(f"  ⚠️  Flag quarantine unavailable, homepage unfiltered: {e}")
        _flagged_slugs = set()
    if _flagged_slugs:
        _n_before = len(articles)
        articles = [a for a in articles
                    if a.get("slug") not in _flagged_slugs]
        print(f"  🚩 Flag quarantine: excluded "
              f"{_n_before - len(articles)} flagged article(s) "
              f"from homepage surfaces")

    # Fetch article IDs already in active developing stories — exclude from featured/hero
    storyline_article_ids: set[str] = set()
    if url and key:
        try:
            active_storylines = fetch_table(url, key, "storylines",
                                            select="id",
                                            filters={"status": "in.(emerging,active,cooling)"})
            if active_storylines:
                # Batch fetch: get ALL storyline_articles in one query instead of N+1
                sl_ids = [s["id"] for s in active_storylines]
                # PostgREST in() filter accepts comma-separated values in parens
                id_list = ",".join(sl_ids)
                all_links = fetch_table(url, key, "storyline_articles",
                                        select="article_id",
                                        filters={"storyline_id": f"in.({id_list})"})
                for link in all_links:
                    storyline_article_ids.add(link["article_id"])
            if storyline_article_ids:
                print(f"  📰 Excluding {len(storyline_article_ids)} developing-story articles from featured/hero")
        except Exception as e:
            print(f"  ⚠️  Could not fetch storyline articles: {e}")

    # Group articles by category
    by_cat: dict[str, list[dict]] = {}
    for a in articles:
        cat = a["category"]
        by_cat.setdefault(cat, []).append(a)

    # Thin-rail backfill (Kiran, 2026-12-16): a category rail that yields
    # fewer than RAIL_MIN articles from the standard windows is filled to
    # RAIL_MIN with the newest older articles (lookback capped at 45 days),
    # so a starved category never renders as a one-card tab. Rails only —
    # the featured/hero selection below does not use this helper, and the
    # carousel passes backfill=False to keep its selection untouched.
    RAIL_MIN = 4

    def get_category_articles(slug: str, limit: int, backfill: bool = True) -> list[dict]:
        """Get articles for a category, sorted by freshness (newest first), preferring recent (72h), fallback to 7d.
        When that yields fewer than RAIL_MIN and backfill is on, extend the
        lookback up to 45 days to fill the rail to RAIL_MIN."""
        pool = [a for a in by_cat.get(slug, []) if a["id"] not in storyline_article_ids]
        recent = [a for a in pool if a["published_at"] >= since_72h]
        recent.sort(key=lambda a: a["published_at"], reverse=True)
        if len(recent) >= 3:
            picked = recent
        else:
            wider = [a for a in pool if a["published_at"] >= since_7d]
            wider.sort(key=lambda a: a["published_at"], reverse=True)
            picked = wider if len(wider) > len(recent) else recent
        if backfill and len(picked) < RAIL_MIN:
            have = {a["id"] for a in picked}
            older = [a for a in pool
                     if a["published_at"] >= since_45d and a["id"] not in have]
            older.sort(key=lambda a: a["published_at"], reverse=True)
            picked = picked + older[: RAIL_MIN - len(picked)]
        return [article_without_body(a) for a in picked[:limit]]

    # Featured article: cascading windows (24h → 72h → 7d) so hero never goes blank
    _NO_FEATURED_CATS = {"food", "travel", "lifestyle-health"}
    featured = None

    # First: check for explicitly pinned featured articles (is_featured=true in DB).
    # Freshness guard: a stale pin must never hijack the hero slot — only pins
    # from the last 72h qualify; older pins fall through to score-based selection.
    _pinned = [a for a in articles if a.get("is_pinned_featured") is True
               and a["hero_image_url"] and a.get("category") not in _NO_FEATURED_CATS
               and a.get("published_at") and a["published_at"] >= since_72h]
    if _pinned:
        _pinned.sort(key=lambda a: a["published_at"], reverse=True)
        featured = article_without_body(_pinned[0])

    # Fallback: score-based selection with cascading time windows
    if not featured:
        for _window_hours in [24, 72, 7 * 24]:
            _since = (now - timedelta(hours=_window_hours)).isoformat()
            _recent = [a for a in articles if a["published_at"] >= _since]
            _recent.sort(key=lambda a: (
                a.get("llm_score") or 0,
                a.get("google_cluster_size") or 0,
                a.get("event_at") or a["published_at"],
            ), reverse=True)
            for a in _recent:
                if a["hero_image_url"] and a.get("category") not in _NO_FEATURED_CATS and a["id"] not in storyline_article_ids:
                    featured = article_without_body(a)
                    break
            if not featured and _recent:
                featured = article_without_body(_recent[0])
            if featured:
                break

    # Sections
    sections = {}
    sections["news"] = get_category_articles(INDIA_NEWS["slug"], INDIA_NEWS["limit"])
    sections["nri-world"] = get_category_articles(WORLD_NEWS["slug"], WORLD_NEWS["limit"])
    for sec in CATEGORY_SECTIONS:
        sections[sec["slug"]] = get_category_articles(sec["slug"], sec["limit"])

    # Interviews: ensure interview articles from the last 30 days always
    # appear in their category section so InterviewSpotlight picks them up.
    since_30d = (now - timedelta(days=30)).isoformat()
    interview_articles = [
        a for a in articles
        if a.get("article_type") == "interview"
        and a["published_at"] >= since_30d
        and a.get("hero_image_url")
    ]
    interview_articles.sort(key=lambda a: a["published_at"], reverse=True)
    for ia in interview_articles:
        cat = ia["category"]
        sec_list = sections.get(cat, [])
        existing_ids = {a["id"] for a in sec_list}
        if ia["id"] not in existing_ids:
            sec_list.append(article_without_body(ia))
            sections[cat] = sec_list

    # Carousel: top 1 article with image from each carousel category
    seen_ids = set()
    carousel = []
    for cat in CAROUSEL_CATEGORIES:
        cat_articles = get_category_articles(cat, 10, backfill=False)  # get more to find one with image; carousel selection stays on the standard windows
        for a in cat_articles:
            if a["hero_image_url"] and a["id"] not in seen_ids:
                carousel.append(a)
                seen_ids.add(a["id"])
                break

    # Editorial pick: article with is_editorial=true (manually curated)
    editorial_article = fetch_editorial(url, key)
    editorial = article_without_body(editorial_article) if editorial_article else None

    return {
        "generated_at": now.isoformat(),
        "featured": featured,
        "editorial": editorial,
        "just_in": _build_just_in(
            articles, now,
            exclude_ids={(featured or {}).get("id")}
            | {c.get("id") for c in carousel}),
        "sections": sections,
        "carousel": carousel,
    }


def _build_just_in(articles: list[dict], now: datetime,
                   exclude_ids: set | None = None) -> list[dict]:
    """Build the 'Just In' strip: most recent articles, purely chronological,
    across all categories. No scoring — just freshness. Excludes the featured
    article and carousel picks (exclude_ids): an article already shown in the
    Featured slot must not repeat in Just In (Kiran, 2026-10-20).
    Window: published in the last 24h, by published_at (when it hit the
    site). Was 48h keyed on event_at-or-published_at until 2026-12-20 —
    that let ~2-day-old articles ride a rail named 'Just In' (reader
    report). Honest-empty applies: fewer items beats stale backfill.
    No hero-image requirement (Kiran, 2026-12-25): the strip's card
    renders text-only when an article has no image, and the old filter
    starved the rail on honest-null data stories."""
    exclude = {i for i in (exclude_ids or set()) if i}
    since_24h = (now - timedelta(hours=24)).isoformat()
    recent = [a for a in articles
              if a["published_at"] >= since_24h
              and a.get("id") not in exclude]
    recent.sort(key=lambda a: a["published_at"], reverse=True)

    # Deduplicate headlines: skip articles whose first 6 headline words match an earlier one
    seen_prefixes: set[str] = set()
    deduped: list[dict] = []
    for a in recent:
        prefix = " ".join(a.get("title", "").split()[:6]).lower()
        if prefix in seen_prefixes:
            continue
        seen_prefixes.add(prefix)
        deduped.append(a)
        # Featured/carousel are excluded above, so all 20 are displayable
        # in the strip (Kiran, 2026-10-20: "Just in could take more now").
        if len(deduped) >= 20:
            break

    return [article_without_body(a) for a in deduped]


# ── Hero image preload injection ──────────────────────────────────────

INDEX_HTML = REPO_ROOT / "index.html"


def optimize_image_url(url: str, width: int = 1200) -> str:
    """Return a bandwidth-optimized variant of the image URL."""
    if not url:
        return ""
    if "images.pexels.com" in url:
        base = url.split("?")[0]
        return f"{base}?auto=compress&cs=tinysrgb&w={width}&fit=crop"
    return url


def inject_hero_preload(hero_url: str) -> None:
    """Inject a <link rel="preload"> for the hero image into index.html.

    Idempotent: removes any previous hero-preload tag first.
    """
    if not hero_url or not INDEX_HTML.exists():
        return

    html = INDEX_HTML.read_text()
    # Remove any existing hero preload
    html = re.sub(r'<link rel="preload"[^>]*data-hero-preload[^>]*/>\n?', "", html)
    # Build the preload tag
    optimized = optimize_image_url(hero_url)
    preload_tag = f'<link rel="preload" as="image" fetchpriority="high" href="{optimized}" data-hero-preload />\n'
    # Replace comment marker or fall back to inserting before </head>
    if "<!-- HERO_PRELOAD -->" in html:
        html = html.replace("<!-- HERO_PRELOAD -->", preload_tag.strip())
    else:
        html = html.replace("</head>", f"    {preload_tag}  </head>")

    INDEX_HTML.write_text(html)
    print(f"  ✓ Hero preload injected: {optimized[:80]}...")


# ── Main ──────────────────────────────────────────────────────────────

YOUTUBE_TAG_RE = re.compile(
    r"<youtube>\s*(?:https?://(?:www\.|m\.)?(?:youtube\.com/watch\?v=|youtu\.be/))?"
    r"([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)
YOUTUBE_OEMBED_CACHE = REPO_ROOT / "pipeline" / ".state" / "youtube_oembed.json"


def _oembed_meta(video_id: str, cache: dict) -> tuple[str | None, str | None]:
    """Resolve a YouTube video's real title + channel via oEmbed (no API key), cached."""
    if video_id in cache:
        hit = cache[video_id]
        if isinstance(hit, dict) and hit.get("author"):
            return hit.get("title"), hit.get("author")
        # Legacy plain-string entry (no author) — fall through and re-fetch
        # so the official-channel check has data to work with.
    try:
        resp = _curl_get(
            "https://www.youtube.com/oembed",
            headers={"User-Agent": "TheVideshi/1.0"},
            params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            title, author = data.get("title"), data.get("author_name")
            if title:
                cache[video_id] = {"title": title, "author": author}
                return title, author
    except Exception:
        pass
    return None, None


# ── Trailer quality gates ──────────────────────────────────────────
# A video only earns the "trailer" label when it looks like an official
# trailer/teaser for a movie, show, or series — not fan edits, box-office
# trackers, reactions, or interviews.
_TRAILER_TITLE_RE = re.compile(r"trailer|teaser", re.IGNORECASE)
_TRAILER_BLOCK_RE = re.compile(
    r"#?shorts?\b|box[\s-]?office|collection|\bvs\.?\b|comparison|reaction|"
    r"review|interview|behind the scenes|\bbts\b|first look|mashup|tribute|"
    r"fancast|day\s*\d+|episode\s*\d+",
    re.IGNORECASE,
)
# Official channels whose uploads we trust as genuine trailers.
# Primary source: pipeline/trailer-channels.json (polled by trailer-watch.py),
# UNIONED with the curated alias set below. The alias set matters because
# YouTube's oEmbed author_name is the channel's live display name, which can
# differ from our config label — config "Sony Pictures" vs oEmbed "Sony
# Pictures Entertainment" kept the Ghost Soldier brief's video out of the
# article-sourced rail on 2026-10-14 (it only entered via the watch-feed
# path, unlinked). Exact membership only — no fuzzy matching.
def _load_official_trailer_channels():
    names = set()
    try:
        cfg = json.loads((REPO_ROOT / "pipeline" / "trailer-channels.json").read_text())
        for c in cfg.get("channels", []):
            if c.get("name"):
                names.add(c["name"].strip().lower())
            # Config aliases count as the channel (e.g. Sun Pictures'
            # uploads appear under the "Sun TV" display name).
            for alias in c.get("aliases") or []:
                if alias and alias.strip():
                    names.add(alias.strip().lower())
    except Exception:
        names = set()
    return names | {
        "t-series", "yash raj films", "yrf", "yrf music", "dharma productions",
        "dharma movies", "sony music india", "sony pictures entertainment",
        "balaji motion pictures", "zee music company", "eros now", "pen movies",
        "netflix india", "netflix", "prime video india", "prime video",
        "disney+ hotstar", "hotstar", "jio cinema", "jio hotstar", "zee5",
        "sonyliv", "mx player", "viacom18", "reliance entertainment", "aa films",
        "saregama", "aditya music", "think music india", "lahari music",
        "sun pictures", "sun tv", "lyca productions", "mythri movie makers",
        "hombale films", "geetha arts", "sri venkateswara creations",
        "phull stop with richa & ali",
        "warner bros. pictures", "universal pictures", "walt disney studios",
        "marvel entertainment", "marvel", "sony pictures", "paramount pictures",
        "20th century studios", "lionsgate", "ign",
    }


OFFICIAL_TRAILER_CHANNELS = _load_official_trailer_channels()


def _watch_feed_trailers():
    """Trailers found by trailer-watch.py polling official channel RSS feeds.

    These bypass article bodies — they land in the rail directly. Each entry is
    re-verified against the title/allowlist gates so the rail stays clean.
    """
    try:
        items = json.loads((REPO_ROOT / "pipeline" / ".state" / "trailer-watch-feed.json").read_text())
    except Exception:
        return []
    out = []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    for d in items if isinstance(items, list) else []:
        if not isinstance(d, dict) or not d.get("video_id"):
            continue
        if d.get("published", "") < cutoff:
            continue
        title = d.get("title") or ""
        author = d.get("channel") or ""
        if not _TRAILER_TITLE_RE.search(title):
            continue
        if _TRAILER_BLOCK_RE.search(title):
            continue
        if author.strip().lower() not in OFFICIAL_TRAILER_CHANNELS:
            continue
        out.append({
            "video_id": d["video_id"],
            "title": title,
            "channel": author,
            "article_slug": None,
            "article_title": None,
            "published_at": d.get("published"),
            "thumbnail": d.get("thumbnail") or f"https://i.ytimg.com/vi/{d['video_id']}/hqdefault.jpg",
        })
    return out


def _is_trailer_video(title: str | None, author: str | None) -> bool:
    """True only for official trailer/teaser uploads for a movie/show/series."""
    if not title or not _TRAILER_TITLE_RE.search(title):
        return False
    if _TRAILER_BLOCK_RE.search(title):
        return False
    if not author:
        return False
    return author.strip().lower() in OFFICIAL_TRAILER_CHANNELS


def _build_trailers(recent_articles: list[dict]) -> list[dict]:
    """Extract latest YouTube trailers from entertainment article bodies.

    Dedups by video_id (newest article wins), resolves real video titles
    via oEmbed with a persistent cache, returns max 12 sorted newest-first.
    """
    try:
        cache = json.loads(YOUTUBE_OEMBED_CACHE.read_text()) if YOUTUBE_OEMBED_CACHE.exists() else {}
    except Exception:
        cache = {}

    seen: dict[str, dict] = {}
    for a in recent_articles:  # newest-first already
        if (a.get("category") or "") != "entertainment":
            continue
        body = a.get("body") or ""
        for m in YOUTUBE_TAG_RE.finditer(body):
            vid = m.group(1)
            if vid in seen:
                continue
            seen[vid] = {
                "video_id": vid,
                "title": None,  # resolved below
                "article_slug": a.get("slug"),
                "article_title": a.get("title"),
                "published_at": a.get("published_at"),
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            }
            if len(seen) >= 16:
                break
        if len(seen) >= 16:
            break

    trailers = []
    for t in seen.values():
        title, author = _oembed_meta(t["video_id"], cache)
        if not _is_trailer_video(title, author):
            continue  # not an official trailer/teaser — don't label it one
        t["title"] = title or t["article_title"] or "Trailer"
        t["channel"] = author
        trailers.append(t)
        if len(trailers) >= 12:
            break

    # Merge direct channel-watch finds (trailer-watch.py). These have no article;
    # dedupe by video_id against article-sourced entries above.
    if len(trailers) < 12:
        have_ids = {t["video_id"] for t in trailers}
        for w in _watch_feed_trailers():
            if w["video_id"] in have_ids:
                continue
            have_ids.add(w["video_id"])
            trailers.append(w)
            if len(trailers) >= 12:
                break

    try:
        YOUTUBE_OEMBED_CACHE.parent.mkdir(parents=True, exist_ok=True)
        YOUTUBE_OEMBED_CACHE.write_text(json.dumps(cache, ensure_ascii=False))
    except Exception:
        pass
    return trailers


EMBED_CACHE_PATH = REPO_ROOT / "pipeline" / "cache" / "embed_cache.json"


def main():
    print("=== Videshi Feed Pre-builder ===")
    load_env()
    url = os.environ["SUPABASE_URL"]
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ["SUPABASE_ANON_KEY"]

    # Fetch all published articles WITHOUT body (fast — for homepage/category feeds)
    raw_rows = fetch_all_published(url, key, include_body=False)
    if not raw_rows:
        print("  WARNING: No published articles found, skipping prebuild")
        return

    articles = [map_row(r) for r in raw_rows]

    # Reading-time stamp: the listing fetch above skips body for speed, but
    # reading_time must come from the real body (compute_reading_time).
    # Fetch bodies for the last 45 days — the widest window any body-less
    # feed uses (category-rail backfill) — and stamp the mapped articles.
    # Older movie reviews (the reviews feed has no recency cap) are stamped
    # by ID in step 2b below.
    rt_cutoff = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    rt_rows = fetch_all_published(url, key, include_body=True, since=rt_cutoff)
    rt_by_id = {r["id"]: compute_reading_time(r.get("body")) for r in rt_rows}
    for a in articles:
        if a["id"] in rt_by_id:
            a["reading_time"] = rt_by_id[a["id"]]
    print(f"  ✓ reading_time stamped from body for {len(rt_by_id)} recent articles")

    # 1. Build homepage feed
    print("  Building homepage-feed.json...")
    feed = build_homepage_feed(articles, url, key)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HOMEPAGE_FEED.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")))
    feed_size = HOMEPAGE_FEED.stat().st_size
    print(f"  ✓ homepage-feed.json ({feed_size:,} bytes, {len(feed['sections'])} sections, carousel: {len(feed['carousel'])})")

    # 1b. Hero image preload injection — disabled (was causing PageSpeed variance
    # because the preload URL could mismatch what React renders, and the preload
    # itself didn't help since LCP element is the headline text, not the image)
    # hero_url = (feed.get("featured") or {}).get("hero_image_url", "")
    # if not hero_url and feed.get("carousel"):
    #     hero_url = feed["carousel"][0].get("hero_image_url", "")
    # inject_hero_preload(hero_url)

    # 2. Build per-category feeds
    print("  Building category feeds...")
    CATEGORY_DIR.mkdir(parents=True, exist_ok=True)
    all_category_slugs = [
        "news", "nri-world", "sports", "entertainment", "technology",
        "markets-finance", "lifestyle-health", "food", "immigration", "travel",
    ]
    now = datetime.now(timezone.utc)
    since_7d = (now - timedelta(days=7)).isoformat()
    since_14d = (now - timedelta(days=14)).isoformat()

    by_cat: dict[str, list[dict]] = {}
    for a in articles:
        by_cat.setdefault(a["category"], []).append(a)

    cat_count = 0
    for slug in all_category_slugs:
        pool = by_cat.get(slug, [])
        # Same logic: 7d first, fallback to 14d
        recent = [a for a in pool if a["published_at"] >= since_7d]
        if len(recent) < PAGE_SIZE_CAT:
            wider = [a for a in pool if a["published_at"] >= since_14d]
            if len(wider) > len(recent):
                recent = wider
        # Include body=false for listing, keep up to 200 articles per category
        cat_feed = {
            "generated_at": now.isoformat(),
            "category": slug,
            "articles": [article_without_body(a) for a in recent[:200]],
        }
        path = CATEGORY_DIR / f"{slug}.json"
        path.write_text(json.dumps(cat_feed, ensure_ascii=False, separators=(",", ":")))
        cat_count += 1
        print(f"    {slug}: {len(cat_feed['articles'])} articles")

    print(f"  ✓ {cat_count} category feeds written")

    # 2b. Movie reviews feed — every published entertainment review, newest
    # first, no recency cap (the rail backfills the full review archive).
    def is_movie_review(a: dict) -> bool:
        if a.get("category") != "entertainment":
            return False
        tags = [str(t).lower() for t in (a.get("tags") or [])]
        # Game reviews belong elsewhere, not in Movie Reviews
        if any(t in ("gaming", "xbox", "playstation", "video game") for t in tags):
            return False
        if any("review" in t for t in tags):
            return True
        if "review" in (a.get("headline") or "").lower():
            return True
        # Catch review roundups that use "Critics" language in headline
        return "review" in (a.get("slug") or "").lower()

    reviews = [a for a in articles if is_movie_review(a)]
    reviews.sort(key=lambda a: a["published_at"], reverse=True)
    # Reviews older than the 45-day stamp window above still need a real
    # reading_time (this feed has no recency cap) — fetch their bodies by ID.
    unstamped = [a for a in reviews if not a.get("reading_time")]
    if unstamped:
        old_rows = fetch_articles_by_ids(url, key, [a["id"] for a in unstamped])
        old_rt = {r["id"]: compute_reading_time(r.get("body")) for r in old_rows}
        for a in unstamped:
            if a["id"] in old_rt:
                a["reading_time"] = old_rt[a["id"]]
        print(f"  ✓ reading_time stamped for {len(old_rt)} older reviews")
    reviews_path = DATA_DIR / "movie-reviews.json"
    reviews_path.write_text(json.dumps({
        "generated_at": now.isoformat(),
        "count": len(reviews),
        "articles": [article_without_body(a) for a in reviews[:60]],
    }, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ movie-reviews.json ({len(reviews)} reviews)")

    # 2c. Unified movies feed — merge theaters + reviews + box office
    print(f"  Building movies.json (unified)...")
    try:
        import subprocess as _sp
        _r = _sp.run([sys.executable, str(REPO_ROOT / "pipeline" / "build-movies.py")],
                     capture_output=True, text=True, timeout=60)
        if _r.returncode != 0:
            print(f"  WARN: build-movies.py failed: {_r.stderr[:300]}")
        else:
            for line in _r.stdout.strip().split("\n"):
                print(f"    {line}")
    except Exception as e:
        print(f"  WARN: build-movies.py error: {e}")

    # 3. Build individual article pages.
    # Recent articles (published in the last 7 days) are always rebuilt.
    # Older articles are ALSO rebuilt when their DB row was edited after
    # their JSON was last written (updated_at > file mtime) or their JSON
    # is missing entirely — otherwise late edits to old articles (reviewer
    # hero nulls, enrichments, merges) silently never reach the live site.
    recent_cutoff = (now - timedelta(days=7)).isoformat()
    print(f"  Fetching recent articles with body (last 7 days)...")
    recent_raw = fetch_all_published(url, key, include_body=True, since=recent_cutoff)
    recent_articles = [map_row(r) for r in recent_raw]
    recent_n = len(recent_articles)

    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    recent_ids = {r["id"] for r in recent_raw}
    stale_ids = select_stale_article_ids(fetch_article_stamps(url, key),
                                         ARTICLES_DIR, recent_ids)
    stale_n = 0
    bake_raw = list(recent_raw)  # full DB rows behind recent_articles
    if stale_ids:
        print(f"  Fetching {len(stale_ids)} older articles edited since their JSON was written (or JSON missing)...")
        stale_rows = fetch_articles_by_ids(url, key, stale_ids)
        stale_articles = [map_row(r) for r in stale_rows]
        stale_n = len(stale_articles)
        recent_articles = recent_articles + stale_articles
        bake_raw += stale_rows

    print(f"  Building article JSONs ({recent_n} recent + {stale_n} stale-updated)...")

    # Bake subject-based related articles into each article JSON (see
    # compute_related_stubs). Best-effort: on any failure the JSONs ship
    # without the field and the frontend falls back to its runtime
    # category+recency rail.
    try:
        story_rows = fetch_table(url, key, "storyline_articles",
                                 order="article_id.asc",
                                 select="article_id,storyline_id")
        story_by_article: dict[str, set] = {}
        articles_by_storyline: dict[str, set] = {}
        for sr in story_rows:
            aid, sid = sr.get("article_id"), sr.get("storyline_id")
            if aid and sid:
                story_by_article.setdefault(aid, set()).add(sid)
                articles_by_storyline.setdefault(sid, set()).add(aid)
        full_by_id = {r["id"]: r for r in bake_raw}
        stub_by_id = {a["id"]: article_without_body(a) for a in articles}
        related_map = compute_related_stubs(
            bake_raw, raw_rows, full_by_id, story_by_article,
            articles_by_storyline, stub_by_id)
        n_rel = 0
        for a in recent_articles:
            rel = related_map.get(a["id"])
            if rel is not None:
                a["related_articles"] = rel
                if rel:
                    n_rel += 1
        print(f"  ✓ related_articles baked "
              f"({n_rel}/{len(recent_articles)} articles with >=1 subject-matched link)")
    except Exception as e:
        print(f"  WARN: related_articles bake failed: {e}")

    # Track all known slugs (from the full lightweight fetch) for stale cleanup
    all_slugs = set()
    for a in articles:
        slug = a["slug"]
        if slug and slug != a["id"]:
            all_slugs.add(slug)

    # Also keep JSONs for archived articles — they must stay accessible
    # (deleting them creates 404s that hurt SEO; Google reported 3.5K+).
    # Only truly deleted articles (gone from DB) should lose their JSON.
    try:
        archived_rows = fetch_table(url, key, "p2_articles",
                                    order="id.asc",
                                    filters={"status": "eq.archived"},
                                    select="slug")
        for r in archived_rows:
            slug = r.get("slug")
            if slug:
                all_slugs.add(slug)
        print(f"  Keeping {len(archived_rows)} archived article slugs")
    except Exception as e:
        print(f"  WARN: could not fetch archived slugs: {e}")

    # Only write JSONs for recent articles (they have body text)
    written = 0
    skipped = 0
    for a in recent_articles:
        slug = a["slug"]
        if not slug or slug == a["id"]:
            continue
        path = ARTICLES_DIR / f"{slug}.json"
        content = json.dumps(a, ensure_ascii=False, separators=(",", ":"))
        # Skip write if file already exists with identical content
        if path.exists():
            try:
                if path.read_text() == content:
                    skipped += 1
                    continue
            except Exception:
                pass
        path.write_text(content)
        written += 1

    # Remove article JSONs for articles that are no longer published at all
    removed = 0
    for existing in ARTICLES_DIR.glob("*.json"):
        if existing.stem not in all_slugs:
            existing.unlink()
            removed += 1

    print(f"  ✓ {written} article JSONs written, {skipped} unchanged, {removed} stale removed")

    # 3b. Build tweet-media.json — full media sets (every photo at the
    # largest served size, video flag + poster) for the tweets referenced
    # by the articles just rebuilt, so article pages can render X photos
    # in place (strip + lightbox) and video posters without any runtime
    # API call. Source is X's syndication endpoint (zero cost — no
    # TwitterAPI.io calls). See pipeline/tweet_media.py.
    print("  Building tweet-media.json...")
    try:
        from tweet_media import build_tweet_media
        build_tweet_media(recent_articles)
    except Exception as e:
        print(f"  WARN: tweet-media build failed: {e}")

    # 4. Build cars.json
    print("  Building cars.json...")
    cars = fetch_table(url, key, "cars", order="sort_order.asc,name.asc")
    cars_path = DATA_DIR / "cars.json"
    cars_path.write_text(json.dumps(cars, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ cars.json ({len(cars)} vehicles)")

    # 5. Build events.json (upcoming + recently past)
    print("  Building events.json...")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    events = fetch_table(url, key, "events", order="date.asc",
                         filters={"date": f"gte.{cutoff}"})
    # Cross-source dedupe: allevents/eventbrite/ticketmaster list the same
    # event under different source_ids (e.g. "Dandiya ka Panchnama" Oct 9
    # Manteca appeared twice on /festivals). Same normalized title + date +
    # venue/city = same event; keep one, preferring the richer source.
    _SOURCE_RANK = {"ticketmaster": 0, "eventbrite": 1, "allevents": 2}
    _seen, deduped = {}, []
    for e in events:
        def _norm(s):
            return "".join(c for c in (s or "").lower() if c.isalnum() or c == " ")
        # NOTE: must not reuse the name `key` here — it shadows main()'s
        # Supabase API key and the directory fetch below 401s (2026-10-07).
        # City is ALWAYS part of the key (2026-10-14 audit): chain venues
        # share one venue_name across cities — 6 BAPS mandirs' Diwali on
        # 2026-11-08 collapsed to a single listing when the key was
        # title+date+venue alone, hiding 22 temple events from the site.
        evt_key = (_norm(e.get("title")), e.get("date") or "",
                   _norm(e.get("venue_name")), _norm(e.get("city")))
        if evt_key in _seen:
            prev = _seen[evt_key]
            rank = lambda r: _SOURCE_RANK.get(r.get("source"), 9)
            if rank(e) < rank(prev):
                deduped[deduped.index(prev)] = e
                _seen[evt_key] = e
        else:
            _seen[evt_key] = e
            deduped.append(e)
    if len(deduped) < len(events):
        print(f"  ⚠ Removed {len(events) - len(deduped)} cross-source duplicate events")
    events = deduped

    # Past events never ship in the full feed (2026-12-15 audit: 101
    # past-dated events sat in events.json). "Today" is the audience's
    # day (America/Los_Angeles), the same definition events-homepage.json
    # uses below — per-event detail JSONs and the homepage strip derive
    # from this same list, so the paths can't diverge.
    today_str = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    upcoming_events = [e for e in events if (e.get("date") or "") >= today_str]
    if len(upcoming_events) < len(events):
        print(f"  ⚠ Dropped {len(events) - len(upcoming_events)} past-dated events (< {today_str})")
    events = upcoming_events

    # Diaspora relevance tier (Kiran, 2026-10-14): geo result lists (Events
    # near-me / ZIP mode, Your Hub weekend) rank diaspora relevance first
    # and generic last — ranking only, never a filter; everything still
    # shows. Tier 2 = diaspora-core, tier 1 = diaspora-friendly (yoga,
    # meditation, food/film festivals — "somewhat diaspora friendly" per
    # Kiran), tier 0 = everything else. This is the ONE vocabulary
    # definition for the tier; it mirrors pipeline/events-tm-refresh-v2.py
    # (ARTIST_KEYWORDS + FALSE_POSITIVE_PATTERNS) so ingest and ranking
    # speak the same language.
    _DESI_CORE_TERMS = [
        "bollywood", "indian", "desi", "diwali", "holi", "garba", "navratri",
        "hindu", "temple", "mandir", "sikh", "gurdwara", "jain", "eid",
        "ramadan", "south asian", "bharatiya", "puja", "aarti", "bhajan",
        "kirtan", "qawwali", "sufi", "ghazal", "kathak", "bharatanatyam",
        "carnatic", "hindustani", "cricket", "punjabi", "gujarati", "tamil",
        "telugu", "marathi", "bengali", "malayalam", "kannada", "urdu",
        "hindi", "onam", "pongal", "vaisakhi", "durga", "ganesh",
        "karva chauth", "rakhi",
    ]
    _DESI_FRIENDLY_TERMS = ["yoga", "meditation", "food festival", "film festival"]
    _DESI_ARTISTS = [
        "Diljit Dosanjh", "Shreya Ghoshal", "Sonu Nigam", "Arijit Singh",
        "AR Rahman", "Atif Aslam", "Neha Kakkar", "Badshah", "AP Dhillon",
        "Karan Aujla", "Armaan Malik", "Amit Trivedi", "Sunidhi Chauhan",
        "Jubin Nautiyal", "Darshan Raval", "Nucleya", "Pritam",
        "Vishal Shekhar", "Kumar Sanu", "Lucky Ali", "Shankar Ehsaan Loy",
        "Salim Sulaiman", "Anirudh Ravichander", "Devi Sri Prasad",
        "Anupam Roy", "Sid Sriram", "Anuv Jain", "Prateek Kuhad", "Ritviz",
        "Divine", "Raja Kumari", "Zakir Hussain", "Ravi Shankar",
        "Anoushka Shankar", "Ali Sethi", "Coke Studio", "Indian Ocean",
        "Agnee", "Kailash Kher", "Sukhwinder Singh", "Mika Singh",
        "Guru Randhawa", "Honey Singh", "B Praak", "Shubh", "Aditya Rikhari",
        "Sidhu Moose Wala", "Zakir Khan", "Vir Das", "Kenny Sebastian",
        "Anubhav Singh Bassi", "Zarna Garg", "Hasan Minhaj", "Aziz Ansari",
        "Biswas Kalyan Rath", "Russell Peters", "Anuvab Pal", "Papa CJ",
        "Atul Khatri", "Kanan Gill", "Abish Mathew",
    ]
    # "indian" place names must not fake a diaspora match — same patterns
    # as FALSE_POSITIVE_PATTERNS in events-tm-refresh-v2.py.
    _DESI_FP_PATTERNS = [
        r"\bcasino\b", r"\bslot\b", r"\bpoker\b",
        r"\bindian wells\b", r"\bindianapolis\b", r"\bindian motorcycle\b",
        r"\bindian rocks\b", r"\bindian trail\b", r"\bindian river\b",
        r"\bindian head\b", r"\bindian lake\b", r"\bindian mound\b",
    ]

    def _terms_re(terms):
        return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b")

    _DESI_CORE_RE = _terms_re(_DESI_CORE_TERMS)
    _DESI_FRIENDLY_RE = _terms_re(_DESI_FRIENDLY_TERMS)
    _DESI_ARTIST_RE = _terms_re([a.lower() for a in _DESI_ARTISTS])

    def _desi_tier(e):
        # Dedicated temple scrapers (temple, BAPS, ISKCON) are
        # diaspora-core by construction — their event titles often
        # carry no vocabulary word ("HH Mahant Swami Maharaj's
        # Birthday - Mahila Celebration"), so source alone decides.
        # (2026-10-14 audit: 69 BAPS/ISKCON events sat at tier 0.)
        if (e.get("source") or "") in ("temple", "baps", "iskcon"):
            return 2
        # Exhibitions & Roadshows (2026-10-18, Kiran's one-stop-shop
        # directive): touring merchants — Dubai/India property expos,
        # jewelry exhibitions, bridal shows — come to US cities FOR the
        # diaspora/NRI audience, so the category alone is diaspora-core
        # even when a title carries no vocabulary word ("DAMAC Dubai
        # Property Roadshow" has none).
        if (e.get("category") or "") == "Exhibitions & Roadshows":
            return 2
        title = e.get("title") or ""
        text = (title + " " + (e.get("description") or "")).lower()
        # Neutralise false-positive phrases before matching so e.g.
        # "Indianapolis" / "Indian River" can't score via "indian".
        for pat in _DESI_FP_PATTERNS:
            text = re.sub(pat, " ", text)
        if _DESI_CORE_RE.search(text) or _DESI_ARTIST_RE.search(title.lower()):
            return 2
        if _DESI_FRIENDLY_RE.search(text):
            return 1
        return 0

    for e in events:
        e["desi_tier"] = _desi_tier(e)

    events_path = DATA_DIR / "events.json"
    events_path.write_text(json.dumps(events, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ events.json ({len(events)} events)")

    # 5a. Build per-event detail JSONs (public/data/events/{slug}.json).
    # Event detail pages used to download the entire events.json (~5 MB)
    # just to find one event (getEventBySlug's first step); one small
    # file per event lets Vercel's CDN serve the record directly — the
    # same pattern as articles/{slug}.json. Content is the exact record
    # emitted into events.json above, so the two paths can't diverge.
    EVENTS_DIR = DATA_DIR / "events"
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    ev_written = ev_skipped = 0
    ev_slugs = set()
    for e in events:
        slug = e.get("slug")
        if not slug:
            continue
        # Only simple URL-safe slugs become filenames (event links are
        # built as /events/{slug}); anything exotic keeps resolving
        # through the Supabase fallback in getEventBySlug.
        if not re.fullmatch(r"[A-Za-z0-9._-]+", slug) or ".." in slug:
            continue
        if slug in ev_slugs:
            continue  # first occurrence wins, matching events.json find()
        ev_slugs.add(slug)
        epath = EVENTS_DIR / f"{slug}.json"
        content = json.dumps(e, ensure_ascii=False, separators=(",", ":"))
        # Skip write if file already exists with identical content
        if epath.exists():
            try:
                if epath.read_text() == content:
                    ev_skipped += 1
                    continue
            except Exception:
                pass
        epath.write_text(content)
        ev_written += 1
    # Remove per-event JSONs for events no longer in events.json
    # (mirrors the article stale cleanup above).
    ev_removed = 0
    for existing in EVENTS_DIR.glob("*.json"):
        if existing.stem not in ev_slugs:
            existing.unlink()
            ev_removed += 1
    print(f"  ✓ {ev_written} event detail JSONs written, {ev_skipped} unchanged, {ev_removed} stale removed")

    # 5b. Build slim events-homepage.json (only fields the homepage strip needs, all upcoming)
    # "Today" is the audience's day, not UTC's: with a UTC date the strip
    # dropped ALL of today's events from 16:00 PT onward (found 2026-11-04
    # weekly audit: 26 events dated today missing from the strip file built
    # 17:17 PT). Pacific is the latest mainland US day boundary, so no US
    # reader loses today's events early.
    # (today_str is defined in the events section above — same LA "today".)
    upcoming = [e for e in events if e.get("date", "") >= today_str]
    slim_fields = ("id", "title", "date", "time", "venue_name", "city", "state", "category", "latitude", "longitude", "slug")
    slim_events = [{k: e.get(k) for k in slim_fields if e.get(k) is not None} for e in upcoming]
    slim_path = DATA_DIR / "events-homepage.json"
    slim_path.write_text(json.dumps(slim_events, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ events-homepage.json ({len(slim_events)} events, {len(slim_path.read_bytes())} bytes)")

    # 6. Build directory.json
    print("  Building directory.json...")
    directory = fetch_table(url, key, "directory_listings",
                            order="featured.desc,rating.desc.nullslast,id.asc")
    # Dedup by slug (safety net — DB should be clean but cache had 405 dupes)
    seen_slugs = set()
    deduped_dir = []
    for d in directory:
        s = d.get("slug", "")
        if s and s in seen_slugs:
            continue
        seen_slugs.add(s)
        deduped_dir.append(d)
    if len(deduped_dir) < len(directory):
        print(f"    ⚠ Removed {len(directory) - len(deduped_dir)} duplicate slugs")
    directory = deduped_dir
    directory_path = DATA_DIR / "directory.json"
    directory_path.write_text(json.dumps(directory, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ directory.json ({len(directory)} listings)")

    # 7. Build classifieds.json
    print("  Building classifieds.json...")
    classifieds = fetch_table(url, key, "classifieds", order="created_at.desc",
                              filters={"status": "eq.active"})
    # Expired listings age out at build time, forever (2026-12-15 audit:
    # all 44 live listings had expires_at in the past yet showed active).
    # A listing with no expires_at never ages out.
    _now_iso = datetime.now(timezone.utc).isoformat()
    _unexpired = [c for c in classifieds
                  if not c.get("expires_at") or c["expires_at"] >= _now_iso]
    if len(_unexpired) < len(classifieds):
        print(f"  ⚠ Dropped {len(classifieds) - len(_unexpired)} expired classifieds at build time")
    classifieds = _unexpired
    classifieds_path = DATA_DIR / "classifieds.json"
    classifieds_path.write_text(json.dumps(classifieds, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ classifieds.json ({len(classifieds)} classifieds)")

    # 8. Build visa-sightings.json (community-reported appointment sightings)
    print("  Building visa-sightings.json...")
    sightings = fetch_table(url, key, "visa_sightings",
                            order="created_at.desc",
                            filters={"status": "eq.published"})
    sightings = sightings[:100]  # cap at most recent 100
    sightings_path = DATA_DIR / "visa-sightings.json"
    sightings_path.write_text(json.dumps(sightings, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ visa-sightings.json ({len(sightings)} sightings)")

    # 9. Build visa-wait-times.json (official consulate wait times)
    print("  Building visa-wait-times.json...")
    wait_times = fetch_table(url, key, "consulate_wait_times",
                             order="scraped_at.desc")
    wait_times_path = DATA_DIR / "visa-wait-times.json"
    wait_times_path.write_text(json.dumps(wait_times, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ visa-wait-times.json ({len(wait_times)} rows)")

    # 10. Build instagram-embeds.json (portrait photo embeds for homepage)
    print("  Building instagram-embeds.json...")
    ig_embeds = fetch_table(url, key, "instagram_embeds",
                            order="likes.desc",
                            filters={"active": "eq.true"},
                            select="shortcode,account,category,likes,caption_preview")
    ig_path = DATA_DIR / "instagram-embeds.json"
    ig_path.write_text(json.dumps(ig_embeds, ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ instagram-embeds.json ({len(ig_embeds)} embeds)")

    # 11. Build trailers.json (latest YouTube trailers from entertainment articles)
    print("  Building trailers.json...")
    trailers = _build_trailers(recent_articles)
    trailers_path = DATA_DIR / "trailers.json"
    trailers_path.write_text(json.dumps(
        {"generated_at": datetime.now(timezone.utc).isoformat(), "trailers": trailers},
        ensure_ascii=False, separators=(",", ":")))
    print(f"  ✓ trailers.json ({len(trailers)} trailers)")

    # 12. Build diaspora-briefs.json (homepage Diaspora Briefs rail).
    # Muse Feed trial (2026-12-27): cards are converted from the Muse
    # Feed cache (pipeline/.state/feed-units.json), deduped against our
    # published articles. build_briefs.py (deadline registry + own
    # articles) stays in the repo as the revert path. The converter
    # runs ONLY when the feed cache exists — a missing cache leaves
    # the existing diaspora-briefs.json untouched. A briefs failure
    # must never break the feed build.
    print("  Building diaspora-briefs.json...")
    feed_cache = Path(__file__).resolve().parent / ".state" / "feed-units.json"
    if not feed_cache.exists():
        print("  ⚠ feed-units cache missing — "
              "diaspora-briefs.json left untouched")
    else:
        try:
            import build_briefs_feed
            build_briefs_feed.main()
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠ diaspora-briefs build failed (continuing): "
                  f"{type(e).__name__}: {e}")

    print("=== Done ===")


if __name__ == "__main__":
    main()
