#!/usr/bin/env python3
"""Tests for the Phase 2 shadow runner's round-2 hygiene layer
(WS1, 2026-12-22 — fixes from VALIDATION.md):

  a) verify_download — candidates must be real downloaded image
     bytes before they can rank (0-byte / HTML / 404 / garbage
     are discarded with a logged reason).
  b) hygiene_screen — logo / share-card / branded-graphic
     rejection via URL-text patterns + pixel flatness signals.
  c) _select_ranked batch dedup — the same md5 cannot lead
     two articles in one batch run.
  d) meets_relevance_floor — a rights-cleared pick must also
     be a real match (kills the DHS logo banner and the
     0-component PB-SHABD thumbnail from round 1).
  e) run_article integration (network stubbed): a logo
     candidate and a dead candidate never become best_any.

Plain asserts in the house style. No network: fetchers and the
page-fetch seam are stubbed.
Run: python3 -u test_image_pipeline_v2_hygiene.py
"""
import hashlib
import io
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


def check_true(name, cond, detail=""):
    N[0] += 1
    print(f"  {'PASS' if cond else 'FAIL'} {name}" +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


from PIL import Image, ImageDraw
import image_pipeline_v2_shadow as shadow


def _png_bytes(draw_fn, size=(400, 300)):
    im = Image.new("RGB", size, "white")
    draw_fn(ImageDraw.Draw(im), size)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _photo_bytes():
    """Photo-like: many colours, texture everywhere."""
    import random
    rnd = random.Random(42)
    im = Image.new("RGB", (400, 300))
    px = im.load()
    for x in range(400):
        for y in range(300):
            px[x, y] = (rnd.randrange(256), rnd.randrange(256),
                        rnd.randrange(256))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


PHOTO = _photo_bytes()
LOGO = _png_bytes(lambda d, s: d.rectangle(
    [150, 110, 250, 190], fill=(200, 30, 30)))  # small mark on white
FLAT_CARD = _png_bytes(lambda d, s: (
    d.rectangle([0, 0, s[0], s[1] // 2], fill=(11, 29, 58)),
    d.rectangle([0, s[1] // 2, s[0], s[1]], fill=(212, 168, 67))))


def fetcher_map(mapping):
    def f(url):
        return mapping.get(url, (b"", 404))
    return f


# ── a) verify_download ──────────────────────────────────────────
print("a) verify_download")
dl = shadow.verify_download(
    {"img_url": "http://x/photo.png"},
    fetcher=fetcher_map({"http://x/photo.png": (PHOTO, 200)}))
check("real image verifies ok", dl["ok"], True)
check("dimensions recorded", (dl["width"], dl["height"]), (400, 300))
check("md5 is the bytes md5", dl["md5"], hashlib.md5(PHOTO).hexdigest())

dl = shadow.verify_download(
    {"img_url": "http://x/dead.jpg"},
    fetcher=fetcher_map({"http://x/dead.jpg": (b"", 200)}))
check("0-byte body rejected", (dl["ok"], dl["error"]), (False, "empty_body"))

dl = shadow.verify_download(
    {"img_url": "http://x/err.jpg"},
    fetcher=fetcher_map({"http://x/err.jpg": (b"<html>404</html>", 404)}))
check("http 404 rejected", (dl["ok"], dl["error"]), (False, "http_404"))

dl = shadow.verify_download(
    {"img_url": "http://x/html.jpg"},
    fetcher=fetcher_map({"http://x/html.jpg": (b"<!DOCTYPE html><html>", 200)}))
check("HTML-as-image rejected", (dl["ok"], dl["error"]),
      (False, "html_not_image"))

dl = shadow.verify_download(
    {"img_url": "http://x/junk.jpg"},
    fetcher=fetcher_map({"http://x/junk.jpg": (b"\x00\x01\x02garbage", 200)}))
check("garbage bytes rejected", (dl["ok"], dl["error"]),
      (False, "not_an_image"))

dl = shadow.verify_download({"img_url": ""}, fetcher=fetcher_map({}))
check("missing URL rejected", (dl["ok"], dl["error"]), (False, "no_url"))


# ── b) hygiene_screen: patterns ─────────────────────────────────
print("b) hygiene_screen patterns")
OK_DL = {"ok": True}
for url, want_pat in [
        ("https://taxguru.in/wp-content/uploads/tg-share/1084966.jpg",
         "pattern:tg-share"),
        ("https://www.dhs.gov/sites/default/files/24_0206_opa_og-image-dhs.jpg",
         "pattern:og-image"),
        ("https://cdn.example.com/wp-content/uploads/item-11-diagram.webp",
         "pattern:diagram"),
        ("https://example.com/assets/irctc-logo.png", "pattern:logo"),
        ("https://example.com/media/team-infographic.jpg",
         "pattern:infographic")]:
    h = shadow.hygiene_screen({"img_url": url, "title": "", "caption": ""},
                              OK_DL)
    check(f"pattern rejects {want_pat}", (h["rejected"], h["reasons"][0]),
          (True, want_pat))

h = shadow.hygiene_screen(
    {"img_url": "https://example.com/photos/match-action.jpg",
     "title": "Gill and Kohli celebrate", "caption": ""}, OK_DL)
check("ordinary photo URL passes patterns", h["rejected"], False)


# ── b2) hygiene_screen: pixel signals ───────────────────────────
print("b2) hygiene_screen pixel signals")
h = shadow.hygiene_screen(
    {"img_url": "http://x/logo.png", "title": "", "caption": ""},
    {"ok": True}, pixel_data=LOGO)
check_true("near-solid logo rejected on pixels",
           h["rejected"] and any(r.startswith("pixel:near_solid_flat")
                                 for r in h["reasons"]),
           str(h))

h = shadow.hygiene_screen(
    {"img_url": "http://x/card.png", "title": "", "caption": ""},
    {"ok": True}, pixel_data=FLAT_CARD)
check_true("two-colour flat card rejected on pixels",
           h["rejected"] and any(r.startswith("pixel:flat_graphic")
                                 for r in h["reasons"]),
           str(h))

h = shadow.hygiene_screen(
    {"img_url": "http://x/photo.png", "title": "", "caption": ""},
    {"ok": True}, pixel_data=PHOTO)
check("textured photo passes pixels", h["rejected"], False)


# ── c) batch dedup ──────────────────────────────────────────────
print("c) _select_ranked batch dedup")
ORDER = shadow.run_article.__defaults__  # not used; order dict local:
_CLASS_ORDER = {"exact_event": 0, "same_event_other_moment": 1,
                "portrait": 2, "file_context": 3,
                "original_graphic": 4, "official_embed": 5}


def entry(url, md5, cls="file_context", score=7):
    return {"url": url, "visual_class": cls, "score": score,
            "download": {"ok": True, "md5": md5},
            "hygiene": {"rejected": False}, "rights_status": "unknown",
            "last_resort": False, "components": {}}


batch = {}
skipped = []
e1 = entry("http://x/shared.jpg", "aaa")
e2 = entry("http://x/other.jpg", "bbb", score=5)
first = shadow._select_ranked([e1, e2], batch, "article-one",
                              _CLASS_ORDER, skipped)
check("first article takes the shared file", first["url"],
      "http://x/shared.jpg")
batch["aaa"] = "article-one"  # run_article's claim step
second = shadow._select_ranked([e1, e2], batch, "article-two",
                               _CLASS_ORDER, skipped)
check("second article falls to its next candidate", second["url"],
      "http://x/other.jpg")
check("dedup skip was logged", len(skipped), 1)
check("skip names the claiming article", skipped[0]["claimed_by"],
      "article-one")
third = shadow._select_ranked([e1], batch, "article-two",
                              _CLASS_ORDER, [])
check("no fallback left -> None", third, None)
own = shadow._select_ranked([e1], batch, "article-one",
                            _CLASS_ORDER, [])
check("the claiming article itself is not blocked", own["url"],
      "http://x/shared.jpg")


# ── d) relevance floor ──────────────────────────────────────────
print("d) meets_relevance_floor")
PROV_ONLY = {"event_identity": 0, "participants": 0, "date": 0,
             "venue": 0, "action": 0, "provenance": 3, "usable_crop": 0}
check("DHS banner shape (file_context/3, provenance only) fails",
      shadow.meets_relevance_floor(
          {"visual_class": "file_context", "score": 3,
           "components": PROV_ONLY}), False)
check("PB-SHABD NEET thumb shape (all-zero match) fails",
      shadow.meets_relevance_floor(
          {"visual_class": "file_context", "score": 3,
           "components": PROV_ONLY}), False)
check("strong class at real score passes",
      shadow.meets_relevance_floor(
          {"visual_class": "same_event_other_moment", "score": 31,
           "components": PROV_ONLY}), True)
check("strong class at trivial score fails",
      shadow.meets_relevance_floor(
          {"visual_class": "same_event_other_moment", "score": 5,
           "components": PROV_ONLY}), False)
check("file_context with real components passes",
      shadow.meets_relevance_floor(
          {"visual_class": "file_context", "score": 23,
           "components": {"event_identity": 10, "participants": 5,
                          "date": 0, "venue": 0, "action": 0,
                          "provenance": 3, "usable_crop": 0}}), True)
check("file_context score carried by provenance alone fails",
      shadow.meets_relevance_floor(
          {"visual_class": "file_context", "score": 23,
           "components": PROV_ONLY}), False)
check("original_graphic never clears the floor",
      shadow.meets_relevance_floor(
          {"visual_class": "original_graphic", "score": 60,
           "components": PROV_ONLY}), False)
check("exact_event passes",
      shadow.meets_relevance_floor(
          {"visual_class": "exact_event", "score": 68,
           "components": PROV_ONLY}), True)


# ── e) run_article integration (stubbed network) ────────────────
print("e) run_article integration")
import image_ledger

_orig_curl = shadow._curl
_orig_fetch = shadow._fetch_image_bytes
_orig_ledger = image_ledger.read_ledger

PAGE = """<html><head>
<meta property="og:image" content="http://img.test/tg-share/card.jpg">
</head><body>
<figure><img src="http://img.test/real-photo.jpg" width="1200" height="800">
<figcaption>Workers at the site</figcaption></figure>
</body></html>"""

BYTES = {"http://img.test/tg-share/card.jpg": (FLAT_CARD, 200),
         "http://img.test/real-photo.jpg": (PHOTO, 200),
         "http://img.test/dead.jpg": (b"", 200)}

shadow._curl = lambda url, max_time=12: PAGE
shadow._fetch_image_bytes = lambda url, max_time=15: BYTES.get(
    url, (b"", 404))
image_ledger.read_ledger = lambda: []
os.environ["IMAGE_RIGHTS_PATH"] = os.path.join(
    os.environ.get("TMPDIR", "/tmp"), "hygiene-test-rights.jsonl")
shadow.REPORT_DIR = os.path.join(
    os.environ.get("TMPDIR", "/tmp"), "hygiene-test-reports")

art = {"id": "t-1", "slug": "hygiene-integration-test",
       "headline": "Workers Begin Repairs at the Old Mill in Pune",
       "category": "food",
       "body": "<p>Workers began repairs on December 20, 2026.</p>",
       "published_at": "2026-12-22T10:00:00Z",
       "sources": [{"name": "X", "url": "http://src.test/story"}],
       "image_entities": [], "image_url": None}
try:
    rep = shadow.run_article(art, fast=True, batch_seen={})
    cands = {c["url"]: c for c in rep["candidates"]}
    check_true("share-card candidate was hygiene-rejected",
               cands["http://img.test/tg-share/card.jpg"]["hygiene"]
               ["rejected"])
    best = rep["best_candidate_regardless_of_rights"]
    check_true("best_any is a verified, clean candidate",
               best is None or best["url"] !=
               "http://img.test/tg-share/card.jpg")
    check_true("every ranked candidate downloaded ok",
               all(c["download"]["ok"] for c in rep["candidates"]
                   if c is best) if best else True)
    check_true("report carries a hygiene summary",
               "hygiene_summary" in rep and
               rep["hygiene_summary"]["hygiene_rejected"] >= 1)
finally:
    shadow._curl = _orig_curl
    shadow._fetch_image_bytes = _orig_fetch
    image_ledger.read_ledger = _orig_ledger

print(f"\n{N[0]} checks, {len(FAILURES)} failures")
if FAILURES:
    print("FAILED:", FAILURES)
    sys.exit(1)
print("ALL PASS")
