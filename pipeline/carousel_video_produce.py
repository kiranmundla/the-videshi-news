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
    gate 2: carousel_frame_qa.run_qa — computed pixel QA on the
            rendered MP4 through the carousel format's own motion
            model (the sibling module Kiran approved 2026-12-29
            after reel_frame_qa proved structurally unable to
            grade this format: it requires the v6 reel renderer's
            manifest/plate/overlay artifacts and its ~35 s arc).
            Same pass bar: all hard checks + score >= 7.0. The
            verdict records the QA module in qa.module /
            qa_module so the provenance is never ambiguous, and
            reel_publish.check_verdict accepts the verdict
            unmodified (it reads only status / factcheck / qa
            score+passed / video / article_slug).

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
key_entities are the article's proper-name tags that appear
VERBATIM in the article's headline/subheadline/body. The gate
grounds every key entity wholesale against the article text, so
the mapping must apply the same test: a capitalized tag that
appears nowhere in the article (e.g. the topic tag "Jammu and
Kashmir weather") is not a named entity of the story and is
excluded. (First run, 2026-12-29: all five card texts passed and
the run held on exactly that tag.)

FRAME QA INPUT. carousel_frame_qa grades the video against the
QA plan the carousel renderer emits (qa-plan.json beside the
carousel manifest: per-card PNG, offset, duration, and motion —
kind / z0 / z1 / fy — plus canvas, output size, fps, fade, total
duration). Without a plan there is nothing truthful to grade
against, so the verdict is HELD at stage "frame_qa" — the driver
never invents one. The driver also validates the plan itself:
a card whose motion gives the crop window zero travel under the
renderer's effective crop model (window size fixed by z0, x/y
clamped to its slack — e.g. a zoomin from z0=1.000) would render
pixel-static, so the verdict is HELD naming those cards before
the QA runs; the QA's motion checks remain the backstop.

Usage:
  set -a; source ~/workspace/.env.supabase; source ~/workspace/.env.openai; set +a
  python3 -u carousel_video_produce.py --slug <article-slug> \
      --video /path/to/master.mp4 --outdir <dir> \
      [--carousel-manifest <manifest.json>] [--qa-plan <json>] \
      [--no-llm]

Exit codes: 0 ready · 1 held · 4 input/config error.
"""
import argparse, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel_factcheck
import carousel_frame_qa

PIPELINE_DIR = Path(__file__).resolve().parent
CAROUSEL_STATE = PIPELINE_DIR / ".state" / "carousels"


def zero_travel_cards(plan):
    """Card indices in a renderer qa-plan whose motion cannot move
    the crop window. Under the renderer's effective crop model the
    window SIZE is fixed by z0 and x/y clamp to its actual slack,
    so a zoomin from z0=1.000 (or any z0=z1=1.000 plan) renders
    pixel-static — the defect that held the first gated carousel
    run at frame QA (motion:card1 / motion:card4). Catching it here
    names the broken plan instead of grading a frozen render; the
    frame QA's own motion checks remain the backstop. Mirrors
    build_sample_v2.window_rect / carousel_frame_qa's model."""
    try:
        cw, ch = plan["canvas"]
    except Exception:
        return []
    bad = []
    for card in plan.get("cards") or []:
        m = card.get("motion") or {}
        try:
            z0, z1, fy = float(m["z0"]), float(m["z1"]), float(m["fy"])
            kind = m["kind"]
        except Exception:
            continue
        w, h = cw / z0, ch / z0
        slack_x, slack_y = cw - w, ch - h

        def corner(e):
            z = z0 + (z1 - z0) * e
            rsx, rsy = cw - cw / z, ch - ch / z
            if kind in ("zoomin", "zoomout"):
                x = rsx * 0.5
            elif kind == "pan_lr":
                x = rsx * e
            elif kind == "pan_rl":
                x = rsx * (1 - e)
            else:
                x = 0.0
            return (min(max(x, 0.0), slack_x),
                    min(max(rsy * fy, 0.0), slack_y))

        (x0, y0), (x1, y1) = corner(0.0), corner(1.0)
        if abs(x1 - x0) + abs(y1 - y0) < 4.0:
            bad.append(card.get("index"))
    return bad


def build_script(carousel_manifest, article):
    """Carousel build manifest + article -> the reel-script claim
    mapping documented in the module docstring. Returns (script,
    cards) where cards is the manifest's card list (for the
    report). key_entities: proper-name tags that appear verbatim
    in the article's headline/subheadline/body — the same
    grounding test the fact-check gate applies wholesale."""
    cards = carousel_manifest.get("cards") or []
    cover = next((c for c in cards if c.get("type") == "cover"), {})
    body_texts = [c["text"] for c in cards
                  if c.get("type") in ("photo", "text")
                  and (c.get("text") or "").strip()]
    article_text = "\n".join(str(article.get(f) or "") for f in
                             ("headline", "subheadline", "body"))
    script = {
        "format": "carousel-video",
        "hook_line": cover.get("headline")
                     or carousel_manifest.get("headline"),
        "news_summary": body_texts[0] if body_texts else None,
        "diaspora_bullets": body_texts[1:],
        "key_entities": [t for t in carousel_manifest.get("tags") or []
                         if t[:1].isupper() and t in article_text],
        "youtube_title": carousel_manifest.get("headline"),
    }
    return script, cards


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
    ap.add_argument("--qa-plan", default=None,
                    help="the carousel renderer's qa-plan.json for "
                         "this video (default: qa-plan.json beside "
                         "the carousel manifest)")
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
    script, _cards = build_script(carousel_manifest, article)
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

    # ── Gate 2: frame QA (carousel_frame_qa.run_qa) ─────────────
    print("── gate 2/2: frame QA (carousel_frame_qa.run_qa)")
    plan_path = Path(args.qa_plan) if args.qa_plan else \
        manifest_path.parent / "qa-plan.json"
    verdict["qa_module"] = "carousel_frame_qa.py"
    if not plan_path.exists():
        verdict["stage"] = "frame_qa"
        verdict["qa"] = {
            "score": None, "passed": False,
            "module": "carousel_frame_qa.py",
            "failing_checks": [
                f"qa_inputs: no QA plan for this video (expected "
                f"{plan_path}) — the carousel renderer must emit "
                "qa-plan.json; grading without one would fabricate "
                "the QA evidence"]}
        print(f"🚫 frame QA cannot run: no QA plan at {plan_path}",
              file=sys.stderr)
        return finish(1)
    verdict["qa_plan"] = str(plan_path)
    try:
        plan_doc = json.loads(plan_path.read_text())
    except Exception:
        plan_doc = {}
    frozen = zero_travel_cards(plan_doc)
    if frozen:
        verdict["stage"] = "frame_qa"
        verdict["qa"] = {
            "score": None, "passed": False,
            "module": "carousel_frame_qa.py",
            "failing_checks": [
                f"qa_plan:motion:card{i} zero-travel motion in the "
                f"renderer plan — the crop window cannot move, the "
                f"card would render pixel-static; fix the render "
                f"plan, not the QA" for i in frozen]}
        print(f"🚫 HELD at frame QA: zero-travel motion for "
              f"card(s) {frozen} in {plan_path}", file=sys.stderr)
        return finish(1)
    try:
        qa = carousel_frame_qa.run_qa(video, plan_path, outdir / "qa")
    except Exception as e:
        verdict["stage"] = "frame_qa_error"
        verdict["detail"] = str(e)[:500]
        print(f"🚫 QA could not run: {e}", file=sys.stderr)
        return finish(1)
    (outdir / "qa-report.json").write_text(json.dumps(qa, indent=2))
    verdict["qa"] = {"score": qa["qa_score"],
                     "passed": qa["qa_passed"],
                     "module": "carousel_frame_qa.py",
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
