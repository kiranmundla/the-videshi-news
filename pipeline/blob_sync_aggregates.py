#!/usr/bin/env python3
"""Sync The Videshi's aggregate public/data/*.json files to Vercel Blob.

Stage 1 of the Vercel Blob migration (~/workspace/vercel-blob-migration/PLAN.md).
Uploads every top-level aggregate JSON (pathname data/<filename>) so the files
can be served from Blob via the /data/* rewrite once cut over. Per-article
files (public/data/articles/, category/, events/, travel-guides/) are NOT part
of stage 1 and are never touched by this script.

Usage:
    python3 -u blob_sync_aggregates.py            # dry run (default, no token)
    python3 -u blob_sync_aggregates.py --apply    # real upload (needs token)

Cache ages follow the inventory cadence in PLAN.md: 60s for files refreshed
every ~2-12h by the writer/enricher/reviewer/market jobs, 300s for daily,
weekly, or effectively-static files.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blob_data import upload_file  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "public" / "data"

# (filename, cache_control_max_age_seconds) — cadence per PLAN.md inventory.
AGGREGATES: list[tuple[str, int]] = [
    # Refreshed every ~2-4h by prebuild-feeds (writer/enricher/reviewer runs)
    ("homepage-feed.json", 60),
    ("events-homepage.json", 60),
    ("events.json", 60),
    ("directory.json", 60),  # 23.7 MB — the single biggest build payload
    ("cars.json", 60),
    ("classifieds.json", 60),
    ("movie-reviews.json", 60),
    ("movies.json", 60),
    ("trailers.json", 60),  # also trailer-watch (~6h)
    ("tweet-media.json", 60),
    ("instagram-embeds.json", 60),
    ("visa-sightings.json", 60),
    ("visa-wait-times.json", 60),  # prebuild rewrites it; scrape is weekly
    ("article-cards.json", 60),
    # Enricher / briefs cadence (~2-4h)
    ("diaspora-briefs.json", 60),  # briefs feed sync every 2h
    ("local-news.json", 60),  # build-local-news with enricher, 4h
    # Markets / FX (12h markets-refresh; usdinr also touched by it)
    ("market-indices.json", 60),
    ("usdinr.json", 60),
    # Daily or slower
    ("usdinr-history.json", 300),  # fetch-usdinr daily 06:00
    ("remittance-rates.json", 300),  # daily 06:30 (written by the cron worker)
    ("visa-updates.json", 300),  # daily 08:00 scanner
    ("flight-deals.json", 300),  # daily fare slices
    ("flight-deals-metros.json", 300),
    ("flight-deals-intl.json", 300),  # weekly intl sweep
    ("now-in-theaters.json", 300),  # daily happenings + weekly entertainment
    ("boxoffice.json", 300),  # weekly entertainment refresh
    ("streaming-picks.json", 300),  # weekly entertainment refresh
    ("social-feed.json", 300),  # Mon/Thu social-feed-cache
    ("snapshots-pool.json", 300),  # weekly snapshots refresh
    ("clusters.json", 300),  # build-local-news side output, infrequent
    ("market-charts.json", 300),
    # Effectively static reference / legacy files (no active writer found)
    ("ai-rankings.json", 300),
    ("tech-buzz.json", 300),
    ("worldcup.json", 300),
    ("ipl-standings.json", 300),
    ("muse-feed.json", 300),  # proof-of-concept file, no pipeline writer
    ("zipcodes.json", 300),
    ("legislators.json", 300),
    ("governors.json", 300),
    ("fips-to-state.json", 300),
    ("travel-by-month.json", 300),
    ("travel-destinations.json", 300),
    ("travel-galleries.json", 300),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually upload (default is a dry run that changes nothing)",
    )
    parser.add_argument(
        "--only",
        nargs="*",
        metavar="FILE",
        help="restrict to these filenames (e.g. --only usdinr.json market-indices.json)",
    )
    args = parser.parse_args()

    selected = AGGREGATES
    if args.only:
        wanted = set(args.only)
        selected = [item for item in AGGREGATES if item[0] in wanted]
        missing = wanted - {name for name, _ in selected}
        if missing:
            print(f"ERROR: not in the aggregate inventory: {sorted(missing)}")
            return 2

    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"[{mode}] {len(selected)} aggregate files -> Blob pathname data/<filename>")
    failures = 0
    for filename, cache_age in selected:
        local = DATA_DIR / filename
        if not local.exists():
            print(f"  MISSING locally, skipped: {filename}")
            failures += 1
            continue
        size = local.stat().st_size
        if not args.apply:
            print(f"  would upload {size:>10,} B  cache={cache_age:>3}s  data/{filename}")
            continue
        try:
            result = upload_file(local, f"data/{filename}", cache_age)
            print(f"  uploaded     {size:>10,} B  cache={cache_age:>3}s  {result.url}")
        except SystemExit:
            raise  # missing-token message from blob_data.require_token()
        except Exception as exc:  # keep going: report every failure at the end
            failures += 1
            print(f"  FAILED {filename}: {exc}")
    if failures:
        print(f"Done with {failures} failure(s).")
        return 1
    print("Done." if args.apply else "Dry run complete — nothing uploaded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
