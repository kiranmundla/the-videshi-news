#!/usr/bin/env python3
"""Tests for the Diaspora Briefs Muse-Feed converter (2026-12-27).

Covers the pure core only — category mapping (incl. the unmapped
💡 Ideas skip), dedup against published headlines and against
already-kept units, brief extraction (links -> text, markdown
stripped, ~200-char word-boundary trim), URL extraction, no-link
skip, stats rows, image copy/validation, and multi-image copying
(media_paths ordering, per-frame failure skipping, image_url
back-compat). No network.

Run: python3 -u test_build_briefs_feed.py
"""
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BF = _load("build_briefs_feed", "build_briefs_feed.py")

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


def unit(uid, title, category="Immigration", body=None, stats=None,
         kicker="Kicker", media_path=None, media_paths=None):
    return {"unit_id": uid, "kicker": kicker, "title": title,
            "category": category,
            "body_md": body if body is not None
            else "Body text with [a link](https://example.com/story).",
            "media_path": media_path, "media_paths": media_paths,
            "stats": stats}


# ── category mapping ────────────────────────────────────────────────────────
check("map Immigration", BF.map_category("Immigration"), "immigration")
check("map Entertainment", BF.map_category("Entertainment"),
      "entertainment")
check("map Cricket", BF.map_category("Cricket"), "sports")
check("map Diaspora life", BF.map_category("Diaspora life"), "nri-world")
check("map Money", BF.map_category("Money"), "markets-finance")
check("map Travel", BF.map_category("Travel"), "travel")
check("map Ideas unmapped", BF.map_category("💡 Ideas"), None)
check("map unknown unmapped", BF.map_category("Weather"), None)
check("map empty unmapped", BF.map_category(""), None)

# ── URL extraction ──────────────────────────────────────────────────────────
check("url first link",
      BF.extract_url("See [the story](https://a.example/1) and "
                     "[another](https://b.example/2)."),
      "https://a.example/1")
check("url none without link", BF.extract_url("No links here."), None)
check("url ignores image", BF.extract_url("![alt](https://img.example/x.jpg)"),
      None)

# ── brief extraction ────────────────────────────────────────────────────────
check("brief link becomes text",
      BF.extract_brief("The court will [hear the case]"
                       "(https://example.com/x) on Tuesday."),
      "The court will hear the case on Tuesday.")
check("brief strips markdown",
      BF.extract_brief("**Bold** claim and *emphasis* with `code`."),
      "Bold claim and emphasis with code.")
check("brief first paragraph only",
      BF.extract_brief("First para here.\n\nSecond para ignored."),
      "First para here.")
check("brief skips html comment",
      BF.extract_brief("<!-- note -->\n\nReal opening line."),
      "Real opening line.")

LONG = ("word " * 60).strip()  # 299 chars
brief = BF.extract_brief(LONG)
check("brief trimmed ends with ellipsis", brief.endswith("…"), True)
check("brief trimmed length", len(brief) <= 201, True)
check("brief trimmed at word boundary", brief[:-1].endswith("word"), True)
check("brief short text untouched", BF.extract_brief("Short and sweet."),
      "Short and sweet.")

# ── body text: full body as plain paragraphs ────────────────────────────────
BODY = ("## The headline bit\n\n"
        "First para with **bold** and a "
        "[source link](https://example.com/x) inside.\n\n"
        "Second para says the fee takes effect in March, "
        "per the filing.")
bt = BF.extract_body_text(BODY)
check("body_text paragraph count", len(bt), 3)
check("body_text heading cleaned", bt[0], "The headline bit")
check("body_text first paragraph", bt[1],
      "First para with bold and a source link inside.")
check("body_text later paragraph present", bt[2],
      "Second para says the fee takes effect in March, per the filing.")
check("body_text no url leak", "example.com" in " ".join(bt), False)
check("body_text no bold markers", "**" in " ".join(bt), False)
check("body_text no heading markers", "##" in " ".join(bt), False)
check("body_text comment dropped",
      BF.extract_body_text("Real text.\n\n<!-- More: no. -->"),
      ["Real text."])
check("body_text empty body", BF.extract_body_text(""), [])
check("body_text emphasis stripped",
      BF.extract_body_text("A *quiet* and _calm_ note."),
      ["A quiet and calm note."])

cards, _ = BF.convert_units(
    [unit("u13", "Consulates pause routine services once more",
          body="Opening [line](https://example.com/story) here.\n\n"
               "Later detail: offices reopen on January 2, "
               "officials said.")], [])
check("card body_text paragraphs", cards[0]["body_text"],
      ["Opening line here.",
       "Later detail: offices reopen on January 2, officials said."])
check("card body_text keeps brief short", cards[0]["brief"],
      "Opening line here.")

# ── dedup: token-set Jaccard ────────────────────────────────────────────────
check("jaccard identical",
      BF.jaccard(BF.normalize_tokens("Same Title Here"),
                 BF.normalize_tokens("same title here")), 1.0)
check("jaccard disjoint",
      BF.jaccard(BF.normalize_tokens("Cats and dogs"),
                 BF.normalize_tokens("Rupee falls sharply")), 0.0)

HEADLINES = [
    "Nithiin's Alias Rukmini Streams on Netflix From December 31",
    "Rupee Closes at Record Low Against the Dollar",
]

cards, dropped = BF.convert_units(
    [unit("u1", "Nithiin's Alias Rukmini streams on Netflix December 31",
          category="Entertainment")], HEADLINES)
check("dedup vs article drops", [c["title"] for c in cards], [])
check("dedup vs article reason", dropped[0]["reason"], "article")
check("dedup vs article matched", dropped[0]["matched"], HEADLINES[0])

cards, dropped = BF.convert_units(
    [unit("u2", "US consulates in India pause routine services")],
    HEADLINES)
check("dedup keeps dissimilar", len(cards), 1)
check("dedup keeps: kind feed", cards[0]["kind"], "feed")
check("dedup keeps: category", cards[0]["category"], "immigration")
check("dedup keeps: days_left null", cards[0]["days_left"], None)
check("no resolver: image_url null", cards[0]["image_url"], None)
check("no resolver: image_urls empty", cards[0]["image_urls"], [])

cards, dropped = BF.convert_units(
    [unit("u3", "King box office crosses another milestone",
          category="Entertainment"),
     unit("u4", "King box office crosses another milestone",
          category="Entertainment")], HEADLINES)
check("dedup self keeps first", [c["title"] for c in cards],
      ["King box office crosses another milestone"])
check("dedup self drops second", dropped[0]["reason"], "duplicate")
check("dedup self matched", dropped[0]["matched"],
      "King box office crosses another milestone")

# ── skips: unmapped category + no link ──────────────────────────────────────
cards, dropped = BF.convert_units(
    [unit("u5", "Stage a verified January visa bulletin explainer",
          category="💡 Ideas")], HEADLINES)
check("ideas unit skipped", cards, [])
check("ideas skip reason", dropped[0]["reason"], "category")

cards, dropped = BF.convert_units(
    [unit("u6", "A unit with no outbound link", body="Plain text only.")],
    HEADLINES)
check("no-link unit skipped", cards, [])
check("no-link skip reason", dropped[0]["reason"], "no-link")

# ── rows from stats ─────────────────────────────────────────────────────────
check("rows pairs capped at 3",
      BF.extract_rows([["A", "1"], ["B", "2"], ["C", "3"], ["D", "4"]]),
      [["A", "1"], ["B", "2"], ["C", "3"]])
check("rows dicts", BF.extract_rows([{"label": "Director",
                                     "value": "Vamshi Paidipally"}]),
      [["Director", "Vamshi Paidipally"]])
check("rows none", BF.extract_rows(None), [])

cards, _ = BF.convert_units(
    [unit("u7", "Jubin Nautiyal plays four US cities",
          category="Diaspora life",
          stats=[["San Jose", "Jan. 30"], ["Boston", "Feb. 7"]])],
    HEADLINES)
check("card rows from stats", cards[0]["rows"],
      [["San Jose", "Jan. 30"], ["Boston", "Feb. 7"]])
check("card category diaspora", cards[0]["category"], "nri-world")
check("card kicker passthrough", cards[0]["kicker"], "Kicker")
check("card url from body", cards[0]["url"], "https://example.com/story")

# ── image copy + validation ─────────────────────────────────────────────────
from PIL import Image  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    src = os.path.join(td, "hero.png")
    Image.new("RGB", (64, 48), (11, 29, 58)).save(src, "PNG")
    old_media_dir, old_home = BF.MEDIA_DIR, BF.HOME_DIR
    BF.MEDIA_DIR = os.path.join(td, "out")
    BF.HOME_DIR = td
    try:
        rel = os.path.relpath(src, td)
        got = BF.copy_image(rel, "unit-xyz")
        check("image copied url", got, "/data/briefs-media/unit-xyz-1.jpg")
        dest = os.path.join(td, "out", "unit-xyz-1.jpg")
        check("image file exists", os.path.isfile(dest), True)
        with Image.open(dest) as im:
            check("image is jpeg", im.format, "JPEG")
        check("image missing file", BF.copy_image("nope/none.jpg", "u8"),
              None)
        bad = os.path.join(td, "bad.jpg")
        with open(bad, "w") as fh:
            fh.write("not an image")
        check("image invalid file", BF.copy_image(bad, "u9"), None)
        check("image null path", BF.copy_image(None, "u10"), None)
        check("image dims returned", BF.copy_image_dims(rel, "unit-dim"),
              ("/data/briefs-media/unit-dim-1.jpg", [64, 48]))
        check("image dims bad file", BF.copy_image_dims(bad, "u-dim-bad"),
              None)

        # ── multi-image: media_paths resolution ──
        check("paths: media_paths wins",
              BF.unit_media_paths({"media_path": "a.jpg",
                                   "media_paths": ["a.jpg", "b.jpg"]}),
              ["a.jpg", "b.jpg"])
        check("paths: fallback to media_path",
              BF.unit_media_paths({"media_path": "a.jpg",
                                   "media_paths": None}), ["a.jpg"])
        check("paths: empty list falls back",
              BF.unit_media_paths({"media_path": "a.jpg",
                                   "media_paths": []}), ["a.jpg"])
        check("paths: neither present",
              BF.unit_media_paths({"media_path": None,
                                   "media_paths": None}), [])

        # ── multi-image: copy all frames, in order ──
        frames = []
        for i, color in enumerate([(200, 30, 30), (30, 200, 30),
                                   (30, 30, 200)], start=1):
            fp = os.path.join(td, f"frame{i}.png")
            Image.new("RGB", (64, 48), color).save(fp, "PNG")
            frames.append(os.path.relpath(fp, td))
        multi = unit("multi-1", "A carousel unit", media_path=frames[0],
                     media_paths=frames)
        urls = BF.copy_images(multi)
        check("multi: all frames copied", urls,
              ["/data/briefs-media/multi-1-1.jpg",
               "/data/briefs-media/multi-1-2.jpg",
               "/data/briefs-media/multi-1-3.jpg"])
        check("multi: frame files exist",
              [os.path.isfile(os.path.join(td, "out", f"multi-1-{n}.jpg"))
               for n in (1, 2, 3)], [True, True, True])

        # ── multi-image: one bad frame is skipped, order kept ──
        mixed = [frames[0], os.path.relpath(bad, td), frames[2]]
        urls = BF.copy_images(unit("multi-2", "Mixed frames unit",
                                   media_path=mixed[0],
                                   media_paths=mixed))
        check("multi: bad frame skipped", urls,
              ["/data/briefs-media/multi-2-1.jpg",
               "/data/briefs-media/multi-2-3.jpg"])

        # ── multi-image: every frame bad -> no images ──
        urls = BF.copy_images(unit("multi-3", "All bad frames unit",
                                   media_path=os.path.relpath(bad, td),
                                   media_paths=[os.path.relpath(bad, td)]))
        check("multi: all bad -> empty", urls, [])

        # ── multi-image: hero-only unit still copies one frame ──
        urls = BF.copy_images(unit("solo-1", "Hero only unit",
                                   media_path=rel))
        check("multi: hero fallback one frame", urls,
              ["/data/briefs-media/solo-1-1.jpg"])

        # ── dims: copy_images_full keeps urls/dims aligned ──
        wide = os.path.join(td, "wide.png")
        Image.new("RGB", (100, 50), (9, 9, 9)).save(wide, "PNG")
        full = BF.copy_images_full(multi)
        check("dims: urls from full copy", full["urls"],
              ["/data/briefs-media/multi-1-1.jpg",
               "/data/briefs-media/multi-1-2.jpg",
               "/data/briefs-media/multi-1-3.jpg"])
        check("dims: aligned with urls", full["dims"],
              [[64, 48], [64, 48], [64, 48]])
        mixed_full = BF.copy_images_full(unit(
            "multi-4", "Mixed sizes unit", media_path=frames[0],
            media_paths=[frames[0], os.path.relpath(bad, td),
                         os.path.relpath(wide, td)]))
        check("dims: bad frame skipped in both", mixed_full,
              {"urls": ["/data/briefs-media/multi-4-1.jpg",
                        "/data/briefs-media/multi-4-3.jpg"],
               "dims": [[64, 48], [100, 50]]})

        # ── convert_units: dict resolver -> image_dims on card ──
        def dict_resolver(u):
            return {"urls": ["/data/briefs-media/y-1.jpg",
                             "/data/briefs-media/y-2.jpg"],
                    "dims": [[1600, 900], [900, 1200]]}

        cards, _ = BF.convert_units(
            [unit("u14", "Consulates pause routine services yet again")],
            HEADLINES, image_resolver=dict_resolver)
        check("card image_dims passthrough", cards[0]["image_dims"],
              [[1600, 900], [900, 1200]])
        check("card image_urls from dict resolver",
              cards[0]["image_urls"],
              ["/data/briefs-media/y-1.jpg",
               "/data/briefs-media/y-2.jpg"])
        cards, _ = BF.convert_units(
            [unit("u15", "Consulates pause routine services yet again")],
            HEADLINES,
            image_resolver=lambda u: ["/data/briefs-media/z-1.jpg"])
        check("card list resolver: dims empty", cards[0]["image_dims"],
              [])

        # ── convert_units: image_urls + image_url back-compat ──
        def fake_resolver(u):
            return ["/data/briefs-media/x-1.jpg",
                    "/data/briefs-media/x-2.jpg"]

        cards, _ = BF.convert_units(
            [unit("u11", "Consulates pause routine services again")],
            HEADLINES, image_resolver=fake_resolver)
        check("card image_urls passthrough", cards[0]["image_urls"],
              ["/data/briefs-media/x-1.jpg",
               "/data/briefs-media/x-2.jpg"])
        check("card image_url is first", cards[0]["image_url"],
              "/data/briefs-media/x-1.jpg")

        cards, _ = BF.convert_units(
            [unit("u12", "Consulates pause routine services again")],
            HEADLINES, image_resolver=lambda u: [])
        check("card no images: image_url null", cards[0]["image_url"],
              None)
        check("card no images: image_urls empty",
              cards[0]["image_urls"], [])
    finally:
        BF.MEDIA_DIR, BF.HOME_DIR = old_media_dir, old_home

# ── cap ─────────────────────────────────────────────────────────────────────
WORDS = [("alpha", "anchor", "apple", "arrow"),
         ("bravo", "basket", "beacon", "birch"),
         ("charlie", "candle", "cedar", "cliff"),
         ("delta", "dagger", "dune", "drift"),
         ("echo", "ember", "elm", "estuary"),
         ("foxtrot", "falcon", "fern", "fjord"),
         ("golf", "garnet", "glacier", "grove"),
         ("hotel", "harbor", "hazel", "heron"),
         ("india", "icicle", "iris", "island"),
         ("juliet", "jasper", "juniper", "jetty"),
         ("kilo", "kelp", "kestrel", "knoll"),
         ("lima", "lagoon", "larch", "ledger"),
         ("mike", "magnet", "maple", "mesa"),
         ("november", "nectar", "north", "notch")]
many = [unit(f"cap{i}", " ".join(words)) for i, words in enumerate(WORDS)]
cards, _ = BF.convert_units(many, [])
check("cap at 10", len(cards), 10)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("All build_briefs_feed tests passed.")
