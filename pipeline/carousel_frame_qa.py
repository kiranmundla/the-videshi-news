#!/usr/bin/env python3
"""
carousel_frame_qa.py — frame QA for The Videshi carousel videos.

The carousel-video sibling of reel_frame_qa.py (Kiran approved the
sibling approach 2026-12-29). reel_frame_qa measures a video through
the v6 reel renderer's own artifacts (render-manifest, text-free
background plate, per-beat overlays, its zoom_at model, ~35 s arc).
A carousel video has none of those: it is finished card images
(1080x1920) whose PHOTO layer is moved by a per-card cosine-eased
crop (zoom / pan) on a 4x canvas while the TEXT overlay is
composited statically on top — locked text (renderer v3, Kiran
approved the locked-text QA update 2026-12-31). Cards are joined
with 0.6 s xfade dissolves. This module grades THAT artifact with
the same kind of rigor and the same pass bar: every number is
computed from the rendered MP4, the QA plan the renderer emitted
(qa-plan.json: per-card PNG, offset, duration, motion) is the
ground truth for where text must land, and qa_passed requires all
hard checks plus score >= 7.0 — the identical threshold to
reel_frame_qa.PASS_SCORE.

Checks (frames extracted with ffmpeg at two settled moments per
card — just after its fade-in and at its midpoint — plus the
midpoint of every dissolve):
  (a) TECHNICAL — ffprobe: exactly one video stream at the plan's
      output size, duration within 1.0 s of the plan total, fps
      matches the plan, at least one audio stream.
  (b) TEXT RECALL / LOCK — the card's text mask (glyph cores —
      near-pure white or brand gold with strong local contrast —
      detected on the source card PNG, small photo-texture
      components dropped) is expected at its STATIC (identity)
      position: the v3 renderer composites the text overlay after
      the photo motion, so glyphs must sit exactly where the card
      PNG puts them. >= 90% of the expected glyph pixels must be
      present as glyph cores in the actual frame at each sample
      moment (11 px dilation tolerance for codec softening). Text
      that moved with the photo, blurred away or vanished fails.
      This is the "text fully inside the frame, not clipped, still
      legible where it was designed to be" check, in pixels.
  (c) EDGE OVERFLOW — glyph-signature clusters (glyph core adjacent
      to dark pixels) of >= 80 px inside the forbidden bands
      (x<36, x>1044, y<28, y>1916 — the design's 70 px margins minus
      the maximum crop excursion, so only text truly touching the
      frame edge lands there) FAIL, unless the cluster is photo
      content: a cluster whose pixels are >= 50% matched by the
      same signature in the expected (warped-card) frame is the
      photo's own bright detail (e.g. a painted sign in the source
      photo), not rendered text. The brand-mark corner
      (x<300, y<220) is whitelisted — the "V." mark lives there by
      design on every card.
  (d) LEGIBILITY CONTRAST — median luminance of detected glyph
      cores inside the expected text region vs the background ring
      around it, per card. Delta < 30 fails (hard); delta < 50
      loses marks. Same thresholds as reel_frame_qa.
  (e) BLANK / MOTION / LOCK — every sampled frame must be a real
      picture (mean luminance and variance floors). Motion is
      graded per layer, matching the v3 design: on photo-bearing
      cards (cover / photo) the PHOTO region (frame minus the
      dilated text region) must actually move between the two
      samples (mean |delta luminance| >= 1.0, the pre-v3 motion
      bar), while the TEXT region must NOT move: the phase-
      correlation shift of the glyph-core mask between the two
      samples must stay within TEXT_LOCK_TOL_PX. Solid text / end
      cards are static by design in v3 — they are graded as
      static-expected (text present per (b), sharp per (d),
      unmoved per the lock) with no photo-motion requirement.
  (f) END CARD — the closing card must carry the brand: white
      wordmark glyph mass in the centre band, gold footer glyph
      mass in the footer band, and the "V." mark in its corner.

Score (computed, /10 — same weights shape as reel_frame_qa):
edge 3.0 + text integrity (recall + blank + motion) 2.0 +
contrast 3.0 x (cards at full marks / cards) + end card 1.0 +
technical 1.0. Hard-check failure zeroes its component.
qa_passed = all hard checks pass AND score >= 7.0.

Usage:
  python3 -u carousel_frame_qa.py --video master.mp4 \
      --plan qa-plan.json [--outdir qa/] [--out qa.json]
Exit codes: 0 pass / 1 QA fail (video held) / 4 input error.
"""
import argparse, json, math, sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reel_frame_qa import luminance, extract_frame, ffprobe

PASS_SCORE = 7.0                # identical bar to reel_frame_qa
RECALL_MIN = 0.90               # expected glyph pixels that must land
CONTRAST_HARD = 30.0            # same thresholds as reel_frame_qa
CONTRAST_PASS = 50.0
MIN_GLYPH_CLUSTER = 80          # px — same as reel_frame_qa
CARD_MIN_COMPONENT = 40         # px — drops photo-texture specks
EDGE_X0, EDGE_X1 = 36, 1044     # forbidden bands (see docstring)
EDGE_Y0, EDGE_Y1 = 28, 1916
MARK_ZONE = (300, 220)          # brand-mark corner whitelist (w, h)
DURATION_TOL = 1.0              # s vs the plan total
MOTION_MIN = 1.0                # mean |delta lum| in the PHOTO region
TEXT_LOCK_TOL_PX = 1.0          # max glyph-mask shift between samples.
                                # Production v3 render measured
                                # <= 0.015 px (Kashmir prod-verify);
                                # 1.0 px leaves ~65x headroom while
                                # real moving text shifts 5-9 px.


# ── Pixel helpers ─────────────────────────────────────────────────
def glyph_core(rgb):
    """Near-pure white or brand-gold cores — the carousel design
    system's two text colours (white serif; gold #D4A843)."""
    arr = rgb.astype(np.int16)
    white = (arr[..., 0] > 235) & (arr[..., 1] > 235) \
        & (arr[..., 2] > 235)
    gold = (np.abs(arr[..., 0] - 212) < 40) \
        & (np.abs(arr[..., 1] - 168) < 40) & (arr[..., 2] < 115) \
        & (arr[..., 0] > arr[..., 2] + 60)
    return white | gold


def glyph_signature(rgb):
    """Glyph cores adjacent to dark pixels — rendered text sits on
    the gradient scrim / navy ground, so its cores always neighbour
    darkness; bright photo detail generally does not."""
    import cv2
    lum = luminance(rgb.astype(np.float32))
    dark = cv2.dilate((lum < 70).astype(np.uint8),
                      np.ones((13, 13), np.uint8)) > 0
    return glyph_core(rgb) & dark


def card_text_mask(rgb):
    """Text mask of a source card PNG: glyph cores standing out
    from their local background (51x51 blur) by > 45 luminance —
    rendered text qualifies everywhere; snow/sky/photo texture,
    whose local background is as bright as its highlights, does
    not. Components < 40 px (photo specks) are dropped."""
    import cv2
    lum = luminance(rgb.astype(np.float32))
    blur = cv2.blur(lum, (51, 51))
    mask = glyph_core(rgb) & ((lum - blur) > 45)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), 8)
    keep = np.zeros_like(mask)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= CARD_MIN_COMPONENT:
            keep[labels == i] = True
    return keep


def _dilate(mask, k):
    import cv2
    return cv2.dilate(mask.astype(np.uint8),
                      np.ones((k, k), np.uint8)) > 0


# ── Motion model (the renderer's own crop math, from the plan) ───
def crop_window(entry, t_local, plan):
    """Canvas-coords crop window (x, y, w, h) at segment-local time
    t_local, replicating the build's cosine-eased moving crop AS
    FFMPEG'S CROP FILTER ACTUALLY EXECUTES IT — measured from the
    rendered segments, not assumed: the crop filter fixes w/h at
    the first frame's value (z = z0) for the whole segment, while
    x/y are re-evaluated per frame with the eased z(t) inside the
    slack, clamped so the window stays on the canvas. (Verified
    against the Kashmir segments: at z0 = 1.0 the window is the
    full canvas and x/y clamp to 0 — a zoomin from 1.0 renders as
    a static card, which the motion check below reports as-is.)
    e = 0.5 - 0.5*cos(pi*n/n_last) over the segment's frames;
    x follows the pan kind, y = slack_y(z(t)) * fy."""
    fps = plan["fps"]
    dur = entry["duration"]
    n_last = int(round(dur * fps)) - 1
    n = min(max(t_local * fps, 0.0), float(n_last))
    e = 0.5 - 0.5 * math.cos(math.pi * n / n_last)
    mo = entry["motion"]
    z_t = mo["z0"] + (mo["z1"] - mo["z0"]) * e
    cw, ch = plan["canvas"]
    w, h = cw / mo["z0"], ch / mo["z0"]       # fixed at first frame
    sx, sy = cw - cw / z_t, ch - ch / z_t     # per-frame slack
    y = sy * mo["fy"]
    kind = mo["kind"]
    if kind in ("zoomin", "zoomout"):
        x = sx * 0.5
    elif kind == "pan_rl":
        x = sx * (1 - e)
    elif kind == "pan_lr":
        x = sx * e
    else:
        raise ValueError(f"unknown motion kind {kind!r}")
    x = min(max(x, 0.0), cw - w)             # the filter clamps
    y = min(max(y, 0.0), ch - h)
    return x, y, w, h


def warp(arr, entry, t_local, plan, is_mask):
    """Warp a card-space array (output size) into frame coords at
    segment-local t_local, through the 2x canvas and the crop —
    the same two resamples the renderer applies."""
    cw, ch = plan["canvas"]
    ow, oh = plan["output"]
    resample = Image.NEAREST if is_mask else Image.LANCZOS
    img = Image.fromarray(arr)
    big = img.resize((cw, ch), resample)
    x, y, w, h = crop_window(entry, t_local, plan)
    crop = big.crop((round(x), round(y), round(x + w), round(y + h)))
    out = crop.resize((ow, oh), resample)
    return np.array(out)


def expected_mask(card_mask, entry, t_local, plan):
    m = warp((card_mask * 255).astype(np.uint8), entry, t_local,
             plan, is_mask=True)
    return m > 127


def expected_frame(card_rgb, entry, t_local, plan):
    return warp(card_rgb, entry, t_local, plan, is_mask=False)


def identity_mask(card_mask, plan):
    """The card's text mask at its STATIC position — where the v3
    renderer composites the text overlay, i.e. exactly where the
    card PNG (already output-sized) puts it. No motion warp."""
    ow, oh = plan["output"]
    if card_mask.shape == (oh, ow):
        return card_mask
    img = Image.fromarray((card_mask * 255).astype(np.uint8))
    return np.array(img.resize((ow, oh), Image.NEAREST)) > 127


def identity_signature(card_rgb, plan):
    """Glyph signature of the card PNG at its static position."""
    ow, oh = plan["output"]
    if card_rgb.shape[:2] != (oh, ow):
        card_rgb = np.array(Image.fromarray(card_rgb).resize(
            (ow, oh), Image.LANCZOS))
    return glyph_signature(card_rgb)


def expected_signature(card_rgb, card_mask, entry, t_local, plan):
    """Expected glyph signature of a rendered frame under the v3
    design, for the edge check's photo-content explanation: the
    PHOTO layer warped through the plan's crop math (its bright
    detail moves with the crop) UNION the TEXT at its static
    identity position (the overlay never moves). The warped
    composite's own text pixels are removed from the warped part
    (dilated warped text mask) so moved-text positions explain
    nothing."""
    warped = expected_frame(card_rgb, entry, t_local, plan)
    sig = glyph_signature(warped)
    wtext = expected_mask(card_mask, entry, t_local, plan)
    photo_sig = sig & ~_dilate(wtext, 15)
    return photo_sig | identity_signature(card_rgb, plan)


def text_lock_shift(frame_a, frame_b, region):
    """Sub-pixel shift of the glyph-core mask between two frames,
    phase-correlated inside `region` (the dilated expected text
    region). Returns (shift_px, response) or (None, 0.0) when
    either frame has too few glyph pixels in the region to
    correlate — no measurable text motion then, and recall (b)
    already guarantees the text is present."""
    import cv2
    ga = (glyph_core(frame_a) & region).astype(np.float32)
    gb = (glyph_core(frame_b) & region).astype(np.float32)
    if ga.sum() < 50 or gb.sum() < 50:
        return None, 0.0
    win = cv2.createHanningWindow(ga.shape[::-1], cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(ga, gb, win)
    return float(np.hypot(dx, dy)), float(resp)


# ── Frame checks ──────────────────────────────────────────────────
def edge_clusters(frame_rgb, exp_sig):
    """Offending glyph clusters in the forbidden bands: clusters
    of the frame's glyph signature inside the bands whose pixels
    are NOT >= 50% explained by the expected frame's signature
    (photo content, e.g. a sign painted in the source photo).
    Returns (n_clusters, largest_cluster)."""
    import cv2
    h, w = frame_rgb.shape[:2]
    zone = np.zeros((h, w), dtype=bool)
    zone[:, :EDGE_X0] = True
    zone[:, EDGE_X1:] = True
    zone[:EDGE_Y0, :] = True
    zone[EDGE_Y1:, :] = True
    zone[:MARK_ZONE[1], :MARK_ZONE[0]] = False   # brand-mark corner
    bad = glyph_signature(frame_rgb) & zone
    exp_d = _dilate(exp_sig, 11)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(
        bad.astype(np.uint8), 8)
    offenders = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < MIN_GLYPH_CLUSTER:
            continue
        comp = labels == i
        explained = float((comp & exp_d).sum()) / area
        if explained < 0.5:
            offenders.append(area)
    return len(offenders), (max(offenders) if offenders else 0)


def blank_stats(frame_rgb):
    lum = luminance(frame_rgb.astype(np.float32))
    return {"mean_luminance": round(float(lum.mean()), 1),
            "std": round(float(lum.std()), 1),
            "blank": bool(lum.mean() <= 4 or lum.mean() >= 252
                          or lum.std() <= 6)}


# ── QA entry point ────────────────────────────────────────────────
def run_qa(video, plan_path, outdir):
    import cv2  # noqa: F401  (hard dep of the pixel checks)
    video = Path(video)
    plan = json.loads(Path(plan_path).read_text())
    outdir = Path(outdir)
    frames_dir = outdir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    ow, oh = plan["output"]
    fade = plan["fade"]

    checks = {}

    # (a) Technical.
    probe = ffprobe(video)
    vstreams = [s for s in probe["streams"] if s["codec_type"] == "video"]
    astreams = [s for s in probe["streams"] if s["codec_type"] == "audio"]
    dur = float(probe["format"]["duration"])
    fps_meas = None
    if vstreams:
        num, _, den = vstreams[0].get("avg_frame_rate", "0/1").partition("/")
        fps_meas = float(num) / float(den or 1)
    tech_ok = (len(vstreams) == 1 and vstreams[0]["width"] == ow
               and vstreams[0]["height"] == oh
               and abs(dur - plan["total_duration"]) <= DURATION_TOL
               and fps_meas is not None
               and abs(fps_meas - plan["fps"]) <= 1
               and len(astreams) >= 1)
    checks["technical"] = {
        "pass": bool(tech_ok),
        "width": vstreams[0]["width"] if vstreams else None,
        "height": vstreams[0]["height"] if vstreams else None,
        "duration_s": round(dur, 2),
        "plan_duration_s": plan["total_duration"],
        "fps": fps_meas, "audio_streams": len(astreams)}

    def load_frame(t, name):
        png = frames_dir / f"{name}.png"
        extract_frame(video, t, png)
        return np.array(Image.open(png).convert("RGB")), png

    cards_out = []
    edge_all, integrity_all = True, True
    contrast_frac_ok, contrast_hard_ok = 0, True
    entries = plan["cards"]
    for entry in entries:
        idx = entry["index"]
        card_rgb = np.array(Image.open(entry["png"]).convert("RGB"))
        cmask = card_text_mask(card_rgb)
        samples = []
        ident = identity_mask(cmask, plan)
        # Two settled moments: just after fade-in, and mid-card.
        for tag, t_local in (("settle", 0.75),
                             ("mid", entry["duration"] / 2 - 0.3)):
            t = entry["offset"] + t_local
            frame, png = load_frame(t, f"card{idx}-{tag}")
            exp = ident
            core = glyph_core(frame)
            recall = (float((exp & _dilate(core, 11)).sum())
                      / float(exp.sum())) if exp.sum() else 0.0
            n_off, largest = edge_clusters(
                frame, expected_signature(card_rgb, cmask, entry,
                                          t_local, plan))
            bs = blank_stats(frame)
            samples.append({
                "at": tag, "t": round(t, 2), "frame": str(png),
                "expected_text_px": int(exp.sum()),
                "recall": round(recall, 4),
                "edge": {"pass": n_off == 0, "clusters": n_off,
                         "largest_cluster": largest},
                "blank": bs})
            if n_off:
                edge_all = False
            if recall < RECALL_MIN or bs["blank"]:
                integrity_all = False
        # Motion, graded per layer (v3 design): the PHOTO region
        # must move on photo-bearing cards; the TEXT must stay
        # locked on every card. Solid text / end cards are static
        # by design — no photo-motion requirement for them.
        fa = np.array(Image.open(samples[0]["frame"]).convert("RGB"))
        fb = np.array(Image.open(samples[1]["frame"]).convert("RGB"))
        exp_b = ident
        region = _dilate(exp_b, 21)
        la = luminance(fa.astype(np.float32))
        lb = luminance(fb.astype(np.float32))
        text_diff = float(np.abs(la - lb)[region].mean()) \
            if region.sum() else 0.0
        photo_region = ~region
        photo_motion = float(np.abs(la - lb)[photo_region].mean()) \
            if photo_region.sum() else 0.0
        photo_required = entry["role"] in ("cover", "photo")
        photo_ok = (photo_motion >= MOTION_MIN) if photo_required \
            else True
        lock_shift, lock_resp = text_lock_shift(fa, fb, region)
        lock_ok = lock_shift is None or lock_shift <= TEXT_LOCK_TOL_PX
        motion_ok = photo_ok and lock_ok
        if not motion_ok:
            integrity_all = False
        # (d) Contrast at the mid sample.
        frame = fb
        exp_d = _dilate(exp_b, 37)
        ring = exp_d & ~_dilate(exp_b, 15)
        text_px = glyph_core(frame) & _dilate(exp_b, 19)
        lum = luminance(frame.astype(np.float32))
        if text_px.sum() >= 50 and ring.sum() >= 200:
            lt = float(np.median(lum[text_px]))
            lb_ = float(np.median(lum[ring]))
            delta = lt - lb_
        else:
            lt = lb_ = delta = 0.0
        c_ok = delta >= CONTRAST_HARD
        c_full = delta >= CONTRAST_PASS
        if not c_ok:
            contrast_hard_ok = False
        if c_full:
            contrast_frac_ok += 1
        cards_out.append({
            "card": idx, "role": entry["role"],
            "card_text_px": int(cmask.sum()),
            "samples": samples,
            "motion": {"pass": bool(motion_ok),
                       "mean_abs_diff_text_region": round(text_diff, 2),
                       "photo": {"required": bool(photo_required),
                                 "pass": bool(photo_ok),
                                 "mean_abs_diff_photo_region":
                                     round(photo_motion, 2)},
                       "text_lock": {"pass": bool(lock_ok),
                                     "shift_px": (round(lock_shift, 3)
                                                  if lock_shift
                                                  is not None else None),
                                     "tolerance_px": TEXT_LOCK_TOL_PX,
                                     "response": round(lock_resp, 3)}},
            "contrast": {"pass": bool(c_ok), "full_marks": bool(c_full),
                         "text_luminance": round(lt, 1),
                         "bg_luminance": round(lb_, 1),
                         "delta": round(delta, 1)}})

    # Dissolve midpoints: not blank, no unexplained edge clusters.
    dissolves_out = []
    for entry in entries[1:]:
        idx = entry["index"]
        t = entry["offset"] + fade / 2
        frame, png = load_frame(t, f"dissolve{idx}")
        prev = entries[idx - 2]
        sig = np.zeros(frame.shape[:2], dtype=bool)
        for ent, tl in ((prev, t - prev["offset"]),
                        (entry, t - entry["offset"])):
            ergb = np.array(Image.open(ent["png"]).convert("RGB"))
            emask = card_text_mask(ergb)
            sig |= expected_signature(ergb, emask, ent, tl, plan)
        n_off, largest = edge_clusters(frame, sig)
        bs = blank_stats(frame)
        if n_off:
            edge_all = False
        if bs["blank"]:
            integrity_all = False
        dissolves_out.append({
            "into_card": idx, "t": round(t, 2), "frame": str(png),
            "edge": {"pass": n_off == 0, "clusters": n_off,
                     "largest_cluster": largest},
            "blank": bs})

    # (f) End card: brand wordmark, footer, mark — measured on the
    # end card's mid sample frame.
    end_entry = entries[-1]
    end_frame = np.array(Image.open(
        frames_dir / f"card{end_entry['index']}-mid.png").convert("RGB"))
    core = glyph_core(end_frame)
    arr = end_frame.astype(np.int16)
    gold = (np.abs(arr[..., 0] - 212) < 40) \
        & (np.abs(arr[..., 1] - 168) < 40) & (arr[..., 2] < 115) \
        & (arr[..., 0] > arr[..., 2] + 60)
    white = (arr[..., 0] > 235) & (arr[..., 1] > 235) \
        & (arr[..., 2] > 235)
    footer_px = int(gold[1820:1912, :].sum())
    wordmark_px = int(white[700:1000, :].sum())
    mark_px = int(core[:MARK_ZONE[1], :MARK_ZONE[0]].sum())
    end_ok = footer_px >= 400 and wordmark_px >= 3000 and mark_px >= 300
    checks["end_card"] = {
        "pass": bool(end_ok), "footer_gold_px": footer_px,
        "wordmark_white_px": wordmark_px, "mark_px": mark_px}

    n_cards = len(entries)
    contrast_frac = contrast_frac_ok / n_cards if n_cards else 0.0

    # Computed score — same weights shape as reel_frame_qa.
    score = 0.0
    score += 3.0 if edge_all else 0.0
    score += 2.0 if integrity_all else 0.0
    score += 3.0 * contrast_frac
    score += 1.0 if end_ok else 0.0
    score += 1.0 if tech_ok else 0.0
    score = round(score, 2)

    qa_passed = bool(edge_all and integrity_all and contrast_hard_ok
                     and end_ok and tech_ok and score >= PASS_SCORE)
    failing = []
    if not tech_ok:
        failing.append("technical")
    for c in cards_out:
        for s in c["samples"]:
            if not s["edge"]["pass"]:
                failing.append(f"edge_overflow:card{c['card']}:{s['at']}")
            if s["recall"] < RECALL_MIN:
                failing.append(f"text_recall:card{c['card']}:{s['at']}")
            if s["blank"]["blank"]:
                failing.append(f"blank_frame:card{c['card']}:{s['at']}")
        if not c["motion"]["photo"]["pass"]:
            failing.append(f"motion:card{c['card']}")
        if not c["motion"]["text_lock"]["pass"]:
            failing.append(f"text_lock:card{c['card']}")
        if not c["contrast"]["pass"]:
            failing.append(f"contrast:card{c['card']}")
    for d in dissolves_out:
        if not d["edge"]["pass"]:
            failing.append(f"edge_overflow:dissolve{d['into_card']}")
        if d["blank"]["blank"]:
            failing.append(f"blank_frame:dissolve{d['into_card']}")
    if not end_ok:
        failing.append("end_card")

    return {
        "qa": "carousel_frame_qa.py",
        "video": str(video),
        "qa_plan": str(plan_path),
        "qa_passed": qa_passed,
        "qa_score": score,
        "pass_threshold": PASS_SCORE,
        "failing_checks": failing,
        "checks": checks,
        "cards": cards_out,
        "dissolves": dissolves_out,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--video", required=True)
    ap.add_argument("--plan", required=True,
                    help="the renderer's qa-plan.json for this video")
    ap.add_argument("--outdir", default=None,
                    help="frames dir parent (default: alongside video)")
    ap.add_argument("--out", default=None, help="write report JSON here")
    args = ap.parse_args()

    if not Path(args.video).exists() or not Path(args.plan).exists():
        print("🚫 video or plan missing", file=sys.stderr)
        return 4
    outdir = Path(args.outdir) if args.outdir \
        else Path(args.video).resolve().parent / "qa"
    try:
        report = run_qa(args.video, args.plan, outdir)
    except Exception as e:
        print(f"🚫 QA could not run: {e}", file=sys.stderr)
        return 4
    out_path = Path(args.out) if args.out else outdir / "qa-report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2))
    print(f"carousel frame QA: score {report['qa_score']}/10 · "
          f"{'PASS' if report['qa_passed'] else 'FAIL'}")
    for c in report["cards"]:
        rec = "/".join(f"{s['recall']:.2f}" for s in c["samples"])
        mo = c["motion"]
        lock = mo["text_lock"]["shift_px"]
        print(f"  card{c['card']:2d} ({c['role']:5s}) recall={rec} "
              f"photo_motion={mo['photo']['mean_abs_diff_photo_region']} "
              f"text_lock={lock if lock is not None else 'n/a'}px "
              f"contrast delta={c['contrast']['delta']}")
    if not report["qa_passed"]:
        print(f"🚫 HELD — failing: {', '.join(report['failing_checks'])}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
