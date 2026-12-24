#!/usr/bin/env python3
"""
reel_finishing.py — post-render finishing stage for The Videshi
reels (added 2026-12-24, Kiran's "free quick wins" approval from
the professional-reels research, §5/§7/§9 of
research_notes/professional-reels-upgrades-research-20261224).

Runs AFTER a renderer (v8, or v7 on the fallback path) and BEFORE
frame QA, so the gates measure the exact artifact that would
publish. Three treatments, all local, all $0:

  1. WORD-LEVEL ANIMATED CAPTIONS — the reel script is known
     before render, so captions are DERIVED from the script and
     the manifest's scene timings (no ASR, no alignment guesswork:
     there is no narration track to align to — the "audio" is a
     music bed). Chunks of 3–5 words; inside a chunk each word
     gets its own ASS dialogue event with the active word popped
     in brand gold (#D4A843) at 112% scale, spoken words white,
     upcoming words grey — the karaoke look the research found on
     professional vertical news. Navy box (#0B1D3A) behind the
     text, Inter, bottom band inside the design safe zone.
     A sidecar .srt (chunk-level) is written beside the ASS for
     accessibility/search. The `news` beat is NOT captioned: the
     Cards design already prints the full summary paragraph on
     screen in the bottom band — a second highlighted copy of the
     same words on top of itself is noise, not a caption layer.
     Every other beat's printed text is short-form (headline,
     stats, bullets, takeaway), where the caption bar reinforces
     the current phrase.

  2. SOUND DESIGN — transition SFX synthesized in code (no
     external samples, nothing to license: a band-swept noise
     whoosh on every scene change, a soft pitched stinger on the
     hook and the payoff). The music bed is ducked under the SFX
     with FFmpeg sidechaincompress (attack 10 ms, release
     400 ms), so transitions punch the bed down briefly — the
     produced feel the research describes, adapted to a
     narration-free format (the SFX bus is the ducking key).

  3. MASTERING — two-pass loudnorm to −14 LUFS integrated /
     −1.5 dBTP (the social working target from the research).
     The finished file's loudness is then MEASURED and recorded
     in the render manifest under "finishing". Measurement only:
     loudness is reported, never gated (gate files and thresholds
     are untouched by this module).

Failure policy (matches the pipeline's enhancement precedent —
sourcing, TikTok pack): finishing never silently ships a broken
file, and a finishing crash does not hold the reel; the caller
falls back to the raw render and the verdict records the failure
under "finishing". VIDESHI_REEL_FINISHING=0 disables the stage.

Usage (standalone, e.g. re-finishing an existing render):
  python3 -u reel_finishing.py --video out.mp4 \
      --script script.json --manifest render-manifest.json \
      --outdir out/
"""
import argparse, json, math, os, re, subprocess, sys, wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

PIPELINE = Path(__file__).resolve().parent
SFX_DIR = PIPELINE / "assets" / "sfx"
FONT_DIR = PIPELINE / "reels" / "fonts-local"
FONT_TTF = PIPELINE / "reels" / "fonts" / "Inter-Bold.ttf"

# Brand + caption design tokens.
NAVY_RGB = (0x0B, 0x1D, 0x3A)
GOLD_RGB = (0xD4, 0xA8, 0x43)
CANVAS_W, CANVAS_H = 1080, 1920
CAPTION_FONT_SIZE = 58
CAPTION_MARGIN_V = 215          # box bottom edge at y = 1920-215 = 1705
CAPTION_MARGIN_LR = 60
CAPTION_MAX_WORDS = 5
CAPTION_MIN_WORDS = 3
SR = 44100                      # SFX / mix sample rate

# Loudness working target (research §7: convention for social,
# not an official platform spec). Recorded, never gated.
TARGET_I = -14.0
TARGET_TP = -1.5
TARGET_LRA = 11.0

BEAT_ORDER = ["hook", "news", "hero", "grid", "diaspora", "payoff"]
# Beats whose on-screen text is a full printed paragraph in the
# caption band itself — captioning them duplicates the design.
CAPTION_SKIP_BEATS = {"news"}


def _ass_colour(rgb, alpha=0):
    r, g, b = rgb
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


GOLD_ASS = _ass_colour(GOLD_RGB)            # &H0043A8D4
WHITE_ASS = "&H00FFFFFF"
DIM_ASS = "&H00C9C9C9"
BOX_ASS = _ass_colour(NAVY_RGB, alpha=0x40)  # 75% opaque navy box


def _ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _srt_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ── Script metrics (hook-first guidance, advisory only) ─────────
def script_metrics(script):
    """Spoken-word count + visual-state count for a reel script,
    against the authoring guidance (research §8): ~85–90 spoken
    words per ~35 s reel, 7–10 visual states, hook (payoff first)
    in the opening beat. ADVISORY ONLY — this never holds a reel;
    reel_produce records it in the verdict so thin/over-long
    scripts are visible in run reports."""
    texts = []
    if script.get("hook_line"):
        texts.append(script["hook_line"])
    if script.get("news_summary"):
        texts.append(script["news_summary"])
    hs = script.get("hook_stat") or {}
    if hs.get("big"):
        texts.append(hs["big"])
    if hs.get("sub"):
        texts.append(hs["sub"])
    n_stats = 0
    for st in script.get("stats") or []:
        n_stats += 1
        texts.append(st.get("big", ""))
        texts.append(st.get("label", ""))
    n_bullets = 0
    for b in script.get("diaspora_bullets") or []:
        n_bullets += 1
        texts.append(b)
    if script.get("payoff"):
        texts.append(script["payoff"])
    words = sum(len(t.split()) for t in texts if t)
    # Visual states: one per scene, plus each additional stat card
    # and diaspora bullet the design reveals inside its scene.
    states = 6 + max(0, n_stats - 1) + max(0, n_bullets - 1)
    advisories = []
    if words > 95:
        advisories.append(
            f"script runs {words} spoken words — over the ~85–90 "
            "word guidance for a 35s reel; tighten the script "
            "rather than lengthening the reel")
    elif words < 55 and words > 0:
        advisories.append(
            f"script runs {words} spoken words — under the ~85–90 "
            "word guidance; the reel may feel thin")
    if states < 7:
        advisories.append(
            f"only {states} visual states — the guidance is 7–10 "
            "per 35s reel (add a stat or a bullet, not a scene)")
    if states > 11:
        advisories.append(
            f"{states} visual states — above the 7–10 guidance; "
            "the reel may feel rushed")
    if not (script.get("hook_line") or "").strip():
        advisories.append(
            "no hook_line — the first 3 seconds must open on the "
            "payoff/hook, never an intro slate")
    return {"spoken_words": words, "visual_states": states,
            "advisories": advisories}


# ── Caption planning ────────────────────────────────────────────
def scene_timings(manifest):
    """[(beat, start, duration)] in beat order, from the render
    manifest (v7 and v8 both record scenes with start/duration).
    Falls back to the locked BEATS arc for manifests without
    scene records (v6 rollback renders)."""
    scenes = (manifest or {}).get("scenes") or {}
    out = []
    for beat in BEAT_ORDER:
        sc = scenes.get(beat)
        if sc and "start" in sc and "duration" in sc:
            out.append((beat, float(sc["start"]),
                        float(sc["duration"])))
    if out:
        return out
    import reel_renderer
    return [(k, s, d) for k, s, d in reel_renderer.BEATS]


def _join_stat(big, label):
    big = (big or "").strip()
    label = (label or "").strip()
    if big and label:
        return f"{big} — {label}"
    return big or label


def caption_segments(script, manifest):
    """The caption-carrying text per beat, sliced into timed
    segments inside each scene. Returns [{beat, start, end,
    text}]. Multi-item beats (grid stats, diaspora bullets) get
    one segment per item, time-sliced in proportion to word
    count. CAPTION_SKIP_BEATS are omitted (see module docstring).
    """
    timings = dict((b, (s, d)) for b, s, d in scene_timings(manifest))
    segments = []

    def add(beat, text, start, end):
        text = re.sub(r"\s+", " ", (text or "")).strip()
        if text and end > start:
            segments.append({"beat": beat, "start": round(start, 3),
                             "end": round(end, 3), "text": text})

    def add_items(beat, items):
        if beat not in timings:
            return
        start, dur = timings[beat]
        items = [re.sub(r"\s+", " ", t).strip() for t in items
                 if t and t.strip()]
        if not items:
            return
        counts = [max(1, len(t.split())) for t in items]
        total = sum(counts)
        t = start
        for text, c in zip(items, counts):
            span = dur * c / total
            add(beat, text, t, t + span)
            t += span

    if "hook" in timings and "hook" not in CAPTION_SKIP_BEATS:
        s, d = timings["hook"]
        add("hook", script.get("hook_line"), s, s + d)
    if "hero" in timings and "hero" not in CAPTION_SKIP_BEATS:
        hs = script.get("hook_stat") or {}
        s, d = timings["hero"]
        add("hero", _join_stat(hs.get("big"), hs.get("sub")), s, s + d)
    if "grid" not in CAPTION_SKIP_BEATS:
        add_items("grid", [_join_stat(st.get("big"), st.get("label"))
                           for st in script.get("stats") or []])
    if "diaspora" not in CAPTION_SKIP_BEATS:
        add_items("diaspora", list(script.get("diaspora_bullets")
                                   or []))
    if "payoff" in timings and "payoff" not in CAPTION_SKIP_BEATS:
        s, d = timings["payoff"]
        add("payoff", script.get("payoff"), s, s + d)
    segments.sort(key=lambda s: s["start"])
    return segments


def chunk_words(text, max_words=CAPTION_MAX_WORDS):
    """Split text into balanced chunks of at most max_words
    words (never a 1-word orphan chunk when the text has more
    than max_words words: 6 words -> 3+3, 11 -> 4+4+3)."""
    words = (text or "").split()
    if not words:
        return []
    if len(words) <= max_words:
        return [" ".join(words)]
    n = math.ceil(len(words) / max_words)
    base, rem = divmod(len(words), n)
    chunks, i = [], 0
    for k in range(n):
        size = base + (1 if k < rem else 0)
        chunks.append(" ".join(words[i:i + size]))
        i += size
    return chunks


def plan_caption_events(segments):
    """Expand segments into word-timed chunk events:
    [{start, end, words: [...], word_starts: [...]}]. Chunk time
    is split across chunks in proportion to word count; inside a
    chunk each word gets an equal slice."""
    events = []
    for seg in segments:
        chunks = chunk_words(seg["text"])
        if not chunks:
            continue
        counts = [len(c.split()) for c in chunks]
        total = sum(counts)
        t = seg["start"]
        span_total = seg["end"] - seg["start"]
        for chunk, c in zip(chunks, counts):
            dur = span_total * c / total
            words = chunk.split()
            wd = dur / len(words)
            events.append({
                "beat": seg["beat"], "start": round(t, 3),
                "end": round(t + dur, 3), "words": words,
                "word_dur": wd})
            t += dur
    return events


# ── ASS / SRT rendering ─────────────────────────────────────────
_width_cache = {}


def _text_width_px(text, font_size):
    """Measured advance width of a caption line in the actual
    caption font (PIL), so over-wide chunks can be scaled down
    instead of overflowing the safe zone. Falls back to a
    per-character estimate when the font file is unavailable."""
    key = (text, font_size)
    if key in _width_cache:
        return _width_cache[key]
    width = None
    try:
        from PIL import ImageFont
        font = ImageFont.truetype(str(FONT_TTF), font_size)
        width = font.getlength(text)
    except Exception:
        width = None
    if width is None:
        width = len(text) * font_size * 0.54
    _width_cache[key] = width
    return width


def build_ass(events, path):
    """Write the karaoke ASS track: one dialogue event per word
    step; the active word is gold and popped to 112%, spoken
    words white, upcoming words dimmed. Chunks whose measured
    width exceeds the safe width are uniformly scaled down."""
    usable = CANVAS_W - 2 * CAPTION_MARGIN_LR - 40   # box padding
    lines = [
        "[Script Info]",
        "Title: The Videshi — reel captions (reel_finishing.py)",
        "ScriptType: v4.00+",
        f"PlayResX: {CANVAS_W}",
        f"PlayResY: {CANVAS_H}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        ("Format: Name, Fontname, Fontsize, PrimaryColour, "
         "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
         "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
         "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
         "MarginV, Encoding"),
        (f"Style: Caption,Inter,{CAPTION_FONT_SIZE},{WHITE_ASS},"
         f"{GOLD_ASS},{_ass_colour(NAVY_RGB)},{BOX_ASS},1,0,0,0,"
         f"100,100,0,0,3,16,10,2,{CAPTION_MARGIN_LR},"
         f"{CAPTION_MARGIN_LR},{CAPTION_MARGIN_V},1"),
        "",
        "[Events]",
        ("Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
         "MarginV, Effect, Text"),
    ]
    n_words = 0
    for ev in events:
        words = ev["words"]
        n_words += len(words)
        plain = " ".join(words)
        scale = 100
        w = _text_width_px(plain, CAPTION_FONT_SIZE)
        if w > usable:
            scale = max(78, int(100 * usable / w))
        pop = int(112 * scale / 100)
        for i, word in enumerate(words):
            start = ev["start"] + i * ev["word_dur"]
            end = start + ev["word_dur"]
            parts = []
            for j, wj in enumerate(words):
                esc = wj.replace("\\", "").replace("{", "").replace(
                    "}", "")
                if j < i:
                    parts.append("{\\c" + WHITE_ASS + "\\fscx"
                                 + str(scale) + "\\fscy" + str(scale)
                                 + "}" + esc)
                elif j == i:
                    parts.append("{\\c" + GOLD_ASS + "\\fscx"
                                 + str(pop) + "\\fscy" + str(pop)
                                 + "}" + esc)
                else:
                    parts.append("{\\c" + DIM_ASS + "\\fscx"
                                 + str(scale) + "\\fscy" + str(scale)
                                 + "}" + esc)
            lines.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},"
                f"Caption,,0,0,0,,{' '.join(parts)}")
    Path(path).write_text("\n".join(lines) + "\n")
    return {"events": sum(len(e["words"]) for e in events),
            "chunks": len(events)}


def build_srt(events, path):
    """Chunk-level sidecar SRT (plain text — the accessible
    companion to the burned-in karaoke track)."""
    lines = []
    for i, ev in enumerate(events, start=1):
        lines.append(str(i))
        lines.append(f"{_srt_time(ev['start'])} --> "
                     f"{_srt_time(ev['end'])}")
        lines.append(" ".join(ev["words"]))
        lines.append("")
    Path(path).write_text("\n".join(lines))
    return len(events)


# ── SFX synthesis (code-generated, no external samples) ─────────
def synth_whoosh(dur=0.45, sr=SR):
    """Band-swept noise whoosh: white noise through a resonant
    bandpass whose centre sweeps 400 -> 2600 -> 500 Hz, under a
    sin^2 amplitude envelope. Pure numpy; nothing sampled."""
    n = int(dur * sr)
    rng = np.random.default_rng(20261224)
    noise = rng.standard_normal(n)
    t = np.linspace(0.0, 1.0, n)
    freq = 400 + 2200 * np.sin(np.pi * t) ** 1.5
    # Two-pole resonant bandpass, coefficients updated in blocks
    # (block-constant coefficients are inaudible at 512-sample
    # blocks and keep this vectorised).
    out = np.zeros(n)
    y1 = y2 = 0.0
    block = 512
    q = 1.1
    for i in range(0, n, block):
        f0 = float(freq[min(i, n - 1)])
        w0 = 2 * math.pi * f0 / sr
        alpha = math.sin(w0) / (2 * q)
        b0 = alpha
        a0 = 1 + alpha
        b1, b2 = 0.0, -alpha
        a1, a2 = -2 * math.cos(w0), 1 - alpha
        seg = noise[i:i + block]
        res = np.empty(len(seg))
        for j, x in enumerate(seg):
            y = (b0 * x + b1 * y1 + b2 * y2
                 - a1 * y1 - a2 * y2) / a0
            y2 = y1
            y1 = y
            res[j] = y
        out[i:i + block] = res
    env = np.sin(np.pi * t) ** 2
    out = out * env
    peak = np.abs(out).max() or 1.0
    return (out / peak * 0.85).astype(np.float32)


def synth_stinger(dur=0.32, sr=SR):
    """Soft pitched accent: a sine partial stack gliding
    520 -> 780 Hz with a fast attack and exponential decay, plus
    a faint click transient. Used on the hook and the payoff."""
    n = int(dur * sr)
    t = np.arange(n) / sr
    freq = 520 + 260 * (1 - np.exp(-t * 18))
    phase = np.cumsum(2 * np.pi * freq / sr)
    tone = (np.sin(phase) * 0.7 + np.sin(2 * phase) * 0.22
            + np.sin(3 * phase) * 0.08)
    env = (1 - np.exp(-t * 90)) * np.exp(-t * 11)
    click = np.zeros(n)
    click[:int(0.006 * sr)] = np.linspace(0.5, 0.0,
                                          int(0.006 * sr))
    out = tone * env + click * np.exp(-t * 60)
    peak = np.abs(out).max() or 1.0
    return (out / peak * 0.8).astype(np.float32)


def ensure_sfx_library(log=print):
    """The vetted local SFX set: two code-synthesized files,
    generated on first use and stored in assets/sfx/. They are
    original programmatic synthesis (this module) — no external
    samples, no licence encumbrance. Returns {name: Path}."""
    SFX_DIR.mkdir(parents=True, exist_ok=True)
    specs = {"whoosh.wav": synth_whoosh, "stinger.wav": synth_stinger}
    out = {}
    for name, fn in specs.items():
        p = SFX_DIR / name
        if not p.exists():
            samples = fn()
            _write_wav(p, samples)
            log(f"   sfx: synthesized {name} (code-generated, "
                "no external samples)")
        out[name] = p
    return out


def _write_wav(path, samples, sr=SR):
    """Float mono -> 16-bit stereo WAV."""
    pcm = np.clip(samples, -1.0, 1.0)
    pcm16 = (pcm * 32767).astype(np.int16)
    stereo = np.repeat(pcm16[:, None], 2, axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(stereo.tobytes())


def _read_wav(path):
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        frames = w.readframes(w.getnframes())
    arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) \
        / 32768.0
    if ch == 2:
        arr = arr.reshape(-1, 2).mean(axis=1)
    return arr, sr


def build_sfx_track(duration, timings, out_path, log=print):
    """Assemble the SFX bus for one reel: a whoosh centred on
    every scene boundary, a stinger on the hook and the payoff.
    Returns the event list [{t, kind}] for the manifest."""
    lib = ensure_sfx_library(log=log)
    whoosh, _ = _read_wav(lib["whoosh.wav"])
    stinger, _ = _read_wav(lib["stinger.wav"])
    track = np.zeros(int(duration * SR) + SR, dtype=np.float32)
    events = []

    def place(samples, at, gain, kind):
        i0 = int(at * SR)
        if i0 < 0:
            samples = samples[-i0:]
            i0 = 0
        i1 = min(len(track), i0 + len(samples))
        if i1 <= i0:
            return
        track[i0:i1] += samples[:i1 - i0] * gain
        events.append({"t": round(at, 2), "kind": kind})

    beats = {b: (s, d) for b, s, d in timings}
    for beat, (start, _d) in beats.items():
        if start > 0.05:
            place(whoosh, start - len(whoosh) / SR / 2, 0.55,
                  "whoosh")
    if "hook" in beats:
        place(stinger, beats["hook"][0] + 0.05, 0.4, "stinger")
    if "payoff" in beats:
        place(stinger, beats["payoff"][0] + 0.03, 0.45, "stinger")
    track = track[:int(duration * SR)]
    _write_wav(out_path, track)
    events.sort(key=lambda e: e["t"])
    return events


# ── Audio finishing: duck, mix, master, measure ─────────────────
def _run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"command failed ({cmd[0]}): "
                           f"{(r.stderr or '')[-500:]}")
    return r


def measure_loudness(audio_path):
    """Integrated loudness + true peak of a file, measured with
    FFmpeg's loudnorm analysis pass. Returns {integrated_lufs,
    true_peak_dbtp, lra_lu, thresh_lufs} as floats."""
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(audio_path),
         "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        capture_output=True, text=True)
    m = re.search(r"\{\s*\"input_i\".*?\}", r.stderr, re.S)
    if not m:
        raise RuntimeError("loudnorm measurement produced no JSON")
    d = json.loads(m.group(0))
    return {"integrated_lufs": float(d["input_i"]),
            "true_peak_dbtp": float(d["input_tp"]),
            "lra_lu": float(d["input_lra"]),
            "thresh_lufs": float(d["input_thresh"]),
            "_raw": d}


def finish_audio(video_path, sfx_path, workdir):
    """Duck the rendered bed under the SFX bus, mix, master with
    two-pass loudnorm, and measure the result. Returns
    (mastered_wav_path, loudness_dict)."""
    workdir = Path(workdir)
    bed = workdir / "fin-bed.wav"
    _run(["ffmpeg", "-y", "-v", "error", "-i", str(video_path),
          "-vn", "-c:a", "pcm_s16le", "-ar", str(SR), str(bed)])
    mix = workdir / "fin-mix.wav"
    fc = ("[1:a]asplit=2[sfxkey][sfxmix];"
          "[0:a][sfxkey]sidechaincompress=threshold=0.02:ratio=8:"
          "attack=10:release=400:makeup=1[ducked];"
          "[ducked][sfxmix]amix=inputs=2:duration=first:"
          "normalize=0[mout]")
    _run(["ffmpeg", "-y", "-v", "error", "-i", str(bed),
          "-i", str(sfx_path), "-filter_complex", fc,
          "-map", "[mout]", "-c:a", "pcm_s16le", str(mix)])
    # Pre-limit: the bed+SFX crest (TP − integrated ≈ 17 dB) is
    # wider than the target window (12.5 dB), so loudnorm alone
    # falls back to dynamic mode and lands ~0.8 LU short of the
    # target. A gentle limiter pass first (only the SFX
    # transients reach it) narrows the crest enough for the
    # measured loudnorm pass to land on target — verified on the
    # 2026-12-23 King render: −14.2 LUFS / −1.42 dBTP vs
    # −14.75 / −1.43 un-limited.
    limited = workdir / "fin-mix-limited.wav"
    _run(["ffmpeg", "-y", "-v", "error", "-i", str(mix),
          "-af", "alimiter=limit=0.45:attack=5:release=50:"
          "level=false", "-c:a", "pcm_s16le", str(limited)])
    measured = measure_loudness(limited)["_raw"]
    mastered = workdir / "fin-mastered.wav"
    ln = (f"loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:"
          f"measured_I={measured['input_i']}:"
          f"measured_TP={measured['input_tp']}:"
          f"measured_LRA={measured['input_lra']}:"
          f"measured_thresh={measured['input_thresh']}:"
          f"offset={measured['target_offset']}:linear=true")
    _run(["ffmpeg", "-y", "-v", "error", "-i", str(limited),
          "-af", ln, "-c:a", "pcm_s16le", "-ar", "48000",
          str(mastered)])
    return mastered


def _escape_filter_path(p):
    return str(p).replace("\\", "/").replace(":", "\\:") \
        .replace("'", "\\'")


# ── The finishing stage ─────────────────────────────────────────
def finish_reel(video_path, script, manifest, outdir, log=print):
    """Apply captions + sound design + mastering to a rendered
    reel. Writes captions.ass / captions.srt beside the render,
    produces <stem>-finished.mp4 in outdir, and returns the
    finishing record for the manifest. Raises on failure — the
    caller decides the fallback (see module docstring)."""
    video_path = Path(video_path)
    outdir = Path(outdir)
    timings = scene_timings(manifest)
    duration = float((manifest or {}).get("duration_s")
                     or sum(d for _b, _s, d in timings) or 35.0)

    segments = caption_segments(script, manifest)
    events = plan_caption_events(segments)
    ass_path = outdir / "captions.ass"
    srt_path = outdir / "captions.srt"
    ass_info = build_ass(events, ass_path)
    n_srt = build_srt(events, srt_path)
    skipped = sorted(set(b for b, _s, _d in timings)
                     - set(s["beat"] for s in segments))
    log(f"   finishing: captions — {ass_info['chunks']} chunks, "
        f"{ass_info['events']} word events"
        + (f"; not captioned (printed text carries it): "
           f"{', '.join(skipped)}" if skipped else ""))

    sfx_path = outdir / "fin-sfx.wav"
    sfx_events = build_sfx_track(duration, timings, sfx_path,
                                  log=log)
    log(f"   finishing: sfx — {len(sfx_events)} events "
        f"({', '.join(e['kind'] for e in sfx_events)})")

    mastered = finish_audio(video_path, sfx_path, outdir)
    finished = outdir / f"{video_path.stem}-finished.mp4"
    vf = (f"ass={_escape_filter_path(ass_path)}"
          f":fontsdir={_escape_filter_path(FONT_DIR)}")
    _run(["ffmpeg", "-y", "-v", "error", "-i", str(video_path),
          "-i", str(mastered), "-vf", vf,
          "-map", "0:v:0", "-map", "1:a:0",
          "-c:v", "libx264", "-preset", "medium", "-crf", "19",
          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
          "-ar", "48000", "-movflags", "+faststart",
          str(finished)])
    loud = measure_loudness(finished)
    record = {
        "applied": True,
        "video": str(finished),
        "captions": {
            "ass": str(ass_path), "srt": str(srt_path),
            "chunks": ass_info["chunks"],
            "word_events": ass_info["events"],
            "srt_entries": n_srt,
            "beats_captioned": sorted(set(
                s["beat"] for s in segments)),
            "beats_not_captioned": skipped,
            "timing_source": "script text + manifest scene "
                             "timings (no narration track "
                             "exists to align to)",
        },
        "sfx": {
            "events": sfx_events,
            "library": "code-synthesized (reel_finishing.py "
                       "synth_whoosh/synth_stinger) — no "
                       "external samples",
            "ducking": "sidechaincompress keyed on the SFX bus "
                       "(threshold 0.02, ratio 8, attack 10ms, "
                       "release 400ms)",
        },
        "loudness": {
            "integrated_lufs": loud["integrated_lufs"],
            "true_peak_dbtp": loud["true_peak_dbtp"],
            "lra_lu": loud["lra_lu"],
            "target": {"integrated_lufs": TARGET_I,
                       "true_peak_dbtp": TARGET_TP},
            "gated": False,
        },
    }
    log(f"   finishing: mastered — {loud['integrated_lufs']:.1f} "
        f"LUFS integrated, {loud['true_peak_dbtp']:.1f} dBTP "
        f"(target {TARGET_I} / {TARGET_TP}, measured not gated)")
    return record


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--video", required=True)
    ap.add_argument("--script", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--outdir", required=True)
    args = ap.parse_args()
    script = json.loads(Path(args.script).read_text())
    manifest = json.loads(Path(args.manifest).read_text())
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    record = finish_reel(args.video, script, manifest, outdir)
    manifest["finishing"] = record
    manifest["video"] = record["video"]
    Path(args.manifest).write_text(json.dumps(manifest, indent=2))
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
