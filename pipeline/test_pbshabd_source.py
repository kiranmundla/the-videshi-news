#!/usr/bin/env python3
"""Tests for pbshabd_source.py — PB-SHABD (@PBSHABD) social image
source: ref parsing, payload normalization (real captured
fxtwitter fixtures — NO live network), the generic-term match
guard, download validation, and the rights-record path
(owner-decision evidence, permission_granted, human-review gate
intact). Plus the image_source_routes named-source wiring.

Plain asserts in the style of test_image_pipeline_v2.py.
Run: python3 -u test_pbshabd_source.py
"""
import importlib.util
import json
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


def check_true(name, cond):
    check(name, bool(cond), True)


def load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(
        mod_name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


pb = load("pbshabd_source", "pbshabd_source.py")
routes = load("image_source_routes", "image_source_routes.py")
rights = load("image_rights", "image_rights.py")

TMP = tempfile.mkdtemp(prefix="pbshabd-test-")
os.environ["IMAGE_RIGHTS_PATH"] = os.path.join(TMP, "rights.jsonl")

FX_PHOTO = json.load(open(os.path.join(
    HERE, "test_fixtures", "fxtwitter_pbshabd_photo_post.json")))
FX_VIDEO = json.load(open(os.path.join(
    HERE, "test_fixtures", "fxtwitter_pbshabd_video_post.json")))

print("== ref parsing ==")
check("url", pb.parse_post_ref(
    "https://x.com/PBSHABD/status/2079574160314179907"),
    "2079574160314179907")
check("photo url", pb.parse_post_ref(
    "https://x.com/PBSHABD/status/2079574160314179907/photo/1"),
    "2079574160314179907")
check("bare id", pb.parse_post_ref("2130264508648296476"),
      "2130264508648296476")
check("garbage", pb.parse_post_ref("https://example.com/x"), None)
check("snowflake date",
      pb.snowflake_date("2079574160314179907").date().isoformat(),
      "2026-07-21")

print("== orig url ==")
check("media orig", pb.orig_photo_url(
    "https://pbs.twimg.com/media/HNwhB_IaoAAY-D2.jpg"),
    "https://pbs.twimg.com/media/HNwhB_IaoAAY-D2.jpg?format=jpg&name=orig")
check("non-pbs untouched", pb.orig_photo_url("https://example.com/a.jpg"),
      "https://example.com/a.jpg")

print("== fxtwitter normalization (fixtures) ==")
post = pb._normalize_fx(FX_PHOTO)
check("photo post id", post["id"], "2079574160314179907")
check("photo count", len(post["photos"]), 4)
check("photo dims", (post["photos"][0]["width"],
                     post["photos"][0]["height"]), (1600, 1200))
check_true("photo orig url", "name=orig" in post["photos"][0]["orig_url"])
check("photo created", post["created_date"], "2026-07-21")
check("photo videos", len(post["videos"]), 0)

vpost = pb._normalize_fx(FX_VIDEO)
check("video post photos", len(vpost["photos"]), 0)
check("video count", len(vpost["videos"]), 1)
check("video dims", (vpost["videos"][0]["width"],
                     vpost["videos"][0]["height"]), (1920, 1080))
check_true("video poster", "pbs.twimg.com" in vpost["videos"][0]["poster_url"])
check_true("video mp4 chosen",
           vpost["videos"][0]["url"].endswith(".mp4?tag=29")
           or ".mp4" in vpost["videos"][0]["url"])
check("video created", vpost["created_date"], "2026-12-08")

bad = json.loads(json.dumps(FX_PHOTO))
bad["tweet"]["author"]["screen_name"] = "SomebodyElse"
check("wrong author rejected", pb._normalize_fx(bad), None)

print("== vxtwitter normalization (inline payload) ==")
vx = {"tweetID": "2079574160314179907", "user_screen_name": "PBSHABD",
      "text": "Army rescue in Assam floods",
      "date_epoch": 1784664491,
      "media_extended": [
          {"type": "photo", "id_str": "1",
           "url": "https://pbs.twimg.com/media/AAA.jpg",
           "size": {"width": 1600, "height": 900}},
          {"type": "video", "id_str": "2",
           "url": "https://video.twimg.com/x.mp4",
           "thumbnail_url": "https://pbs.twimg.com/amplify_video_thumb/2/img/B.jpg",
           "size": {"width": 1920, "height": 1080},
           "duration_millis": 30000}]}
vxp = pb._normalize_vx(vx)
check("vx photos", len(vxp["photos"]), 1)
check("vx videos", len(vxp["videos"]), 1)
check("vx duration", vxp["videos"][0]["duration_s"], 30.0)

print("== keyword match / generic guard ==")
posts = [
    {"id": "1", "text": "Union Minister leads India's delegation to the UN Water Conference"},
    {"id": "2", "text": "Indian Army rescued 571 people from flood-affected areas of Assam"},
    {"id": "3", "text": "Cabinet approves DA hike for employees"},
]
hits = pb.match_posts(posts, "women in india neither learning nor earning")
check("generic-only 'india' does not match", [p["id"] for p, _ in hits], [])
hits = pb.match_posts(posts, "assam flood army rescue operation")
check("specific terms match", [p["id"] for p, _ in hits], ["2"])
hits = pb.match_posts(posts, "cabinet da hike employees pensioners")
check("cabinet post matches", [p["id"] for p, _ in hits], ["3"])

print("== download validation (stubbed network) ==")
from PIL import Image


def fake_download_factory(kind):
    def fake(url, dest, max_time=60):
        if kind == "jpeg":
            Image.new("RGB", (1600, 1200)).save(dest, "JPEG")
        else:
            with open(dest, "w") as f:
                f.write("<html>not an image</html>")
        return os.path.getsize(dest)
    return fake


pb._curl_download = fake_download_factory("jpeg")
got = pb.download_image("https://pbs.twimg.com/media/X.jpg?format=jpg&name=orig",
                        os.path.join(TMP, "dl"))
check("jpeg dims", (got["width"], got["height"]), (1600, 1200))
check("jpeg format", got["format"], "JPEG")
pb._curl_download = fake_download_factory("text")
got = pb.download_image("https://pbs.twimg.com/media/Y.jpg?format=jpg&name=orig",
                        os.path.join(TMP, "dl"))
check("non-image rejected", got, None)

print("== fetch end-to-end + rights record (stubbed network) ==")
pb._curl_download = fake_download_factory("jpeg")


def fake_curl_json(url, max_time=20):
    if "fxtwitter" in url:
        return 200, FX_PHOTO
    return 0, None


pb._curl_json = fake_curl_json
res = pb.fetch_assets("https://x.com/PBSHABD/status/2079574160314179907",
                      out_dir=os.path.join(TMP, "assets"))
check("assets fetched", len(res["assets"]), 4)
check_true("all hero_ok", all(a["hero_ok"] for a in res["assets"]))
recs = [r for r in rights.read_rights()
        if r.get("provider") == "PB-SHABD (X)"]
check("rights records written", len(recs), 4)
r0 = recs[0]
check("rights status", r0["rights_status"], "permission_granted")
check("rights owner", r0["copyright_owner"], "Prasar Bharati / PB-SHABD")
check("rights license", r0["license_type"],
      "PB-SHABD media-use grant via social post (owner-approved)")
check("rights attribution", r0["attribution"], "PB-SHABD")
check("rights capture date", r0["capture_date"], "2026-07-21")
check("rights source page", r0["source_page_url"],
      "https://x.com/PBSHABD/status/2079574160314179907")
check_true("evidence names owner decision",
           "Owner decision 2026-12-22" in (r0["permission_evidence"] or ""))
check("article allowed", r0["article_allowed"], True)
check("reviewed_by stays null", r0["reviewed_by"], None)
check("not publishable without reviewer",
      rights.is_publishable(r0, "article"), False)
r0["reviewed_by"] = "test-editor"
check("publishable after human review",
      rights.is_publishable(r0, "article"), True)

print("== routes wiring ==")
# WS4 (2026-12-22) added PIBPhotoDivision as a second named
# source for the India-gov categories; PBSHABD must be present
# in all five, and alone in sports/entertainment.
for cat in ("news", "nri-world", "immigration", "sports", "entertainment"):
    named = routes.named_sources_for_category(cat)
    handles = [s.get("handle") for s in named]
    check_true(f"named source in {cat}", "PBSHABD" in handles)
    if cat in ("news", "nri-world", "immigration"):
        check_true(f"PIB named source in {cat}",
                   "PIBPhotoDivision" in handles)
    else:
        check(f"only PBSHABD named in {cat}", handles, ["PBSHABD"])
check("named source not in food",
      routes.named_sources_for_category("food"), [])
check("named rights tag",
      [s for s in routes.named_sources_for_category("news")
       if s.get("handle") == "PBSHABD"][0]["rights"], "rehost_ok")
check_true("named in routes_for_category(news)",
           any(s.get("handle") == "PBSHABD"
               for s in routes.routes_for_category("news")))
check("general X stays embed_only",
      routes.route_for_domain("https://x.com/OtherHandle/status/1")["rights"],
      "embed_only")

print(f"\n{N[0]} checks, {len(FAILURES)} failures")
if FAILURES:
    print("FAILED:", FAILURES)
    sys.exit(1)
print("ALL PASS")
