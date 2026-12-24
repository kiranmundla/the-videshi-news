# Phase 1 reel + carousel samples (LOCAL ONLY — nothing uploaded)

## Script authoring guidance (2026-12-24 — hook-first rules)

Scripts are authored against the locked 6-beat / 35 s arc
(hook → news → hero → grid → diaspora → payoff). The format
rules that make a reel read as professional vertical news
(research: professional-reels-upgrades, §8):

- **Hook first, always.** The reel opens on the payoff/hook in
  the first 3 seconds — `hook_line` is the opening frame. Never
  an intro slate, logo sting, or greeting. Write the hook as
  the strongest true claim in the article, full scope (the
  fact-check gate holds hooks that narrow the headline).
- **~85–90 spoken words total** across hook_line + news_summary
  + hook_stat (big + sub) + stats (big + label) + diaspora
  bullets + payoff. Over ~95 words the reel feels rushed;
  under ~55 it feels thin. Tighten the script — never ask for
  a longer reel; the 35 s arc is locked.
- **7–10 visual states.** The 6 scenes are the floor; each
  extra stat in the grid and each extra diaspora bullet is
  another state. 3 stats + 2 bullets = 9 states. Aim there.
- **Captions are derived from the script** by the finishing
  stage (word-timed karaoke ASS + sidecar SRT), timed from the
  scene timings — so script text is quite literally what the
  viewer reads word by word. Write it to be read: short
  phrases, numbers verbatim, no clause longer than a breath.
  (The news beat is not captioned — its printed paragraph
  already carries that segment.)

`reel_produce.py` computes the word count and visual states
for every script and records them as advisory `script_metrics`
in the verdict. Guidance, not a gate: an out-of-band script
still publishes if the gates pass, but the run report shows it.

Produced by the Phase 1 production pipeline (reel_renderer.py +
reel_factcheck.py + reel_frame_qa.py, driven by reel_produce.py;
carousel_render.py for the carousel set). Both reel crons remained
disabled throughout; no sample was uploaded or marked ready in
prebuilt_reels. "ready" in a verdict.json is a LOCAL sample status.

## Reel samples

| Dir | Article type | Composition exercised |
|---|---|---|
| sukanya-chakrabarti-american-physical-society-fellow-dark-matter | clear face photo (2000×1336) | cover-fill |
| indian-american-republicans-h-1b-backlash-ballot-2026 | tight close-up (2348×3128, face 62% chin) | dark-stage fit fallback |
| cracker-prices-rise-15-20-percent-diwali-sivakasi-production-falls | non-face photo (1280×853) | cover-fill, heuristic focal box |

Each dir: article.json (the source article row), script.json (the
reel script — for the H-1B sample this is the generator's own
pulse-stats output, reused as-is), output/ with the MP4,
render-manifest.json, factcheck-report.json, qa-report.json +
qa/frames/*.png (one frame grab per text beat), verdict.json.

## Negative tests

- negative-wrong-fact/ — the Sukanya script with three planted errors
  (name "Sukanya Chatterjee", stat "12%", year "2029"). The
  fact-check gate must HOLD it; see its factcheck report.
- Over-long line — covered by test_reel_gates.py (measured fit
  raises TextFitError instead of shipping cropped text).

## Carousel sample

sukanya-...-dark-matter/carousel/ — 4 cards at 1080×1350
(carousel-<slug>-1..4.png): cover, verbatim-quote card (speaker photo
= the article's verified hero), key-facts card, end card carrying
THIS story's headline. Gates: carousel-factcheck.json (verbatim
quote verified as a substring of the article body + full claim gate)
and carousel-qa.json (computed margins/contrast/face checks).

## Reproduce

    set -a; source ~/workspace/.env.supabase; source ~/workspace/.env.openai; set +a
    cd pipeline
    python3 -u reel_produce.py --slug <slug> --script <dir>/script.json \
        --article-file <dir>/article.json --outdir <dir>/output
    python3 -u carousel_render.py --spec <dir>/carousel-spec.json \
        --article <dir>/article.json --hero <dir>/output/hero.jpg \
        --outdir <dir>/carousel
    python3 -u test_reel_gates.py
