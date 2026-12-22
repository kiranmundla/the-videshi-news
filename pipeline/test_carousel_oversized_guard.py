#!/usr/bin/env python3
"""Tests for the oversized-image guard (Phase 2 hardening #8).

Before: a hero whose pixel count exceeds PIL's MAX_IMAGE_PIXELS raised
DecompressionBombError in the carousel render path (a 3840px-wide map
hero crashed circle_photo) and killed the whole render.

After: carousel_render.guard_image_size / open_image_guarded (and the
mirrored helpers in social_card.py) downscale a copy to <=2000px on the
long side and under the pixel limit BEFORE processing; the render path
returns a processed image instead of raising.

The tests lower Image.MAX_IMAGE_PIXELS so a modest 2000x1500 test image
(3M px) stands in for a >89M px hero — cheap and deterministic.

Run: python3 -u test_carousel_oversized_guard.py
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if os.path.isdir(os.path.join(HERE, ".pylibs")):
    sys.path.insert(0, os.path.join(HERE, ".pylibs"))

from PIL import Image  # noqa: E402

import carousel_render as cr  # noqa: E402
import social_card as sc  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


REAL_LIMIT = Image.MAX_IMAGE_PIXELS
Image.MAX_IMAGE_PIXELS = 1_000_000  # 2000x1500 (3M px) is now "oversized"
try:
    big = Image.new("RGB", (2000, 1500), (24, 40, 80))
    face = (800.0, 600.0, 200.0, 200.0)

    print("── sanity: unguarded PIL really raises on this image ──")
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        big_path = tf.name
    big.save(big_path)
    try:
        img = Image.open(big_path)
        img.load()
        raised = False
    except Image.DecompressionBombError:
        raised = True
    check("plain Image.open raises DecompressionBombError", raised)

    print("── open_image_guarded survives and downscales ──")
    img = cr.open_image_guarded(big_path)
    check("guarded open returns an image", img is not None)
    check("guarded open is under the pixel limit",
          img.width * img.height <= 1_000_000,
          f"size={img.size}")
    check("guarded open keeps long side <= 2000", max(img.size) <= 2000)
    img2 = sc._open_image_guarded(open(big_path, "rb").read())
    check("social_card guarded open also downscales",
          img2.width * img2.height <= 1_000_000, f"size={img2.size}")
    os.unlink(big_path)

    print("── render path: circle_photo / cover_crop do not crash ──")
    out = cr.circle_photo(big.copy(), face, 300)
    check("circle_photo returns the 300px circle", out.size == (300, 300),
          f"size={out.size}")
    card, _face_card = cr.cover_crop(big.copy(), face)
    check("cover_crop returns a full card", card.size == (cr.CW, cr.CH),
          f"size={card.size}")

    print("── guard leaves normal images untouched ──")
    small = Image.new("RGB", (900, 700), (10, 20, 30))
    out_img, out_face = cr.guard_image_size(small, face)
    check("under-limit image size unchanged", out_img.size == (900, 700))
    check("under-limit face box unchanged", out_face == face)
finally:
    Image.MAX_IMAGE_PIXELS = REAL_LIMIT

print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAILURES: {FAILURES}'}")
sys.exit(1 if FAILURES else 0)
