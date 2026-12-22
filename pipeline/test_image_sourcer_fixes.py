#!/usr/bin/env python3
"""Regression tests for the two 2026-12-22 production fixes (WS5):

  a) image_sourcer._bing_site_search — Bing RSS drops the site:
     restriction on headline-length queries, so the official-
     source route silently returned []. The function now retries
     with progressively shorter (entity-first) query prefixes.
     The network seam (_safe_run) is stubbed to reproduce Bing's
     documented behaviour: long query -> generic web results
     only; short query -> on-domain results.

  b) Commons metadata enrichment gate — _run_shadow_eval only
     enriched upload.wikimedia.org candidates; thumb.wikimedia
     .org candidates (e.g. the US Army parade photo) skipped
     enrichment and lost their DateTimeOriginal capture date.
     Now both hosts enrich, via commons_metadata's thumb-URL ->
     File: title mapping (also unit-tested directly).

Plain asserts, house style. No live network.
Run: python3 -u test_image_sourcer_fixes.py
"""
import os
import sys
import tempfile
import urllib.parse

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


import image_sourcer
import commons_metadata

# ── a) _bing_site_search shortening ─────────────────────────────
print("a) _bing_site_search query shortening")

CALLS = []


class _Res:
    def __init__(self, stdout):
        self.stdout = stdout


def _rss(links):
    items = "".join(f"<item><link>{u}</link></item>" for u in links)
    return f"<rss><channel>{items}</channel></rss>"


DEEP = "https://www.isro.gov.in/GSAT-7R-launch.html"
HOME = "https://www.isro.gov.in/"
OFF = "https://en.wikipedia.org/wiki/ISRO"


def fake_bing(cmd, **kwargs):
    """Bing behaviour double: >4 query words -> the site:
    restriction is dropped (generic results only); <=4 words ->
    the restriction holds and on-domain pages come back."""
    url = cmd[-1]
    q = urllib.parse.parse_qs(
        urllib.parse.urlparse(url).query)["q"][0]
    query_part = q.split(" ", 1)[1] if " " in q else ""
    CALLS.append(query_part)
    if len(query_part.split()) > 4:
        return _Res(_rss([HOME, OFF,
                          "https://www.britannica.com/topic/ISRO"]))
    return _Res(_rss([HOME, DEEP, OFF]))


_orig_safe_run = image_sourcer._safe_run
image_sourcer._safe_run = fake_bing
try:
    CALLS.clear()
    out = image_sourcer._bing_site_search(
        "isro.gov.in",
        "isro gsat launch satellite communication sriharikota pslv "
        "mission india")
    check("headline-length query now returns the on-domain page",
          out, [DEEP])
    check_true("shortening actually retried", len(CALLS) > 1,
               f"calls={CALLS}")
    check_true("retries are strict prefixes, entity first",
               all(CALLS[0].startswith(c) or c == CALLS[0]
                   for c in CALLS[1:]), f"calls={CALLS}")

    CALLS.clear()
    out = image_sourcer._bing_site_search("isro.gov.in", "isro gsat")
    check("short query still works in one attempt", out, [DEEP])
    check("short query made exactly one call", len(CALLS), 1)

    def fake_bing_empty(cmd, **kwargs):
        return _Res(_rss([OFF, "https://example.com/x"]))
    image_sourcer._safe_run = fake_bing_empty
    out = image_sourcer._bing_site_search(
        "isro.gov.in", "isro gsat launch satellite extra words here")
    check("genuinely empty stays empty", out, [])
finally:
    image_sourcer._safe_run = _orig_safe_run


# ── b) commons thumb-URL mapping + enrichment gate ──────────────
print("b) commons_metadata thumb.wikimedia.org mapping")

TMP = tempfile.mkdtemp(prefix="ws5-commons-")
os.environ["COMMONS_METADATA_CACHE_PATH"] = os.path.join(
    TMP, "cache.json")
commons_metadata._MEM_CACHE.clear()
commons_metadata._DISK_CACHE = None

FIXTURE = {
    "query": {"pages": {"123": {
        "title": "File:US Army Parade 2010.jpg",
        "imageinfo": [{
            "timestamp": "2024-03-01T00:00:00Z",
            "extmetadata": {
                "DateTimeOriginal": {"value": "2010-06-12 10:00:00"},
                "ImageDescription": {"value": "Army parade rehearsal"},
                "Artist": {"value": "US Army"},
            }}]}}}}

_orig_curl_json = commons_metadata._curl_json
commons_metadata._curl_json = lambda url: FIXTURE
try:
    THUMB = ("https://thumb.wikimedia.org/wikipedia/commons/thumb/"
             "a/ab/US_Army_Parade_2010.jpg/1280px-US_Army_Parade_2010.jpg")
    meta = commons_metadata.commons_file_metadata(THUMB)
    check("thumb URL resolves to capture_date (DateTimeOriginal)",
          meta.get("capture_date"), "2010-06-12")
    check("thumb URL keeps upload_date separate",
          meta.get("upload_date"), "2024-03-01T00:00:00Z")
    check("thumb URL description parsed",
          meta.get("description"), "Army parade rehearsal")

    commons_metadata._MEM_CACHE.clear()
    commons_metadata._DISK_CACHE = None
    UP = ("https://upload.wikimedia.org/wikipedia/commons/a/ab/"
          "US_Army_Parade_2010.jpg")
    meta2 = commons_metadata.commons_file_metadata(UP)
    check("upload URL still resolves (control)",
          meta2.get("capture_date"), "2010-06-12")
finally:
    commons_metadata._curl_json = _orig_curl_json


print("b2) _run_shadow_eval enrichment gate fires for thumb host")
import image_ledger

os.environ["IMAGE_SHADOW_MATCH"] = "1"
captured = {}
_orig_record = image_ledger.record_provenance
image_ledger.record_provenance = lambda **kw: captured.update(kw)
commons_metadata._MEM_CACHE.clear()
commons_metadata._DISK_CACHE = None
commons_metadata._curl_json = lambda url: FIXTURE

ARTICLE = {
    "id": "ws5-test", "slug": "army-day-parade-2026",
    "headline": "Army Day Parade Held in New Delhi",
    "category": "news",
    "body": ("<p>The Army Day parade was held on January 15, 2026 "
             "in New Delhi.</p>"),
    "published_at": "2026-01-16T10:00:00Z",
    "image_entities": [],
}
try:
    cand = {"img_url": THUMB, "source_name": "wikimedia",
            "title": "US Army Parade 2010", "caption": "",
            "description": "", "attribution": "Wikimedia Commons"}
    image_sourcer._run_shadow_eval(ARTICLE, [cand], [], None)
    cands = (captured.get("extra") or {}).get("candidates") or []
    check_true("shadow_eval recorded the candidate", len(cands) == 1,
               str(captured)[:300])
    if cands:
        conflicts = " ".join(cands[0].get("conflicts") or [])
        check_true(
            "thumb candidate enriched -> 2010 date conflicts with "
            "2026 event", "outside the event window" in conflicts,
            f"conflicts={conflicts!r}")
    # Control: a non-Wikimedia candidate must NOT be enriched
    captured.clear()
    cand2 = {"img_url": "https://example.com/parade.jpg",
             "source_name": "other", "title": "Parade",
             "caption": "", "description": "", "attribution": ""}
    image_sourcer._run_shadow_eval(ARTICLE, [cand2], [], None)
    cands2 = (captured.get("extra") or {}).get("candidates") or []
    if cands2:
        conflicts2 = " ".join(cands2[0].get("conflicts") or [])
        check_true("non-Wikimedia candidate not enriched",
                   "outside the event window" not in conflicts2,
                   f"conflicts={conflicts2!r}")
finally:
    image_ledger.record_provenance = _orig_record
    commons_metadata._curl_json = _orig_curl_json
    os.environ.pop("IMAGE_SHADOW_MATCH", None)

print(f"\n{N[0]} checks, {len(FAILURES)} failures")
if FAILURES:
    print("FAILED:", FAILURES)
    sys.exit(1)
print("ALL PASS")
