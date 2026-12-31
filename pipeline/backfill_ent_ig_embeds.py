#!/usr/bin/env python3
"""Backfill entertainment IG embeds via the 2026-12-31 lanes.

Runs the two new discovery lanes from enrich-on-publish.py over
recent published ENTERTAINMENT articles that still have no Instagram
embed:
  1. subject resolution (enrich_ig_from_derived_handles) — the
     article subject's own handle, multi-signal identity verified;
  2. maintained-list scan (enrich_ig_from_ent_list) — topical posts
     from handles on entertainment-ig-handles.json, served from the
     embed cache.

Found embeds are applied the way enrich-on-publish applies them:
bare URL on its own line in the body (insert_embed_in_body) plus a
social_embeds entry {"url", "type": "instagram", "author"}. Newly
verified subject handles persist to the maintained list + registry
(IG_PERSIST_VERIFIED on --apply runs).

Usage:
  python3 -u backfill_ent_ig_embeds.py [--hours 24] [--max 15] [--apply]
Without --apply: dry run, reports only.
"""

import argparse, importlib.util, json, os, sys
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)


def _load_enr():
    spec = importlib.util.spec_from_file_location(
        "enrich_on_publish", os.path.join(_HERE, "enrich-on-publish.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--max", type=int, default=15)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    enr = _load_enr()
    enr.IG_PERSIST_VERIFIED = bool(args.apply)

    since = (datetime.now(timezone.utc)
             - timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    articles = enr.sb_get("p2_articles", {
        "select": "id,headline,slug,category,body,social_embeds,"
                  "published_at",
        "status": "eq.published",
        "category": "eq.entertainment",
        "published_at": f"gte.{since}",
        "order": "published_at.desc",
        "limit": "50",
    })
    if not isinstance(articles, list):
        print(f"fetch failed: {str(articles)[:200]}")
        return 1

    targets = [a for a in articles
               if not enr.has_embed(a.get("body") or "", "instagram")]
    print(f"Entertainment articles in last {args.hours}h: "
          f"{len(articles)}; without an IG embed: {len(targets)}")

    cache = enr.load_cache()
    outcomes = {"embedded": [], "no_embed": [], "errors": []}

    for art in targets[:args.max]:
        if enr.IG_RATE_LIMITED:
            print("  ⛔ IG rate limited — stopping")
            break
        enr._IG_DERIVED_ATTEMPTS = 0  # one enrich pass per article
        print(f"\n  📰 {art['headline'][:80]}")
        try:
            url, info = enr.enrich_ig_from_derived_handles(
                art, cache=cache)
            lane = "derived"
            if not url:
                url, info = enr.enrich_ig_from_ent_list(art, cache=cache)
                lane = "ent-list"
        except Exception as e:
            outcomes["errors"].append((art["slug"], str(e)[:160]))
            print(f"     ⚠ error: {e}")
            continue

        if not url:
            outcomes["no_embed"].append(art["slug"])
            print("     → no verified topical IG post found")
            continue

        handle = info.get("handle", "")
        print(f"     → [{lane}] @{handle}: {url} "
              f"(signals: {info.get('identity_signals') or '-'})")
        outcomes["embedded"].append({
            "slug": art["slug"], "handle": handle, "url": url,
            "lane": lane,
            "signals": info.get("identity_signals"),
        })
        if args.apply:
            new_body = enr.insert_embed_in_body(
                art.get("body") or "", url, "instagram")
            embeds = art.get("social_embeds") or []
            if isinstance(embeds, str):
                try:
                    embeds = json.loads(embeds)
                except (json.JSONDecodeError, TypeError):
                    embeds = []
            have = {e.get("url") if isinstance(e, dict) else str(e)
                    for e in embeds}
            if url not in have:
                embeds.append({"url": url, "type": "instagram",
                               "author": handle})
            ok = enr.sb_patch(art["id"], {
                "body": new_body, "social_embeds": embeds,
                "enriched_at": datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")})
            print(f"     {'✅ applied' if ok else '❌ PATCH FAILED'}")

    print("\n═══ Summary ═══")
    print(f"New embeds: {len(outcomes['embedded'])}")
    for e in outcomes["embedded"]:
        print(f"  + {e['slug']} ← @{e['handle']} ({e['lane']}) {e['url']}")
    print(f"No embed found: {len(outcomes['no_embed'])}")
    for s in outcomes["no_embed"]:
        print(f"  - {s}")
    print(f"Errors: {len(outcomes['errors'])}")
    for s, e in outcomes["errors"]:
        print(f"  ! {s}: {e}")
    print(f"Pending verified handles: {enr._IG_PENDING_VERIFIED}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
