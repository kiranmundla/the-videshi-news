#!/usr/bin/env python3
"""Tests for the Instagram carousel builder + poster (trial,
2026-12-26).

Covers the qualification gates and the card plan with pure fixtures
(no network, no posting): a quarantined slug must fail, an
unpublished article must fail, a <1080px cover must fail even when
later images are big, a single usable image must fail, smaller
inline images must be skipped (never upscaled into a card), the
plan must land in 4–6 cards with cover first and end last, and all
card text must come from the article's own headline/subheadline/
takeaways. Also: image-URL extraction order/dedupe, the poster's
caption shape (article URL, <=5 hashtags), and the posted.json
one-per-article guard.

Run: python3 -u test_carousel_builder.py
"""
import importlib.util
import json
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


CB = _load("carousel_builder", "carousel_builder.py")
CP = _load("carousel_post", "carousel_post.py")

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


def check_true(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'} {name} {detail}")
    if not cond:
        FAILURES.append(name)


def gate_reason(article, flagged, sizes):
    """None when the article qualifies, else the GateFailure text."""
    try:
        CB.evaluate(article, flagged, sizes)
    except CB.GateFailure as e:
        return str(e)
    return None


HERO = "https://img.example/hero.jpg"
IMG2 = "https://img.example/inline2.jpg"
IMG3 = "https://img.example/inline3.jpg"
SMALL = "https://img.example/small.jpg"

TAKEAWAYS = [
    "First verified fact from the article.",
    "Second verified fact from the article.",
    "Third verified fact from the article.",
    "Fourth verified fact from the article.",
    "Fifth verified fact from the article.",
]


def article(**over):
    a = {
        "id": "00000000-0000-0000-0000-000000000001",
        "slug": "sample-story",
        "headline": "Sample Headline Here",
        "subheadline": "A two-part deck. With two sentences.",
        "body": f'<p>x</p><img src="{IMG2}"><p>y</p><img src="{IMG3}">',
        "category": "immigration",
        "status": "published",
        "published_at": "2026-12-26T10:00:00+00:00",
        "image_url": HERO,
        "gallery_images": None,
        "key_takeaways": list(TAKEAWAYS),
        "tags": ["H-1B", "USCIS"],
        "image_entities": ["USCIS", "H-1B Visa"],
    }
    a.update(over)
    return a


BIG = {HERO: (1600, 1000), IMG2: (1920, 2400), IMG3: (1200, 900)}

# ── extraction ──────────────────────────────────────────────────────
urls = CB.extract_image_urls(article())
check("extract: hero first, inlines in order", urls, [HERO, IMG2, IMG3])
dup = article(body=f'<img src="{IMG2}"><img src="{IMG2}">',
              image_url=IMG2)
check("extract: dedupe across hero/body", CB.extract_image_urls(dup), [IMG2])
check("takeaways: from column", CB.extract_takeaways(article()), TAKEAWAYS)
fallback = article(key_takeaways=None,
                   body='<div class="key-takeaways"><ul>'
                        '<li>Alpha fact.</li><li>Beta fact.</li></ul></div>')
check("takeaways: body fallback", CB.extract_takeaways(fallback),
      ["Alpha fact.", "Beta fact."])

# ── gates ───────────────────────────────────────────────────────────
check("gate: clean article qualifies", gate_reason(article(), set(), BIG), None)
r = gate_reason(article(), {"sample-story"}, BIG)
check_true("gate: quarantined slug fails", r is not None and "quarantine" in r, r or "")
r = gate_reason(article(status="draft"), set(), BIG)
check_true("gate: unpublished fails", r is not None and "published" in r, r or "")
small_cover = dict(BIG)
small_cover[HERO] = (800, 500)
r = gate_reason(article(), set(), small_cover)
check_true("gate: <1080px cover fails even with big inlines",
           r is not None and "cover image too small" in r, r or "")
one_big = {HERO: (1600, 1000), IMG2: (900, 700), IMG3: None}
r = gate_reason(article(), set(), one_big)
check_true("gate: only 1 usable image fails", r is not None and "only 1 usable" in r, r or "")
r = gate_reason(article(key_takeaways=["Only one."]), set(), BIG)
check_true("gate: <2 takeaways fails", r is not None and "takeaways" in r, r or "")
r = gate_reason(article(image_url=None, body="<p>no images</p>"), set(), {})
check_true("gate: no images fails", r is not None and "no images" in r, r or "")

# ── usable set: smaller inlines skipped, order kept ────────────────
mixed = {HERO: (1600, 1000), IMG2: (700, 500), IMG3: (1400, 1750),
         SMALL: (500, 500)}
art = article(body=f'<img src="{IMG2}"><img src="{IMG3}"><img src="{SMALL}">')
usable = CB.evaluate(art, set(), mixed)
check("usable: sub-1080 inlines skipped, order kept",
      [u["url"] for u in usable], [HERO, IMG3])

# ── card plan ───────────────────────────────────────────────────────
plan = CB.plan_cards(article(), CB.evaluate(article(), set(), BIG))
types = [c["type"] for c in plan]
check_true("plan: 4-6 cards", 4 <= len(plan) <= 6, str(types))
check("plan: cover first, end last", (types[0], types[-1]), ("cover", "end"))
check("plan: cover kicker is category", plan[0]["kicker"], "IMMIGRATION")
check("plan: deck from subheadline", plan[0]["deck"],
      "A two-part deck. With two sentences.")
allowed = set(TAKEAWAYS) | {"Sample Headline Here",
                            "A two-part deck. With two sentences."}
texts = [c.get("text") for c in plan if c.get("text")]
check_true("plan: every card text is the article's own words",
           all(t in allowed for t in texts), str(texts))
# no subheadline -> first takeaway becomes the deck and is not reused
plan2 = CB.plan_cards(article(subheadline=""), CB.evaluate(article(), set(), BIG))
check("plan: deck falls back to takeaway 1", plan2[0]["deck"], TAKEAWAYS[0])
texts2 = [c.get("text") for c in plan2 if c.get("text")]
check_true("plan: deck takeaway not repeated on a card",
           TAKEAWAYS[0] not in texts2, str(texts2))
# many images + takeaways still cap at 6
many_imgs = [{"url": f"https://img.example/m{i}.jpg", "width": 1600,
              "height": 2000} for i in range(6)]
plan3 = CB.plan_cards(article(), many_imgs)
check_true("plan: caps at 6 cards", len(plan3) <= 6, str(len(plan3)))

# ── render smoke test (local PIL fixtures, no network) ─────────────
from PIL import Image  # noqa: E402
tmp = tempfile.mkdtemp(prefix="carousel-test-")
local = {}
for i, u in enumerate([HERO, IMG2, IMG3]):
    p = os.path.join(tmp, f"src{i}.jpg")
    Image.new("RGB", BIG[u], (30, 40, 60)).save(p)
    local[u] = p
cards = CB.render_cards(article(), plan, local, tmp)
check("render: one file per planned card", len(cards), len(plan))
sizes = set()
for c in cards:
    with Image.open(os.path.join(tmp, c["file"])) as im:
        sizes.add(im.size)
check("render: all cards 1080x1350", sizes, {(1080, 1350)})

# ── poster: caption + posted guard (pure, no posting) ──────────────
manifest = {"slug": "sample-story",
            "subheadline": "A two-part deck. With two sentences.",
            "key_takeaways": TAKEAWAYS,
            "tags": ["H-1B", "USCIS"], "image_entities": ["USCIS", "H-1B Visa"],
            "category": "immigration", "cards": cards}
caption = CP.build_caption(manifest)
check_true("caption: carries the article URL",
           "Full story: https://www.thevideshi.com/articles/sample-story" in caption)
check_true("caption: summary from subheadline",
           caption.startswith("A two-part deck. With two sentences."))
tags = CP.build_hashtags(manifest)
check_true("caption: <=5 hashtags", 1 <= len(tags) <= 5, str(tags))
check_true("caption: hashtags deduped + camel-cased",
           "#H1B" in tags and "#Uscis" in tags, str(tags))

posted_path = os.path.join(tmp, "posted.json")
check("posted: unknown slug not posted", CP.already_posted("sample-story", posted_path), False)
CP.record_posted("sample-story", {"permalink": "https://www.instagram.com/p/XYZ/",
                                  "media_fbid": "123", "posted_at": "2026-12-26T00:00:00+00:00"},
                 posted_path)
check("posted: recorded slug is posted", CP.already_posted("sample-story", posted_path), True)
with open(posted_path) as f:
    saved = json.load(f)
check("posted: entry shape", sorted(saved["sample-story"].keys()),
      ["media_fbid", "permalink", "posted_at"])

# skip-list gate (2026-12-27: skip-list was Threads-only; FB mirror
# dry-run selected the skip-listed slug, IG builder had no gate either)
try:
    CB.evaluate(article(), set(), BIG, skip_slugs={"sample-story"})
    _skip_reason = None
except CB.GateFailure as e:
    _skip_reason = str(e)
check_true("gate: skip-listed slug refused",
           _skip_reason is not None and "skip-list" in _skip_reason,
           str(_skip_reason))

total = 30
print(f"\n{total - len(FAILURES)}/{total} checks passed"
      if not FAILURES else f"\nFAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
