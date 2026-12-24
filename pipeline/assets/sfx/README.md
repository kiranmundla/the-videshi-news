# Reel SFX library — code-synthesized, no external samples

Used by `pipeline/reel_finishing.py` (sound-design stage, added
2026-12-24). Every file here is generated programmatically by
`synth_whoosh()` / `synth_stinger()` in `reel_finishing.py`:

- `whoosh.wav` — white noise through a resonant bandpass swept
  400 → 2600 → 500 Hz under a sin² envelope (0.45 s). Placed on
  every scene transition.
- `stinger.wav` — sine partial stack gliding 520 → 780 Hz with a
  fast attack / exponential decay plus a faint click (0.32 s).
  Placed on the hook and the payoff.

There are NO third-party samples in this directory and nothing
was downloaded: the files are original synthesis from the code
above, so there is no licence to track and nothing to attribute.
If a file is deleted, the finishing stage regenerates it
identically (fixed synthesis seed) on the next run.

Do not drop downloaded SFX files in here without recording their
source and licence in this README — the reel pipeline's rule is a
pre-vetted local whitelist only, never per-reel live pulls.
