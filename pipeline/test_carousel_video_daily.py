#!/usr/bin/env python3
"""
Unit tests for carousel_video_daily's selector: ranking order,
the one-video-per-article guard, gate rejection, music rotation.
Offline — image downloads and the quarantine are stubbed.

Run: python3 -u test_carousel_video_daily.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import carousel_video_daily as daily
import carousel_builder as cb


def cand(slug, category, n_cards, sizes, published="2026-12-29T10:00:00Z"):
    return {"slug": slug, "category": category,
            "published_at": published, "n_cards": n_cards,
            "images": [{"width": w, "height": h} for w, h in sizes]}


def test_upscale_math():
    assert daily.upscale_of(3840, 2560) == 0.75
    assert daily.upscale_of(1920, 1280) == 1.5
    assert daily.upscale_of(1080, 1920) == 1.0
    assert daily.upscale_of(1080, 1080) == 1.779


def test_ranking_visual_strength_wins():
    strong = cand("strong", "sports", 6,
                  [(3840, 2560), (2048, 1536), (1920, 1280)])
    weak = cand("weak", "immigration", 4,
                [(1200, 800), (1100, 900)])
    ranked = daily.rank_candidates([weak, strong])
    assert ranked[0]["slug"] == "strong", ranked[0]["slug"]
    assert ranked[0]["score"]["total"] > ranked[1]["score"]["total"]
    # native-res sports 6-card: photo 1.0 (cover 0.75x, others <=1.25x
    # except 1920x1280 = 1.5x -> q=0.833; weighted (2*1+0.94+0.83)/4)
    assert ranked[0]["score"]["photo"] > 0.9
    assert ranked[0]["score"]["fit"] == 1.0
    assert ranked[1]["score"]["fit"] == 0.30


def test_ranking_tiebreak_recency():
    a = cand("older", "news", 5, [(2000, 1500), (2000, 1500)],
             published="2026-12-29T08:00:00Z")
    b = cand("newer", "news", 5, [(2000, 1500), (2000, 1500)],
             published="2026-12-29T12:00:00Z")
    ranked = daily.rank_candidates([a, b])
    assert ranked[0]["slug"] == "newer"


def _article(slug, n_images=3, category="sports"):
    imgs = "".join(
        f'<p>x</p><img src="https://img.example/{slug}-{i}.jpg">'
        for i in range(n_images))
    return {"id": f"id-{slug}", "slug": slug, "headline": f"H {slug}",
            "subheadline": "sub", "body": imgs, "category": category,
            "status": "published", "published_at": "2026-12-29T10:00:00Z",
            "image_url": f"https://img.example/{slug}-hero.jpg",
            "gallery_images": [],
            "key_takeaways": ["t1", "t2", "t3"], "tags": [],
            "image_entities": []}


def test_select_guards(monkey):
    pool = [_article("fresh-one"), _article("already-done"),
            _article("flagged-one"), _article("thin-one", n_images=0)]
    state = {"videos": {"already-done": {"status": "published"}}}

    def fake_download(urls, outdir):
        sizes = {}
        for u in urls:
            sizes[u] = (2000, 1500)
        return sizes, {u: "/dev/null" for u in urls}

    monkey(cb, "download_images", fake_download)
    monkey(daily.flag_quarantine, "flagged_slugs",
           lambda: {"flagged-one"})
    ranked, rejected = daily.select(pool, state, 30)
    slugs = [c["slug"] for c in ranked]
    assert slugs == ["fresh-one"], slugs
    reasons = {r["slug"]: r["reason"] for r in rejected}
    assert "already has a carousel video" in reasons["already-done"]
    assert "flag quarantine" in reasons["flagged-one"]
    assert "usable image" in reasons["thin-one"]


def test_music_rotation():
    state = {"videos": {}}
    t1 = daily.next_track(state)
    assert t1["file"] == daily.TRACKS[0]["file"]
    state["videos"]["a"] = {"status": "published",
                            "music_track": t1["file"]}
    t2 = daily.next_track(state)
    assert t2["file"] != t1["file"]
    assert t2["file"] == daily.TRACKS[1]["file"]
    # gate-failed entries don't consume the rotation
    state["videos"]["b"] = {"status": "gate_failed",
                            "music_track": daily.TRACKS[3]["file"]}
    assert daily.next_track(state)["file"] == t2["file"]


def test_fb_caption_shape():
    art = _article("some-story")
    art["headline"] = "A Headline"
    art["subheadline"] = "A summary sentence."
    art["tags"] = ["Dal Lake", "Jammu and Kashmir weather"]
    text = daily.fb_caption(art)
    assert "https://www.thevideshi.com/articles/some-story" in text
    assert "#DalLake" in text and "#TheVideshi" in text
    assert len(text) <= 1024


class _Monkey:
    def __init__(self):
        self._undo = []

    def __call__(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def restore(self):
        for obj, name, old in reversed(self._undo):
            setattr(obj, name, old)


def main():
    test_upscale_math()
    print("ok upscale math")
    test_ranking_visual_strength_wins()
    print("ok ranking: visual strength wins")
    test_ranking_tiebreak_recency()
    print("ok ranking: recency tiebreak")
    monkey = _Monkey()
    try:
        test_select_guards(monkey)
    finally:
        monkey.restore()
    print("ok select: one-per-article guard + gates")
    test_music_rotation()
    print("ok music rotation")
    test_fb_caption_shape()
    print("ok fb caption")
    print("ALL TESTS PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
