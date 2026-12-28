#!/usr/bin/env python3
"""New-style carousel card attach helper for x-autopost.py.

Kiran's directive 2026-12-28: everyday X posts carry the SAME
full-bleed carousel cards as Instagram — carousel_builder.py's set
(verified photo full-bleed, white serif headline over a dark
gradient scrim, gold category kicker, "V." mark) — not the old
navy social_card set x_cards.py attached (photo on top, headline
in a navy block, "THE VIDESHI" pill). x_cards.py itself is
untouched: the social flush path still uses it.

Build sharing (one build per article, one location): builds live
in carousel_builder's canonical directory,
pipeline/.state/carousels/<slug>/ (manifest.json + cardN.jpg).
This helper REUSES an existing build found there — built by the
IG daily job, an earlier x-autopost run, or by hand — and only
builds when none exists, via carousel_builder.build(), which
fetches the canonical article record itself and applies the
builder's hard gates (published, not flag-quarantined, not on the
permanent skip-list, >=2 usable images with the cover >=1080px
wide, no upscaling). A build made here is found by the IG job at
the same path later (carousel_post.py reads that manifest), so
the two flows share builds instead of diverging.

All-or-nothing, exactly like x_cards.py: no slug, no extractable
images, a gate failure, a build failure, a missing card file, or
ANY upload failure returns [] and x-autopost's fallbacks (the
prebuilt-reel carousel check, then the single hero image, then
text-only) run exactly as before. A partial set never goes out
half-attached.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import carousel_builder  # noqa: E402

MAX_X_IMAGES = 4
STATE_DIR = carousel_builder.STATE_DIR


def existing_card_paths(slug, state_dir=STATE_DIR):
    """Card file paths from an existing build for slug, in set
    order — or None when there is no complete build on disk
    (no manifest, slug mismatch, no cards listed, or any listed
    card file missing). A partial build is NOT reused; the caller
    falls through to a fresh build, which overwrites the same
    directory and repairs it."""
    if not slug:
        return None
    base = os.path.join(state_dir, slug)
    manifest_path = os.path.join(base, "manifest.json")
    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
    except (OSError, ValueError):
        return None
    if manifest.get("slug") != slug:
        return None
    paths = [os.path.join(base, c["file"])
             for c in manifest.get("cards") or []]
    if not paths or any(not os.path.exists(p) for p in paths):
        return None
    return paths


def card_paths_for_article(article, build_fn=None, state_dir=STATE_DIR):
    """Resolve the article's new-style card files: reuse the
    shared build if one exists, else build it (gates apply).
    Returns the full card path list in set order, or [] when the
    article cannot produce a set — the caller then falls back."""
    slug = article.get("slug")
    if not slug:
        return []
    # Cheap pre-check on the dict x-autopost already holds: with
    # no extractable image URLs the builder cannot qualify the
    # article, so skip its Supabase fetch + image downloads.
    if not carousel_builder.extract_image_urls(article):
        return []
    paths = existing_card_paths(slug, state_dir=state_dir)
    if paths:
        return paths
    if build_fn is None:
        build_fn = carousel_builder.build
    try:
        manifest, outdir = build_fn(slug=slug)
    except Exception as e:
        # GateFailure (article does not qualify) and any build
        # error land here alike: no set, fallbacks run.
        print(f"    carousel build failed: {e}")
        return []
    paths = [os.path.join(outdir, c["file"])
             for c in manifest.get("cards") or []]
    if not paths or any(not os.path.exists(p) for p in paths):
        print("    carousel build produced missing card files; "
              "abandoning set")
        return []
    return paths


def card_set_media_ids(api_v1, article, compress_fn, upload_fn,
                       build_fn=None, limit=MAX_X_IMAGES,
                       state_dir=STATE_DIR):
    """Resolve (reuse or build) the article's carousel cards and
    upload up to `limit` of them, in set order. Returns the X
    media_ids ([] on any failure — see module docstring).

    compress_fn / upload_fn are x-autopost's own helpers
    (compress_for_upload / upload_image_file), injected so this
    stays unit-testable without touching X. build_fn defaults to
    carousel_builder.build."""
    paths = card_paths_for_article(article, build_fn=build_fn,
                                   state_dir=state_dir)
    files = paths[:limit]
    if not files:
        return []
    media_ids = []
    for path in files:
        up_path = None
        try:
            up_path = compress_fn(path)
            media_ids.append(upload_fn(api_v1, up_path))
        except Exception as e:
            print(f"    carousel card upload failed ({e}); "
                  f"abandoning set")
            return []
        finally:
            # compress_fn returns a fresh temp file on success and
            # the source path itself on failure — only ever delete
            # the temp copy, never the rendered card.
            if up_path and up_path != path:
                try:
                    os.unlink(up_path)
                except Exception:
                    pass
    return media_ids
