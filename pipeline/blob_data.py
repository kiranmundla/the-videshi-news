#!/usr/bin/env python3
"""Vercel Blob upload helper for The Videshi's public/data migration.

Stage 1 of the Vercel Blob migration (see ~/workspace/vercel-blob-migration/PLAN.md):
aggregate JSON files under public/data/ will be served from Vercel Blob instead
of the git deployment, so data refreshes stop triggering Vercel builds.

Requires the official Python SDK, pinned:
    pip install --break-system-packages vercel-blob==0.6.6
(verified 2026-12-29: module `vercel.blob`, sync API `vercel.blob.sync.put_blob`)

Credentials: the SDK resolves a read-write token from the BLOB_READ_WRITE_TOKEN
environment variable. For this repo the token lives in ~/workspace/.env.vercel-blob
(same KEY=VALUE convention as the other ~/workspace/.env.* files). This module
loads that file into os.environ if present. If no token is available, any real
upload fails fast with a clear message; --dry-run paths never need the token.
"""

from __future__ import annotations

import mimetypes
import os
import sys
from pathlib import Path

# vercel-blob==0.6.6 (pinned — see module docstring)
ENV_FILE = Path.home() / "workspace" / ".env.vercel-blob"
TOKEN_VAR = "BLOB_READ_WRITE_TOKEN"


def _load_env_file() -> None:
    """Load KEY=VALUE lines from ~/workspace/.env.vercel-blob into os.environ.

    Existing environment variables win (same convention as `set -a; source`)."""
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def require_token() -> str:
    """Return the Blob read-write token or exit with an actionable message."""
    _load_env_file()
    token = os.environ.get(TOKEN_VAR, "").strip()
    if not token:
        sys.exit(
            f"ERROR: {TOKEN_VAR} is not set.\n"
            f"Create the Blob store in the Vercel dashboard (Storage -> Blob),\n"
            f"copy its read-write token, and save it in {ENV_FILE} as:\n"
            f"    {TOKEN_VAR}=vercel_blob_rw_...\n"
            "Dry-run mode (--dry-run) works without a token."
        )
    return token


def upload_file(local_path: str | Path, pathname: str, cache_max_age_seconds: int):
    """Upload one file to Blob at a fixed pathname, overwriting any prior copy.

    - add_random_suffix=False: the URL stays stable across refreshes.
    - allow_overwrite=True: refreshes replace the previous copy in place.
    - cache_control_max_age: how long the CDN/browser may serve the cached
      copy before revalidating (per research: overwrites also take up to
      ~60s to become consistent, so values below 60 buy nothing).
    Returns the SDK PutResult (has .url and .pathname).
    """
    require_token()
    from vercel.blob.sync import put_blob  # imported late: dry-run needs no SDK

    local_path = Path(local_path)
    body = local_path.read_bytes()
    content_type, _ = mimetypes.guess_type(local_path.name)
    return put_blob(
        pathname,
        body,
        access="public",
        add_random_suffix=False,
        allow_overwrite=True,
        cache_control_max_age=int(cache_max_age_seconds),
        content_type=content_type or "application/octet-stream",
    )


def _dry_run_listing() -> int:
    """List what a full aggregate sync would upload — no token, no network."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from blob_sync_aggregates import AGGREGATES, DATA_DIR

    print(f"Dry run — {len(AGGREGATES)} aggregate files would upload to Blob:")
    total = 0
    for filename, cache_age in AGGREGATES:
        local = DATA_DIR / filename
        size = local.stat().st_size if local.exists() else -1
        total += max(size, 0)
        status = f"{size:>10,} B" if size >= 0 else "MISSING"
        print(f"  {status}  cache={cache_age:>3}s  data/{filename}")
    print(f"Total: {total:,} bytes across {len(AGGREGATES)} files. No token used.")
    return 0


if __name__ == "__main__":
    # Standalone use is dry-run only; real uploads go through
    # blob_sync_aggregates.py --apply (or import upload_file()).
    raise SystemExit(_dry_run_listing())
