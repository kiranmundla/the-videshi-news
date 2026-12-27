#!/usr/bin/env python3
"""Diaspora Briefs rail builder — Muse Feed trial (Kiran, 2026-12-27).

TRIAL: the homepage Diaspora Briefs rail keeps its format/component,
but the cards now come from the Muse Feed instead of our own
articles. build_briefs.py (the own-articles builder) stays in the
repo untouched as the revert path.

Input: pipeline/.state/feed-units.json — a list of unit records
{unit_id, kicker, title, category, body_md, media_path, media_paths,
stats} synced from the Feed (feed.unit_list / feed.unit_get).
media_paths lists ALL of the unit's stored images in order (a
one-element list for hero units, null for widget/no-attachment
units); media_path remains the first frame. If the cache is
missing, this builder leaves the existing diaspora-briefs.json
untouched (prebuild-feeds.py also guards on the cache's existence).

Rules:
  - Category map (Feed -> site): Immigration->immigration,
    Entertainment->entertainment, Cricket->sports,
    Diaspora life->nri-world, Money->markets-finance,
    Travel->travel. Units in any other category (incl. 💡 Ideas)
    are skipped.
  - Dedup: a unit is dropped when its normalized title's token-set
    Jaccard similarity is >= 0.5 against any article headline we
    published in the last 7 days, or against an already-kept unit.
  - brief = first paragraph of body_md, markdown links replaced by
    their link text, other markdown stripped, trimmed to ~200 chars
    at a word boundary with "…" if cut.
  - url = the first markdown link URL in body_md. A unit with no
    link is skipped (the card must lead somewhere).
  - rows = the unit's stats, first 3, else [].
  - images: every path in media_paths (falling back to [media_path])
    is resolved against ~/, validated with PIL, converted and copied
    to public/data/briefs-media/<unit_id>-<n>.jpg (n from 1, order
    preserved). The card's image_urls lists all copied URLs in
    order; image_url stays equal to the first (older readers). A
    frame that fails validation is skipped, keeping the rest; if
    every frame fails the card is text-only — never reference an
    image that was not copied and validated.
  - image_dims: [width, height] per copied frame, aligned with
    image_urls, so the card renders each image at its natural
    aspect ratio (no cropping).
  - body_text: the unit's FULL body as plain-text paragraphs
    (markdown links become their text, heading/emphasis markers
    stripped, paragraph breaks preserved) for the expanded
    in-place view; brief stays the ~200-char collapsed teaser.
  - Feed order (newest first) is preserved; cap 10 cards.

Output: public/data/diaspora-briefs.json — the same schema as
build_briefs.py, with kind "feed" on every card.

Supabase access via curl only (urllib/requests fail through this
host's proxy).
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(PIPELINE_DIR)
HOME_DIR = os.path.expanduser("~")
CACHE_PATH = os.path.join(PIPELINE_DIR, ".state", "feed-units.json")
OUT_PATH = os.path.join(REPO_DIR, "public", "data", "diaspora-briefs.json")
MEDIA_DIR = os.path.join(REPO_DIR, "public", "data", "briefs-media")

CATEGORY_MAP = {
    "Immigration": "immigration",
    "Entertainment": "entertainment",
    "Cricket": "sports",
    "Diaspora life": "nri-world",
    "Money": "markets-finance",
    "Travel": "travel",
}
TOTAL_CAP = 10
DEDUP_THRESHOLD = 0.5
HEADLINE_WINDOW_DAYS = 7
BRIEF_LIMIT = 200
MAX_ROWS = 3

LINK_RE = re.compile(r"(?<!\!)\[([^\]]+)\]\((https?://[^)\s]+)\)")
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


# ── Pure helpers ────────────────────────────────────────────────────────────

def map_category(feed_category):
    """Feed category -> site category, or None (unit is skipped)."""
    return CATEGORY_MAP.get((feed_category or "").strip())


def normalize_tokens(text):
    """Lowercase alphanumeric token set of a title/headline."""
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def extract_url(body_md):
    """URL of the first markdown link in the body, or None."""
    m = LINK_RE.search(body_md or "")
    return m.group(2) if m else None


def trim_text(text, limit=BRIEF_LIMIT):
    """Trim to `limit` chars at a word boundary, with an ellipsis."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return cut + "…"


def first_paragraph(body_md):
    """First non-empty paragraph block of the body (comments removed)."""
    text = COMMENT_RE.sub("", body_md or "")
    for block in re.split(r"\n\s*\n", text):
        if block.strip():
            return block
    return ""


def strip_markdown(text):
    """Links -> their text; images -> their alt; tags and markdown
    punctuation removed; whitespace collapsed."""
    text = IMAGE_RE.sub(r"\1", text)
    text = LINK_RE.sub(r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`#>]", "", text)
    return " ".join(text.split())


def extract_brief(body_md, limit=BRIEF_LIMIT):
    return trim_text(strip_markdown(first_paragraph(body_md)), limit)


def _plain_block(block):
    """One markdown block -> plain text: heading/quote markers
    dropped line-wise, links become their text, images their alt,
    tags and emphasis markers removed, whitespace collapsed."""
    lines = []
    for line in block.splitlines():
        line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
        line = re.sub(r"^\s{0,3}>\s?", "", line)
        lines.append(line)
    text = " ".join(lines)
    text = IMAGE_RE.sub(r"\1", text)
    text = LINK_RE.sub(r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\*\*|__", "", text)
    text = re.sub(r"[*_`]", "", text)
    return " ".join(text.split())


def extract_body_text(body_md):
    """The FULL body as a list of plain-text paragraphs (comments
    removed, paragraph breaks preserved) for the expanded view."""
    text = COMMENT_RE.sub("", body_md or "")
    paras = []
    for block in re.split(r"\n\s*\n", text):
        para = _plain_block(block)
        if para:
            paras.append(para)
    return paras


def extract_rows(stats):
    """stats ([label, value] pairs, or {label, value} dicts) -> the
    first MAX_ROWS as [label, value] string pairs; else []."""
    rows = []
    for item in stats or []:
        if isinstance(item, dict):
            label, value = item.get("label"), item.get("value")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            label, value = item[0], item[1]
        else:
            continue
        if label is not None and value is not None:
            rows.append([str(label), str(value)])
        if len(rows) >= MAX_ROWS:
            break
    return rows


# ── Image handling ──────────────────────────────────────────────────────────

def resolve_media_path(media_path):
    """media_path may be absolute or relative to ~/ (the Feed stores
    paths like workspace/feed/media/...). Returns an existing file
    path or None."""
    if not media_path:
        return None
    p = str(media_path)
    if not os.path.isabs(p):
        p = os.path.join(HOME_DIR, p)
    return p if os.path.isfile(p) else None


def copy_image_dims(media_path, unit_id, frame=1):
    """Validate one of the unit's images with PIL and copy it
    (normalized to JPEG) into
    public/data/briefs-media/<unit_id>-<frame>.jpg. Returns
    (site-relative URL, [width, height]) of the copied frame, or
    None — a card never references an image that was not copied
    and validated."""
    src = resolve_media_path(media_path)
    if not src:
        return None
    try:
        from PIL import Image
        with Image.open(src) as im:
            im.verify()
        with Image.open(src) as im:
            rgb = im.convert("RGB")
            dims = [rgb.width, rgb.height]
            os.makedirs(MEDIA_DIR, exist_ok=True)
            rgb.save(os.path.join(MEDIA_DIR, f"{unit_id}-{frame}.jpg"),
                     "JPEG", quality=85)
    except Exception:  # noqa: BLE001 — a failed frame is skipped
        return None
    return f"/data/briefs-media/{unit_id}-{frame}.jpg", dims


def copy_image(media_path, unit_id, frame=1):
    """copy_image_dims, URL only (see its docstring)."""
    got = copy_image_dims(media_path, unit_id, frame)
    return got[0] if got else None


def unit_media_paths(unit):
    """All stored image paths for a unit, in display order:
    media_paths when present, else [media_path], else []."""
    paths = unit.get("media_paths")
    if isinstance(paths, list) and paths:
        return [p for p in paths if p]
    first = unit.get("media_path")
    return [first] if first else []


def copy_images(unit):
    """Copy every frame of a unit; returns the copied URLs in order.
    Frames that fail validation are skipped; [] means text-only."""
    uid = unit.get("unit_id", "")
    urls = []
    for n, path in enumerate(unit_media_paths(unit), start=1):
        url = copy_image(path, uid, frame=n)
        if url:
            urls.append(url)
    return urls


def copy_images_full(unit):
    """Copy every frame of a unit; returns
    {"urls": [...], "dims": [[width, height], ...]} with dims
    aligned to urls by index. Frames that fail validation are
    skipped from both lists; empty lists mean text-only."""
    uid = unit.get("unit_id", "")
    urls, dims = [], []
    for n, path in enumerate(unit_media_paths(unit), start=1):
        got = copy_image_dims(path, uid, frame=n)
        if got:
            urls.append(got[0])
            dims.append(got[1])
    return {"urls": urls, "dims": dims}


# ── Conversion ──────────────────────────────────────────────────────────────

def convert_units(units, headlines, image_resolver=None):
    """Feed units + our recent headlines -> (cards, dropped).

    dropped entries: {"unit_id", "title", "reason", "matched"} with
    reason in {"category", "no-link", "article", "duplicate"}; for
    "article"/"duplicate", "matched" names what it collided with.
    image_resolver(unit) -> the card's image URLs in order, either
    as a plain list or as {"urls": [...], "dims": [[w, h], ...]}
    (defaults to no images, so tests stay offline; main() passes
    copy_images_full). The card's image_url is the first URL, or
    None when the list is empty (backward compatibility with
    single-image readers); image_dims mirrors the resolver's dims
    ([] when it returned a plain list)."""
    headline_tokens = [(h, normalize_tokens(h)) for h in headlines]
    kept_tokens = []
    cards = []
    dropped = []
    for unit in units:
        uid = unit.get("unit_id", "")
        title = unit.get("title", "")
        category = map_category(unit.get("category"))
        if category is None:
            dropped.append({"unit_id": uid, "title": title,
                            "reason": "category", "matched": None})
            continue
        url = extract_url(unit.get("body_md"))
        if not url:
            dropped.append({"unit_id": uid, "title": title,
                            "reason": "no-link", "matched": None})
            continue
        tokens = normalize_tokens(title)
        hit = None
        for headline, htoks in headline_tokens:
            if jaccard(tokens, htoks) >= DEDUP_THRESHOLD:
                hit = ("article", headline)
                break
        if hit is None:
            for kept_title, ktoks in kept_tokens:
                if jaccard(tokens, ktoks) >= DEDUP_THRESHOLD:
                    hit = ("duplicate", kept_title)
                    break
        if hit is not None:
            dropped.append({"unit_id": uid, "title": title,
                            "reason": hit[0], "matched": hit[1]})
            continue
        resolved = image_resolver(unit) if image_resolver else []
        if isinstance(resolved, dict):
            image_urls = list(resolved.get("urls") or [])
            image_dims = [list(d) for d in (resolved.get("dims") or [])]
        else:
            image_urls = list(resolved or [])
            image_dims = []
        cards.append({
            "kind": "feed",
            "kicker": unit.get("kicker", ""),
            "title": title,
            "brief": extract_brief(unit.get("body_md")),
            "body_text": extract_body_text(unit.get("body_md")),
            "rows": extract_rows(unit.get("stats")),
            "url": url,
            "days_left": None,
            "category": category,
            "image_url": image_urls[0] if image_urls else None,
            "image_urls": image_urls,
            "image_dims": image_dims,
        })
        kept_tokens.append((title, tokens))
        if len(cards) >= TOTAL_CAP:
            break
    return cards, dropped


# ── Supabase fetch (curl only) ──────────────────────────────────────────────

def _sb_env():
    sys.path.insert(0, PIPELINE_DIR)
    import deadline_watch
    return deadline_watch._sb_env()


def fetch_recent_headlines(days=HEADLINE_WINDOW_DAYS, now=None):
    """Headlines of articles published in the last `days` days."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).isoformat()
    sb, key = _sb_env()
    cmd = (["curl", "-sS", "--fail", "-G",
            f"{sb}/rest/v1/p2_articles",
            "--data-urlencode", "select=headline",
            "--data-urlencode", "status=eq.published",
            "--data-urlencode", f"published_at=gte.{cutoff}",
            "--data-urlencode", "order=published_at.desc",
            "--data-urlencode", "limit=1000",
            "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return [row["headline"] for row in json.loads(r.stdout)
            if row.get("headline")]


# ── Main ────────────────────────────────────────────────────────────────────

def load_cache(path=CACHE_PATH):
    with open(path) as fh:
        units = json.load(fh)
    return units if isinstance(units, list) else []


def main(argv=None):
    if not os.path.exists(CACHE_PATH):
        print(f"  ⚠ feed cache missing ({CACHE_PATH}) — "
              "diaspora-briefs.json left untouched")
        return 0
    units = load_cache()
    headlines = fetch_recent_headlines()

    cards, dropped = convert_units(units, headlines,
                                   image_resolver=copy_images_full)
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "briefs": cards}
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, OUT_PATH)
    for c in cards:
        n_img = len(c.get("image_urls") or [])
        img_note = f" [{n_img} img]" if n_img else ""
        print(f"  🗞 {c['kicker']}: {c['title'][:80]}{img_note}")
    for d in dropped:
        extra = f" (matched: {d['matched']})" if d["matched"] else ""
        print(f"  ⤵ dropped [{d['reason']}] {d['title'][:80]}{extra}")
    print(f"Diaspora Briefs (feed): {len(cards)} card(s), "
          f"{len(dropped)} dropped -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
