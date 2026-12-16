#!/usr/bin/env python3
"""Backfill in-body source links for published articles whose body has
ZERO external links (content audit, 2026-12-15).

Reuses pipeline/body_source_links.ensure_body_source_links — the exact
transformation the insert choke point (v3-insert-article.py) now applies
prospectively — and PATCHes only the `body` column. Sources come from
each article's own metadata, normalized the same way the insert path
normalizes them (source_gate.valid_sources over normalize_sources).
Nothing is invented; articles with no usable source are skipped.

Safety invariant, checked per article before any PATCH: the visible
text of the transformed body must equal the original visible text, plus
the Sources footer line's text when a footer was added. If the check
fails the article is skipped, never patched.

Usage:
  python3 -u backfill-body-source-links.py [--days 60] [--limit N]
                                           [--dry-run]
"""
import argparse, importlib.util, json, os, re, subprocess, sys
from datetime import datetime, timedelta, timezone

PIPELINE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PIPELINE)
import body_source_links as bsl
import source_gate

# normalize_sources lives in v3-insert-article.py (not importable by name).
_spec = importlib.util.spec_from_file_location(
    "v3_insert", os.path.join(PIPELINE, "v3-insert-article.py"))
_v3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_v3)  # reads SUPABASE_URL/KEY from env; no calls
normalize_sources = _v3.normalize_sources

BASE = os.environ["SUPABASE_URL"].rstrip("/")
KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
_HDRS = ["-H", f"apikey: {KEY}", "-H", f"Authorization: Bearer {KEY}"]


def _curl(args, timeout=120):
    r = subprocess.run(["curl", "-sS"] + args, capture_output=True,
                       text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[:300])
    return r.stdout


def fetch_page(cutoff_iso, offset, limit=50):
    url = (f"{BASE}/rest/v1/p2_articles"
           f"?select=id,slug,published_at,body,sources"
           f"&status=eq.published&published_at=gte.{cutoff_iso}"
           f"&order=id.asc&limit={limit}&offset={offset}")
    rows = json.loads(_curl([url] + _HDRS))
    if not isinstance(rows, list):
        raise RuntimeError(f"unexpected response: {str(rows)[:200]}")
    return rows


def fetch_one(article_id):
    url = (f"{BASE}/rest/v1/p2_articles?select=id,slug,body,sources"
           f"&id=eq.{article_id}")
    rows = json.loads(_curl([url] + _HDRS))
    return rows[0] if rows else None


def patch_body(article_id, new_body):
    out = _curl(["-X", "PATCH",
                 f"{BASE}/rest/v1/p2_articles?id=eq.{article_id}",
                 "-H", "Content-Type: application/json",
                 "-H", "Prefer: return=representation",
                 "--data", json.dumps({"body": new_body})] + _HDRS)
    rows = json.loads(out)
    return isinstance(rows, list) and rows and rows[0].get("id") == article_id


def visible_text(html_body):
    # Tags are removed WITHOUT inserting a space: an inserted anchor
    # around "India." must not turn the text into "India .". Block
    # boundaries still separate via the markup's own whitespace, and
    # both sides of the comparison go through this same function.
    txt = re.sub(r"<[^>]+>", "", html_body or "")
    import html as _html
    return re.sub(r"\s+", " ", _html.unescape(txt)).strip()


def text_matches(before_body, after_body, footer_names):
    """Invariant: after_body's visible text == before_body's visible
    text with the Sources footer line's text inserted (the footer is
    placed before any trailing related-coverage block, so compare by
    removing the footer text wherever it landed)."""
    vt_old = visible_text(before_body)
    vt_new = visible_text(after_body)
    if not footer_names:
        return vt_new == vt_old
    footer_text = "Sources: " + " · ".join(footer_names)
    if footer_text not in vt_new:
        return False
    stripped = re.sub(r"\s+", " ",
                      vt_new.replace(footer_text, " ", 1)).strip()
    return stripped == vt_old


def linkable_sources(raw_sources):
    """Mirror the insert path: valid_sources over normalize_sources.
    Handles legacy shapes (JSON string / bare URLs) via valid_sources
    first when the raw value is not a plain list of dicts."""
    if isinstance(raw_sources, list) and all(
            isinstance(s, dict) for s in raw_sources):
        return source_gate.valid_sources(normalize_sources(raw_sources))
    valid = source_gate.valid_sources(raw_sources)
    return source_gate.valid_sources(normalize_sources(valid))


def norm_url(u):
    return (u or "").strip().rstrip("/").lower()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--limit", type=int, default=0, help="0 = no limit")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cutoff = (datetime.now(timezone.utc) - timedelta(days=args.days))
    cutoff_iso = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"Cutoff: published_at >= {cutoff_iso} (last {args.days} days)")

    stats = {"scanned_window": 0, "zero_link": 0, "patched": 0,
             "would_patch": 0, "skipped_no_sources": 0,
             "skipped_one_source_only": 0, "skipped_invariant": 0,
             "failed": 0, "already_linked_now": 0}
    log = []
    samples = []  # first 5 patched: {id, slug, before_body, before_sources}

    offset = 0
    done = False
    while not done:
        rows = fetch_page(cutoff_iso, offset)
        if not rows:
            break
        offset += len(rows)
        for row in rows:
            stats["scanned_window"] += 1
            body = row.get("body") or ""
            if bsl.count_external_links(body) > 0:
                continue
            stats["zero_link"] += 1
            if args.limit and (stats["patched"] + stats["would_patch"]
                               >= args.limit):
                done = True
                break
            try:
                srcs = linkable_sources(row.get("sources"))
            except RecursionError:
                # Legacy rows can carry multiply-JSON-encoded sources;
                # source_gate.valid_sources unwraps one layer per recursion.
                # Skip + log rather than kill the run (2026-12-15).
                stats["skipped_no_sources"] += 1
                log.append({"id": row["id"], "slug": row.get("slug"),
                            "published_at": row.get("published_at"),
                            "valid_sources": 0,
                            "outcome": "skipped_pathological_sources_recursion"})
                continue
            new_body, changed, rep = bsl.ensure_body_source_links(body, srcs)
            entry = {"id": row["id"], "slug": row.get("slug"),
                     "published_at": row.get("published_at"),
                     "valid_sources": len(srcs), "report": rep}
            if not changed:
                if len(srcs) == 0:
                    stats["skipped_no_sources"] += 1
                    entry["outcome"] = "skipped_no_usable_sources"
                else:
                    stats["failed"] += 1
                    entry["outcome"] = "transform_no_change_unexpected"
                log.append(entry)
                continue
            # Safety invariant: visible text preserved (footer aside).
            if not text_matches(body, new_body, rep["footer"]):
                stats["skipped_invariant"] += 1
                entry["outcome"] = "skipped_text_invariant"
                log.append(entry)
                continue
            if len(srcs) == 1:
                stats["skipped_one_source_only"] += 1
                entry["one_source"] = True
            if args.dry_run:
                stats["would_patch"] += 1
                entry["outcome"] = "dry_run_would_patch"
                log.append(entry)
                continue
            try:
                ok = patch_body(row["id"], new_body)
            except Exception as e:
                ok = False
                entry["error"] = str(e)[:200]
            if ok:
                stats["patched"] += 1
                entry["outcome"] = "patched"
                if len(samples) < 5:
                    samples.append({"id": row["id"], "slug": row.get("slug"),
                                    "before_body": body,
                                    "before_sources": row.get("sources"),
                                    "footer": rep["footer"]})
            else:
                stats["failed"] += 1
                entry["outcome"] = "patch_failed"
            log.append(entry)
        print(f"  ... window scanned {stats['scanned_window']}, "
              f"zero-link {stats['zero_link']}, patched {stats['patched']}",
              flush=True)

    print(json.dumps(stats, indent=2))
    with open("/tmp/backfill_body_links_log.json", "w") as f:
        json.dump({"stats": stats, "entries": log, "samples": samples}, f)
    print("Log: /tmp/backfill_body_links_log.json")

    # ---- Sample verification: re-read 5 patched rows fresh ----
    if samples and not args.dry_run:
        print("\nSample verification (fresh re-read of 5 patched rows):")
        all_ok = True
        for s in samples:
            row = fetch_one(s["id"])
            if not row:
                print(f"  ✗ {s['slug']}: row not found on re-read")
                all_ok = False
                continue
            ext = bsl.external_link_urls(row["body"])
            meta_urls = {norm_url(x["url"]) for x in
                         linkable_sources(s["before_sources"])}
            links_ok = len(ext) > 0 and all(
                norm_url(u) in meta_urls for u in ext)
            text_ok = text_matches(s["before_body"], row["body"],
                                   s["footer"])
            sources_ok = row.get("sources") == s["before_sources"]
            ok = links_ok and text_ok and sources_ok
            all_ok = all_ok and ok
            print(f"  {'✓' if ok else '✗'} {s['slug']}: "
                  f"ext_links={len(ext)} links_match_metadata={links_ok} "
                  f"text_intact={text_ok} sources_unchanged={sources_ok}")
        print("Sample verification:", "ALL OK" if all_ok else "FAILURES — see above")


if __name__ == "__main__":
    main()
