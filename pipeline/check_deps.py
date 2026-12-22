#!/usr/bin/env python3 -u
"""check_deps.py — verify the pipeline's critical Python packages import,
and self-heal with the known reinstall recipe when they don't.

Why this exists: pip-installed packages have vanished from this box
repeatedly (VM rebuild / overlay resets, Dec 16–22 2026), and every
pipeline job then fails in its own confusing way — worst, the image
pipeline silently falls back to centre-crop while cv2 is missing.
Running this at the start of a job turns that into one fast, explicit
check: exit 0 in well under 5s when healthy.

Reinstall recipe (learned the hard way, see AGENTS.md):
  pip install --break-system-packages --ignore-installed \
      openai supabase beautifulsoup4 feedparser tweepy Pillow
  pip install --break-system-packages --ignore-installed --no-deps \
      opencv-python-headless==4.10.0.84
(opencv v5's wheel lacks CascadeClassifier, which focal_point.py needs,
hence the pinned v4 + --no-deps.)

Exit codes: 0 = deps ok (already present, or fixed by reinstall);
1 = still broken after reinstall.

Run: python3 -u check_deps.py
"""
import importlib
import subprocess
import sys

# (import name, pip name) for every critical package.
CRITICAL = [
    ("supabase", "supabase"),
    ("openai", "openai"),
    ("cv2", "opencv-python-headless==4.10.0.84"),
    ("bs4", "beautifulsoup4"),
    ("feedparser", "feedparser"),
    ("tweepy", "tweepy"),
    ("PIL", "Pillow"),
]

BULK_PACKAGES = ["openai", "supabase", "beautifulsoup4", "feedparser",
                 "tweepy", "Pillow"]
OPENCV_PACKAGE = "opencv-python-headless==4.10.0.84"


def missing_packages() -> list[str]:
    """Import names of critical packages that fail to import right now."""
    missing = []
    for import_name, _pip_name in CRITICAL:
        try:
            importlib.import_module(import_name)
        except Exception as e:  # ImportError or a broken partial install
            print(f"check_deps: cannot import {import_name}: {e}",
                  file=sys.stderr)
            missing.append(import_name)
    return missing


def reinstall() -> None:
    """Run the known-good reinstall recipe via pip."""
    base = [sys.executable, "-m", "pip", "install",
            "--break-system-packages", "--ignore-installed"]
    print("check_deps: reinstalling bulk packages: "
          + " ".join(BULK_PACKAGES), file=sys.stderr)
    subprocess.run(base + BULK_PACKAGES, check=False)
    print(f"check_deps: reinstalling {OPENCV_PACKAGE} (--no-deps)",
          file=sys.stderr)
    subprocess.run(base + ["--no-deps", OPENCV_PACKAGE], check=False)
    # Drop any stale import caches so the re-check sees the new installs.
    importlib.invalidate_caches()


def main() -> int:
    missing = missing_packages()
    if not missing:
        print("deps ok")
        return 0
    print(f"check_deps: missing/broken: {', '.join(missing)} — "
          "attempting reinstall", file=sys.stderr)
    reinstall()
    still = missing_packages()
    if not still:
        print("deps ok (after reinstall: "
              + ", ".join(missing) + ")")
        return 0
    print("check_deps: STILL BROKEN after reinstall: "
          + ", ".join(still), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
