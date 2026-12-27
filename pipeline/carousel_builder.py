#!/usr/bin/env python3
"""
Instagram carousel builder for The Videshi (trial approved by Kiran
2026-12-26: "let's do this and try for sometime").

Builds a 4–6 card 1080x1350 Instagram carousel for one published
article, in the Firstpost shape Kiran picked: near-black #05080E
field, "V." brand mark top-left (white Noto Serif Bold, gold dot),
gold letterspaced serif kicker, white Noto Serif text, full-bleed
photo cards with a bottom gradient scrim, landscape heroes full-width
on the black field with the headline below, text-led cards for facts
without a photo, and a branded end card.

Reference implementation (the hand-built sample Kiran approved, now
live at https://www.instagram.com/p/DhbfH7dDNET/):
~/workspace/carousel-sample/build_cards.py

Text comes ONLY from the article's headline, subheadline and key
takeaways — the builder never invents copy.

QUALIFICATION GATES (hard — a failure exits 3 with the reason named;
a carousel is never forced):
  * article status must be "published"
  * slug must NOT be in the flag quarantine (flag_quarantine.py)
  * >= 2 usable images, in article order (hero first, then body
    inline <img> in document order, then gallery_images)
  * the cover image (first in order) must be >= 1080px wide
  * every other photo-card image must be >= 1080px wide — smaller
    images are SKIPPED, never upscaled (no upscaling anywhere in
    this module; layouts adapt instead: an image that cannot fill
    1080x1350 natively sits full-width on the black field)
  * >= 2 key takeaways (enough article text for a 4-card plan)
  * the card plan must come to 4–6 cards

Output: pipeline/.state/carousels/<slug>/{card1..N.jpg, manifest.json}

CLI:
  python3 -u carousel_builder.py <slug>
  python3 -u carousel_builder.py --article-id <uuid>
Exit codes: 0 built, 3 gate failure (reason printed), 2 usage/error.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from html import unescape

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(PIPELINE_DIR, ".state", "carousels")
ENV_FILE = os.path.expanduser("~/workspace/.env.supabase")

W, H = 1080, 1350
MIN_IMAGE_W = 1080          # hard floor for any photo card / cover
FULL_BLEED_MIN_H = 1350     # native height needed to fill a card
GOLD = (212, 168, 67)
WHITE = (255, 255, 255)
BLACK = (5, 8, 14)
SERIF_B = "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf"
SERIF_R = "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf"
SITE_ARTICLE = "https://www.thevideshi.com/articles/{slug}"

sys.path.insert(0, PIPELINE_DIR)


class GateFailure(Exception):
    """Article does not qualify for a carousel; reason is named."""


# ── article text extraction (pure) ──────────────────────────────────

_IMG_SRC_RE = re.compile(r"""<img[^>]+?src\s*=\s*["']([^"']+)["']""", re.I)
_LI_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(text):
    text = _TAG_RE.sub("", text or "")
    return re.sub(r"\s+", " ", unescape(text)).strip()


def extract_image_urls(article):
    """Verified-image candidates in article order: hero (image_url)
    first, then body inline <img> in document order, then
    gallery_images. Deduped, order preserved; data: URIs and empty
    values dropped."""
    urls, seen = [], set()

    def add(u):
        if not u or not isinstance(u, str):
            return
        u = u.strip()
        if not u or u.startswith("data:") or u in seen:
            return
        seen.add(u)
        urls.append(u)

    add(article.get("image_url"))
    for m in _IMG_SRC_RE.finditer(article.get("body") or ""):
        add(m.group(1))
    gallery = article.get("gallery_images")
    if isinstance(gallery, list):
        for item in gallery:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(item.get("url") or item.get("src"))
    return urls


def extract_takeaways(article):
    """Key takeaways as clean strings: the key_takeaways column
    first; fall back to the body's key-takeaways <li> items."""
    raw = article.get("key_takeaways")
    out = []
    if isinstance(raw, list):
        out = [_clean_text(str(t)) for t in raw]
    if not any(out):
        body = article.get("body") or ""
        m = re.search(r"key-takeaways(.*?)</ul>", body, re.I | re.S)
        if m:
            out = [_clean_text(li) for li in _LI_RE.findall(m.group(1))]
    return [t for t in out if t]


# ── gates + card plan (pure) ────────────────────────────────────────

def evaluate(article, flagged, image_sizes, skip_slugs=frozenset()):
    """Apply the qualification gates.

    image_sizes: {url: (width, height) or None} for every URL from
    extract_image_urls (None = download/probe failed).
    Returns the list of usable image dicts [{url, width, height}]
    in article order. Raises GateFailure with the reason named."""
    slug = article.get("slug") or "?"
    if article.get("status") != "published":
        raise GateFailure(
            f"{slug}: status is {article.get('status')!r}, not 'published'")
    if slug in flagged:
        raise GateFailure(f"{slug}: in flag quarantine (review score <5)")
    if slug in skip_slugs:
        raise GateFailure(f"{slug}: on permanent social skip-list")

    urls = extract_image_urls(article)
    if not urls:
        raise GateFailure(f"{slug}: no images in article")
    cover_url = urls[0]
    cover_size = image_sizes.get(cover_url)
    if not cover_size:
        raise GateFailure(f"{slug}: cover image could not be downloaded/verified: {cover_url}")
    if cover_size[0] < MIN_IMAGE_W:
        raise GateFailure(
            f"{slug}: cover image too small ({cover_size[0]}px wide "
            f"< {MIN_IMAGE_W}px minimum): {cover_url}")

    usable = [{"url": cover_url, "width": cover_size[0],
               "height": cover_size[1]}]
    skipped = []
    for url in urls[1:]:
        size = image_sizes.get(url)
        if size and size[0] >= MIN_IMAGE_W:
            usable.append({"url": url, "width": size[0], "height": size[1]})
        else:
            skipped.append(url)
    if len(usable) < 2:
        raise GateFailure(
            f"{slug}: only {len(usable)} usable image(s) >= {MIN_IMAGE_W}px "
            f"wide (need >= 2); skipped {len(skipped)} smaller/unreadable")
    if len(extract_takeaways(article)) < 2:
        raise GateFailure(f"{slug}: fewer than 2 key takeaways — not enough article text for a carousel")
    return usable


def plan_cards(article, usable):
    """Plan 4–6 cards. Text only from headline / subheadline /
    key takeaways. Card dicts:
      cover: {type, image, kicker, headline, deck}
      photo: {type, image, text}
      text:  {type, kicker, text}
      end:   {type, text or None}
    Raises GateFailure if the plan cannot reach 4 cards."""
    slug = article.get("slug") or "?"
    takeaways = extract_takeaways(article)
    category = (article.get("category") or "").upper()
    deck = _clean_text(article.get("subheadline") or "")
    used = 0  # takeaways consumed
    if not deck:
        deck = takeaways[0]
        used = 1

    cards = [{"type": "cover", "image": usable[0], "kicker": category,
              "headline": _clean_text(article.get("headline") or ""),
              "deck": deck}]
    for img in usable[1:]:
        if used < len(takeaways):
            cards.append({"type": "photo", "image": img,
                          "text": takeaways[used]})
            used += 1
        else:
            cards.append({"type": "photo", "image": img, "text": ""})
    text_cards = 0
    while used < len(takeaways) and text_cards < 3:
        cards.append({"type": "text", "kicker": category,
                      "text": takeaways[used]})
        used += 1
        text_cards += 1
    end_text = None
    if used < len(takeaways):
        end_text = takeaways[used]
        used += 1
    cards.append({"type": "end", "text": end_text})

    if len(cards) < 4:
        raise GateFailure(
            f"{slug}: card plan has only {len(cards)} cards (minimum 4) — "
            f"not enough images/takeaways")
    # Cap at 6: trim text-led cards first, then trailing photo cards.
    while len(cards) > 6:
        idx = next((i for i in range(len(cards) - 2, 0, -1)
                    if cards[i]["type"] == "text"), None)
        if idx is None:
            idx = next((i for i in range(len(cards) - 2, 0, -1)
                        if cards[i]["type"] == "photo"), None)
        if idx is None:
            break
        cards.pop(idx)
    return cards


# ── rendering (ported from the approved reference) ──────────────────

from PIL import Image, ImageDraw, ImageFont  # noqa: E402


def _font(path, size):
    return ImageFont.truetype(path, size)


def _spaced(s):
    return " ".join(list(s.replace(" ", "  ")))


def _wrap(draw, text, fnt, maxw):
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=fnt) <= maxw:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _fit_lines(draw, text, font_path, sizes, maxw, maxh, lh):
    """Wrap text at the largest size whose block fits maxh.
    Returns (font, lines, fits) — fits is False when even the
    smallest size overflows maxh (caller decides: drop or draw)."""
    f = lines = None
    for size in sizes:
        f = _font(font_path, size)
        lines = _wrap(draw, text, f, maxw)
        if len(lines) * int(size * lh) <= maxh:
            return f, lines, True
    return f, lines, False


def _draw_lines(draw, lines, fnt, size, y, lh, x=70, fill=WHITE):
    for ln in lines:
        draw.text((x, y), ln, font=fnt, fill=fill)
        y += int(size * lh)
    return y


def gradient_scrim(img, top_frac=0.28, max_alpha=248):
    """Black gradient rising from the bottom (strengthened version
    from the approved sample)."""
    ov = Image.new("L", (1, H))
    for y in range(H):
        if y < H * top_frac:
            a = 0
        else:
            a = int(max_alpha * ((y - H * top_frac) / (H * (1 - top_frac))) ** 1.15)
        ov.putpixel((0, y), a)
    ov = ov.resize((W, H))
    black = Image.new("RGB", (W, H), (0, 0, 0))
    return Image.composite(black, img, ov)


def cover_crop(img, tw, th):
    """Crop to fill tw x th, centered on the upper third. Only ever
    called when the source is at least tw x th natively (no upscale)."""
    iw, ih = img.size
    scale = max(tw / iw, th / ih)
    nw, nh = int(iw * scale + 0.5), int(ih * scale + 0.5)
    img = img.resize((nw, nh), Image.LANCZOS)
    x = (nw - tw) // 2
    y = max(0, (nh - th) // 3)
    return img.crop((x, y, x + tw, y + th))


def can_full_bleed(img):
    """True when the image fills 1080x1350 with no upscaling."""
    return img.width >= W and img.height >= FULL_BLEED_MIN_H


def brand_mark(draw):
    f = _font(SERIF_B, 92)
    draw.text((64, 48), "V", font=f, fill=WHITE)
    w = draw.textlength("V", font=f)
    draw.text((64 + w + 4, 48), ".", font=f, fill=GOLD)


def draw_kicker(draw, text, y):
    if text:
        draw.text((70, y), _spaced(text), font=_font(SERIF_B, 40), fill=GOLD)


def bottom_rule(draw):
    draw.line([(70, H - 88), (W - 70, H - 88)], fill=GOLD, width=3)


def _field_photo(card, img):
    """Landscape/short image: full width at native aspect (downscale
    only), pasted at top, bottom edge blended into the black field.
    Returns the y where the photo visually ends."""
    photo = img.resize((W, int(img.height * W / img.width)), Image.LANCZOS)
    card.paste(photo, (0, 0))
    blend_h = min(260, photo.height)
    blend = Image.new("L", (1, blend_h))
    for y in range(blend_h):
        blend.putpixel((0, y), int(255 * (y / (blend_h - 1)) ** 1.3))
    blend = blend.resize((W, blend_h))
    card.paste(Image.new("RGB", (W, blend_h), BLACK),
               (0, photo.height - blend_h + 60), blend)
    return photo.height


def render_cover(card_spec, img):
    if can_full_bleed(img):
        card = gradient_scrim(cover_crop(img, W, H))
        d = ImageDraw.Draw(card)
        brand_mark(d)
        y = 800
        draw_kicker(d, card_spec["kicker"], y)
        f, lines, _ = _fit_lines(d, card_spec["headline"], SERIF_B,
                                 [76, 68, 60, 54], W - 140, 300, 1.25)
        y = _draw_lines(d, lines, f, f.size, y + 62, 1.25)
        if card_spec["deck"]:
            f2, lines2, fits = _fit_lines(
                d, card_spec["deck"], SERIF_R, [44, 40, 36],
                W - 140, H - 125 - (y + 24), 1.42)
            if fits:  # a deck that cannot fit is dropped, never spilled
                _draw_lines(d, lines2, f2, f2.size, y + 24, 1.42)
        bottom_rule(d)
        return card
    card = Image.new("RGB", (W, H), BLACK)
    photo_bottom = _field_photo(card, img)
    d = ImageDraw.Draw(card)
    brand_mark(d)
    y = max(800, photo_bottom + 130)
    draw_kicker(d, card_spec["kicker"], y)
    f, lines, _ = _fit_lines(d, card_spec["headline"], SERIF_B,
                             [76, 68, 60, 54, 48], W - 140, 320, 1.25)
    y = _draw_lines(d, lines, f, f.size, y + 62, 1.25)
    if card_spec["deck"]:
        f2, lines2, fits = _fit_lines(
            d, card_spec["deck"], SERIF_R, [44, 40, 36],
            W - 140, H - 125 - (y + 26), 1.42)
        if fits:  # a deck that cannot fit is dropped, never spilled
            _draw_lines(d, lines2, f2, f2.size, y + 26, 1.42)
    bottom_rule(d)
    d.text((70, H - 66), "Swipe  >", font=_font(SERIF_R, 34), fill=GOLD)
    return card


def render_photo(card_spec, img):
    text = card_spec.get("text") or ""
    if can_full_bleed(img):
        card = gradient_scrim(cover_crop(img, W, H))
        d = ImageDraw.Draw(card)
        brand_mark(d)
        if text:
            f, lines, _ = _fit_lines(d, text, SERIF_R, [47, 44, 40, 36],
                                     W - 140, 420, 1.42)
            block_h = len(lines) * int(f.size * 1.42)
            _draw_lines(d, lines, f, f.size, H - 130 - block_h, 1.42)
        bottom_rule(d)
        return card
    card = Image.new("RGB", (W, H), BLACK)
    photo_bottom = _field_photo(card, img)
    d = ImageDraw.Draw(card)
    brand_mark(d)
    if text:
        f, lines, _ = _fit_lines(d, text, SERIF_R, [47, 44, 40, 36],
                                 W - 140, H - 140 - (photo_bottom + 60), 1.42)
        _draw_lines(d, lines, f, f.size, photo_bottom + 60, 1.42)
    bottom_rule(d)
    return card


def render_text(card_spec):
    card = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(card)
    brand_mark(d)
    draw_kicker(d, card_spec.get("kicker") or "", 300)
    f, lines, _ = _fit_lines(d, card_spec["text"], SERIF_R,
                             [54, 50, 46, 42], W - 140, 700, 1.42)
    _draw_lines(d, lines, f, f.size, 380, 1.42)
    bottom_rule(d)
    return card


def render_end(card_spec):
    card = Image.new("RGB", (W, H), BLACK)
    d = ImageDraw.Draw(card)
    brand_mark(d)
    if card_spec.get("text"):
        f, lines, _ = _fit_lines(d, card_spec["text"], SERIF_R,
                                 [50, 46, 42], W - 140, 560, 1.42)
        _draw_lines(d, lines, f, f.size, 380, 1.42)
    else:
        f = _font(SERIF_B, 84)
        t = "THE VIDESHI"
        tw = d.textlength(t, font=f)
        d.text(((W - tw) / 2, 560), t, font=f, fill=WHITE)
    bottom_rule(d)
    d.text((70, H - 66), "THE VIDESHI  ·  Full story at thevideshi.com",
           font=_font(SERIF_B, 36), fill=GOLD)
    return card


def render_cards(article, plan, local_images, outdir):
    """local_images: {url: local path}. Writes card JPGs, returns the
    manifest card list."""
    os.makedirs(outdir, exist_ok=True)
    out = []
    for i, spec in enumerate(plan, start=1):
        path = os.path.join(outdir, f"card{i}.jpg")
        if spec["type"] in ("cover", "photo"):
            img = Image.open(local_images[spec["image"]["url"]]).convert("RGB")
            card = (render_cover(spec, img) if spec["type"] == "cover"
                    else render_photo(spec, img))
        elif spec["type"] == "text":
            card = render_text(spec)
        else:
            card = render_end(spec)
        card.save(path, quality=92)
        entry = {"file": os.path.basename(path), "type": spec["type"]}
        if spec["type"] in ("cover", "photo"):
            entry["image_url"] = spec["image"]["url"]
            entry["image_width"] = spec["image"]["width"]
            entry["image_height"] = spec["image"]["height"]
        if spec.get("headline"):
            entry["headline"] = spec["headline"]
        if spec.get("text"):
            entry["text"] = spec["text"]
        if spec.get("deck"):
            entry["deck"] = spec["deck"]
        out.append(entry)
    return out


# ── IO: Supabase fetch + image download (curl only) ─────────────────

def _sb_env():
    env = dict(os.environ)
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", "")


def fetch_article(slug=None, article_id=None):
    sb, key = _sb_env()
    if not sb or not key:
        raise GateFailure("Supabase env not available (~/workspace/.env.supabase)")
    filt = f"slug=eq.{slug}" if slug else f"id=eq.{article_id}"
    cmd = ["curl", "-sS", "--fail", "-G", f"{sb}/rest/v1/p2_articles",
           "--data-urlencode",
           "select=id,slug,headline,subheadline,body,category,status,"
           "published_at,image_url,gallery_images,key_takeaways,tags,"
           "image_entities",
           "--data-urlencode", filt,
           "--data-urlencode", "limit=1",
           "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise GateFailure(f"Supabase fetch failed: {r.stderr.strip()[:200]}")
    rows = json.loads(r.stdout)
    if not rows:
        raise GateFailure(f"article not found: {slug or article_id}")
    return rows[0]


def download_images(urls, outdir):
    """Download each URL via curl and probe with PIL.
    Returns ({url: (w, h) or None}, {url: local_path})."""
    src_dir = os.path.join(outdir, "src")
    os.makedirs(src_dir, exist_ok=True)
    sizes, local = {}, {}
    for i, url in enumerate(urls):
        path = os.path.join(src_dir, f"img{i}")
        r = subprocess.run(
            ["curl", "-sS", "--fail", "-L", "--max-time", "45",
             "-A", "TheVideshi/1.0", "-o", path, url],
            capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not os.path.exists(path):
            sizes[url] = None
            continue
        try:
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                sizes[url] = im.size
            local[url] = path
        except Exception:
            sizes[url] = None
    return sizes, local


# ── build ────────────────────────────────────────────────────────────

def build(slug=None, article_id=None, outdir=None):
    article = fetch_article(slug=slug, article_id=article_id)
    slug = article["slug"]
    import flag_quarantine
    flagged = flag_quarantine.flagged_slugs()
    try:
        with open(os.path.join(PIPELINE_DIR, ".state", "social-skip-list.json")) as f:
            _skip = json.load(f)
        skip_slugs = set(_skip if isinstance(_skip, list)
                         else _skip.get("slugs", []))
    except (OSError, ValueError):
        skip_slugs = set()

    outdir = outdir or os.path.join(STATE_DIR, slug)
    os.makedirs(outdir, exist_ok=True)
    urls = extract_image_urls(article)
    sizes, local = download_images(urls, outdir)
    usable = evaluate(article, flagged, sizes, skip_slugs=skip_slugs)
    plan = plan_cards(article, usable)
    cards = render_cards(article, plan, local, outdir)

    manifest = {
        "slug": slug,
        "article_id": article.get("id"),
        "headline": article.get("headline"),
        "subheadline": _clean_text(article.get("subheadline") or ""),
        "category": article.get("category"),
        "published_at": article.get("published_at"),
        "article_url": SITE_ARTICLE.format(slug=slug),
        "key_takeaways": extract_takeaways(article),
        "tags": article.get("tags") or [],
        "image_entities": article.get("image_entities") or [],
        "images": [{"url": u["url"], "width": u["width"],
                    "height": u["height"]} for u in usable],
        "cards": cards,
        "built_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(os.path.join(outdir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    return manifest, outdir


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("slug", nargs="?", help="article slug")
    ap.add_argument("--article-id", help="article UUID (instead of slug)")
    ap.add_argument("--outdir", help="output dir (default .state/carousels/<slug>)")
    args = ap.parse_args(argv)
    if not args.slug and not args.article_id:
        ap.print_usage(sys.stderr)
        return 2
    try:
        manifest, outdir = build(slug=args.slug, article_id=args.article_id,
                                 outdir=args.outdir)
    except GateFailure as e:
        print(f"CAROUSEL GATE FAIL: {e}")
        return 3
    print(f"CAROUSEL BUILT: {manifest['slug']} — {len(manifest['cards'])} cards "
          f"({', '.join(c['type'] for c in manifest['cards'])})")
    print(f"  manifest: {os.path.join(outdir, 'manifest.json')}")
    for c in manifest["cards"]:
        print(f"  {c['file']} [{c['type']}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
