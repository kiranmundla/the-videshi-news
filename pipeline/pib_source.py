#!/usr/bin/env python3
"""pib_source.py — PIB Photo Division image source for The Videshi
(Phase 2, shadow-first). Mirrors pbshabd_source.py's shape.

PROVENANCE / RIGHTS BASIS (IMAGE-SOURCE-REGISTRY.md, 2026-12-22):
  The Press Information Bureau (Government of India) publishes
  dated, captioned publicity photographs — with a Photo ID per
  image — expressly for media dissemination. The registry grades
  PIB "RE-HOST OK" on that dissemination basis: free download,
  credit "PIB" as practice. There is NO explicit per-photo
  licence text on the gallery, so the basis recorded per asset
  is the dissemination purpose itself (see EVIDENCE below), and
  reviewed_by stays null — the human-review gate in
  image_rights.is_publishable() is NOT bypassed by this module.

READ PATHS — what actually works from this server (live-tested
2026-12-22):
  (a) Photo gallery https://pib.gov.in/Photogallery.aspx
      (lang=1&reg=1): server-rendered listing of the latest
      photo set(s) — English caption per photo, "(Photo Id:N)",
      and a Downloadimg.aspx?fn=... link per photo serving the
      ORIGINAL file (verified: 2200x1466 JPEG). Captions in the
      listing are truncated (~55 chars); the names/events still
      carry the match signal.
  (b) Press releases via RSS https://pib.gov.in/RssMain.aspx
      (ModId=6&Lang=1&Regid=3): ~20 recent releases with PRIDs
      and titles (mixed Hindi/English — PIB issues many releases
      Hindi-first; the English version carries its own PRID).
      Each release page (PressReleaseIframePage.aspx?PRID=)
      embeds its photos at static.pib.gov.in/WriteReadData/
      userfiles/image/... — full-size originals.
  (c) AllRel.aspx is JS-driven (no server-rendered links) and
      is NOT used.
  pib.gov.in is FLAKY from this server (empty replies, slow
  first byte): every fetch retries up to 3 times. Discovery is
  cached for 30 min in .state/ like pbshabd's.

Usage:
  python3 -u pib_source.py --discover --limit 10
  python3 -u pib_source.py --fetch 2353455
  python3 -u pib_source.py --fetch https://pib.gov.in/PressReleaseIframePage.aspx?PRID=2353455
  python3 -u pib_source.py --match "president khelo india youth games"
No env needed (public endpoints only).
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PROVIDER = "PIB Photo Division"
COPYRIGHT_OWNER = "Government of India / Press Information Bureau"
ATTRIBUTION = "PIB"
LICENSE_TYPE = ("Government of India publicity photograph (PIB Photo "
                "Division) — published for media dissemination; "
                "re-host with 'PIB' attribution")
EVIDENCE = ("PIB Photo Division publishes dated, captioned photos "
            "with Photo IDs expressly for media dissemination; "
            "IMAGE-SOURCE-REGISTRY.md (2026-12-22) grades PIB "
            "rehost_ok with PIB credit. No explicit per-photo "
            "licence text exists on the gallery — the recorded "
            "basis is the dissemination purpose.")
HERO_MIN_WIDTH = 800
DISCOVERY_CACHE = os.path.join(HERE, ".state", "pib-discovery-cache.json")
DISCOVERY_TTL = 1800
DEFAULT_OUT = os.path.join(HERE, ".state", "pib-assets")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

GALLERY_URL = "https://pib.gov.in/Photogallery.aspx?lang=1&reg=1"
RSS_URL = ("https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3")
RELEASE_URL = "https://pib.gov.in/PressReleaseIframePage.aspx?PRID={prid}"
DOWNLOAD_URL = "https://pib.gov.in/Downloadimg.aspx?fn={fn}"

_PRID_RE = re.compile(r"PRID=(\d+)")


# ── small helpers ────────────────────────────────────────────────

def _curl(url, max_time=30, retries=3):
    """GET via curl (urllib fails through the proxy). PIB is
    flaky — retry empty/failed responses. Returns body text."""
    for attempt in range(retries):
        try:
            r = subprocess.run(
                ["curl", "-sSL", "--max-time", str(max_time),
                 "-A", _UA, url],
                capture_output=True, text=True,
                timeout=max_time + 10)
            if r.stdout:
                return r.stdout
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(2 * (attempt + 1))
    return ""


def _curl_download(url, dest, max_time=60):
    """Download to dest via curl; returns byte size or 0."""
    for attempt in range(2):
        try:
            r = subprocess.run(
                ["curl", "-sSL", "--max-time", str(max_time),
                 "-A", _UA, "-o", dest, url],
                capture_output=True, timeout=max_time + 10)
            if r.returncode == 0 and os.path.exists(dest) \
                    and os.path.getsize(dest) > 0:
                return os.path.getsize(dest)
        except Exception:
            pass
        time.sleep(2)
    return 0


def _strip_tags(html):
    import html as _html
    t = re.sub(r"<script.*?</script>", " ", html or "",
               flags=re.S | re.I)
    t = re.sub(r"<style.*?</style>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return _html.unescape(re.sub(r"\s+", " ", t)).strip()


def parse_release_ref(ref):
    """A PRID (digits) or any PIB release URL -> PRID string."""
    s = str(ref or "").strip()
    m = _PRID_RE.search(s)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{5,}", s):
        return s
    return None


def release_url(prid):
    return RELEASE_URL.format(prid=prid)


# ── gallery parsing ──────────────────────────────────────────────

def parse_gallery(html):
    """Parse Photogallery.aspx into photo dicts:
    {photo_id, caption, download_fn, hires_url, date}.
    Layout per item: caption text ... "(Photo Id:N)" ... a
    Downloadimg.aspx?fn= link for THAT photo after its caption.
    Dates: the page carries one set date ("22 Dec 2026 10:10 PM")
    applied to all items of the set."""
    if not html:
        return []
    date_m = re.search(r"(\d{2} [A-Z][a-z]{2} 20\d{2}) \d{1,2}:\d{2} [AP]M",
                       html)
    set_date = None
    if date_m:
        try:
            set_date = datetime.strptime(
                date_m.group(1), "%d %b %Y").date().isoformat()
        except ValueError:
            set_date = None
    id_marks = [(m.start(), m.group(1))
                for m in re.finditer(r"\(Photo Id:(\d+)\)", html)]
    fn_marks = [(m.start(), m.group(1)) for m in re.finditer(
        r"Downloadimg\.aspx\?fn=([^\"'&]+)", html)]
    out = []
    for i, (pos, pid) in enumerate(id_marks):
        # caption = plain text immediately before "(Photo Id:N)",
        # after the previous item's download block
        seg_start = fn_marks[i - 1][0] if 0 < i <= len(fn_marks) else max(
            0, pos - 1500)
        raw = html[seg_start:pos]
        # segment may begin mid-tag (window cut) — drop the
        # partial tag so its attributes don't leak into the text
        lt, gt = raw.find("<"), raw.find(">")
        if gt != -1 and (lt == -1 or gt < lt):
            raw = raw[gt + 1:]
        caption = _strip_tags(raw)[-220:].strip()
        caption = re.sub(r"^.*?Download\s+", "", caption).strip()
        # this photo's download fn = first fn mark AFTER its id
        fn = None
        for fpos, fval in fn_marks:
            if fpos > pos:
                fn = fval
                break
        out.append({
            "photo_id": pid,
            "caption": caption,
            "download_fn": fn,
            "hires_url": (DOWNLOAD_URL.format(fn=fn) if fn else None),
            "date": set_date,
            "source_page_url": GALLERY_URL,
        })
    return out


# ── release parsing ──────────────────────────────────────────────

def parse_rss(xml):
    """RSS -> [{prid, title, url}] (newest first as served)."""
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml or "", re.S):
        link = re.search(r"<link>([^<]+)</link>", item)
        title = re.search(r"<title>(.*?)</title>", item, re.S)
        if not link:
            continue
        prid = parse_release_ref(link.group(1))
        if not prid:
            continue
        out.append({"prid": prid,
                    "title": _strip_tags(title.group(1)) if title else "",
                    "url": link.group(1).strip()})
    return out


def parse_release(html, prid):
    """PressReleaseIframePage -> {prid, title, date, photos[],
    url}. Photos = embedded userfiles/image originals (the
    specificdocs/ header graphics are excluded)."""
    if not html:
        return None
    text = _strip_tags(html)
    title_m = re.search(r"Ministry of[^\n]{0,200}", text)
    # Headline: the release's own heading sits in the centered
    # block; fall back to the longest early text chunk.
    head_m = re.search(
        r"<h2[^>]*>(.*?)</h2>|<h3[^>]*>(.*?)</h3>", html, re.S | re.I)
    title = ""
    if head_m:
        title = _strip_tags(head_m.group(1) or head_m.group(2))
    date = None
    dm = re.search(r"Posted On:\s*(\d{2} [A-Z]{3} 20\d{2})", text) or \
        re.search(r"(\d{2} [A-Z][a-z]{2} 20\d{2}) \d{1,2}:\d{2} [AP]M", text)
    if dm:
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                date = datetime.strptime(
                    dm.group(1).title(), fmt).date().isoformat()
                break
            except ValueError:
                continue
    photos, seen = [], set()
    for m in re.finditer(
            r"<img[^>]+src=[\"']([^\"']*WriteReadData/userfiles/image/"
            r"[^\"']+)[\"']", html, re.I):
        u = m.group(1)
        if not u.startswith("http"):
            u = "https://pib.gov.in" + (u if u.startswith("/") else "/" + u)
        if u not in seen:
            seen.add(u)
            photos.append(u)
    return {"prid": str(prid), "title": title, "date": date,
            "photos": photos, "url": release_url(prid),
            "ministry_line": title_m.group(0) if title_m else ""}


# ── discovery ────────────────────────────────────────────────────

def _cache_read():
    try:
        with open(DISCOVERY_CACHE) as f:
            c = json.load(f)
        if time.time() - c.get("ts", 0) < DISCOVERY_TTL:
            return c
    except Exception:
        pass
    return None


def _cache_write(data):
    try:
        os.makedirs(os.path.dirname(DISCOVERY_CACHE), exist_ok=True)
        with open(DISCOVERY_CACHE, "w") as f:
            json.dump({"ts": time.time(), **data}, f)
    except Exception:
        pass


def discover_recent(limit=10, use_cache=True):
    """Recent PIB material: {gallery: [...], releases: [...],
    paths: [...]} — gallery photo sets + RSS releases, each
    path reported honestly (PIB flakiness included)."""
    if use_cache:
        c = _cache_read()
        if c:
            return {"gallery": c.get("gallery", [])[:limit],
                    "releases": c.get("releases", [])[:limit],
                    "paths": c.get("paths", []) + ["cache hit"]}
    paths = []
    gallery = parse_gallery(_curl(GALLERY_URL))
    paths.append(f"gallery: {len(gallery)} photos"
                 if gallery else "gallery: FAILED/empty (PIB flaky, "
                 "retries exhausted)")
    releases = parse_rss(_curl(RSS_URL))
    paths.append(f"rss: {len(releases)} releases"
                 if releases else "rss: FAILED/empty")
    if gallery or releases:
        _cache_write({"gallery": gallery, "releases": releases,
                      "paths": paths})
    return {"gallery": gallery[:limit], "releases": releases[:limit],
            "paths": paths}


def fetch_release(ref):
    """Fetch + parse one release by PRID/URL. None on failure."""
    prid = parse_release_ref(ref)
    if not prid:
        return None
    return parse_release(_curl(release_url(prid)), prid)


# ── keyword match (mirrors pbshabd.match_posts discipline) ───────

_STOP = set("the a an of to in on for and or at by with from as is "
            "was are be has have had will would".split())
_GENERIC = {"india", "indian", "delhi", "news", "government",
            "minister", "national"}


def match_items(items, query, min_overlap=1, text_key="title"):
    """Filter items whose text shares content words with `query`.
    Generic-only single-term matches do not qualify (same rule
    as pbshabd_source.match_posts). Returns [(item, terms)]."""
    terms = {w for w in re.findall(r"[a-z0-9]+", (query or "").lower())
             if len(w) > 2 and w not in _STOP}
    out = []
    for it in items:
        text = (it.get(text_key) or "").lower()
        hits = sorted(t for t in terms if t in text)
        specific = [t for t in hits if t not in _GENERIC]
        if len(specific) >= 1 and len(hits) >= min_overlap:
            out.append((it, hits))
    out.sort(key=lambda x: -len(x[1]))
    return out


# ── download + rights record ─────────────────────────────────────

def download_image(url, dest_dir, filename_hint=""):
    """Download one image, PIL-validate, measure. Returns
    {"path","width","height","format","bytes"} or None.
    (PIB serves JPEG bytes with a text/html content-type on
    Downloadimg.aspx — PIL validation, not headers, decides.)"""
    from PIL import Image
    os.makedirs(dest_dir, exist_ok=True)
    base = os.path.basename(urllib.parse.urlparse(url).path) \
        or filename_hint or "image.jpg"
    if "Downloadimg" in url:
        fn = urllib.parse.parse_qs(
            urllib.parse.urlparse(url).query).get("fn", ["image.jpg"])[0]
        base = os.path.basename(fn) or base
    dest = os.path.join(dest_dir, base)
    if not _curl_download(url, dest):
        return None
    try:
        with Image.open(dest) as im:
            im.verify()
        with Image.open(dest) as im:
            w, h, fmt = im.size[0], im.size[1], im.format
    except Exception:
        try:
            os.unlink(dest)
        except OSError:
            pass
        return None
    return {"path": dest, "width": w, "height": h, "format": fmt,
            "bytes": os.path.getsize(dest)}


def record_asset_rights(item, asset_url, article_id=None, slug=None,
                        relevance_score=0):
    """Write the §9 rights record for one fetched PIB asset.
    reviewed_by stays null: the dissemination basis is recorded,
    but image_rights.is_publishable() still requires a recorded
    human reviewer per asset."""
    import image_rights
    prid = item.get("prid")
    photo_id = item.get("photo_id")
    notes = "PIB Photo Division asset"
    if photo_id:
        notes += f"; Photo Id:{photo_id}"
    if prid:
        notes += f"; release PRID {prid}"
    notes += "; fetched via pib_source (registry rehost_ok basis)"
    return image_rights.record_rights(
        provider=PROVIDER,
        source_page_url=item.get("url") or item.get("source_page_url")
        or GALLERY_URL,
        original_asset_url=asset_url,
        photographer=None,
        copyright_owner=COPYRIGHT_OWNER,
        license_type=LICENSE_TYPE,
        permission_evidence=EVIDENCE,
        attribution=ATTRIBUTION,
        capture_date=item.get("date"),
        relevance_score=relevance_score,
        rights_status="permission_granted",
        article_allowed=True, homepage_allowed=True,
        social_preview_allowed=True, social_upload_allowed=True,
        newsletter_allowed=True, video_allowed=True,
        archive_allowed=True, cropping_allowed=True,
        article_id=article_id, slug=slug,
        notes=notes,
    )


def fetch_assets(ref, out_dir=None, article_id=None, slug=None):
    """End-to-end for one release (PRID/URL): fetch, download
    every embedded photo, rights record per asset. For a gallery
    Photo Id, pass the gallery item dict via ref as
    {"photo_id": ...} is not supported — use download_image +
    record_asset_rights directly for gallery items.
    Returns a result dict; never raises on network failure."""
    rel = fetch_release(ref)
    result = {"ref": str(ref), "release": rel, "assets": []}
    if not rel:
        result["error"] = "release unavailable (PIB flaky or bad PRID)"
        return result
    out_dir = out_dir or os.path.join(DEFAULT_OUT, rel["prid"])
    for u in rel["photos"]:
        got = download_image(u, out_dir)
        if got:
            rec = record_asset_rights(rel, u, article_id=article_id,
                                      slug=slug)
            result["assets"].append({
                **got, "kind": "release_photo", "orig_url": u,
                "hero_ok": got["width"] >= HERO_MIN_WIDTH,
                "rights_asset_id": rec["asset_id"]})
    return result


# ── CLI ──────────────────────────────────────────────────────────

def main(argv):
    args = argv[1:]
    if "--discover" in args:
        n = int(args[args.index("--limit") + 1]) \
            if "--limit" in args else 10
        res = discover_recent(limit=n, use_cache=False)
        print("paths:", "; ".join(res["paths"]))
        for g in res["gallery"]:
            print(f"  [gallery] Photo {g['photo_id']} {g['date']} "
                  f"{g['caption'][:100]}")
        for r in res["releases"]:
            print(f"  [release] PRID {r['prid']} {r['title'][:100]}")
        return 0
    if "--fetch" in args:
        ref = args[args.index("--fetch") + 1]
        res = fetch_assets(ref)
        if res.get("error"):
            print("ERROR:", res["error"])
            return 1
        rel = res["release"]
        print(f"release {rel['prid']}: {rel['title'][:100]} "
              f"({rel['date']}) — {len(res['assets'])} assets")
        for a in res["assets"]:
            print(f"  {a['width']}x{a['height']} {a['orig_url']} "
                  f"rights={a['rights_asset_id']}")
        return 0
    if "--match" in args:
        q = args[args.index("--match") + 1]
        res = discover_recent(limit=20)
        gh = match_items(res["gallery"], q, text_key="caption")
        rh = match_items(res["releases"], q, text_key="title")
        for it, terms in gh:
            print(f"  [gallery] Photo {it['photo_id']} terms={terms} "
                  f"{it['caption'][:100]}")
        for it, terms in rh:
            print(f"  [release] PRID {it['prid']} terms={terms} "
                  f"{it['title'][:100]}")
        if not gh and not rh:
            print("  no matches")
        return 0
    print(__doc__.split("Usage:")[1].strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
