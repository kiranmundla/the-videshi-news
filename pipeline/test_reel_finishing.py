#!/usr/bin/env python3
"""Tests for the reel finishing stage (reel_finishing.py, added
2026-12-24): word-level animated captions (ASS + SRT), code-
synthesized SFX, ducking/loudnorm mastering maths, and the
advisory script metrics. No network. The end-to-end finish test
runs only when the 2026-12-23 King sample render is present.
Run: python3 -u test_reel_finishing.py
"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel_finishing as F

PIPELINE_DIR = Path(__file__).resolve().parent
KING = (PIPELINE_DIR / "reel-runs"
        / "2026-12-23-king-advance-bookings-cross-rs-55-crore"
          "-shah-rukh-khan")

PASSED = 0
FAILED = 0


def check(name, fn):
    global PASSED, FAILED
    try:
        fn()
        PASSED += 1
        print(f"  PASS  {name}")
    except Exception as e:  # noqa: BLE001 - test runner
        FAILED += 1
        print(f"  FAIL  {name}: {type(e).__name__}: {e}")


def king_script_manifest():
    script = json.loads((KING / "script.json").read_text())
    manifest = json.loads(
        (KING / "output" / "render-manifest.json").read_text())
    return script, manifest


def t_chunk_balancing():
    assert F.chunk_words("") == []
    assert F.chunk_words("one two") == ["one two"]
    assert F.chunk_words("a b c d") == ["a b c d"]
    six = F.chunk_words("a b c d e f")
    assert [len(c.split()) for c in six] == [3, 3], six
    eleven = F.chunk_words(" ".join(f"w{i}" for i in range(11)))
    sizes = [len(c.split()) for c in eleven]
    assert max(sizes) <= 5 and min(sizes) >= 3, sizes
    assert sum(sizes) == 11
    twenty = F.chunk_words(" ".join(f"w{i}" for i in range(20)))
    assert all(len(c.split()) == 5 for c in twenty), twenty


def t_segments_king():
    script, manifest = king_script_manifest()
    segs = F.caption_segments(script, manifest)
    beats = [s["beat"] for s in segs]
    assert "news" not in beats, beats          # printed paragraph
    assert beats[0] == "hook" and segs[0]["start"] == 0.0
    assert segs[0]["text"] == script["hook_line"]
    grid = [s for s in segs if s["beat"] == "grid"]
    assert len(grid) == 3, grid
    assert all(16.0 <= s["start"] and s["end"] <= 23.0
               for s in grid)
    dia = [s for s in segs if s["beat"] == "diaspora"]
    assert len(dia) == 2, dia
    assert segs[-1]["beat"] == "payoff"
    assert segs[-1]["end"] == 35.0
    # Segments never overlap and stay inside the reel.
    for a, b in zip(segs, segs[1:]):
        assert a["end"] <= b["start"] + 1e-6, (a, b)


def t_events_word_timing():
    script, manifest = king_script_manifest()
    segs = F.caption_segments(script, manifest)
    events = F.plan_caption_events(segs)
    total_words = sum(len(s["text"].split()) for s in segs)
    assert sum(len(e["words"]) for e in events) == total_words
    assert all(len(e["words"]) <= 5 for e in events)
    prev_end = 0.0
    for e in events:
        assert e["start"] >= prev_end - 1e-6
        assert abs(e["end"] - e["start"]
                   - e["word_dur"] * len(e["words"])) < 0.01
        prev_end = e["end"]
    assert events[-1]["end"] <= 35.0 + 1e-6


def t_ass_and_srt():
    script, manifest = king_script_manifest()
    events = F.plan_caption_events(
        F.caption_segments(script, manifest))
    with tempfile.TemporaryDirectory() as td:
        ass = Path(td) / "captions.ass"
        info = F.build_ass(events, ass)
        text = ass.read_text()
        assert "PlayResX: 1080" in text
        assert "PlayResY: 1920" in text
        assert F.GOLD_ASS in text               # gold active word
        assert text.count("Dialogue:") == info["events"]
        assert info["events"] == sum(len(e["words"])
                                     for e in events)
        srt = Path(td) / "captions.srt"
        n = F.build_srt(events, srt)
        stext = srt.read_text()
        assert n == len(events)
        assert stext.count(" --> ") == len(events)
        # Chunk-level entries: the hook line appears as its
        # chunks, not as one contiguous line.
        assert "KING ADVANCE BOOKINGS CROSS" in stext
        assert "RS 55 CRORE" in stext


def t_sfx_synthesis():
    whoosh = F.synth_whoosh()
    assert len(whoosh) == int(0.45 * F.SR)
    assert np.abs(whoosh).max() > 0.5           # not silent
    # Envelope: energy concentrated mid-file, quiet at the ends.
    third = len(whoosh) // 3
    e_mid = float(np.abs(whoosh[third:2 * third]).mean())
    e_end = float(np.abs(whoosh[-third // 2:]).mean())
    assert e_mid > e_end, (e_mid, e_end)
    sting = F.synth_stinger()
    assert len(sting) == int(0.32 * F.SR)
    assert np.abs(sting).max() > 0.4
    # Deterministic (fixed seed): identical on re-synthesis.
    assert np.array_equal(whoosh, F.synth_whoosh())


def t_sfx_track_events():
    timings = [("hook", 0.0, 4.0), ("news", 4.0, 6.0),
               ("hero", 10.0, 6.0), ("grid", 16.0, 7.0),
               ("diaspora", 23.0, 7.0), ("payoff", 30.0, 5.0)]
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "sfx.wav"
        events = F.build_sfx_track(35.0, timings, out,
                                   log=lambda *a: None)
        kinds = [e["kind"] for e in events]
        assert kinds.count("whoosh") == 5, events   # 5 boundaries
        assert kinds.count("stinger") == 2, events  # hook + payoff
        samples, sr = F._read_wav(out)
        assert sr == F.SR
        assert abs(len(samples) / sr - 35.0) < 0.05
        # Energy near the 10s boundary (whoosh centred there).
        seg = samples[int(9.8 * sr):int(10.2 * sr)]
        assert float(np.abs(seg).max()) > 0.2


def t_loudness_measurement():
    # A -20 dBFS sine must measure near -20 LUFS integrated.
    sr = F.SR
    t = np.arange(sr * 3) / sr
    tone = (np.sin(2 * np.pi * 1000 * t) * 0.1).astype(np.float32)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "tone.wav"
        F._write_wav(p, tone)
        m = F.measure_loudness(p)
        assert -21.5 < m["integrated_lufs"] < -18.5, m
        assert m["true_peak_dbtp"] < -15.0, m


def t_script_metrics():
    script, _m = king_script_manifest()
    met = F.script_metrics(script)
    assert met["visual_states"] == 9, met       # 6 + 2 stats + 1 bullet
    assert met["spoken_words"] == 105, met
    assert any("85–90" in a for a in met["advisories"]), met
    short = {"hook_line": "BIG WIN FOR INDIA", "news_summary":
             "A short summary of events today.",
             "hook_stat": {"big": "5", "sub": "things happened"},
             "stats": [{"big": "1", "label": "one thing"}],
             "diaspora_bullets": ["One bullet for the diaspora"],
             "payoff": "That is the story."}
    met2 = F.script_metrics(short)
    assert met2["visual_states"] == 6, met2
    assert any("visual states" in a for a in met2["advisories"])
    nohook = dict(short)
    nohook["hook_line"] = ""
    assert any("hook_line" in a
               for a in F.script_metrics(nohook)["advisories"])


def t_finish_end_to_end():
    video = (KING / "output"
             / "king-advance-bookings-cross-rs-55-crore"
               "-shah-rukh-khan.mp4")
    if not video.exists():
        print("    (skipped — King sample render not present)")
        return
    script, manifest = king_script_manifest()
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        rec = F.finish_reel(video, script, manifest, out,
                            log=lambda *a: None)
        finished = Path(rec["video"])
        assert finished.exists()
        assert (out / "captions.ass").exists()
        assert (out / "captions.srt").exists()
        loud = rec["loudness"]
        # Mastering lands near the target (not a gate — a sanity
        # band around the two-pass loudnorm result).
        assert -15.5 < loud["integrated_lufs"] < -13.0, loud
        assert loud["true_peak_dbtp"] <= -1.0, loud
        assert loud["gated"] is False
        assert rec["captions"]["beats_not_captioned"] == ["news"]
        assert len(rec["sfx"]["events"]) == 7


def main():
    tests = [
        ("chunk balancing (3–5 words, no orphans)",
         t_chunk_balancing),
        ("caption segments from the King script", t_segments_king),
        ("word timing inside chunks", t_events_word_timing),
        ("ASS karaoke + SRT sidecar", t_ass_and_srt),
        ("SFX synthesis (whoosh/stinger)", t_sfx_synthesis),
        ("SFX track assembly + event list", t_sfx_track_events),
        ("loudness measurement on a known tone",
         t_loudness_measurement),
        ("script metrics + advisories", t_script_metrics),
        ("end-to-end finish of the King render",
         t_finish_end_to_end),
    ]
    for name, fn in tests:
        check(name, fn)
    print(f"\n{PASSED} passed, {FAILED} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
