#!/usr/bin/env python3
"""Tests for pib_source.py (WS4) — PIB Photo Division adapter.

Fixtures reproduce the live page layouts probed 2026-12-22:
  - Photogallery.aspx: caption ... "(Photo Id:N)" ... then that
    photo's Downloadimg.aspx?fn= link; one set date per page.
  - RssMain.aspx items with PressReleaseIframePage links.
  - PressReleaseIframePage: photos embedded under
    WriteReadData/userfiles/image/ (header graphics live under
    specificdocs/ and must be excluded).
Network seams (_curl, _curl_download) are stubbed; the rights
store is redirected to a temp path.
Run: python3 -u test_pib_source.py
"""
import io
import os
import sys
import tempfile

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


import pib_source as pib

GALLERY_HTML = """
<html><body>
<div class="date">22 Dec 2026 10:10 PM</div>
<div class="item">
  <p>The President of India, Smt Droupadi Murmu at the closing
  ceremony of Khelo India Youth Games (Photo Id:223800)</p>
  <a href='Downloadimg.aspx?fn=2026/Dec/H20261222223800.JPG'>Download</a>
</div>
<div class="item">
  <p>The President of India, Smt Droupadi Murmu at the closing
  ceremony of Khelo India Youth Games (Photo Id:223801)</p>
  <a href='Downloadimg.aspx?fn=2026/Dec/H20261222223801.JPG'>Download</a>
</div>
</body></html>"""

RSS_XML = """<rss><channel>
<item><title>President attends Khelo India Youth Games closing</title>
<link>https://pib.gov.in/PressReleaseIframePage.aspx?PRID=2353455</link></item>
<item><title>Cabinet approves new semiconductor mission phase</title>
<link>https://pib.gov.in/PressReleaseIframePage.aspx?PRID=2353430</link></item>
</channel></rss>"""

RELEASE_HTML = """
<html><body>
<img src="https://static.pib.gov.in/WriteReadData/specificdocs/photo/2021/aug/logo.png">
<h2>President attends Khelo India Youth Games closing ceremony</h2>
<p>Posted On: 22 DEC 2026 8:54PM by PIB Delhi</p>
<img src="https://static.pib.gov.in/WriteReadData/userfiles/image/2026/dec/ASS_2502_20261222205401_695067.JPG">
<img src="https://static.pib.gov.in/WriteReadData/userfiles/image/2026/dec/AS0_4362_20261222205419_e10164.JPG">
</body></html>"""

print("gallery parsing")
g = pib.parse_gallery(GALLERY_HTML)
check("two gallery photos parsed", len(g), 2)
check("photo id captured", g[0]["photo_id"], "223800")
check("hires URL built from fn", g[0]["hires_url"],
      "https://pib.gov.in/Downloadimg.aspx?fn=2026/Dec/H20261222223800.JPG")
check("second photo gets its own fn", g[1]["download_fn"],
      "2026/Dec/H20261222223801.JPG")
check_true("caption carries the subject",
           "Droupadi Murmu" in g[0]["caption"], g[0]["caption"])
check("set date parsed", g[0]["date"], "2026-12-22")
check("empty gallery -> []", pib.parse_gallery(""), [])

print("rss parsing")
r = pib.parse_rss(RSS_XML)
check("two releases parsed", len(r), 2)
check("prid extracted", r[0]["prid"], "2353455")
check("release url kept", "PRID=2353455" in r[0]["url"], True)

print("release parsing")
rel = pib.parse_release(RELEASE_HTML, "2353455")
check("release title parsed", rel["title"],
      "President attends Khelo India Youth Games closing ceremony")
check("release date parsed", rel["date"], "2026-12-22")
check("only userfiles photos kept", len(rel["photos"]), 2)
check_true("photo urls are static.pib.gov.in originals",
           all("userfiles/image" in u for u in rel["photos"]))
check("empty release -> None", pib.parse_release("", "1"), None)

print("release ref parsing")
check("bare prid", pib.parse_release_ref("2353455"), "2353455")
check("url -> prid",
      pib.parse_release_ref(
          "https://pib.gov.in/PressRelaseDetailm.aspx?PRID=2353430&lang=1"),
      "2353430")
check("junk -> None", pib.parse_release_ref("hello"), None)

print("match discipline")
items = [{"title": "President attends Khelo India Youth Games closing"},
         {"title": "India government minister news today"},
         {"title": "Cabinet approves semiconductor mission"}]
hits = pib.match_items(items, "president khelo india youth games")
check("specific match qualifies", [h[0]["title"] for h in hits],
      ["President attends Khelo India Youth Games closing"])
hits = pib.match_items(items, "india minister")
check("generic-only match does not qualify", hits, [])
hits = pib.match_items(items, "semiconductor mission cabinet")
check("second release matchable", len(hits), 1)

print("download + rights")
from PIL import Image
buf = io.BytesIO()
Image.new("RGB", (1600, 1000), (30, 60, 90)).save(buf, "JPEG")
JPEG = buf.getvalue()


def fake_download(url, dest, max_time=60):
    with open(dest, "wb") as f:
        f.write(JPEG)
    return len(JPEG)


_orig_dl = pib._curl_download
pib._curl_download = fake_download
TMP = tempfile.mkdtemp(prefix="pib-test-")
try:
    got = pib.download_image(
        "https://pib.gov.in/Downloadimg.aspx?fn=2026/Dec/H1.JPG", TMP)
    check("download validates + measures",
          (got["width"], got["height"]), (1600, 1000))
    check("downloadimg fn becomes the filename",
          os.path.basename(got["path"]), "H1.JPG")

    def bad_download(url, dest, max_time=60):
        with open(dest, "wb") as f:
            f.write(b"<html>error</html>")
        return 18
    pib._curl_download = bad_download
    check("HTML error page rejected by PIL",
          pib.download_image("https://pib.gov.in/x.jpg", TMP), None)
finally:
    pib._curl_download = _orig_dl

os.environ["IMAGE_RIGHTS_PATH"] = os.path.join(TMP, "rights.jsonl")
import image_rights
rec = pib.record_asset_rights(
    {"prid": "2353455", "date": "2026-12-22",
     "url": "https://pib.gov.in/PressReleaseIframePage.aspx?PRID=2353455"},
    "https://static.pib.gov.in/WriteReadData/userfiles/image/x.JPG",
    slug="test-story")
check("rights provider", rec["provider"], "PIB Photo Division")
check("rights status", rec["rights_status"], "permission_granted")
check("rights owner", rec["copyright_owner"],
      "Government of India / Press Information Bureau")
check("rights attribution", rec["attribution"], "PIB")
check("capture date recorded", rec["capture_date"], "2026-12-22")
check("human gate intact (not publishable without reviewer)",
      image_rights.is_publishable(rec, "article"), False)
check_true("evidence cites the registry basis",
           "IMAGE-SOURCE-REGISTRY" in rec["permission_evidence"])

print("shadow runner stage F wiring")
import image_pipeline_v2_shadow as runner
import visual_search_record as vsr_mod

_orig_disc = pib.discover_recent
_orig_fetch = pib.fetch_release
pib.discover_recent = lambda limit=20, use_cache=True: {
    "gallery": pib.parse_gallery(GALLERY_HTML),
    "releases": pib.parse_rss(RSS_XML), "paths": ["stub"]}
pib.fetch_release = lambda ref: pib.parse_release(RELEASE_HTML, ref)
try:
    v = vsr_mod.build_record({
        "headline": "President attends Khelo India Youth Games "
                    "closing ceremony",
        "title": "President attends Khelo India Youth Games",
        "slug": "pib-stage-f-test", "category": "news",
        "published_at": "2026-12-22T10:00:00+00:00",
        "summary": "The President of India attended the closing "
                   "ceremony of the Khelo India Youth Games.",
        "key_takeaways": [], "content": ""})
    cands = runner.stage_f_pib(v)
    check_true("stage F emits candidates", len(cands) >= 2,
               str(len(cands)))
    check_true("gallery candidate carries granted basis",
               any(c.get("_stage") == "F_pib" and
                   c.get("_rights") == "permission_granted" and
                   "Downloadimg" in c["img_url"] for c in cands))
    check_true("release photos emitted",
               any(c["source_name"] == "pib_release"
                   for c in cands))
    check("derive_rights honours the adapter basis",
          runner.derive_rights(cands[0]), "permission_granted")
    v2 = vsr_mod.build_record({
        "headline": "Apple expands self-service repair in India",
        "title": "Apple repair", "slug": "pib-stage-f-none",
        "category": "technology",
        "published_at": "2026-12-22T10:00:00+00:00",
        "summary": "Apple repair programme.", "key_takeaways": [],
        "content": ""})
    check("unrelated article gets no PIB candidates",
          runner.stage_f_pib(v2), [])
finally:
    pib.discover_recent = _orig_disc
    pib.fetch_release = _orig_fetch

print(f"\n{N[0]} checks, {len(FAILURES)} failures")
if FAILURES:
    print("FAILED:", FAILURES)
    sys.exit(1)
print("ALL PASS")
