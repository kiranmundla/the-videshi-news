#!/usr/bin/env python3
"""
reel_produce.py — production driver for The Videshi reels.

Runs the full gate chain for ONE article + reel script:

    fact-check gate  ->  render (Reels v7/v8)  ->  finishing
    (captions + sound design + loudness mastering)  ->  frame QA

and writes a verdict.json whose status is "ready" only if every
gate passed on measured evidence. The finishing stage
(reel_finishing.py, added 2026-12-24) runs BEFORE frame QA so
the gates measure the exact artifact that would publish; it is
an enhancement, not a gate — a finishing failure falls back to
the raw render and is recorded in the verdict, and loudness is
measured and recorded, never gated. Disable with
VIDESHI_REEL_FINISHING=0.

SCRIPT GUIDANCE (2026-12-24, from the professional-reels
research §8 — what the pros' vertical-news format does):
  - HOOK FIRST: the reel opens on the payoff/hook in the first
    3 seconds — the hook beat IS the opening frame. Never an
    intro slate, logo sting or greeting; branding rides as the
    persistent corner bug the design already carries.
  - LENGTH: ~85–90 spoken words of script text (hook_line +
    news_summary + stat big/labels + bullets + payoff) per
    ~35 s reel. Over ~95 words the reel feels rushed; under
    ~55 it feels thin. Tighten the script, never lengthen the
    reel past the locked 35 s arc.
  - VISUAL STATES: target 7–10 per reel (the 6 scenes, plus the
    extra stat cards in the grid scene and extra diaspora
    bullets). A visual change every 3–5 s is the pro pacing.
  reel_produce computes both numbers for every script and
  records them as ADVISORY script_metrics in the verdict —
  guidance for the author, never a hold.

  - reel_factcheck.py: every on-screen claim grounded in the
    article (deterministic numbers/names/eyebrow + GPT-4o-mini
    verification). UNCHANGED by the v7 adoption.
  - reel_renderer_v7.py: the Cards v1 design system ("Firstpost
    revised style") on the v6 pipeline — per-scene images (hero,
    article inlines, verified supplementary entity pictures),
    full-bleed only when the 9:16 cover-crop needs no upscale,
    otherwise the constant-size backdrop box on the BLACK stage
    (production default; navy remains a --stage parameter),
    0.4s crossfade scene joins, Playfair/Inter type. Adopted
    2026-10-24 on Kiran's approval of the rev.2 sample.
  - reel_entity_sourcing.py: when the article's own images
    (hero + inlines) total fewer than 5 usable scene images,
    supplementary entity pictures are sourced through the gated
    ladder (Commons originals -> official sources -> web search
    as discovery) with provenance recorded in the run's
    supplementary/provenance.json. Sourcing never blocks the
    reel: zero yield falls back to the hero chain.
  - reel_frame_qa.py: computed pixel QA on the rendered MP4
    (safe zones, face overlap, contrast, photo resolution,
    technicals). UNCHANGED.

ROLLBACK: production renders through render_reel_v7 by default.
Setting USE_V7_RENDERER = False below (one line) restores the
locked v6 renderer (reel_renderer.py, kept intact in the tree);
the verdict and gate flow are identical either way.

A failure at any stage = status "held", the stage and failing
checks named, and the chain stops. This driver never uploads and
never writes to prebuilt_reels — reel_publish.py is the single
publisher and consumes a "ready" verdict.

Usage:
  set -a; source ~/workspace/.env.supabase; source ~/workspace/.env.openai; set +a
  python3 -u reel_produce.py --slug <article-slug> --script script.json \
      --outdir <dir> [--music bed.mp3] [--stage black|navy] \
      [--no-sourcing] [--extras provenance.json] [--no-llm]

Exit codes: 0 ready · 1 held · 4 input/config error.
"""
import argparse, json, subprocess, sys
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel_entity_sourcing
import reel_factcheck
import reel_finishing
import reel_frame_qa
import reel_publish
import reel_renderer

# NOTE: reel_renderer_v7 and social_card are imported LAZILY (in
# render() / fetch_inline_images). social_card imports
# original_url from THIS module at its top level, and
# reel_renderer_v7 imports social_card — a top-level import of
# either here would be circular and would silently leave
# social_card with its no-upgrade fallback binding.

# ── ROLLBACK SWITCHES ───────────────────────────────────────────
# True  = Reels v7 renderer (production, adopted 2026-10-24).
# False = the locked v6 renderer (reel_renderer.py) — one-line
# rollback; nothing else in this file changes.
USE_V7_RENDERER = True

# Reels v8 (adopted 2026-11-11, Kiran's approval of the
# GPT-benchmark sample): the benchmark chrome + a DISTINCT photo
# on every scene + the topical-stock route for concept/policy
# stories. USE_V8_RENDERER = False restores the v7 path above
# exactly as it was; the env var VIDESHI_REEL_RENDERER
# (v8|v7|v6) overrides both switches without a code edit.
USE_V8_RENDERER = True


def _use_v8():
    import os
    env = (os.environ.get("VIDESHI_REEL_RENDERER") or "").lower()
    if env in ("v7", "v6"):
        return False
    if env == "v8":
        return True
    return USE_V8_RENDERER and USE_V7_RENDERER

# Fallback bed only — callers (the videshi-pulse-reels job) always
# pass --music with a rotated upbeat collection track. The previous
# default, anthemic-triumph-eternal-hope.mp3 (~66 BPM, sparse),
# was judged dull by Kiran on 2026-10-14 and is excluded from the
# rotation pool.
DEFAULT_MUSIC = (Path(__file__).resolve().parent / "music"
                 / "pixabay-breaking-full.mp3")

# Production stage variant (Kiran's pick on the rev.2 sample).
DEFAULT_STAGE = "black"


def download(url, dest):
    r = subprocess.run(["curl", "-sSL", "-A", "TheVideshi/1.0",
                        "-o", str(dest), url],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or not Path(dest).exists() \
            or Path(dest).stat().st_size < 10000:
        raise RuntimeError(f"hero download failed: {url} "
                           f"({r.stderr[:200]}")


_RASTER_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def original_url(url):
    """Best render-time upgrade of a stored hero URL to its
    original.

    Article heroes are stored at the article rung (Wikimedia
    thumbs at 1920 wide, NASA ~large) — right for readers, but a
    landscape hero's 9:16 reel crop is set by its HEIGHT (a
    1920-wide Capitol frame is only 963px tall), so reels
    layout-held on heroes that were fine for the article. Reel
    downloads are pipeline-side (readers pay no bytes), so fetch
    the original at render time (Kiran's pick, 2026-10-24):
    - upload.wikimedia.org thumb URLs -> the original file URL
    - commons Special:FilePath?width=N -> width dropped (original)
    - NASA ~large.jpg -> ~orig.jpg
    - Pexels size params (w/h/dpr) -> dropped (original)
    Anything else is returned unchanged.
    """
    import urllib.parse
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return url
    host = (p.netloc or "").lower()
    if host in ("upload.wikimedia.org", "thumb.wikimedia.org") \
            and "/thumb/" in p.path:
        parts = p.path.split("/")
        # /wikipedia/commons/thumb/<a>/<ab>/<file>/<rendition>
        # (the Commons API serves thumbs from thumb.wikimedia.org
        # and appends utm query params; originals live on
        # upload.wikimedia.org)
        if len(parts) >= 8 and parts[3] == "thumb":
            original_path = "/".join(parts[:3] + parts[4:-1])
            if Path(original_path).suffix.lower() in _RASTER_SUFFIXES:
                return urllib.parse.urlunparse(p._replace(
                    netloc="upload.wikimedia.org",
                    path=original_path, query=""))
        return url
    if "Special:FilePath" in p.path and p.query:
        qs = urllib.parse.parse_qsl(p.query)
        if any(k == "width" for k, _v in qs):
            qs = [(k, v) for k, v in qs if k != "width"]
            return urllib.parse.urlunparse(
                p._replace(query=urllib.parse.urlencode(qs)))
        return url
    if "~large." in url and ("nasa.gov" in host or "nasa" in url):
        return url.replace("~large.", "~orig.")
    if host == "images.pexels.com" and p.query:
        qs = urllib.parse.parse_qsl(p.query)
        kept = [(k, v) for k, v in qs if k not in ("w", "h", "dpr")]
        if len(kept) != len(qs):
            return urllib.parse.urlunparse(
                p._replace(query=urllib.parse.urlencode(kept)))
    return url


def download_hero(url, dest):
    """Download the hero, preferring the render-time original (see
    original_url); falls back to the stored URL if the upgrade
    fails."""
    upgraded = original_url(url)
    if upgraded != url:
        try:
            download(upgraded, dest)
            print(f"   hero: original fetched for render "
                  f"({upgraded[:90]})")
            return
        except Exception:
            print("   hero: original fetch failed, using stored URL")
    download(url, dest)


def _inline_urls(article):
    """The article's inline body image URLs in body order
    (hero excluded) — the one extraction both the downloader
    and the inline person resolver consume, so their indices
    always agree."""
    import social_card as SC    # lazy: see the import note above
    hero_url = article.get("image_url")
    return [u for u in SC.extract_inline_images(article.get("body"))
            if not SC._same_image(u, hero_url)]


def fetch_inline_images(article, outdir, log=print):
    """Download the article's inline body images (originals at
    render time, hero excluded) -> [(path, (w, h)), ...] in body
    order. Unusable downloads are skipped, never fatal: the v7
    planner falls back down its chain."""
    urls = _inline_urls(article)
    paths = []
    for i, url in enumerate(urls):
        dest = outdir / f"inline-{i + 1}.jpg"
        try:
            download(original_url(url), dest)
            with Image.open(dest) as im:
                paths.append((dest, im.size))
            log(f"   inline {i + 1}: {paths[-1][1]}")
        except Exception as e:
            log(f"   inline {i + 1} skipped ({e})")
    return paths


def load_extras(extras_path):
    """provenance.json -> the v7 renderer's extras dict, with
    local paths resolved against the provenance file's directory.
    Only entries carrying a beat assignment are used. The
    resolved entity identity rides along (2026-11-02) so the
    planner can apply the scene-person rule to extras too."""
    extras_path = Path(extras_path)
    data = json.loads(extras_path.read_text())
    out = {}
    for e in data.get("extras", []):
        if not e.get("beat"):
            continue
        out[e["beat"]] = {
            "label": e["label"],
            "path": str(extras_path.parent / e["path"]),
            "size": e["size"], "role": e.get("role"),
            "anchor": e.get("anchor"),
            "entity": e.get("entity"),
            "entity_type": e.get("entity_type"),
            "entity_aliases": e.get("entity_aliases"),
            "provenance": {k: e.get(k) for k in
                           ("subject", "route", "source_page",
                            "file_url", "license", "artist")}}
    return out


def footer_source_for(article):
    """The v8 footer source line: first named article source +
    publication date ('Source: The Hindu / MHA review • 11 NOV
    2026' in the approved sample — the source name comes from
    the article's own sources, never invented)."""
    import datetime
    name = None
    for s in article.get("sources") or []:
        if isinstance(s, dict) and s.get("name"):
            name = s["name"]
            break
    date = ""
    pub = article.get("published_at") or ""
    try:
        dt = datetime.datetime.fromisoformat(
            str(pub).replace("Z", "+00:00"))
        date = dt.strftime("%d %b %Y").upper()
    except Exception:
        date = ""
    parts = [p for p in (name, date) if p]
    return ("Source: " + " • ".join(parts)) if parts else ""


def build_v8_candidates(hero, hero_size, inline_paths, extras,
                        inline_persons=None):
    """The v8 renderer's candidate list, in priority order:
    the hero, the article's inline images, then verified
    supplementary extras. Stock scenes are appended by the
    caller when the distinct-image count requires them. Each
    candidate carries its provenance for the manifest."""
    cands = [{"label": "hero", "kind": "hero", "path": str(hero),
              "size": list(hero_size), "person": None,
              "provenance": {"route": "article hero"}}]
    for i, (path, size) in enumerate(inline_paths):
        person = None
        if inline_persons and i < len(inline_persons):
            person = inline_persons[i]
        cands.append({"label": f"inline:{i + 1}", "kind": "inline",
                      "path": str(path), "size": list(size),
                      "person": person,
                      "provenance": {"route": "article inline"}})
    for beat, e in (extras or {}).items():
        person = None
        if e.get("entity_type") == "person":
            person = e.get("entity")
        cands.append({"label": f"extra:{e['label']}",
                      "kind": "extra", "path": str(e["path"]),
                      "size": list(e["size"]), "person": person,
                      "provenance": e.get("provenance")})
    return cands


def render(script, article, hero, inline_paths, extras, music,
           outdir, name, stage, log=print, inline_persons=None,
           v8_candidates=None, footer_credit="", force_v7=False):
    """The render dispatch — the ONLY place production chooses a
    renderer (see USE_V8_RENDERER / USE_V7_RENDERER). Returns
    the manifest dict (with a 'video' path) in every branch.
    force_v7 is the named-person distinct-image fallback
    (Kiran, 2026-11-22): it renders this one script with v7
    even when v8 is the production default."""
    category = (article.get("category") or "News") \
        .replace("-", " ").title()
    if _use_v8() and not force_v7:
        import reel_renderer_v8     # lazy: see the import note
        video, manifest = reel_renderer_v8.render_reel_v8(
            script, v8_candidates, music, outdir, name=name,
            category=category, photo_url=article.get("image_url"),
            article_slug=article.get("slug"),
            article_id=article.get("id"), stage=stage, log=log,
            footer_source=footer_source_for(article),
            footer_credit=footer_credit)
        manifest = dict(manifest)
        manifest["video"] = str(video)
        return manifest
    if USE_V7_RENDERER:
        import reel_renderer_v7     # lazy: see the import note
        video, manifest = reel_renderer_v7.render_reel_v7(
            script, hero, inline_paths, music, outdir, name=name,
            category=category, photo_url=article.get("image_url"),
            article_slug=article.get("slug"),
            article_id=article.get("id"), stage=stage,
            extras=extras, log=log,
            inline_persons=inline_persons)
        manifest = dict(manifest)
        manifest["video"] = str(video)
        return manifest
    return reel_renderer.render_reel(
        script, hero, music, outdir, name, category=category,
        photo_url=article.get("image_url"),
        article_slug=article.get("slug"),
        article_id=article.get("id"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--script", required=True)
    ap.add_argument("--slug", default=None)
    ap.add_argument("--article-file", default=None)
    ap.add_argument("--hero-file", default=None,
                    help="use a local hero instead of the article "
                         "image")
    ap.add_argument("--music", default=str(DEFAULT_MUSIC))
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--name", default=None,
                    help="output stem (default: article slug)")
    ap.add_argument("--stage", choices=("navy", "black"),
                    default=DEFAULT_STAGE,
                    help="v7 stage variant (production default: "
                         "black)")
    ap.add_argument("--extras", default=None,
                    help="supplementary provenance.json to use "
                         "instead of running the sourcing ladder")
    ap.add_argument("--no-sourcing", action="store_true",
                    help="skip supplementary entity sourcing")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    V8 = None
    if _use_v8():
        import reel_renderer_v8 as V8
    renderer_name = ("reel_renderer_v8.py" if V8 is not None
                     else "reel_renderer_v7.py" if USE_V7_RENDERER
                     else "reel_renderer.py")
    verdict = {"driver": "reel_produce.py", "status": "held",
               "stage": None,
               "render": {"renderer": renderer_name,
                          "stage_color": args.stage
                          if USE_V7_RENDERER else None}}

    def finish(code):
        (outdir / "verdict.json").write_text(json.dumps(verdict,
                                                        indent=2))
        print(json.dumps(verdict, indent=2))
        return code

    # ── Finishing stage (2026-12-24) ───────────────────────────
    # Word-level animated captions + SFX/ducking + loudnorm
    # mastering (reel_finishing.py), applied to the rendered
    # video BEFORE frame QA so the gates measure the final
    # artifact. Enhancement precedent (sourcing, TikTok pack):
    # a finishing failure never holds the reel — the raw render
    # proceeds and the verdict records the failure.
    def _apply_finishing(manifest):
        import os
        if os.environ.get("VIDESHI_REEL_FINISHING") == "0":
            verdict["finishing"] = {"status": "disabled by env"}
            print("   finishing: disabled "
                  "(VIDESHI_REEL_FINISHING=0)")
            return manifest
        try:
            record = reel_finishing.finish_reel(
                manifest["video"], script, manifest, outdir)
        except Exception as e:
            verdict["finishing"] = {
                "status": "failed — raw render kept",
                "error": str(e)[:300]}
            print(f"   ⚠ finishing failed ({e}) — raw render "
                  "kept, failure recorded in verdict")
            return manifest
        manifest = dict(manifest)
        manifest["finishing"] = record
        manifest["video"] = record["video"]
        # Frame QA reads the manifest FILE — rewrite it with the
        # finishing record so QA and publish see the same state.
        mpath = outdir / "render-manifest.json"
        try:
            on_disk = json.loads(mpath.read_text())
            on_disk["finishing"] = record
            on_disk["video"] = record["video"]
            mpath.write_text(json.dumps(on_disk, indent=2))
        except Exception as e:
            print(f"   ⚠ manifest rewrite after finishing "
                  f"failed ({e})")
        verdict["finishing"] = {
            "status": "applied",
            "loudness_lufs": record["loudness"]
            ["integrated_lufs"],
            "true_peak_dbtp": record["loudness"]
            ["true_peak_dbtp"],
            "caption_word_events": record["captions"]
            ["word_events"],
            "sfx_events": len(record["sfx"]["events"])}
        return manifest

    # ── v7 fallback for named-person distinct-image holds ──────
    # Kiran's calibration ruling, 2026-11-22 (option C): when the
    # v8 distinct-image gate holds a NAMED-PERSON story — stock
    # is forbidden there and verified photos are scarce by
    # nature — render the same script with the v7 renderer
    # instead. The fallback verdict is "ready" ONLY at frame QA
    # 10.0, a stricter bar than the normal ≥7.0 pass; fact-check
    # (gate 1) has already passed on this identical script.
    # Proven manually on Sachin Tendulkar–Recykal and the Cato
    # H-1B reel (2026-11-14), both published public clean.
    fallback_qa = None

    def attempt_v7_fallback(reason):
        nonlocal fallback_qa
        import reel_stock_sourcing
        try:
            # VERIFIED persons only: a shape-only match here
            # would unlock hero-crop publishing on a story with
            # no named person (2026-12-17: 'Rule From January',
            # "Air India's First"). See verified_story_person_names.
            persons = reel_stock_sourcing \
                .verified_story_person_names(article, script)
        except Exception as e:
            print(f"   ⚠ v7 fallback: person check failed ({e})")
            return None
        if not persons:
            return None
        print(f"── v7 fallback: named-person story "
              f"({', '.join(persons)}) — {reason}")
        fb = {"attempted": True, "persons": persons,
              "reason": reason}
        verdict["fallback"] = fb
        try:
            fb_manifest = render(
                script, article, hero, inline_paths, extras,
                args.music, outdir, name, args.stage,
                inline_persons=inline_persons, force_v7=True)
        except Exception as e:
            fb["result"] = f"v7 render failed: {str(e)[:300]}"
            print(f"   ⚠ v7 fallback render failed: {e}")
            return None
        # Finishing before the fallback's QA too — its stricter
        # 10.0 bar measures the final artifact, like gate 3.
        fb_manifest = _apply_finishing(fb_manifest)
        try:
            fb_qa = reel_frame_qa.run_qa(
                fb_manifest["video"],
                outdir / "render-manifest.json", outdir / "qa")
        except Exception as e:
            fb["result"] = f"v7 frame QA errored: {str(e)[:300]}"
            print(f"   ⚠ v7 fallback QA errored: {e}")
            return None
        (outdir / "qa-report.json").write_text(
            json.dumps(fb_qa, indent=2))
        fb["qa_score"] = fb_qa["qa_score"]
        fb["qa_passed"] = fb_qa["qa_passed"]
        if fb_qa["qa_passed"] and fb_qa["qa_score"] >= 10.0:
            fb["result"] = "ready (QA 10.0)"
            fallback_qa = fb_qa
            verdict["render"] = {
                "renderer": "reel_renderer_v7.py",
                "stage_color": args.stage,
                "via": "v7 fallback — named-person distinct-image "
                       "hold (Kiran 2026-11-22)"}
            print(f"   ✅ v7 fallback READY — frame QA "
                  f"{fb_qa['qa_score']}/10")
            return fb_manifest
        fb["result"] = (f"v7 fallback QA {fb_qa['qa_score']} "
                        f"< 10.0 — hold stands")
        print(f"   ⚠ {fb['result']}")
        return None

    # ── Load script + article ───────────────────────────────────
    if not Path(args.script).exists():
        print(f"🚫 script not found: {args.script}", file=sys.stderr)
        verdict["stage"] = "input"
        return finish(4)
    script = json.loads(Path(args.script).read_text())
    try:
        if args.article_file:
            article = json.loads(Path(args.article_file).read_text())
            if isinstance(article, list):   # raw Supabase REST dump
                article = article[0]
        elif args.slug:
            article = reel_factcheck.fetch_article_by_slug(args.slug)
        else:
            print("🚫 need --slug or --article-file",
                  file=sys.stderr)
            verdict["stage"] = "input"
            return finish(4)
    except Exception as e:
        print(f"🚫 article load failed: {e}", file=sys.stderr)
        verdict["stage"] = "input"
        return finish(4)
    slug = article.get("slug") or args.slug or "reel"
    name = args.name or slug
    verdict.update({"article_slug": slug, "name": name,
                    "script": str(args.script)})
    print(f"🎬 {slug} — gate chain (renderer: {renderer_name})")

    # ── Script metrics (advisory only — see SCRIPT GUIDANCE) ──
    metrics = reel_finishing.script_metrics(script)
    verdict["script_metrics"] = metrics
    print(f"   script: {metrics['spoken_words']} spoken words, "
          f"{metrics['visual_states']} visual states "
          "(guidance: ~85–90 words, 7–10 states)")
    for adv in metrics["advisories"]:
        print(f"   ⚠ script guidance: {adv}")

    # ── Gate 1: fact-check ──────────────────────────────────────
    print("── gate 1/3: fact-check")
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

    # ── Images: hero + the article's own inlines ────────────────
    if args.hero_file:
        hero = Path(args.hero_file)
    else:
        photo_url = article.get("image_url")
        if not photo_url:
            print("🚫 article has no image_url", file=sys.stderr)
            verdict["stage"] = "photo"
            return finish(1)
        ext = Path(photo_url.split("?")[0]).suffix or ".jpg"
        hero = outdir / f"hero{ext}"
        try:
            download_hero(photo_url, hero)
        except Exception as e:
            print(f"🚫 {e}", file=sys.stderr)
            verdict["stage"] = "photo"
            return finish(1)
    inline_paths = fetch_inline_images(article, outdir)

    # ── Inline person resolution (scene-person rule) ────────
    # Each downloaded inline's filename encodes its URL index
    # (inline-<i+1>.jpg); resolve_inline_persons maps URL
    # indices to the person an inline depicts (identity-only),
    # so the v7 planner can keep a person's photo off scenes
    # whose text is about someone else. Resolution failure
    # leaves every inline generic — never blocks the reel.
    inline_persons = None
    if USE_V7_RENDERER and inline_paths:
        try:
            by_index = reel_entity_sourcing.resolve_inline_persons(
                _inline_urls(article), article, script)
            inline_persons = []
            for path, _size in inline_paths:
                stem = Path(path).stem          # inline-<i+1>
                idx = int(stem.rsplit("-", 1)[-1]) - 1
                inline_persons.append(by_index.get(idx))
            named = {p for p in inline_persons if p}
            if named:
                print(f"   inline persons resolved: "
                      f"{sorted(named)}")
        except Exception as e:      # never block the reel
            print(f"   ⚠ inline person resolution failed ({e}) "
                  f"— inlines stay generic")
            inline_persons = None

    # ── Supplementary entity sourcing (v7 production step) ────
    extras = {}
    own_count = 1 + len(inline_paths)
    if args.extras:
        extras = load_extras(args.extras)
        verdict["sourcing"] = {
            "mode": "provided", "provenance": str(args.extras),
            "extras": {b: e["label"] for b, e in extras.items()}}
    elif args.no_sourcing or not USE_V7_RENDERER:
        verdict["sourcing"] = {"mode": "skipped", "extras": {}}
    elif own_count < reel_entity_sourcing.TARGET_DISTINCT:
        print("── supplementary entity sourcing")
        supp_dir = outdir / "supplementary"
        supp_dir.mkdir(parents=True, exist_ok=True)
        try:
            prov = reel_entity_sourcing.source_extras(
                article, script, supp_dir, own_count)
        except Exception as e:      # sourcing never blocks a reel
            print(f"   ⚠ sourcing failed ({e}) — hero chain only")
            prov = {"extras": []}
        (supp_dir / "provenance.json").write_text(
            json.dumps(prov, indent=2))
        extras = load_extras(supp_dir / "provenance.json")
        verdict["sourcing"] = {
            "mode": "ladder",
            "provenance": str(supp_dir / "provenance.json"),
            "own_images": own_count,
            "extras": {b: e["label"] for b, e in extras.items()}}
    else:
        verdict["sourcing"] = {
            "mode": "not-needed", "own_images": own_count,
            "extras": {}}

    manifest = None     # set by gate 2, or by the v7 fallback

    # ── v8: distinct-image assembly + HOLD + stock route ───────
    # A v8 reel needs one DISTINCT usable photo per scene (all
    # six beats are photo scenes). Candidates: the article's own
    # imagery + verified extras; when they fall short AND the
    # story is a concept/policy story, topical Pexels stock
    # fills the gap (reels only, credited in the footer). Still
    # short -> HOLD here, before any render: never re-crop one
    # image across beats (the rejected visa Short, 2026-11-11).
    v8_candidates, footer_credit = None, ""
    if V8 is not None:
        from PIL import Image as _Im
        with _Im.open(hero) as _him:
            hero_size = _him.size
        v8_candidates = V8.usable_distinct(build_v8_candidates(
            hero, hero_size, inline_paths, extras,
            inline_persons=inline_persons))
        n_scenes = len(reel_renderer.BEATS)
        if len(v8_candidates) < n_scenes:
            import reel_stock_sourcing
            eligible, why = reel_stock_sourcing \
                .is_concept_policy_story(article, script)
            verdict["stock"] = {"eligible": eligible,
                                "reason": why}
            if eligible:
                print("── topical stock sourcing (reels only)")
                stock_dir = outdir / "stock"
                # Per-scene sourcing: the planner fills beats
                # in order, so stock covers the beats beyond
                # the article/extras candidates — source each
                # from that beat's OWN text.
                beat_keys = [k for k, _s, _d
                             in reel_renderer.BEATS]
                prov = reel_stock_sourcing.source_stock_scenes(
                    article, script, stock_dir,
                    n_scenes - len(v8_candidates),
                    beats=beat_keys[len(v8_candidates):])
                (stock_dir / "provenance.json").write_text(
                    json.dumps(prov, indent=2))
                for sc in prov["scenes"]:
                    v8_candidates.append({
                        "label": f"stock:{sc['pexels_id']}",
                        "kind": "stock",
                        "path": str(stock_dir / sc["path"]),
                        "size": sc["size"], "person": None,
                        "beat": sc.get("beat"),
                        "provenance": {
                            "route": prov["route"],
                            "pexels_id": sc["pexels_id"],
                            "size": sc["size"],
                            "query": sc.get("query"),
                            "beat": sc.get("beat"),
                            "page": sc["page"],
                            "photographer": sc["photographer"],
                            "license": sc["license"]}})
                v8_candidates = V8.usable_distinct(v8_candidates)
                verdict["stock"]["scenes"] = len(prov["scenes"])
                verdict["stock"]["provenance"] = str(
                    stock_dir / "provenance.json")
            else:
                print(f"   stock route ineligible: {why}")
        if any(c["kind"] == "stock" for c in v8_candidates):
            footer_credit = "Stock imagery: Pexels"
        verdict["distinct_images"] = {
            "usable": len(v8_candidates), "scenes": n_scenes,
            "labels": [c["label"] for c in v8_candidates]}
        if len(v8_candidates) < n_scenes:
            fb_manifest = attempt_v7_fallback(
                f"v8 distinct-image hold: {len(v8_candidates)} "
                f"distinct usable images for {n_scenes} scenes")
            if fb_manifest is not None:
                manifest = fb_manifest
            else:
                verdict["stage"] = "distinct_images"
                verdict["detail"] = (
                    f"only {len(v8_candidates)} distinct usable "
                    f"images for {n_scenes} photo scenes — holding "
                    "rather than re-cropping one image across beats "
                    "(2026-11-11 visa Short failure)")
                print(f"🚫 HELD: {verdict['detail']}",
                      file=sys.stderr)
                return finish(1)

    # ── Gate 2: render ──────────────────────────────────────────
    if manifest is None:
        print(f"── gate 2/3: render ({renderer_name}"
              + (f", stage={args.stage}" if USE_V7_RENDERER else "")
              + ")")
        try:
            manifest = render(script, article, hero, inline_paths,
                              extras, args.music, outdir, name,
                              args.stage,
                              inline_persons=inline_persons,
                              v8_candidates=v8_candidates,
                              footer_credit=footer_credit)
        except (V8.DistinctImagesError if V8 is not None
                else reel_renderer.PhotoTooSmallError) as e:
            manifest = attempt_v7_fallback(
                f"v8 render rejected: {e}")
            if manifest is None:
                verdict["stage"] = "distinct_images"
                verdict["detail"] = str(e)
                print(f"🚫 HELD: {e}", file=sys.stderr)
                return finish(1)
        except reel_renderer.PhotoTooSmallError as e:
            verdict["stage"] = "render_photo_floor"
            verdict["detail"] = str(e)
            print(f"🚫 HELD: {e}", file=sys.stderr)
            return finish(1)
        except (reel_renderer.TextFitError, RuntimeError,
                FileNotFoundError) as e:
            verdict["stage"] = "render"
            verdict["detail"] = str(e)[:500]
            print(f"🚫 HELD at render: {e}", file=sys.stderr)
            return finish(1)
    if fallback_qa is None:
        # Normal path: finish the render before gate 3. (The v7
        # fallback path already finished + QA'd its render
        # inside attempt_v7_fallback.)
        manifest = _apply_finishing(manifest)
    verdict["manifest"] = str(outdir / "render-manifest.json")
    verdict["video"] = manifest["video"]

    # ── Gate 3: frame QA ────────────────────────────────────────
    if fallback_qa is not None:
        # The v7 fallback already ran QA under its stricter bar
        # (10.0 required) — reuse that result.
        qa = fallback_qa
        verdict["qa"] = {"score": qa["qa_score"],
                         "passed": qa["qa_passed"],
                         "failing_checks": qa["failing_checks"]}
    else:
        print("── gate 3/3: frame QA")
        try:
            qa = reel_frame_qa.run_qa(manifest["video"],
                                      outdir / "render-manifest.json",
                                      outdir / "qa")
        except Exception as e:
            verdict["stage"] = "frame_qa_error"
            verdict["detail"] = str(e)[:500]
            print(f"🚫 QA could not run: {e}", file=sys.stderr)
            return finish(1)
        (outdir / "qa-report.json").write_text(json.dumps(qa,
                                                          indent=2))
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
    # TikTok pack beside the verdict (file artifact only — the
    # caption + MP4 path Kiran gets at delivery; never fatal).
    try:
        pack = reel_publish.write_tiktok_pack(
            outdir, manifest["video"], article, script)
        verdict["tiktok_pack"] = str(pack)
    except Exception as e:
        print(f"   ⚠ TikTok pack not written ({e})")
    print(f"✅ READY — fact-check ✓ · render ✓ · frame QA "
          f"{qa['qa_score']}/10 · {manifest['video']}")
    return finish(0)


if __name__ == "__main__":
    sys.exit(main())
