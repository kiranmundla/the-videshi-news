#!/usr/bin/env python3
"""
carousel_video_render.py — production renderer for The Videshi
carousel videos (format approved by Kiran 2026-12-29; daily flow
at 2–3 stories/day set 2026-12-29 21:31 EST).

Renders ONE article's carousel as a native 1080x1920 vertical
video: cards re-rendered at 9:16 from the article's ORIGINAL
verified photos in the carousel_builder design system (Noto
Serif, gold #D4A843, navy-black #05080E, gradient scrim, "V."
mark, gold rule, branded end card), per-card Ken Burns motion via
upscale-then-moving-crop over a 4320x7680 canvas (NO zoompan),
cosine-eased, 0.6s xfade dissolves, ~3.4s/card, royalty-free music
loudnorm'd to -14 LUFS.

LOCKED TEXT (v3, Kiran approved 2026-12-31): each card renders as
TWO layers — a photo layer (the cropped photo only; solid navy
for text/end cards) and a transparent overlay (scrim + "V." mark
+ kicker + headline/body + gold rule). Motion applies to the
photo layer ONLY on the 4x canvas; the overlay is composited
statically over each finished segment, and only then does the
xfade chain run — so text dissolves at card boundaries but never
pans, zooms or drifts inside a card. Motion travel is ~half the
v2 family's (a gentle drift), per Kiran's 2026-12-30 feedback on
the v2 sample. Port of the approved sample
~/workspace/carousel-video-sample/v3/build_sample_v3.py.

This is a port of the approved sample build
(~/workspace/carousel-video-sample/v2/build_sample_v2.py — the
Kashmir video that passed the gates at 10.0/10), generalized:
  * the card plan (texts + images) comes from
    carousel_builder.plan_cards over carousel_builder.evaluate —
    the SAME eligibility gates as the Instagram carousel
    (published, not flag-quarantined, not skip-listed, >= 2 usable
    images >= 1080px wide, cover >= 1080px, >= 2 takeaways,
    4-6 cards). A gate failure exits 3 with the reason named;
    nothing is forced.
  * 9:16 crops are anchored on focal points
    (focal_point.compute_focal_point: faces -> saliency ->
    centre) instead of the sample's hand-tuned offsets.
  * the motion plan is assigned per card role from the same
    parameter family the sample proved, and validate_plan()
    refuses any plan whose crop window cannot actually move
    (the zero-travel defect the frame QA caught on the first
    gated run: a zoomin from z0=1.000 renders pixel-static).
  * qa-plan.json is emitted from the SAME plan the render uses,
    so carousel_frame_qa grades the artifact against the truth.

Text comes ONLY from the article (headline / subheadline / key
takeaways via carousel_builder.plan_cards) — never invented.
No AI-generated images; only the article's verified photos.

Outputs (in --outdir, default
pipeline/.state/carousel-videos/<slug>/):
  cards/card1..N.png (composited stills), layers/photo1..N.png +
  layers/overlay1..N.png (the two render layers), master.mp4,
  preview.mp4, manifest.json (carousel_builder schema),
  qa-plan.json, src/img* (downloads).

CLI:
  python3 -u carousel_video_render.py --slug <slug> \
      --music assets/carousel-music/<track>.mp3 [--music-start 12] \
      [--outdir DIR]
Exit codes: 0 rendered - 3 carousel gate failure - 2 usage/error.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PIPELINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PIPELINE_DIR))

import carousel_builder as cb          # gates + card plan (unmodified)
import flag_quarantine
from focal_point import compute_focal_point

STATE_DIR = PIPELINE_DIR / ".state" / "carousel-videos"
SITE_ARTICLE = "https://www.thevideshi.com/articles/{slug}"

W, H = 1080, 1920
GOLD = (212, 168, 67)
WHITE = (255, 255, 255)
BLACK = (5, 8, 14)
GOLD_A = GOLD + (255,)
WHITE_A = WHITE + (255,)
SERIF_B = "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf"
SERIF_R = "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf"

CW, CH = 4320, 7680          # motion canvas (4x output — v3: at 2x
                             # ffmpeg's integer crop steps landed as
                             # ~0.43-output-px jumps with stall frames;
                             # at 4x + Lanczos downscale the cadence
                             # blends to ~0.25px steps)
OW, OH = 1080, 1920
FPS = 30
FADE = 0.6
CARD_DUR = 3.4
END_DUR = 4.6


# -- motion plan (the sample's proven parameter family) ----------

def window_rect(plan, e):
    """Crop window (x, y, w, h) on the CW x CH canvas at easing
    position e in [0, 1], under the renderer's EFFECTIVE model:
    w/h fixed by z0 (ffmpeg fixes crop size at the first frame);
    x/y follow the easing, clamped to the window's actual slack.
    Mirrors carousel_frame_qa.crop_window exactly."""
    z_size = plan["z0"]
    w, h = CW / z_size, CH / z_size
    z = plan["z0"] + (plan["z1"] - plan["z0"]) * e
    slack_x, slack_y = CW - w, CH - h
    raw_slack_x, raw_slack_y = CW - CW / z, CH - CH / z
    if plan["kind"] in ("zoomin", "zoomout"):
        x = raw_slack_x * 0.5
    elif plan["kind"] == "pan_lr":
        x = raw_slack_x * e
    elif plan["kind"] == "pan_rl":
        x = raw_slack_x * (1 - e)
    else:
        raise ValueError(plan["kind"])
    y = raw_slack_y * plan["fy"]
    return (min(max(x, 0.0), slack_x), min(max(y, 0.0), slack_y), w, h)


def plan_travel(plan):
    x0, y0, _, _ = window_rect(plan, 0.0)
    x1, y1, _, _ = window_rect(plan, 1.0)
    return abs(x1 - x0) + abs(y1 - y0)


def validate_plan(plan_list):
    """Refuse any plan a card cannot move under (see module
    docstring — the frozen-card defect). Raises SystemExit."""
    bad = []
    for i, p in enumerate(plan_list, 1):
        if p["z0"] < 1.0 or p["z1"] < 1.0:
            bad.append(f"card{i}: z0/z1 below 1.0 puts the crop "
                       f"window outside the canvas")
        elif plan_travel(p) < 4.0:
            bad.append(f"card{i}: zero-travel motion "
                       f"({p['kind']} z0={p['z0']} z1={p['z1']}) - "
                       f"the crop window cannot move; the card "
                       f"would render pixel-static")
    if bad:
        raise SystemExit("INVALID MOTION PLAN — refusing to render:\n  "
                         + "\n  ".join(bad))


# Motion assignment per role — v3 GENTLE DRIFT (Kiran 2026-12-30):
# each card's total crop-window travel is ~half the v2 family's, in
# OUTPUT px (the parameter values are the approved v3 sample's,
# PLAN in build_sample_v3.py). On the 4x canvas the same numbers
# give ~0.3 output px/frame at mid-ease — a broadcast-style slow
# drift. Photo cards cycle pan/zoom for variety; text cards settle
# out to full frame.
_PHOTO_MOTIONS = [
    dict(kind="pan_rl",  z0=1.022, z1=1.022, fy=0.45),
    dict(kind="zoomout", z0=1.040, z1=1.015, fy=0.42),
    dict(kind="pan_lr",  z0=1.022, z1=1.022, fy=0.45),
    dict(kind="zoomin",  z0=1.040, z1=1.062, fy=0.42),
]


def assign_motion(plan_specs):
    """plan_specs: carousel_builder card specs. Returns the motion
    plan list (dur/kind/z0/z1/fy per card)."""
    out = []
    photo_i = 0
    for spec in plan_specs:
        t = spec["type"]
        if t == "cover":
            m = dict(kind="zoomin", z0=1.045, z1=1.070, fy=0.42)
            dur = CARD_DUR
        elif t == "photo":
            m = dict(_PHOTO_MOTIONS[photo_i % len(_PHOTO_MOTIONS)])
            photo_i += 1
            dur = CARD_DUR
        elif t == "text":
            m = dict(kind="zoomout", z0=1.016, z1=1.000, fy=0.42)
            dur = CARD_DUR
        else:  # end
            m = dict(kind="zoomout", z0=1.010, z1=1.000, fy=0.50)
            dur = END_DUR
        out.append(dict(dur=dur, **m))
    return out


# -- 9:16 card rendering (design ported from the sample) ---------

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


def gradient_alpha(top_frac=0.28, max_alpha=248):
    """The scrim as an alpha mask ('L') — v3 overlay layer: black
    with this alpha IS gradient_scrim()'s darkening, separable
    from the photo so the photo can move underneath it."""
    ov = Image.new("L", (1, H))
    for y in range(H):
        if y < H * top_frac:
            a = 0
        else:
            a = int(max_alpha * ((y - H * top_frac) / (H * (1 - top_frac))) ** 1.15)
        ov.putpixel((0, y), a)
    return ov.resize((W, H))


def _blank_overlay(with_scrim):
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if with_scrim:
        black = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        black.putalpha(gradient_alpha())
        ov = Image.alpha_composite(ov, black)
    return ov


def _measure():
    """A throwaway draw used only for textlength measurement."""
    return ImageDraw.Draw(Image.new("RGBA", (W, H)))


def brand_mark(draw):
    # y=64 — extra headroom so the moving crop window can never
    # clip the mark (sample v2 placement, QA-verified).
    f = _font(SERIF_B, 92)
    draw.text((64, 64), "V", font=f, fill=WHITE)
    w = draw.textlength("V", font=f)
    draw.text((64 + w + 4, 64), ".", font=f, fill=GOLD)


def draw_kicker(draw, text, y):
    if text:
        draw.text((70, y), _spaced(text), font=_font(SERIF_B, 40), fill=GOLD)


def bottom_rule(draw):
    draw.line([(70, H - 88), (W - 70, H - 88)], fill=GOLD, width=3)


# Overlay-layer variants (RGBA fills) — same layout math as the
# baked-card helpers above; the overlay is composited statically
# over the moving photo layer, so its text never moves mid-card.
def _brand_mark_a(draw):
    f = _font(SERIF_B, 92)
    draw.text((64, 64), "V", font=f, fill=WHITE_A)
    w = draw.textlength("V", font=f)
    draw.text((64 + w + 4, 64), ".", font=f, fill=GOLD_A)


def _draw_kicker_a(draw, text, y):
    if text:
        draw.text((70, y), _spaced(text), font=_font(SERIF_B, 40),
                  fill=GOLD_A)


def _bottom_rule_a(draw):
    draw.line([(70, H - 88), (W - 70, H - 88)], fill=GOLD_A, width=3)


def crop_916(img, focal):
    """Largest 9:16 window in the source, centred on the focal
    point (clamped to the frame), resized to card size."""
    iw, ih = img.size
    fx, fy = focal
    if iw / ih > W / H:            # wider than 9:16: full height
        win_w, win_h = int(ih * W / H), ih
        x = int(min(max(fx * iw - win_w / 2, 0), iw - win_w))
        y = 0
    else:                          # taller: full width
        win_w, win_h = iw, int(iw * H / W)
        x = 0
        y = int(min(max(fy * ih - win_h / 2, 0), ih - win_h))
    return img.crop((x, y, x + win_w, y + win_h)).resize((W, H),
                                                         Image.LANCZOS)


def upscale_factor(img):
    """How much the 9:16 crop must be upscaled to reach 1080 wide
    (<= 1.0 means native or downscale)."""
    iw, ih = img.size
    win_w = min(iw, int(ih * W / H))
    return round(W / win_w, 3)


def render_cover_layers(img, focal, kicker, headline):
    """(photo, overlay) for the cover card: photo is the bare 9:16
    crop; overlay carries scrim + mark + kicker + headline + rule."""
    photo = crop_916(img, focal)
    ov = _blank_overlay(with_scrim=True)
    d = ImageDraw.Draw(ov, "RGBA")
    _brand_mark_a(d)
    f, lines, _ = _fit_lines(_measure(), headline, SERIF_B,
                             [76, 68, 60, 54], W - 140, 340, 1.25)
    block_h = len(lines) * int(f.size * 1.25)
    head_top = (H - 290) - block_h
    _draw_kicker_a(d, kicker, head_top - 62)
    _draw_lines(d, lines, f, f.size, head_top, 1.25, fill=WHITE_A)
    _bottom_rule_a(d)
    return photo, ov


def render_photo_layers(img, focal, text):
    photo = crop_916(img, focal)
    ov = _blank_overlay(with_scrim=True)
    d = ImageDraw.Draw(ov, "RGBA")
    _brand_mark_a(d)
    if text:
        f, lines, _ = _fit_lines(_measure(), text, SERIF_R,
                                 [47, 44, 40, 36], W - 140, 460, 1.42)
        block_h = len(lines) * int(f.size * 1.42)
        _draw_lines(d, lines, f, f.size, H - 130 - block_h, 1.42,
                    fill=WHITE_A)
    _bottom_rule_a(d)
    return photo, ov


def render_text_layers(text, kicker):
    photo = Image.new("RGB", (W, H), BLACK)
    ov = _blank_overlay(with_scrim=False)
    d = ImageDraw.Draw(ov, "RGBA")
    _brand_mark_a(d)
    _draw_kicker_a(d, kicker, 430)
    f, lines, _ = _fit_lines(_measure(), text, SERIF_R,
                             [54, 50, 46, 42], W - 140, 760, 1.42)
    _draw_lines(d, lines, f, f.size, 515, 1.42, fill=WHITE_A)
    _bottom_rule_a(d)
    return photo, ov


def render_end_layers():
    # Always the branded end card (the frame QA measures the
    # wordmark / gold footer / "V." mark in the frame). A plan end
    # card's spare takeaway text is not part of the fact-check
    # claim inventory and is not shown — same as the sample.
    photo = Image.new("RGB", (W, H), BLACK)
    ov = _blank_overlay(with_scrim=False)
    d = ImageDraw.Draw(ov, "RGBA")
    _brand_mark_a(d)
    f = _font(SERIF_B, 84)
    t = "THE VIDESHI"
    tw = d.textlength(t, font=f)
    d.text(((W - tw) / 2, 800), t, font=f, fill=WHITE_A)
    _bottom_rule_a(d)
    d.text((70, H - 66), "THE VIDESHI  ·  Full story at thevideshi.com",
           font=_font(SERIF_B, 36), fill=GOLD_A)
    return photo, ov


def _composite(photo, overlay):
    return Image.alpha_composite(photo.convert("RGBA"),
                                 overlay).convert("RGB")


def render_cover(img, focal, kicker, headline):
    """Composited still (photo + overlay) — the card PNG the
    manifest / qa-plan reference."""
    return _composite(*render_cover_layers(img, focal, kicker,
                                           headline))


def render_photo(img, focal, text):
    return _composite(*render_photo_layers(img, focal, text))


def render_text(text, kicker):
    return _composite(*render_text_layers(text, kicker))


def render_end():
    return _composite(*render_end_layers())


# -- motion + assembly (sample technique) -------------------------

def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd[:6]), "...")
    subprocess.run(cmd, check=True, **kw)


def crop_expr(plan, dur):
    n_last = int(round(dur * FPS)) - 1
    e = f"(0.5-0.5*cos(PI*n/{n_last}))"
    z = f"({plan['z0']}+({plan['z1']}-{plan['z0']})*{e})"
    w = f"({CW}/{z})"
    h = f"({CH}/{z})"
    slack_x = f"({CW}-{w})"
    slack_y = f"({CH}-{h})"
    fy = plan["fy"]
    y = f"({slack_y}*{fy})"
    kind = plan["kind"]
    if kind in ("zoomin", "zoomout"):
        x = f"({slack_x}*0.5)"
    elif kind == "pan_lr":
        x = f"({slack_x}*{e})"
    elif kind == "pan_rl":
        x = f"({slack_x}*(1-{e}))"
    else:
        raise ValueError(kind)
    return f"crop=w='{w}':h='{h}':x='{x}':y='{y}'"


def make_segment(photo, overlay, plan, out):
    """Motion on the PHOTO layer only (4x canvas moving crop);
    the overlay is composited statically over the finished
    segment — no scale, no crop, no independent fade — so the
    card's text is pixel-locked for the whole card."""
    dur = plan["dur"]
    fc = (f"[0:v]scale={CW}:{CH}:flags=lanczos,"
          f"{crop_expr(plan, dur)},scale={OW}:{OH}:flags=lanczos,"
          f"fps={FPS},settb=AVTB[base];"
          f"[1:v]format=rgba[ov];"
          f"[base][ov]overlay=0:0,format=yuv420p[v]")
    run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(photo),
         "-i", str(overlay),
         "-filter_complex", fc, "-map", "[v]", "-t", str(dur),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "12",
         str(out)])


def join_segments(segs, plan_list, work):
    inputs = []
    for s in segs:
        inputs += ["-i", str(s)]
    parts, prev, offset = [], "0:v", 0.0
    for i in range(1, len(segs)):
        offset += plan_list[i - 1]["dur"] - FADE
        label = f"x{i}"
        parts.append(f"[{prev}][{i}:v]xfade=transition=fade:"
                     f"duration={FADE}:offset={offset:.3f}[{label}]")
        prev = label
    total = offset + plan_list[-1]["dur"]
    fc = ";".join(parts)
    out = work / "video_silent.mp4"
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", fc,
         "-map", f"[{prev}]", "-c:v", "libx264", "-preset", "medium",
         "-crf", "17", "-pix_fmt", "yuv420p", "-r", str(FPS), str(out)])
    return out, total


def make_audio(total, music, music_start, work):
    raw = work / "music_trim.wav"
    run(["ffmpeg", "-y", "-v", "error", "-ss", str(music_start),
         "-t", str(total), "-i", str(music),
         "-af", f"afade=t=in:st=0:d=0.4,afade=t=out:st={total-2.6:.2f}:d=2.6",
         str(raw)])
    res = subprocess.run(
        ["ffmpeg", "-i", str(raw), "-af",
         "loudnorm=I=-14:TP=-1:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True)
    stats = json.loads(res.stderr[res.stderr.index("{"):res.stderr.rindex("}") + 1])
    ln = (f"loudnorm=I=-14:TP=-1:LRA=11:"
          f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
          f"measured_LRA={stats['input_lra']}:"
          f"measured_thresh={stats['input_thresh']}:"
          f"offset={stats['target_offset']}:linear=true")
    out = work / "music_norm.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af", ln, str(out)])
    return out


def emit_qa_plan(cards, plan_list, roles, out_path):
    """qa-plan.json generated from the SAME plan the render used —
    carousel_frame_qa grades against this file."""
    offsets, t = [], 0.0
    for p in plan_list:
        offsets.append(round(t, 3))
        t += p["dur"] - FADE
    total = round(t + FADE, 3)
    qa = {
        "format": "carousel-video",
        "renderer": "carousel_video_render.py",
        "canvas": [CW, CH], "output": [OW, OH], "fps": FPS,
        "fade": FADE, "total_duration": total,
        "cards": [
            {"index": i, "role": roles[i - 1], "png": str(card),
             "offset": offsets[i - 1], "duration": plan_list[i - 1]["dur"],
             "motion": {k: plan_list[i - 1][k]
                        for k in ("kind", "z0", "z1", "fy")}}
            for i, card in enumerate(cards, 1)],
    }
    out_path.write_text(json.dumps(qa, indent=2))
    return out_path, total


# -- build ---------------------------------------------------------

def _skip_slugs():
    try:
        with open(PIPELINE_DIR / ".state" / "social-skip-list.json") as f:
            data = json.load(f)
        return set(data if isinstance(data, list) else data.get("slugs", []))
    except (OSError, ValueError):
        return set()


def render(slug, music, music_start=12.0, outdir=None):
    article = cb.fetch_article(slug=slug)
    slug = article["slug"]
    flagged = flag_quarantine.flagged_slugs()
    outdir = Path(outdir) if outdir else STATE_DIR / slug
    outdir.mkdir(parents=True, exist_ok=True)

    urls = cb.extract_image_urls(article)
    sizes, local = cb.download_images(urls, str(outdir))
    usable = cb.evaluate(article, flagged, sizes,
                         skip_slugs=_skip_slugs())
    plan_specs = cb.plan_cards(article, usable)

    # Focal points + upscale factors per usable image.
    focals, upscales = {}, {}
    for u in usable:
        path = local[u["url"]]
        with open(path, "rb") as fh:
            focals[u["url"]] = compute_focal_point(fh.read())
        with Image.open(path) as im:
            upscales[u["url"]] = upscale_factor(im)

    motion = assign_motion(plan_specs)
    validate_plan(motion)

    cards_dir = outdir / "cards"
    cards_dir.mkdir(exist_ok=True)
    layers_dir = outdir / "layers"
    layers_dir.mkdir(exist_ok=True)
    card_paths, layer_pairs, manifest_cards, roles = [], [], [], []
    for i, spec in enumerate(plan_specs, 1):
        t = spec["type"]
        roles.append(t)
        if t == "cover":
            img = Image.open(local[spec["image"]["url"]]).convert("RGB")
            photo, ov = render_cover_layers(
                img, focals[spec["image"]["url"]],
                spec["kicker"], spec["headline"])
        elif t == "photo":
            img = Image.open(local[spec["image"]["url"]]).convert("RGB")
            photo, ov = render_photo_layers(
                img, focals[spec["image"]["url"]],
                spec.get("text") or "")
        elif t == "text":
            photo, ov = render_text_layers(spec["text"],
                                           spec.get("kicker") or "")
        else:
            photo, ov = render_end_layers()
        pp = layers_dir / f"photo{i}.png"
        op = layers_dir / f"overlay{i}.png"
        photo.save(pp)
        ov.save(op)
        layer_pairs.append((pp, op))
        p = cards_dir / f"card{i}.png"
        _composite(photo, ov).save(p)
        card_paths.append(p)
        entry = {"file": p.name, "type": t}
        if t in ("cover", "photo"):
            entry["image_url"] = spec["image"]["url"]
            entry["image_width"] = spec["image"]["width"]
            entry["image_height"] = spec["image"]["height"]
        if spec.get("headline"):
            entry["headline"] = spec["headline"]
        if spec.get("text"):
            entry["text"] = spec["text"]
        if spec.get("deck"):
            entry["deck"] = spec["deck"]
        manifest_cards.append(entry)
        print(f"card {i} [{t}] {p}")

    qa_plan_path, total = emit_qa_plan(card_paths, motion, roles,
                                       outdir / "qa-plan.json")
    print("qa-plan ->", qa_plan_path)

    work = outdir / "work"
    work.mkdir(exist_ok=True)
    segs = []
    for i, ((pp, op), plan) in enumerate(zip(layer_pairs, motion), 1):
        seg = work / f"seg{i}.mp4"
        make_segment(pp, op, plan, seg)
        segs.append(seg)
    silent, total = join_segments(segs, motion, work)
    audio = make_audio(total, music, music_start, work)
    master = outdir / "master.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(silent),
         "-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-c:a", "aac", "-b:a", "160k", "-shortest",
         "-movflags", "+faststart", str(master)])
    preview = outdir / "preview.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(master),
         "-vf", "scale=720:1280:flags=lanczos", "-c:v", "libx264",
         "-preset", "medium", "-b:v", "780k", "-maxrate", "880k",
         "-bufsize", "1760k", "-c:a", "aac", "-b:a", "80k",
         "-movflags", "+faststart", str(preview)])

    manifest = {
        "slug": slug,
        "article_id": article.get("id"),
        "headline": article.get("headline"),
        "subheadline": cb._clean_text(article.get("subheadline") or ""),
        "category": article.get("category"),
        "published_at": article.get("published_at"),
        "article_url": SITE_ARTICLE.format(slug=slug),
        "key_takeaways": cb.extract_takeaways(article),
        "tags": article.get("tags") or [],
        "image_entities": article.get("image_entities") or [],
        "images": [{"url": u["url"], "width": u["width"],
                    "height": u["height"],
                    "focal": list(focals[u["url"]]),
                    "video_upscale": upscales[u["url"]]}
                   for u in usable],
        "cards": manifest_cards,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "video": {"master": str(master), "preview": str(preview),
                  "duration_s": round(total, 2),
                  "music_file": str(music),
                  "music_start_s": music_start,
                  "qa_plan": str(qa_plan_path)},
    }
    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"RENDERED: {slug} — {len(card_paths)} cards, {total:.1f}s, "
          f"music {Path(music).name}@{music_start}s")
    print(f"  master: {master}")
    return manifest, outdir


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--slug", required=True)
    ap.add_argument("--music", required=True,
                    help="path to a licensed track (see "
                         "assets/carousel-music/LICENSES.md)")
    ap.add_argument("--music-start", type=float, default=12.0)
    ap.add_argument("--outdir", default=None)
    args = ap.parse_args(argv)
    if not Path(args.music).exists():
        print(f"music file not found: {args.music}", file=sys.stderr)
        return 2
    try:
        render(args.slug, Path(args.music), args.music_start,
               args.outdir)
    except cb.GateFailure as e:
        print(f"CAROUSEL GATE FAIL: {e}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
