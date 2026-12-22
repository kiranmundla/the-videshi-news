# Image Rights & Provenance Record — Schema (Phase 2, shadow)

Store: `pipeline/.state/image-rights.jsonl` (append-only JSONL; latest
record per `asset_id` wins). Module: `pipeline/image_rights.py`.
Spec: Master Brief §9. Companion to `image_ledger.py` (the ledger
records placements; this store records what may legally be done
with an asset, per placement).

## Fields

| Field | Type | Notes |
|---|---|---|
| `asset_id` | string | `provider:canonical-file-key` (image_ledger.file_key_for) or `provider:sha256:<16>` |
| `provider` | string | e.g. `pib`, `official_source`, `fotocorp`, `wikimedia`, `dvids` |
| `source_page_url` | string | Page the asset was found on |
| `original_asset_url` | string | The asset file URL itself |
| `photographer` | string\|null | Credit line name |
| `copyright_owner` | string\|null | Rights holder if different |
| `license_type` | string\|null | e.g. `CC BY 4.0`, `public-domain`, `RM-editorial` |
| `license_url` | string\|null | Licence text URL |
| `permission_evidence` | string\|null | Press-kit URL, PR email ref, accreditation ref — the record that proves permission |
| `attribution` | string\|null | Exact credit string to publish |
| `capture_date` | string\|null | When the photo was TAKEN (never upload date) |
| `event_id` | string\|null | Event identifier the asset depicts |
| `relevance_score` | number | image_event_match score 0–100 at evaluation time |
| `rights_status` | enum | See below. Default `unknown` |
| `article_allowed`, `homepage_allowed`, `social_preview_allowed`, `social_upload_allowed`, `newsletter_allowed`, `video_allowed`, `archive_allowed`, `cropping_allowed` | bool | Per-placement permissions, all default `false` |
| `expiration_date` | string\|null | Rights lapse date (ISO) |
| `reviewed_by`, `reviewed_at` | string\|null | Human reviewer — REQUIRED before `is_publishable` can return true |
| `recorded_at` | string | Append timestamp (UTC ISO) |
| `article_id`, `slug` | string\|null | Article the record was evaluated for |
| `notes` | string\|null | Free text |

## rights_status enum

`unknown` · `pending_review` · `licensed` · `permission_granted` ·
`verified_public_domain` · `verified_creative_commons` ·
`official_embed_only` · `restricted` · `expired` · `withdrawn`

## The gate

`image_rights.is_publishable(record, placement)` returns true ONLY
when: status ∈ {licensed, permission_granted,
verified_public_domain, verified_creative_commons}, the placement
boolean is true, the record is unexpired, and `reviewed_by` is set.
`official_embed_only` clears only `placement="embed"` — never a
file placement. Unknown/unresolved rights are NEVER publishable.
Phase 2 is shadow-only: records are evidence for a future human
review queue, not publication clearance.
