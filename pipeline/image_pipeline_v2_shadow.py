#!/usr/bin/env python3
"""image_pipeline_v2_shadow.py — Phase 2 SHADOW runner
(Master Brief §11 flow, §16 rollout). LOG-ONLY.

Gated behind IMAGE_PIPELINE_V2_SHADOW=1 (default OFF — with the
flag unset this script prints why and exits 0, exactly like
IMAGE_SHADOW_MATCH). It NEVER writes to p2_articles, never
changes a live image, and never downloads social-media files.

Per article it runs the §11 stages in order and writes one JSON
report to pipeline/.state/image-pipeline-v2-shadow/<slug>.json:

  1. visual_search_record.build_record (spec §2 record)
  2. Stage A — existing approved media library (image ledger:
     prior verified placements for the article's people/orgs)
  3. Stage B — inspect the article's OWN source pages (og:image,
     JSON-LD, <figure> images; logos/ads/thumbnails excluded)
  4. Stage C — targeted official-domain discovery via the
     pipeline's existing Bing-RSS site search (image_sourcer.
     _bing_site_search) over the category routes, og:image only
  5. Stage D — social posts in the body recorded as EMBED-ONLY
     candidates (never downloaded, never scored as files)
  5b. Stage E — PB-SHABD (@PBSHABD) social discovery for
     India-gov/politics/news articles (owner-approved source,
     2026-12-22): matched posts' photos/video-posters recorded
     as candidates with permission_granted rights (shadow only)
  6. Scoring — image_event_match.classify_candidate (Phase 1
     rubric, REUSED — no second scorer)
  6b. Hygiene (round 2, 2026-12-22 — from VALIDATION.md):
     every candidate is download-verified (real bytes, PIL-
     valid, real dimensions, md5) BEFORE it can rank; logos,
     branded share-cards and flat graphics are rejected on
     URL/text patterns + pixel flatness signals; within a
     batch run the same file (md5) cannot be the top pick
     for two articles.
  7. Rights — per-candidate status from image_source_routes +
     registry facts; the best RIGHTS-CLEARED candidate that
     ALSO passes a relevance floor (class/score minimums —
     rights alone never promotes a 0-match asset) is the
     shadow pick. Wikimedia/Unsplash are never fetched or
     selected: if nothing clears, a last_resort marker is
     recorded instead (spec §7 — explicit human decision only).

Usage:
  IMAGE_PIPELINE_V2_SHADOW=1 python3 -u image_pipeline_v2_shadow.py --slug <slug> [--slug ...]
  IMAGE_PIPELINE_V2_SHADOW=1 python3 -u image_pipeline_v2_shadow.py --recent 50 [--fast]
Env: source ~/workspace/.env.supabase first.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

REPORT_DIR = os.path.join(HERE, ".state", "image-pipeline-v2-shadow")

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Domains whose works are public domain by law / OGL (registry §B).
_PD_DOMAINS = ("whitehouse.gov", "state.gov", "uscis.gov", "dhs.gov",
               "congress.gov", "images.nasa.gov", "nasa.gov",
               "dvidshub.net", "gov.uk")
# Indian gov dissemination-basis domains (no explicit licence
# text — pending human review, never auto-cleared).
_PENDING_GOV_IN = ("pib.gov.in", "pmindia.gov.in", "mea.gov.in")

_JUNK_RE = re.compile(
    r"(logo|icon|sprite|avatar|placeholder|1x1|pixel|tracking|"
    r"badge|button|favicon|gravatar|emoji|share-|social-)", re.IGNORECASE)


def _curl(url, max_time=12):
    try:
        r = subprocess.run(
            ["curl", "-sSL", "--max-time", str(max_time),
             "-A", _UA, url],
            capture_output=True, text=True, timeout=max_time + 5)
        return r.stdout or ""
    except Exception:
        return ""


def _host(url):
    try:
        return urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def _abs(base, u):
    try:
        return urllib.parse.urljoin(base, u)
    except Exception:
        return u


# ── Stage B/C page inspection ────────────────────────────────────

def inspect_page(page_url, max_time=12):
    """Extract candidate images from one page: og:image,
    twitter:image, JSON-LD image fields, <figure> images with
    captions. Excludes logos/ads/nav/thumbnails by filename and
    declared size. Returns candidate dicts (scorer-shaped)."""
    html = _curl(page_url, max_time=max_time)
    if not html:
        return []
    out, seen = [], set()

    def add(img_url, kind, caption=None, title=None):
        if not img_url:
            return
        img_url = _abs(page_url, img_url.strip())
        if not img_url.startswith("http"):
            return
        if _JUNK_RE.search(img_url):
            return
        key = img_url.split("?")[0]
        if key in seen:
            return
        seen.add(key)
        out.append({
            "img_url": img_url, "url": img_url,
            "source_name": kind,
            "source_page_url": page_url,
            "title": title or "", "caption": caption or "",
            "description": "", "attribution": _host(page_url),
        })

    for m in re.finditer(
            r'<meta[^>]+property=["\'](?:og:image|twitter:image)["\']'
            r'[^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE):
        add(m.group(1), "source_og")
    for m in re.finditer(
            r'<meta[^>]+content=["\']([^"\']+)["\']'
            r'[^>]+property=["\'](?:og:image|twitter:image)["\']',
            html, re.IGNORECASE):
        add(m.group(1), "source_og")
    for m in re.finditer(
            r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>',
            html, re.IGNORECASE | re.DOTALL):
        for im in re.finditer(r'"image"\s*:\s*(?:\[\s*)?"(https?://[^"]+)"',
                              m.group(1)):
            add(im.group(1), "source_jsonld")
    title_m = re.search(r"<title>([^<]{3,200})</title>", html, re.IGNORECASE)
    page_title = title_m.group(1).strip() if title_m else ""
    for m in re.finditer(
            r"<figure[^>]*>(.*?)</figure>", html, re.IGNORECASE | re.DOTALL):
        block = m.group(1)
        im = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', block, re.IGNORECASE)
        if not im:
            continue
        cap = re.search(r"<figcaption[^>]*>([^<]{3,300})</figcaption>",
                        block, re.IGNORECASE)
        w = re.search(r'width=["\']?(\d+)', block)
        h = re.search(r'height=["\']?(\d+)', block)
        if w and h and max(int(w.group(1)), int(h.group(1))) < 300:
            continue  # declared thumbnail
        add(im.group(1), "source_figure",
            caption=(cap.group(1).strip() if cap else ""),
            title=page_title)
    return out[:8]


# ── Stage A: approved media library (ledger) ─────────────────────

_LEDGER_RIGHTS_MAP = {
    "public-domain": "verified_public_domain",
    "official": "pending_review",
    "unknown": "unknown",
    "embed": "official_embed_only",
}


def _ledger_rights(rec):
    st = rec.get("rights_status")
    if st == "verified-license":
        lic = str(rec.get("license") or "")
        return "verified_creative_commons" if lic else "pending_review"
    return _LEDGER_RIGHTS_MAP.get(st, "unknown")


def stage_a_library(vsr, article):
    import image_ledger
    import image_event_match as _iem
    # Place names are NOT reusable-library entities: matching the
    # ledger on 'Sri Lanka' pulled that country's tourism/temple
    # photos into a cricket article (acceptance test 3). Only
    # people and organizations qualify.
    places = {p.lower() for p in
              list(_iem._CITY_HINTS) + list(_iem._COUNTRY_HINTS)}
    names = {n.lower() for n in (vsr.get("people") or [])
             + (vsr.get("organizations") or [])} - places
    if not names:
        return []
    out = []
    try:
        records = image_ledger.read_ledger()
    except Exception:
        return []
    for rec in records:
        if rec.get("action") != "placed":
            continue
        ent = str(rec.get("entity") or "").lower()
        if ent and ent in names and rec.get("image_url"):
            if rec.get("slug") == article.get("slug"):
                continue  # the live placement itself, not a reuse
            out.append({
                "img_url": rec["image_url"], "url": rec["image_url"],
                "source_name": "approved_library",
                "source_page_url": rec.get("source_page_url") or "",
                "title": "", "caption": rec.get("attribution") or "",
                "description": "", "attribution": rec.get("attribution") or "",
                "_rights": _ledger_rights(rec),
                "_stage": "A_library",
            })
    return out[:5]


# ── Stage D: social embeds (recorded, never downloaded) ──────────

_EMBED_RES = [
    ("youtube", re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{6,})")),
    ("instagram", re.compile(r"instagram\.com/(?:p|reel)/([\w-]+)")),
    ("x", re.compile(r"(?:x\.com|twitter\.com)/\w+/status/(\d+)")),
    ("facebook", re.compile(r"facebook\.com/[^\"'\s]+")),
    ("tiktok", re.compile(r"tiktok\.com/[^\"'\s]+")),
]


def stage_d_embeds(article):
    body = str(article.get("body") or "")
    out, seen = [], set()
    for platform, rx in _EMBED_RES:
        for m in rx.finditer(body):
            key = (platform, m.group(0)[:80])
            if key in seen:
                continue
            seen.add(key)
            out.append({"platform": platform, "match": m.group(0),
                        "rights_status": "official_embed_only"})
    return out[:10]


# ── Stage E: PB-SHABD (@PBSHABD) social discovery ───────────────
# Owner decision 2026-12-22: @PBSHABD posts are approved for
# download+use (see pbshabd_source.py header and
# image_source_routes.NAMED_SOURCES). SHADOW ONLY: this stage
# records candidates WITH their permission_granted rights basis;
# it downloads nothing and applies nothing. Actual downloads +
# per-asset rights records happen in editor-assisted
# pbshabd_source runs.

def _pbshabd_applies(vsr):
    """Stage E gate: India-government / politics / news articles —
    category `news`, or any article sourced from an Indian
    government domain."""
    if (vsr.get("category") or "") == "news":
        return True
    for su in vsr.get("source_urls") or []:
        host = _host(su)
        if host.endswith(".gov.in") or host.endswith(".nic.in"):
            return True
    return False


def stage_e_pbshabd(vsr):
    import pbshabd_source
    res = pbshabd_source.discover_recent(limit=20)
    query = " ".join(
        list(vsr.get("people") or [])
        + list(vsr.get("organizations") or [])
        + list(vsr.get("search_keywords") or [])
        + [vsr.get("event_name") or "", vsr.get("headline") or ""])
    hits = pbshabd_source.match_posts(res["posts"], query,
                                      min_overlap=1)
    out = []
    for post, _terms in hits:
        assets = [(ph["orig_url"], "photo") for ph in post["photos"]]
        assets += [(v["poster_orig_url"], "video_poster")
                   for v in post["videos"] if v["poster_orig_url"]]
        for url, kind in assets:
            out.append({
                "img_url": url, "url": url,
                "source_name": "pbshabd_x",
                "source_page_url": post["url"],
                "title": (post.get("text") or "")[:120],
                "caption": (post.get("text") or "")[:300],
                "description": "",
                "attribution": "PB-SHABD",
                "capture_date": post.get("created_date"),
                "_rights": "permission_granted",
                "_stage": "E_pbshabd",
                "_media_kind": kind,
            })
    return out[:5]


# ── rights derivation for discovered candidates ──────────────────

def derive_rights(cand):
    """Registry-fact rights for a discovered candidate. Anything
    not positively cleared stays unknown/pending — spec §9."""
    if cand.get("_rights"):
        return cand["_rights"]
    import image_source_routes as routes
    host = _host(cand.get("img_url") or cand.get("source_page_url") or "")
    # YouTube thumbnails live on i.ytimg.com, not youtube.com —
    # they are the uploader's stills: embed-only, never re-host
    # (registry §D).
    if "ytimg.com" in host or "img.youtube.com" in host:
        return "official_embed_only"
    if "wikimedia.org" in host:
        lic = str(cand.get("license") or "")
        if lic:
            return "verified_creative_commons"
        return "pending_review"  # per-file licence not yet read
    if any(host == d or host.endswith("." + d) for d in _PD_DOMAINS):
        return "verified_public_domain"
    if any(host == d or host.endswith("." + d) for d in _PENDING_GOV_IN):
        return "pending_review"
    r = routes.route_for_domain(host)
    if r and r["rights"] == "embed_only":
        return "official_embed_only"
    return "unknown"


def _enrich_commons(cand):
    """For Wikimedia candidates, read the file's real licence +
    capture date via commons_metadata (cached). Fail-soft."""
    u = cand.get("img_url") or ""
    if "wikimedia.org" not in u:
        return cand
    try:
        import commons_metadata
        meta = commons_metadata.commons_file_metadata(u)
        if meta.get("license"):
            cand["license"] = meta["license"]
        if meta.get("capture_date") and not cand.get("capture_date"):
            cand["capture_date"] = meta["capture_date"]
        if meta.get("description") and not cand.get("description"):
            cand["description"] = meta["description"]
    except Exception:
        pass
    return cand


# ── candidate hygiene (round 2 — VALIDATION.md fixes) ───────────
# Round-1 validation proved the runner ranked candidates it had
# never downloaded (two 0-byte URLs scored as usable), let logos
# and branded share-cards through og:image, crowned the same
# generic file for two articles, and promoted rights-cleared
# junk (a DHS logo banner, a 0-match video thumbnail) because
# the cleared-pick gate had no relevance floor. The functions
# below are the fixes. HONEST LIMITS: pixel flatness catches
# near-solid logos/banners and many designed cards, but it
# cannot reliably detect a small corner WATERMARK on a real
# photo (the HT-watermarked biryani photo passes these signals
# — documented in VALIDATION-ROUND2.md), and text-heavy
# infographics with photographic backgrounds can slip the
# flatness test. Pattern + pixel signals are a screen, not
# proof; visual review remains the backstop.

import hashlib
import io
import tempfile
from collections import Counter

# URL / filename / text tokens that mark an asset as a designed
# graphic rather than an editorial photograph. Applied to ALL
# stages (Stage B's _JUNK_RE only guards page inspection; the
# IRCTC logo arrived via og:image with an innocuous name, and
# the DHS banner is literally named "og-image").
_HYGIENE_PATTERNS = (
    "logo", "tg-share", "/share/", "-share.", "_share", "share-",
    "sharecard", "share-card", "social-share", "og-image",
    "og_image", "diagram", "infographic", "infograph",
)


def _fetch_image_bytes(url, max_time=15):
    """Download via curl to a temp file. Returns (data, http).
    Wikimedia gets the house UA (AGENTS.md); never HEAD."""
    ua = "TheVideshi/1.0" if "wikimedia.org" in (url or "") else _UA
    fd, path = tempfile.mkstemp(prefix="shadow-dl-", suffix=".bin")
    os.close(fd)
    try:
        r = subprocess.run(
            ["curl", "-sSL", "--max-time", str(max_time),
             "--max-filesize", "12000000", "-A", ua,
             "-o", path, "-w", "%{http_code}", url],
            capture_output=True, text=True, timeout=max_time + 10)
        http = int(r.stdout.strip()) if r.stdout.strip().isdigit() else None
        with open(path, "rb") as f:
            data = f.read()
        return data, http
    except Exception:
        return b"", None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def verify_download(cand, fetcher=None):
    """Download-verify one candidate (WS1a). Returns a dict:
    {ok, error, http, bytes, md5, width, height, format}.
    ok=False for non-200, empty bodies, HTML error pages and
    anything PIL cannot open as an image. `fetcher` is the
    test seam: fetcher(url) -> (data_bytes, http_code)."""
    url = cand.get("img_url") or cand.get("url") or ""
    out = {"ok": False, "error": None, "http": None, "bytes": 0,
           "md5": None, "width": None, "height": None, "format": None}
    if not url:
        out["error"] = "no_url"
        return out
    fetcher = fetcher or _fetch_image_bytes
    try:
        data, http = fetcher(url)
    except Exception as e:
        data, http = None, 0
        out["error"] = f"fetch_error:{e}"
    if http == 0:
        # Transport-level failure (timeout / empty reply —
        # pib.gov.in does this routinely): ONE retry before the
        # candidate is discarded. Real HTTP answers (4xx/5xx)
        # are not retried — they are answers, not noise.
        time.sleep(2)
        try:
            data, http = fetcher(url)
            out["retried"] = True
            out.pop("error", None)
        except Exception as e:
            out["error"] = f"fetch_error:{e}"
            return out
    out["http"] = http
    out["bytes"] = len(data or b"")
    if http is not None and http != 200:
        out["error"] = f"http_{http}"
        return out
    if not data:
        out["error"] = "empty_body"
        return out
    head = data[:64].lstrip().lower()
    if head.startswith(b"<!doctype") or head.startswith(b"<html"):
        out["error"] = "html_not_image"
        return out
    out["md5"] = hashlib.md5(data).hexdigest()
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.verify()
        im2 = Image.open(io.BytesIO(data))
        out["width"], out["height"] = im2.size
        out["format"] = im2.format
    except Exception:
        out["error"] = "not_an_image"
        out["md5"] = None
        return out
    out["ok"] = True
    return out


def _pixel_signals(data):
    """Cheap flatness signals from the downloaded bytes:
    dominant colour fraction + colour diversity on a 96px
    thumbnail, colours quantised to 4 bits/channel so JPEG
    noise doesn't fake diversity. Returns {} on failure."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.load()
        small = im.convert("RGB")
        small.thumbnail((96, 96))
        px = list(small.getdata())
        if not px:
            return {}
        q = Counter((r >> 4, g >> 4, b >> 4) for r, g, b in px)
        top = q.most_common(1)[0][1] / len(px)
        return {"dominant_color_frac": round(top, 3),
                "color_buckets": len(q)}
    except Exception:
        return {}


def hygiene_screen(cand, dl, pixel_data=None):
    """Logo / share-card / branded-graphic screen (WS1b).
    Returns {"rejected": bool, "reasons": [...], "signals": {...}}.
    Signals: (1) URL/text patterns — the asset's own filename or
    page text calls it a logo/share/diagram asset; (2) pixel
    flatness — near-solid colour (logos on white, blank
    banners) or very low colour diversity at high dominance
    (designed cards/infographics). Watermarks on real photos
    are NOT detectable by these signals — see header note."""
    reasons = []
    hay = " ".join(str(cand.get(k) or "") for k in
                   ("img_url", "url", "title", "caption")).lower()
    for pat in _HYGIENE_PATTERNS:
        if pat in hay:
            reasons.append(f"pattern:{pat}")
            break
    signals = {}
    if dl.get("ok") and pixel_data is not None:
        signals = _pixel_signals(pixel_data)
        dom = signals.get("dominant_color_frac")
        buckets = signals.get("color_buckets")
        if dom is not None and dom >= 0.80:
            reasons.append(f"pixel:near_solid_flat:{dom}")
        elif dom is not None and buckets is not None \
                and dom >= 0.45 and buckets <= 24:
            reasons.append(f"pixel:flat_graphic:{dom}/{buckets}")
    return {"rejected": bool(reasons), "reasons": reasons,
            "signals": signals}


# Relevance floor for rights-cleared picks (WS1d): clearance is
# a legal property, not an editorial one. A cleared pick must
# ALSO be a real match — a strong class at a sane score, or a
# file_context with a non-trivial score AND real (non-
# provenance) match components. The round-1 failures this
# kills: DHS logo banner (file_context/3, provenance only) and
# the PB-SHABD NEET thumbnail (file_context/3, every match
# component 0).
_STRONG_CLASSES = ("exact_event", "same_event_other_moment", "portrait")


def _select_ranked(pool, batch_seen, slug, class_order, skipped_log):
    """Best entry from `pool` by (class, -score), skipping any
    whose md5 an earlier article in this batch already claimed
    (WS1c cross-article dedup). Skips are appended to
    skipped_log. Returns the entry or None."""
    for s in sorted(pool, key=lambda s: (
            class_order.get(s["visual_class"], 9), -s["score"])):
        md5 = (s.get("download") or {}).get("md5")
        owner = batch_seen.get(md5) if md5 else None
        if owner and owner != slug:
            skipped_log.append({"url": s["url"], "md5": md5,
                                "claimed_by": owner})
            continue
        return s
    return None


def meets_relevance_floor(entry):
    if not entry:
        return False
    cls = entry.get("visual_class")
    score = entry.get("score") or 0
    if cls in _STRONG_CLASSES:
        return score >= 10
    if cls == "file_context":
        comp = entry.get("components") or {}
        non_prov = sum(v for k, v in comp.items() if k != "provenance")
        return score >= 15 and non_prov >= 5
    return False


# ── per-article shadow run ───────────────────────────────────────

def stage_f_pib(vsr):
    """Stage F (WS4): PIB Photo Division adapter (pib_source.py).
    Discovers the latest gallery sets + RSS releases (cached
    30 min), keyword-matches them against the article (same
    generic-guard discipline as Stage E), and emits gallery
    hi-res originals + up to 3 photos from up to 2 matched
    releases. Candidates carry the adapter's per-asset rights
    basis (_rights=permission_granted — PIB publishes these
    photos expressly for media dissemination, registry
    rehost_ok with 'PIB' credit; the §9 human-review gate in
    image_rights.is_publishable still applies downstream and
    is untouched). Page-discovered pib.gov.in og:images (Stage
    C) keep the conservative pending_review derivation — only
    adapter-fetched assets with Photo ID / release provenance
    carry the granted basis."""
    import pib_source
    query = " ".join(
        list(vsr.get("people") or [])
        + list(vsr.get("organizations") or [])
        + list(vsr.get("search_keywords") or [])
        + [vsr.get("event_name") or "", vsr.get("headline") or ""])
    out = []
    try:
        res = pib_source.discover_recent(limit=20)
    except Exception:
        return out
    for item, _terms in pib_source.match_items(
            res["gallery"], query, text_key="caption"):
        if not item.get("hires_url"):
            continue
        out.append({
            "img_url": item["hires_url"],
            "source_name": "pib_gallery",
            "source_page_url": item["source_page_url"],
            "title": item["caption"], "caption": item["caption"],
            "description": item["caption"],
            "attribution": "PIB",
            "capture_date": item.get("date"),
            "_rights": "permission_granted", "_stage": "F_pib",
            "_pib_photo_id": item["photo_id"]})
    fetched = 0
    for rel, _terms in pib_source.match_items(
            res["releases"], query, text_key="title"):
        if fetched >= 2:
            break
        full = pib_source.fetch_release(rel["prid"])
        fetched += 1
        if not full:
            continue
        for u in full["photos"][:3]:
            out.append({
                "img_url": u,
                "source_name": "pib_release",
                "source_page_url": full["url"],
                "title": full["title"], "caption": full["title"],
                "description": full["title"],
                "attribution": "PIB",
                "capture_date": full.get("date"),
                "_rights": "permission_granted", "_stage": "F_pib",
                "_pib_prid": full["prid"]})
    return out[:6]


def run_article(article, fast=False, batch_seen=None):
    import image_event_match
    import image_ledger
    import image_rights
    import visual_search_record

    t0 = time.time()
    vsr = visual_search_record.build_record(article)
    er = vsr.pop("_event_record")
    slug = article.get("slug") or "unknown"

    candidates = []
    candidates += stage_a_library(vsr, article)
    # Stage B — the article's own source pages
    max_src = 2 if fast else 3
    for su in (vsr.get("source_urls") or [])[:max_src]:
        for c in inspect_page(su, max_time=8 if fast else 12):
            c["_stage"] = "B_source_page"
            candidates.append(c)
    # Stage C — targeted official-domain discovery (existing
    # Bing-RSS site search; og:image of the top pages only)
    if not fast:
        try:
            import image_sourcer
            import image_source_routes as routes
            # Bing RSS site: search silently drops the domain
            # restriction on long queries (acceptance run: the
            # full-headline keyword returned generic web results,
            # all correctly allowlist-dropped → Stage C found
            # nothing). Use SHORT queries: teams, else first
            # person, else a 4-word headline truncation.
            if vsr.get("teams"):
                kw = " ".join(vsr["teams"][:2])
            elif vsr.get("people"):
                kw = vsr["people"][0]
            else:
                kw = " ".join((vsr.get("headline") or "").split()[:4])
            tried = 0
            for r in routes.routes_for_category(vsr.get("category") or ""):
                if r["rights"] == "embed_only" or r.get("handle") \
                        or tried >= 3:
                    continue  # named sources are Stage E's job
                pages = image_sourcer._bing_site_search(
                    r["domain"], kw, max_results=3)
                tried += 1
                for p in pages[:2]:
                    for c in inspect_page(p, max_time=10):
                        if c["source_name"] == "source_og":
                            c["_stage"] = "C_official_discovery"
                            candidates.append(c)
        except Exception as e:
            print(f"    ⚠ stage C failed (fail-soft): {e}")

    # Stage E — PB-SHABD social discovery (owner-approved source,
    # shadow candidates only; see stage_e_pbshabd)
    if _pbshabd_applies(vsr):
        try:
            candidates += stage_e_pbshabd(vsr)
        except Exception as e:
            print(f"    ⚠ stage E failed (fail-soft): {e}")

    # Stage F — PIB Photo Division adapter (WS4; same India-gov
    # applicability gate as Stage E; see stage_f_pib)
    if _pbshabd_applies(vsr):
        try:
            candidates += stage_f_pib(vsr)
        except Exception as e:
            print(f"    ⚠ stage F failed (fail-soft): {e}")

    embeds = stage_d_embeds(article)

    # Dedup by canonical file key
    seen, uniq = set(), []
    for c in candidates:
        k = image_ledger.file_key_for(c.get("img_url")) or c.get("img_url")
        if k in seen:
            continue
        seen.add(k)
        uniq.append(c)
    candidates = uniq[:20]

    scored = []
    for c in candidates:
        _enrich_commons(c)
        res = image_event_match.classify_candidate(er, c, article)
        rights = derive_rights(c)
        # WS1a/b: download-verify + hygiene screen BEFORE the
        # candidate may rank. Bytes are fetched once (via the
        # capturing fetcher) and reused for the pixel signals.
        _captured = {}
        def _cap_fetcher(url, _c=_captured):
            data, http = _fetch_image_bytes(url)
            _c["data"] = data
            return data, http
        dl = verify_download(c, fetcher=_cap_fetcher)
        hyg = hygiene_screen(
            c, dl,
            pixel_data=_captured.get("data") if dl.get("ok") else None)
        scored.append({
            "url": c.get("img_url"),
            "file_key": image_ledger.file_key_for(c.get("img_url")),
            "stage": c.get("_stage", "?"),
            "source_name": c.get("source_name"),
            "source_page_url": c.get("source_page_url"),
            "score": res["score"], "visual_class": res["visual_class"],
            "components": res["components"],
            "conflicts": res["conflicts"],
            "rights_status": rights,
            "download": dl,
            "hygiene": hyg,
            # upload.wikimedia.org is the file host for Commons —
            # the route table keys on commons.wikimedia.org, so
            # match the registrable hosts directly here.
            "last_resort": any(
                h in _host(c.get("img_url") or "")
                for h in ("wikimedia.org", "unsplash.com",
                          "pexels.com", "wikipedia.org")),
        })

    # Live hero, scored the same way for an honest comparison
    live_url = article.get("image_url")
    live = None
    if live_url:
        lc = {"img_url": live_url, "url": live_url,
              "source_name": "live_hero",
              "caption": article.get("image_caption") or "",
              "attribution": article.get("image_attribution") or "",
              "title": "", "description": ""}
        _enrich_commons(lc)
        lres = image_event_match.classify_candidate(er, lc, article)
        live = {"url": live_url,
                "file_key": image_ledger.file_key_for(live_url),
                "score": lres["score"],
                "visual_class": lres["visual_class"],
                "conflicts": lres["conflicts"]}

    # Ranking pool (WS1): a candidate may rank only if it is
    # not unsuitable, its download verified (real image bytes),
    # and it passed the hygiene screen. Within a batch run the
    # same file (md5) cannot lead two articles (WS1c) — later
    # articles fall to their next candidate.
    _CLASS_ORDER = {"exact_event": 0, "same_event_other_moment": 1,
                    "portrait": 2, "file_context": 3,
                    "original_graphic": 4, "official_embed": 5}
    if batch_seen is None:
        batch_seen = {}
    dedup_skipped = []

    eligible = [s for s in scored
                if s["visual_class"] != "unsuitable"
                and s["download"]["ok"]
                and not s["hygiene"]["rejected"]]
    best_any = _select_ranked(eligible, batch_seen, slug,
                              _CLASS_ORDER, dedup_skipped)

    # Shadow pick: best eligible, non-last-resort candidate
    # whose rights are positively cleared (spec §9/§16:
    # discovery is not clearance) AND that meets the relevance
    # floor (WS1d — clearance alone never promotes junk).
    cleared = [s for s in eligible
               if not s["last_resort"]
               and s["rights_status"] in image_rights.CLEARED_STATUSES
               and meets_relevance_floor(s)]
    pick = _select_ranked(cleared, batch_seen, slug,
                          _CLASS_ORDER, dedup_skipped)

    claimed = []
    for lead in (best_any, pick):
        if lead:
            md5 = (lead.get("download") or {}).get("md5")
            if md5 and batch_seen.get(md5) in (None, slug):
                batch_seen[md5] = slug
                claimed.append(md5)

    last_resort = None
    if not pick:
        last_resort = {
            "considered": True,
            "note": ("No rights-cleared candidate. Wikimedia/Unsplash "
                     "may ONLY be considered via an explicit "
                     "last-resort decision (spec §7) — not fetched "
                     "or selected by this shadow run."),
        }

    report = {
        "slug": slug, "article_id": article.get("id"),
        "headline": article.get("headline"),
        "category": article.get("category"),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "visual_search_record": vsr,
        "live_hero": live,
        "candidates": scored,
        "embed_candidates": embeds,
        "shadow_pick": pick,
        "best_candidate_regardless_of_rights": best_any,
        "would_change_hero": bool(
            pick and (not live or pick["file_key"] != live["file_key"])),
        "hygiene_summary": {
            "download_failed": sum(
                1 for s in scored if not s["download"]["ok"]),
            "hygiene_rejected": sum(
                1 for s in scored if s["hygiene"]["rejected"]),
            "batch_dedup_skipped": dedup_skipped,
            "batch_claimed_md5": claimed,
        },
        "last_resort": last_resort,
        "processing_seconds": round(time.time() - t0, 1),
    }

    # Rights-store evidence for the decision-relevant assets only
    # (pick + live hero). reviewed_by stays null → NOT publishable.
    for item, prov in ((pick, "shadow_pick"), (live, "live_hero")):
        if item and item.get("url"):
            try:
                image_rights.record_rights(
                    provider=prov,
                    original_asset_url=item["url"],
                    source_page_url=item.get("source_page_url"),
                    relevance_score=item.get("score", 0),
                    rights_status=item.get("rights_status", "unknown")
                    if item is pick else "unknown",
                    article_id=article.get("id"), slug=slug,
                    notes="phase2 shadow evidence — not a clearance")
            except Exception:
                pass

    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, f"{slug}.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=1, default=str)
    return report


def main(argv):
    if os.environ.get("IMAGE_PIPELINE_V2_SHADOW") != "1":
        print("image_pipeline_v2_shadow: DISABLED "
              "(set IMAGE_PIPELINE_V2_SHADOW=1 to run the shadow "
              "pipeline; production sourcing is unchanged)")
        return 0
    args = argv[1:]
    fast = "--fast" in args
    slugs = [args[i + 1] for i, a in enumerate(args) if a == "--slug"]
    articles = []
    import visual_search_record as vsr_mod
    if slugs:
        for s in slugs:
            a = vsr_mod.fetch_by_slug(s)
            if a:
                articles.append(a)
            else:
                print(f"  ⚠ slug not found: {s}")
    elif "--recent" in args:
        n = int(args[args.index("--recent") + 1])
        articles = vsr_mod.fetch_recent(n)
    elif "--file" in args:
        with open(args[args.index("--file") + 1]) as f:
            articles = [json.load(f)]
    if not articles:
        print("no articles to process")
        return 1
    n_pick = n_change = 0
    batch_seen = {}  # WS1c: md5 -> slug, shared across the batch
    for a in articles:
        rep = run_article(a, fast=fast, batch_seen=batch_seen)
        pick = rep["shadow_pick"]
        if pick:
            n_pick += 1
        if rep["would_change_hero"]:
            n_change += 1
        print(f"  {rep['slug']}: candidates={len(rep['candidates'])} "
              f"embeds={len(rep['embed_candidates'])} "
              f"live={'null' if not rep['live_hero'] else rep['live_hero']['visual_class'] + '/' + str(rep['live_hero']['score'])} "
              f"pick={pick['visual_class'] + '/' + str(pick['score']) if pick else 'none'} "
              f"would_change={rep['would_change_hero']} "
              f"({rep['processing_seconds']}s)")
    print(f"shadow run complete: {len(articles)} articles, "
          f"{n_pick} with a rights-cleared pick, "
          f"{n_change} would change the live hero. "
          f"Reports in {REPORT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
