#!/usr/bin/env python3
"""
Unit tests for carousel_frame_qa's locked-text grading (v3 design,
Kiran approved 2026-12-31): identity text recall positions, the
glyph-mask phase-correlation lock, and the expected-signature
split (warped photo ∪ static text). Offline, synthetic frames.

Run: python3 -u test_carousel_frame_qa.py
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import carousel_frame_qa as Q

PLAN = {"canvas": [4320, 7680], "output": [1080, 1920], "fps": 30,
        "fade": 0.6, "total_duration": 3.4}


def synthetic_card():
    """Navy card with white 'glyph' blocks in a text zone — glyph
    cores with strong local contrast, components >> 40 px."""
    rgb = np.zeros((1920, 1080, 3), dtype=np.uint8)
    rgb[..., 2] = 40                       # dark navy ground
    for row in range(6):                   # text lines
        y = 1400 + row * 60
        for col in range(10):              # word blocks
            x = 80 + col * 95
            rgb[y:y + 34, x:x + 62] = 255
    return rgb


def shifted(rgb, dx, dy):
    out = np.zeros_like(rgb)
    out[..., 2] = 40
    img = Image.fromarray(rgb)
    out_img = Image.new("RGB", (1080, 1920), (0, 0, 40))
    out_img.paste(img, (dx, dy))
    return np.array(out_img)


def test_thresholds_unchanged():
    # The pass bar and recall floor are Kiran's gates — the
    # locked-text update must not move them.
    assert Q.PASS_SCORE == 7.0
    assert Q.RECALL_MIN == 0.90
    assert Q.MOTION_MIN == 1.0
    assert 0.1 < Q.TEXT_LOCK_TOL_PX <= 2.0


def test_identity_mask():
    card = synthetic_card()
    mask = Q.card_text_mask(card)
    assert mask.sum() > 10000
    ident = Q.identity_mask(mask, PLAN)
    assert ident.shape == (1920, 1080)
    assert (ident == mask).all()           # output-sized: untouched
    small = mask[::2, ::2]                 # resize path
    back = Q.identity_mask(small, PLAN)
    assert back.shape == (1920, 1080) and back.sum() > 0


def test_lock_shift_static_and_moved():
    card = synthetic_card()
    mask = Q.card_text_mask(card)
    region = Q._dilate(Q.identity_mask(mask, PLAN), 21)
    # Same frame twice: locked — shift ~0, well inside tolerance.
    s, resp = Q.text_lock_shift(card, card.copy(), region)
    assert s is not None and s <= 0.1, s
    # Text displaced by (6, 4) px: real motion — shift ~7.2 px,
    # far beyond the lock tolerance.
    moved = shifted(card, 6, 4)
    s2, _ = Q.text_lock_shift(card, moved, region)
    assert s2 is not None and abs(s2 - 7.21) < 1.0, s2
    assert s2 > Q.TEXT_LOCK_TOL_PX
    # No glyph pixels in region: unmeasurable -> None (recall
    # check, not the lock, owns text presence).
    blank = np.zeros((1920, 1080), dtype=bool)
    s3, _ = Q.text_lock_shift(card, card.copy(), blank)
    assert s3 is None


def test_identity_recall_discriminates():
    # Recall at identity: the locked frame scores ~1.0; the moved
    # frame loses glyph pixels beyond the dilation tolerance.
    card = synthetic_card()
    mask = Q.card_text_mask(card)
    ident = Q.identity_mask(mask, PLAN)

    def recall(frame):
        core = Q.glyph_core(frame)
        return float((ident & Q._dilate(core, 11)).sum()) / ident.sum()

    assert recall(card) >= 0.99
    moved = shifted(card, 30, 20)
    assert recall(moved) < Q.RECALL_MIN


def test_expected_signature_has_static_text():
    card = synthetic_card()
    mask = Q.card_text_mask(card)
    entry = {"index": 1, "role": "photo", "png": "x",
             "offset": 0.0, "duration": 3.4,
             "motion": {"kind": "pan_rl", "z0": 1.022, "z1": 1.022,
                        "fy": 0.45}}
    sig = Q.expected_signature(card, mask, entry, 1.4, PLAN)
    static_sig = Q.identity_signature(card, PLAN)
    # Every static-text signature pixel must be explained by the
    # expected signature (text explains itself at identity).
    assert (static_sig & ~sig).sum() == 0
    assert sig.sum() >= static_sig.sum()


def main():
    test_thresholds_unchanged()
    print("ok thresholds: pass bar / recall / lock tolerance")
    test_identity_mask()
    print("ok identity mask")
    test_lock_shift_static_and_moved()
    print("ok text lock shift: static ~0, moved ~7.2px, empty None")
    test_identity_recall_discriminates()
    print("ok identity recall discriminates locked vs moved text")
    test_expected_signature_has_static_text()
    print("ok expected signature carries static text")
    print("ALL TESTS PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
