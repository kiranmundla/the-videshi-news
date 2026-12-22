#!/usr/bin/env python3
"""image_rights.py — Phase 2 (shadow): image rights & provenance
store (Master Brief §9). Sibling to image_ledger.py: the ledger
records what was PLACED; this store records what we may legally
DO with an asset, per placement.

Store: pipeline/.state/image-rights.jsonl (append-only JSONL;
IMAGE_RIGHTS_PATH env overrides — tests use a temp path).
Schema: pipeline/image-rights-schema.md.

Rules (non-negotiable, spec §9):
  - Default rights_status is "unknown".
  - An asset is publishable for a placement ONLY when its status
    is one of the cleared statuses AND that placement's boolean
    is true AND the record is not expired/withdrawn.
  - Shadow mode only RECORDS. Nothing in this module publishes,
    and no caller may treat a record here as publication
    clearance until a human reviewer sets reviewed_by/at.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))

RIGHTS_STATUSES = (
    "unknown", "pending_review", "licensed", "permission_granted",
    "verified_public_domain", "verified_creative_commons",
    "official_embed_only", "restricted", "expired", "withdrawn",
)

CLEARED_STATUSES = frozenset({
    "licensed", "permission_granted",
    "verified_public_domain", "verified_creative_commons",
})

PLACEMENTS = (
    "article", "homepage", "social_preview", "social_upload",
    "newsletter", "video", "archive", "cropping",
)

RECORD_FIELDS = (
    "asset_id", "provider", "source_page_url", "original_asset_url",
    "photographer", "copyright_owner", "license_type", "license_url",
    "permission_evidence", "attribution", "capture_date", "event_id",
    "relevance_score", "rights_status",
) + tuple(f"{p}_allowed" for p in PLACEMENTS) + (
    "expiration_date", "reviewed_by", "reviewed_at", "recorded_at",
    "article_id", "slug", "notes",
)


def rights_path():
    env = os.environ.get("IMAGE_RIGHTS_PATH")
    if env:
        return env
    return os.path.join(HERE, ".state", "image-rights.jsonl")


def _now():
    return datetime.now(timezone.utc).isoformat()


def asset_id_for(original_asset_url, provider=""):
    """Stable asset id from the canonical file key when possible
    (reuses image_ledger.file_key_for), else a URL hash."""
    try:
        import image_ledger
        key = image_ledger.file_key_for(original_asset_url)
    except Exception:
        key = None
    if key:
        return f"{provider or 'unknown'}:{key}"
    h = hashlib.sha256(str(original_asset_url or "").encode()).hexdigest()
    return f"{provider or 'unknown'}:sha256:{h[:16]}"


def empty_record(**overrides):
    rec = {f: None for f in RECORD_FIELDS}
    rec["rights_status"] = "unknown"
    rec["relevance_score"] = 0
    for p in PLACEMENTS:
        rec[f"{p}_allowed"] = False
    rec["recorded_at"] = _now()
    for k, v in overrides.items():
        if k not in RECORD_FIELDS:
            raise ValueError(f"unknown rights field: {k}")
        rec[k] = v
    if rec["rights_status"] not in RIGHTS_STATUSES:
        raise ValueError(f"invalid rights_status: {rec['rights_status']}")
    return rec


def record_rights(**fields):
    """Validate + append one rights record. Returns the record."""
    rec = empty_record(**fields)
    if not rec["asset_id"]:
        rec["asset_id"] = asset_id_for(rec.get("original_asset_url"),
                                       rec.get("provider") or "")
    path = rights_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


def read_rights(path=None):
    path = path or rights_path()
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def latest_by_asset(records=None):
    """Latest record per asset_id wins (append-only corrections)."""
    out = {}
    for rec in (records if records is not None else read_rights()):
        if rec.get("asset_id"):
            out[rec["asset_id"]] = rec
    return out


def get_rights(asset_id, records=None):
    return latest_by_asset(records).get(asset_id)


def _expired(rec):
    exp = rec.get("expiration_date")
    if not exp:
        return False
    m = re.search(r"20\d{2}-\d{2}-\d{2}", str(exp))
    if not m:
        return False
    today = datetime.now(timezone.utc).date().isoformat()
    return m.group(0) < today


def is_publishable(rec, placement="article"):
    """THE gate (spec §9): unresolved rights are never publishable.

    True only when: record exists, status is a cleared status,
    the placement boolean is true, the record is not past its
    expiration, and a human reviewer is recorded (reviewed_by).
    `official_embed_only` is cleared ONLY for placements rendered
    as embeds — callers must pass placement="embed" for those,
    which is deliberately not in PLACEMENTS for file use."""
    if not rec:
        return False
    if placement == "embed":
        return rec.get("rights_status") == "official_embed_only" \
            and not _expired(rec)
    if placement not in PLACEMENTS:
        raise ValueError(f"unknown placement: {placement}")
    if rec.get("rights_status") not in CLEARED_STATUSES:
        return False
    if rec.get("rights_status") in ("expired", "withdrawn", "restricted"):
        return False
    if _expired(rec):
        return False
    if not rec.get(f"{placement}_allowed"):
        return False
    if not rec.get("reviewed_by"):
        return False  # no human review recorded → not cleared
    return True


if __name__ == "__main__":
    import sys
    n = len(read_rights())
    print(f"image-rights store: {n} records at {rights_path()}")
    sys.exit(0)
