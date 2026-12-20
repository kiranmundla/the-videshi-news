#!/usr/bin/env python3
"""
test_hero_blocked_screen.py — Phase 1.5 (workstream B) tests:

  1. Commons metadata parsing (commons_metadata): DateTimeOriginal
     becomes capture_date; the imageinfo timestamp stays
     upload_date and is NEVER a capture date.
  2. image_sourcer._fetch_commons_with_date carries description +
     capture_date through from extmetadata.
  3. Hero-route blocked screen (image_sourcer.source_hero_image):
     registry blocked_files and the per-article removed set are
     consulted — blocked candidates are filtered after collect,
     blocked ranked winners are skipped, blocked slow-source
     fallback picks are rejected, and when everything is blocked
     the result is (None, None, None, None).

Run: python3 test_hero_blocked_screen.py   (exit 0 = all pass)
"""
import json
import os
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Isolated disk caches / ledger for this test run.
_TMP = tempfile.mkdtemp(prefix="hero-blocked-test-")
os.environ["COMMONS_METADATA_CACHE_PATH"] = str(
    Path(_TMP) / "commons-metadata-cache.json")
os.environ["IMAGE_LEDGER_PATH"] = str(Path(_TMP) / "ledger.jsonl")

S = SourceFileLoader("image_sourcer", str(HERE / "image_sourcer.py")
                     ).load_module()
CM = SourceFileLoader("commons_metadata",
                      str(HERE / "commons_metadata.py")).load_module()
import entity_resolve  # noqa: E402  (same module image_sourcer imports)

FAILS = []


def check(name, cond, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


# ── 1. Metadata parsing ─────────────────────────────────────────
print("commons_metadata — extmetadata parsing")
FIXTURE_WITH_DTO = {
    "query": {"pages": {"123": {
        "title": "File:Example Capture.jpg",
        "imageinfo": [{
            "url": "https://upload.wikimedia.org/wikipedia/commons/"
                   "a/ab/Example_Capture.jpg",
            "timestamp": "2025-06-01T10:00:00Z",
            "mime": "image/jpeg",
            "width": 2000, "height": 1200,
            "extmetadata": {
                "ImageDescription": {
                    "value": "A <b>bridge</b> at dawn &amp; fog"},
                "DateTimeOriginal": {"value": "2019-03-04 05:06:07"},
                "Artist": {"value": '<a href="/wiki/User:J">Jane '
                                    'Doe</a>'},
            },
        }],
    }}}}
FIXTURE_NO_DTO = {
    "query": {"pages": {"124": {
        "title": "File:No Date Photo.jpg",
        "imageinfo": [{
            "url": "https://upload.wikimedia.org/wikipedia/commons/"
                   "b/bc/No_Date_Photo.jpg",
            "timestamp": "2024-01-15T08:30:00Z",
            "width": 1600, "height": 900,
            "extmetadata": {
                "ImageDescription": {"value": "A river valley"},
            },
        }],
    }}}}

meta = CM.metadata_from_imageinfo(FIXTURE_WITH_DTO)
check("description parsed and HTML-stripped",
      meta.get("description") == "A bridge at dawn & fog",
      repr(meta.get("description")))
check("capture_date parsed from DateTimeOriginal",
      meta.get("capture_date") == "2019-03-04",
      repr(meta.get("capture_date")))
check("artist parsed and HTML-stripped",
      meta.get("artist") == "Jane Doe", repr(meta.get("artist")))
check("upload_date is the imageinfo timestamp, kept separate",
      meta.get("upload_date") == "2025-06-01T10:00:00Z"
      and meta.get("upload_date") != meta.get("capture_date"))

meta2 = CM.metadata_from_imageinfo(FIXTURE_NO_DTO)
check("no DateTimeOriginal → capture_date None (upload date "
      "exists but is never promoted)",
      meta2.get("capture_date") is None
      and meta2.get("upload_date") == "2024-01-15T08:30:00Z",
      repr(meta2))

# Through the public helper, with the network seam stubbed.
_orig_curl = CM._curl_json
try:
    CM._curl_json = lambda url: FIXTURE_WITH_DTO
    got = CM.commons_file_metadata(
        "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/"
        "Example_Capture.jpg/1920px-Example_Capture.jpg",
        use_cache=False)
finally:
    CM._curl_json = _orig_curl
check("commons_file_metadata via upload.wikimedia.org URL",
      got.get("capture_date") == "2019-03-04"
      and got.get("description") == "A bridge at dawn & fog"
      and got.get("title") == "File:Example Capture.jpg",
      repr(got))

# Through _fetch_commons_with_date, with the curl seam stubbed.
print("image_sourcer._fetch_commons_with_date — extmetadata pass-through")
_orig_run = S.subprocess.run
_seen = {}


class _FakeProc:
    stdout = json.dumps(FIXTURE_WITH_DTO)


def _fake_run(cmd, **kw):
    _seen["cmd"] = cmd
    return _FakeProc()


try:
    S.subprocess.run = _fake_run
    cands = S._fetch_commons_with_date(
        "Example Capture", headline="Example Capture Opens")
finally:
    S.subprocess.run = _orig_run
check("request asks for extmetadata",
      any("extmetadata" in str(a) for a in _seen.get("cmd", [])))
check("candidate carries description + capture_date + upload_date",
      len(cands) == 1
      and cands[0].get("description") == "A bridge at dawn & fog"
      and cands[0].get("capture_date") == "2019-03-04"
      and cands[0].get("upload_date") is not None
      and cands[0]["upload_date"].year == 2025,
      repr(cands))

# ── 2. Blocked screen ───────────────────────────────────────────
print("source_hero_image — hero-route blocked screen")
BLOCKED_URL = ("https://upload.wikimedia.org/wikipedia/commons/"
               "a/ab/Wrong_Photo.jpg")
CLEAN_URL = ("https://upload.wikimedia.org/wikipedia/commons/"
             "c/cd/Clean_Photo.jpg")
BLOCKED_KEY = entity_resolve.file_key(BLOCKED_URL)


def _cand(url, source="commons_search"):
    return {"img_url": url, "attribution": "Wikimedia Commons",
            "source_name": source, "upload_date": None,
            "title": ""}


ARTICLE = {"headline": "New Bridge Opens Over River Valley",
           "slug": "blocked-screen-test-slug",
           "image_entities": ["Blocked Entity"],
           "image_search_query": "bridge", "category": "news"}

_orig_resolve = entity_resolve.resolve
_orig_collect = S._collect_hero_candidates
_orig_rank = S._score_and_rank_candidates


def _stub_resolve(name, context=""):
    if name == "Blocked Entity":
        return {"blocked_files": [BLOCKED_KEY]}
    return {"blocked_files": []}


def _rank_from(candidates, headline=""):
    return [(c, 100.0 - i, 1600, 900, b"imgbytes")
            for i, c in enumerate(candidates)]


try:
    entity_resolve.resolve = _stub_resolve

    # (a) blocked candidate filtered after collect; clean selected.
    S._collect_hero_candidates = lambda a, u=None: [
        _cand(BLOCKED_URL), _cand(CLEAN_URL)]
    S._score_and_rank_candidates = _rank_from
    url, attr, cap, src = S.source_hero_image(dict(ARTICLE))
    check("blocked candidate dropped, clean candidate selected",
          url == CLEAN_URL, repr(url))

    # (b) ranked-winner loop skips a blocked winner even when the
    # ranked list itself injects one.
    S._collect_hero_candidates = lambda a, u=None: [_cand(CLEAN_URL)]
    S._score_and_rank_candidates = lambda c, headline="": [
        (_cand(BLOCKED_URL), 200.0, 1600, 900, b"imgbytes"),
        (_cand(CLEAN_URL), 100.0, 1600, 900, b"imgbytes")]
    url, attr, cap, src = S.source_hero_image(dict(ARTICLE))
    check("blocked ranked winner skipped for clean runner-up",
          url == CLEAN_URL, repr(url))

    # (c) per-article removed set (ledger) blocks without any
    # registry block.
    entity_resolve.resolve = lambda name, context="": {
        "blocked_files": []}
    with open(os.environ["IMAGE_LEDGER_PATH"], "w") as f:
        f.write(json.dumps({
            "article_id": None, "slug": ARTICLE["slug"],
            "action": "removed",
            "file_key": entity_resolve.file_key(BLOCKED_URL)}) + "\n")
    S._collect_hero_candidates = lambda a, u=None: [
        _cand(BLOCKED_URL), _cand(CLEAN_URL)]
    S._score_and_rank_candidates = _rank_from
    url, attr, cap, src = S.source_hero_image(dict(ARTICLE))
    check("per-article removed file blocked, clean selected",
          url == CLEAN_URL, repr(url))
    os.remove(os.environ["IMAGE_LEDGER_PATH"])

    # (d) ALL candidates blocked + fallbacks yield blocked files
    # too → no hero at all.
    entity_resolve.resolve = _stub_resolve
    S._collect_hero_candidates = lambda a, u=None: [_cand(BLOCKED_URL)]
    S._score_and_rank_candidates = _rank_from
    _orig_off = S.fetch_official_source_image
    _orig_prn = S.fetch_prnewswire_image
    _orig_pex = S.fetch_pexels_image
    _orig_ver = S.verify_image_url
    _orig_dl = S.download_image
    _orig_dims = S.get_image_dimensions
    try:
        S.fetch_official_source_image = lambda *a, **k: (
            BLOCKED_URL, "Official")
        S.fetch_prnewswire_image = lambda q: BLOCKED_URL
        S.fetch_pexels_image = lambda q: (BLOCKED_URL, "a blocked photo")
        S.verify_image_url = lambda u: (True, "image/jpeg", 2000)
        S.download_image = lambda u, timeout=12: b"imgbytes"
        S.get_image_dimensions = lambda b: (1600, 900)
        result = S.source_hero_image(dict(ARTICLE))
    finally:
        S.fetch_official_source_image = _orig_off
        S.fetch_prnewswire_image = _orig_prn
        S.fetch_pexels_image = _orig_pex
        S.verify_image_url = _orig_ver
        S.download_image = _orig_dl
        S.get_image_dimensions = _orig_dims
    check("all blocked (candidates + fallbacks) → (None,)*4",
          result == (None, None, None, None), repr(result))
finally:
    entity_resolve.resolve = _orig_resolve
    S._collect_hero_candidates = _orig_collect
    S._score_and_rank_candidates = _orig_rank

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {FAILS}")
    sys.exit(1)
print("ALL CHECKS PASSED")
