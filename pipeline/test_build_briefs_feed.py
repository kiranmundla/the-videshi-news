#!/usr/bin/env python3
"""Tests for the Diaspora Briefs Muse-Feed converter (2026-12-27).

Covers the pure core only — category mapping (incl. the unmapped
💡 Ideas skip), dedup against published headlines and against
already-kept units, brief extraction (links -> text, markdown
stripped, ~200-char word-boundary trim), URL extraction, no-link
skip, stats rows, and image copy/validation. No network.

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
         kicker="Kicker", media_path=None):
    return {"unit_id": uid, "kicker": kicker, "title": title,
            "category": category,
            "body_md": body if body is not None
            else "Body text with [a link](https://example.com/story).",
            "media_path": media_path, "stats": stats}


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
        check("image copied url", got, "/data/briefs-media/unit-xyz.jpg")
        dest = os.path.join(td, "out", "unit-xyz.jpg")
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
