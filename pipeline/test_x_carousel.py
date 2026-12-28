#!/usr/bin/env python3
"""Tests for x_carousel.py — the new-style (carousel_builder)
card attach path in x-autopost.py (Kiran 2026-12-28: everyday X
posts carry the same full-bleed cards as Instagram, not the old
navy social_card set).

Covers, with fakes only (no network, no X, no real builds):
  * fresh build success: build_fn is called with the slug, the
    first <=4 cards upload in set order, media_ids returned
  * build reuse: a complete build already in the shared state
    dir is used as-is and build_fn is never called (this is how
    x-autopost and the IG daily job share one build per article)
  * an incomplete on-disk build (a listed card file missing) is
    NOT reused — it falls through to a fresh build
  * gate failure (build_fn raises GateFailure) returns [] and
    uploads nothing, so x-autopost's fallbacks run
  * an article with no extractable images returns [] without
    calling build_fn at all
  * an upload failure mid-set abandons the whole set (returns
    []) — a partial set never goes out
  * the rendered card files are never deleted; only the
    compress step's temp copies are
  * wiring: x-autopost.py calls x_carousel, not x_cards

Run: python3 -u test_x_carousel.py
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


XC = _load("x_carousel", "x_carousel.py")
CB = _load("carousel_builder", "carousel_builder.py")

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def check_eq(name, got, want):
    check(name, got == want, f"got {got!r}, want {want!r}")


SLUG = "some-article-slug"
ARTICLE = {
    "id": "00000000-0000-0000-0000-000000000001",
    "slug": SLUG,
    "headline": "A Headline",
    "image_url": "https://img.example/hero.jpg",
    "body": '<p>x</p><img src="https://img.example/inline.jpg">',
    "key_takeaways": ["One.", "Two."],
}


def write_build(state_dir, slug, n_cards=6, skip_file=None):
    """Create a fake build dir: manifest.json + cardN.jpg files.
    skip_file: omit this card file (incomplete build)."""
    base = os.path.join(state_dir, slug)
    os.makedirs(base, exist_ok=True)
    cards = []
    for i in range(1, n_cards + 1):
        name = f"card{i}.jpg"
        cards.append({"file": name, "type": "cover" if i == 1 else "photo"})
        if name != skip_file:
            with open(os.path.join(base, name), "wb") as f:
                f.write(b"\xff\xd8fake")
    with open(os.path.join(base, "manifest.json"), "w") as f:
        json.dump({"slug": slug, "cards": cards}, f)
    return base


class Recorder:
    """Fake compress/upload pair. compress returns a fresh temp
    copy (like compress_for_upload on success); upload records
    the order and can be told to fail on the Nth call."""

    def __init__(self, fail_on_upload=None):
        self.uploaded = []       # basenames, in call order
        self.temp_paths = []
        self.fail_on_upload = fail_on_upload

    def compress(self, path):
        fd, tmp = tempfile.mkstemp(suffix=".jpg")
        with os.fdopen(fd, "wb") as f:
            f.write(b"compressed")
        self.temp_paths.append(tmp)
        return tmp

    def upload(self, api_v1, path):
        self.uploaded.append(path)
        if self.fail_on_upload is not None and \
                len(self.uploaded) == self.fail_on_upload:
            raise RuntimeError("upload boom")
        return f"media-{len(self.uploaded)}"


print("── fresh build: uploads first 4 of 6, in order ──")
with tempfile.TemporaryDirectory() as td:
    state = os.path.join(td, "carousels")
    build_dir = write_build(state, SLUG, n_cards=6)
    calls = []

    def fake_build(slug=None, article_id=None, outdir=None):
        calls.append(slug)
        with open(os.path.join(build_dir, "manifest.json")) as f:
            return json.load(f), build_dir

    rec = Recorder()
    ids = XC.card_set_media_ids(object(), ARTICLE, rec.compress,
                                rec.upload, build_fn=fake_build,
                                state_dir=os.path.join(td, "empty"))
    check_eq("build_fn called once with the slug", calls, [SLUG])
    check_eq("4 media ids returned (X cap)", ids,
             ["media-1", "media-2", "media-3", "media-4"])
    check_eq("temp copies cleaned up",
             [os.path.exists(p) for p in rec.temp_paths],
             [False, False, False, False])
    check("rendered cards still on disk",
          all(os.path.exists(os.path.join(build_dir, f"card{i}.jpg"))
              for i in range(1, 7)))

print("── reuse: existing complete build, build_fn never called ──")
with tempfile.TemporaryDirectory() as td:
    state = os.path.join(td, "carousels")
    write_build(state, SLUG, n_cards=5)

    def forbidden_build(**kw):
        raise AssertionError("build_fn must not be called on reuse")

    rec = Recorder()
    ids = XC.card_set_media_ids(object(), ARTICLE, rec.compress,
                                rec.upload, build_fn=forbidden_build,
                                state_dir=state)
    check_eq("reuse returns 4 media ids", ids,
             ["media-1", "media-2", "media-3", "media-4"])

print("── incomplete build on disk falls through to a fresh build ──")
with tempfile.TemporaryDirectory() as td:
    state = os.path.join(td, "carousels")
    write_build(state, SLUG, n_cards=4, skip_file="card3.jpg")
    good_dir = write_build(os.path.join(td, "fresh"), SLUG, n_cards=4)
    calls = []

    def fake_build(slug=None, article_id=None, outdir=None):
        calls.append(slug)
        with open(os.path.join(good_dir, "manifest.json")) as f:
            return json.load(f), good_dir

    rec = Recorder()
    ids = XC.card_set_media_ids(object(), ARTICLE, rec.compress,
                                rec.upload, build_fn=fake_build,
                                state_dir=state)
    check_eq("fresh build used", calls, [SLUG])
    check_eq("4 media ids from the fresh build", len(ids), 4)

print("── gate failure: [] and nothing uploaded ──")
with tempfile.TemporaryDirectory() as td:
    def gate_build(slug=None, article_id=None, outdir=None):
        raise CB.GateFailure(f"{slug}: cover image too small")

    rec = Recorder()
    ids = XC.card_set_media_ids(object(), ARTICLE, rec.compress,
                                rec.upload, build_fn=gate_build,
                                state_dir=os.path.join(td, "carousels"))
    check_eq("gate failure returns []", ids, [])
    check_eq("nothing uploaded", rec.uploaded, [])

print("── no extractable images: [] without calling build_fn ──")
with tempfile.TemporaryDirectory() as td:
    calls = []

    def fake_build(**kw):
        calls.append(kw)
        raise AssertionError("must not be called")

    bare = dict(ARTICLE, image_url=None, body="<p>text only</p>")
    rec = Recorder()
    ids = XC.card_set_media_ids(object(), bare, rec.compress,
                                rec.upload, build_fn=fake_build,
                                state_dir=os.path.join(td, "carousels"))
    check_eq("no-image article returns []", ids, [])
    check_eq("build_fn not called", calls, [])

print("── upload failure mid-set abandons the whole set ──")
with tempfile.TemporaryDirectory() as td:
    state = os.path.join(td, "carousels")
    build_dir = write_build(state, SLUG, n_cards=6)
    rec = Recorder(fail_on_upload=3)
    ids = XC.card_set_media_ids(object(), ARTICLE, rec.compress,
                                rec.upload, build_fn=None,
                                state_dir=state)
    check_eq("partial set abandoned -> []", ids, [])
    check_eq("3 uploads were attempted", len(rec.uploaded), 3)
    check("rendered cards still on disk after failure",
          all(os.path.exists(os.path.join(build_dir, f"card{i}.jpg"))
              for i in range(1, 7)))

print("── missing slug: [] ──")
rec = Recorder()
ids = XC.card_set_media_ids(object(), dict(ARTICLE, slug=None),
                            rec.compress, rec.upload,
                            build_fn=lambda **kw: 1 / 0,
                            state_dir="/nonexistent")
check_eq("no slug returns []", ids, [])

print("── wiring in x-autopost.py ──")
src = open(os.path.join(HERE, "x-autopost.py"), encoding="utf-8").read()
check("x-autopost imports x_carousel", "import x_carousel" in src)
check("x-autopost calls x_carousel.card_set_media_ids",
      "x_carousel.card_set_media_ids(" in src)
check("x-autopost no longer calls x_cards",
      "x_cards.card_set_media_ids(" not in src
      and "import x_cards" not in src)
check("fallback chain intact (prebuilt_reels check still present)",
      "prebuilt_reels" in src and "Hero image uploaded" in src)

print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAILURES: {FAILURES}'}")
sys.exit(1 if FAILURES else 0)
