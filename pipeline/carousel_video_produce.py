#!/usr/bin/env python3
"""
carousel_video_produce.py — gate-chain driver for carousel videos.

The carousel-video format (Kiran, 2026-12-29) turns an article's
Instagram carousel cards into a vertical video with Ken Burns
motion + music. Kiran approved wiring the format into the gated
pipeline properly (2026-12-29, declining a one-off gate bypass):
this driver is the carousel-video sibling of reel_produce.py. It
runs the SAME gates, unmodified, and writes a verdict.json in the
exact schema reel_publish.py consumes:

    gate 1: reel_factcheck.run_gate — every on-screen card text
            checked against the article (deterministic numbers /
            names + GPT-4o-mini verification), same as reels.
    gate 2: reel_frame_qa.run_qa — computed pixel QA on the
            rendered MP4, same as reels.

A failure at any stage = status "held", the stage and failing
checks named, and the chain stops. This driver never uploads —
reel_publish.py is the single publisher and consumes a "ready"
verdict.

SCRIPT MAPPING (carousel manifest -> reel script claim fields).
The fact-check claim inventory is every factual string the video
puts on screen. For a carousel video those are the card texts in
the carousel build manifest (pipeline/.state/carousels/<slug>/
manifest.json): the cover headline -> hook_line, the first body
card -> news_summary, the remaining body cards ->
diaspora_bullets. Two on-screen strings are NOT claims and are
excluded, mirroring reel_factcheck.TEMPLATE_OWNED:
  * the kicker — carousel_builder.py derives it mechanically
    from the article's category (it is the category label, the
    same string on every card: template chrome, not a claim);
  * the end card — brand line + "Full story at thevideshi.com"
    ("the videshi" / "thevideshi.com" are TEMPLATE_OWNED).
key_entities come from the article's own tags in the build
manifest (proper-name tags only).

FRAME QA PRECONDITIONS. reel_frame_qa.run_qa measures a video
through the v6 renderer's artifact set: a render-manifest.json
carrying photo/face/scenes, a text-free background.jpg plate and
per-beat overlay-<beat>.png files, all warped through the
renderer's Ken Burns model (zoom_at over TOTAL seconds), plus a
technical check requiring the video duration to sit within
2.0 s of reel_renderer.TOTAL. The carousel renderer (cards ->
moving-crop segments -> xfade) emits none of those artifacts and
its motion is not the renderer's zoom model, so QA inputs cannot
be assembled truthfully for a carousel video today. This driver
therefore audits the preconditions BEFORE invoking run_qa: if
the duration is outside the technical window or no genuine
renderer manifest exists for the video, the verdict is HELD at
stage "frame_qa" with each failed precondition named — it never
fabricates a manifest, plate or overlays to make the numbers
come out. When a future carousel render emits a real manifest
(pass --qa-manifest), run_qa is invoked on it unmodified.

Usage:
  set -a; source ~/workspace/.env.supabase; source ~/workspace/.env.openai; set +a
  python3 -u carousel_video_produce.py --slug <article-slug> \
      --video /path/to/master.mp4 --outdir <dir> \
      [--carousel-manifest <manifest.json>] [--qa-manifest <json>] \
      [--no-llm]

Exit codes: 0 ready · 1 held · 4 input/config error.
"""
import argparse, json, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel_factcheck
import reel_frame_qa
from reel_renderer import TOTAL as RENDERER_TOTAL, W, H

PIPELINE_DIR = Path(__file__).resolve().parent
CAROUSEL_STATE = PIPELINE_DIR / ".state" / "carousels"
# reel_frame_qa.py technical check: abs(duration - TOTAL) <= 2.0
QA_DURATION_TOLERANCE = 2.0


def ffprobe(video):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format",
         "-of", "json", str(video)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr[-300:]}")
    return json.loads(r.stdout)


def build_script(carousel_manifest):
    """Carousel build manifest -> the reel-script claim mapping
    documented in the module docstring. Returns (script, cards)
    where cards is the manifest's card list (for the report)."""
    cards = carousel_manifest.get("cards") or []
    cover = next((c for c in cards if c.get("type") == "cover"), {})
    body_texts = [c["text"] for c in cards
                  if c.get("type") in ("photo", "text")
                  and (c.get("text") or "").strip()]
    script = {
        "format": "carousel-video",
        "hook_line": cover.get("headline")
                     or carousel_manifest.get("headline"),
        "news_summary": body_texts[0] if body_texts else None,
        "diaspora_bullets": body_texts[1:],
        # Proper-name tags only (the story's key entities, from
        # the article's own tags as recorded in the build
        # manifest); checked wholesale by the fact-check gate.
        "key_entities": [t for t in carousel_manifest.get("tags") or []
                         if t[:1].isupper()],
        "youtube_title": carousel_manifest.get("headline"),
    }
    return script, cards


def qa_preconditions(video, qa_manifest):
    """Audit whether reel_frame_qa.run_qa can measure THIS video
    truthfully. Returns (problems, probe): problems is a list of
    failed-precondition strings (empty = run_qa may be invoked);
    probe is the measured technical facts. Nothing here is
    invented: duration/dimensions/audio come from ffprobe of the
    actual file, and the manifest check looks for the real
    renderer artifacts run_qa opens (background.jpg plate,
    overlay-<beat>.png per scene, photo/face/scenes keys)."""
    problems = []
    probe = ffprobe(video)
    vstreams = [s for s in probe["streams"]
                if s["codec_type"] == "video"]
    astreams = [s for s in probe["streams"]
                if s["codec_type"] == "audio"]
    dur = float(probe["format"]["duration"])
    facts = {"duration_s": round(dur, 2),
             "width": vstreams[0]["width"] if vstreams else None,
             "height": vstreams[0]["height"] if vstreams else None,
             "audio_streams": len(astreams),
             "renderer_total_s": RENDERER_TOTAL,
             "qa_duration_tolerance_s": QA_DURATION_TOLERANCE}
    if not vstreams or facts["width"] != W or facts["height"] != H:
        problems.append(
            f"technical: video is {facts['width']}x{facts['height']}, "
            f"reel_frame_qa requires {W}x{H}")
    if abs(dur - RENDERER_TOTAL) > QA_DURATION_TOLERANCE:
        problems.append(
            f"technical: duration {dur:.1f}s is outside "
            f"reel_frame_qa's window (reel_renderer.TOTAL "
            f"{RENDERER_TOTAL:.0f}s ± {QA_DURATION_TOLERANCE:.0f}s) — "
            "the frame QA technical check fails this artifact by "
            "construction; the carousel format's per-card pacing "
            "(~2.8s/card) is not the reels' locked 35s arc")
    if not astreams:
        problems.append("technical: no audio stream")
    if qa_manifest is None:
        problems.append(
            "qa_inputs: no renderer manifest exists for this video "
            "(reel_frame_qa.run_qa requires a render-manifest.json "
            "with photo/face/scenes plus background.jpg and "
            "overlay-<beat>.png artifacts warped through the "
            "renderer's zoom model; the carousel renderer emits "
            "cards and segments only, and its moving-crop motion "
            "is not that zoom model — assembling those inputs "
            "would fabricate the QA evidence)")
    else:
        mdir = Path(qa_manifest).resolve().parent
        try:
            manifest = json.loads(Path(qa_manifest).read_text())
            for key in ("photo", "face", "scenes"):
                if key not in manifest:
                    problems.append(
                        f"qa_inputs: manifest lacks '{key}'")
            if not (mdir / "background.jpg").exists():
                problems.append(
                    "qa_inputs: background.jpg plate missing "
                    "beside the manifest")
            for beat in (manifest.get("scenes") or {}):
                if not (mdir / f"overlay-{beat}.png").exists():
                    problems.append(
                        f"qa_inputs: overlay-{beat}.png missing "
                        "beside the manifest")
        except Exception as e:
            problems.append(f"qa_inputs: manifest unreadable: {e}")
    return problems, facts


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--slug", required=True)
    ap.add_argument("--video", required=True,
                    help="the rendered carousel video (MP4)")
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--carousel-manifest", default=None,
                    help="carousel build manifest.json (default: "
                         "pipeline/.state/carousels/<slug>/"
                         "manifest.json)")
    ap.add_argument("--qa-manifest", default=None,
                    help="a genuine reel-renderer manifest for "
                         "this video, if one exists")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    verdict = {"driver": "carousel_video_produce.py",
               "format": "carousel-video",
               "status": "held", "stage": None}

    def finish(code):
        (outdir / "verdict.json").write_text(json.dumps(verdict,
                                                        indent=2))
        print(json.dumps(verdict, indent=2))
        return code

    # ── Load inputs ─────────────────────────────────────────────
    video = Path(args.video)
    if not video.exists():
        print(f"🚫 video not found: {video}", file=sys.stderr)
        verdict["stage"] = "input"
        return finish(4)
    manifest_path = Path(args.carousel_manifest) if \
        args.carousel_manifest else \
        CAROUSEL_STATE / args.slug / "manifest.json"
    if not manifest_path.exists():
        print(f"🚫 carousel manifest not found: {manifest_path}",
              file=sys.stderr)
        verdict["stage"] = "input"
        return finish(4)
    carousel_manifest = json.loads(manifest_path.read_text())
    try:
        article = reel_factcheck.fetch_article_by_slug(args.slug)
    except Exception as e:
        print(f"🚫 article load failed: {e}", file=sys.stderr)
        verdict["stage"] = "input"
        return finish(4)
    slug = article.get("slug") or args.slug
    verdict.update({"article_slug": slug, "name": slug,
                    "video": str(video.resolve())})
    # reel_publish.resolve_inputs reads the script and the
    # article.json beside it — place both in the outdir.
    script, _cards = build_script(carousel_manifest)
    script_path = outdir / "script.json"
    script_path.write_text(json.dumps(script, indent=2))
    (outdir / "article.json").write_text(json.dumps(article,
                                                    indent=2))
    verdict["script"] = str(script_path.resolve())
    verdict["carousel_manifest"] = str(manifest_path)
    print(f"🎬 {slug} — carousel-video gate chain")
    print(f"   claims: hook_line + news_summary + "
          f"{len(script['diaspora_bullets'])} card texts; "
          f"key_entities: {script['key_entities']}")

    # ── Gate 1: fact-check (unmodified) ─────────────────────────
    print("── gate 1/2: fact-check (reel_factcheck.run_gate)")
    fc = reel_factcheck.run_gate(script, article,
                                 use_llm=not args.no_llm)
    (outdir / "factcheck-report.json").write_text(json.dumps(fc,
                                                            indent=2))
    verdict["factcheck"] = {
        "verdict": fc["verdict"], "held_claims": fc["held_claims"],
        "llm_cost_usd": fc["llm"]["cost_usd"]}
    if fc["verdict"] != "pass":
        verdict["stage"] = "factcheck"
        print(f"🚫 HELD at fact-check: {fc['held_claims']}",
              file=sys.stderr)
        return finish(1)
    print("   ✅ all claims grounded")

    # ── Gate 2: frame QA (reel_frame_qa.run_qa, unmodified) ─────
    print("── gate 2/2: frame QA (reel_frame_qa.run_qa)")
    problems, facts = qa_preconditions(video, args.qa_manifest)
    verdict["qa_preconditions"] = {"facts": facts,
                                   "problems": problems}
    if problems:
        verdict["stage"] = "frame_qa"
        verdict["qa"] = {"score": None, "passed": False,
                         "failing_checks": problems}
        for p in problems:
            print(f"🚫 frame QA cannot pass: {p}", file=sys.stderr)
        return finish(1)
    try:
        qa = reel_frame_qa.run_qa(video, args.qa_manifest,
                                  outdir / "qa")
    except Exception as e:
        verdict["stage"] = "frame_qa_error"
        verdict["detail"] = str(e)[:500]
        print(f"🚫 QA could not run: {e}", file=sys.stderr)
        return finish(1)
    (outdir / "qa-report.json").write_text(json.dumps(qa, indent=2))
    verdict["qa"] = {"score": qa["qa_score"],
                     "passed": qa["qa_passed"],
                     "failing_checks": qa["failing_checks"]}
    if not qa["qa_passed"]:
        verdict["stage"] = "frame_qa"
        print(f"🚫 HELD at frame QA (score {qa['qa_score']}): "
              f"{qa['failing_checks']}", file=sys.stderr)
        return finish(1)

    verdict["status"] = "ready"
    verdict["stage"] = "complete"
    print(f"✅ READY — fact-check ✓ · frame QA "
          f"{qa['qa_score']}/10 · {video}")
    return finish(0)


if __name__ == "__main__":
    sys.exit(main())
