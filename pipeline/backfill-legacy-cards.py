#!/usr/bin/env python3
"""Backfill: convert legacy `card_type`-keyed data_cards to the
`type`-keyed shapes ArticlePage renders (enrichment audit §5,
2026-12-16).

5,461 polish-era cards (stat_grid / comparison / timeline /
highlights / hero_stat) in 2,869 published articles were stored but
NEVER displayed — ArticlePage has no `card_type` renderer. This
script reuses the exact, tested polish-path conversion:

    guard_timeline_cards()   (extractive timeline guard, on legacy)
    to_renderable_cards()    (timeline->key_dates,
                              stat_grid/comparison->price_compare,
                              highlights->checklist)
    guard_price_compare_cards()  (defect #57: non-genuine
                              price_compare -> checklist)

Existing renderable `type` cards are preserved verbatim (the polish
`keep` predicate). Nothing is invented: a card that cannot convert
honestly is dropped and logged with its reason.

The single hero_stat card (article 8c59fefa…, Brampton Diwali
Mithai Mela) has label/value items and no hero_stat field — it is a
stat_grid in everything but name. It is rewritten card_type ->
"stat_grid" and routed through the same converter + guards, and
logged explicitly.

Safety:
  - Articles published in the last 30 days are never touched
    (audit: they carry zero legacy cards; enforced here regardless).
  - Articles with anomalous card shapes (non-dict entries, a card
    carrying both `type` and `card_type`) are skipped and logged.
  - Apply mode writes a recovery JSONL (article id + BEFORE value
    of data_cards) ahead of every PATCH.

Usage:
  python3 -u backfill-legacy-cards.py --dry-run [--limit N]
  python3 -u backfill-legacy-cards.py --apply   [--limit N]
"""
import argparse, importlib.util, json, os, re, subprocess, sys
from collections import Counter
from datetime import datetime, timedelta, timezone

PIPELINE = os.path.dirname(os.path.abspath(__file__))
REPORTS = os.path.join(PIPELINE, "reports")

# ── Load the polish converter module (hyphenated filename) ──
_spec = importlib.util.spec_from_file_location(
    "article_polish", os.path.join(PIPELINE, "article-polish.py"))
_polish = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_polish)  # loads env files itself; no calls
to_renderable_cards = _polish.to_renderable_cards
guard_price_compare_cards = _polish.guard_price_compare_cards
guard_timeline_cards = _polish.guard_timeline_cards

BASE = os.environ["SUPABASE_URL"].rstrip("/")
KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
_HDRS = ["-H", f"apikey: {KEY}", "-H", f"Authorization: Bearer {KEY}"]
RECENT_DAYS = 30


def _curl(args, timeout=180):
    """subprocess curl that never leaks argv (headers carry the key)
    into exception text."""
    try:
        r = subprocess.run(["curl", "-sS"] + args, capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"curl timed out after {timeout}s")
    if r.returncode != 0:
        raise RuntimeError(f"curl failed rc={r.returncode}: "
                           f"{r.stderr[:200]}")
    return r.stdout


def fetch_page(offset, limit=1000):
    url = (f"{BASE}/rest/v1/p2_articles"
           f"?select=id,slug,published_at,data_cards"
           f"&status=eq.published&order=id.asc"
           f"&limit={limit}&offset={offset}")
    rows = json.loads(_curl([url] + _HDRS))
    if not isinstance(rows, list):
        raise RuntimeError(f"unexpected response: {str(rows)[:200]}")
    return rows


def fetch_bodies(ids):
    """Fetch body text for a chunk of article ids -> {id: body}."""
    out = {}
    for i in range(0, len(ids), 40):
        chunk = ids[i:i + 40]
        in_list = ",".join(chunk)
        url = (f"{BASE}/rest/v1/p2_articles?select=id,body"
               f"&id=in.({in_list})")
        rows = json.loads(_curl([url] + _HDRS))
        for r in rows:
            out[r["id"]] = r.get("body") or ""
    return out


def patch_cards(article_id, new_cards):
    out = _curl(["-X", "PATCH",
                 f"{BASE}/rest/v1/p2_articles?id=eq.{article_id}",
                 "-H", "Content-Type: application/json",
                 "-H", "Prefer: return=representation",
                 "--data", json.dumps({"data_cards": new_cards})] + _HDRS)
    rows = json.loads(out)
    return (isinstance(rows, list) and rows
            and rows[0].get("data_cards") == new_cards)


def plain_text(html_body):
    t = re.sub(r"<[^>]+>", " ", html_body or "")
    return re.sub(r"\s+", " ", t).strip()


def is_legacy(card):
    return isinstance(card, dict) and bool(card.get("card_type"))


def keep_predicate(card):
    """The polish keep logic, verbatim: pre-existing renderable cards
    survive alongside converted ones."""
    return (isinstance(card, dict)
            and card.get("type") not in (None, "")
            and not (card.get("card_title") and card.get("card_type")
                     and card.get("items")))


_SCALAR_FIELDS = ("label", "value", "name", "text", "date", "event")


def normalize_nones(card):
    """None -> "" in the scalar item fields the converter stringifies
    (str(None) would otherwise persist the literal text "None").
    Returns the number of fields normalized. Data is not invented —
    a missing value stays missing, just empty instead of "None"."""
    n = 0
    items = card.get("items")
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                for f in _SCALAR_FIELDS:
                    if f in it and it[f] is None:
                        it[f] = ""
                        n += 1
    hs = card.get("hero_stat")
    if isinstance(hs, dict):
        for f in ("label", "value", "trend"):
            if f in hs and hs[f] is None:
                hs[f] = ""
                n += 1
    return n


def convert_article(article, body, stats, examples, log):
    """Convert one article's data_cards. Returns new list, or None if
    the article must be skipped (anomaly)."""
    aid = article["id"]
    cards = article.get("data_cards")
    # Defensive unwrap (probe found none, but never guess at shapes).
    if isinstance(cards, str):
        try:
            cards = json.loads(cards)
            stats["string_encoded_rows"] += 1
        except Exception:
            log.append({"id": aid, "slug": article.get("slug"),
                        "outcome": "skipped_unparseable_data_cards"})
            return None
    if not isinstance(cards, list):
        log.append({"id": aid, "slug": article.get("slug"),
                    "outcome": "skipped_nonlist_data_cards"})
        return None
    if any(not isinstance(c, dict) for c in cards):
        log.append({"id": aid, "slug": article.get("slug"),
                    "outcome": "skipped_nondict_card_entry"})
        return None
    if any(c.get("type") and c.get("card_type") for c in cards):
        log.append({"id": aid, "slug": article.get("slug"),
                    "outcome": "skipped_card_with_both_keys"})
        return None

    keep = [c for c in cards if keep_predicate(c)]
    legacy = [c for c in cards if is_legacy(c)]
    try:
        pub_year = int(str(article.get("published_at") or "")[:4])
    except ValueError:
        pub_year = datetime.now(timezone.utc).year
    body_text = plain_text(body)

    converted = []
    for raw in legacy:
        card = json.loads(json.dumps(raw))  # deep copy; never mutate DB row
        kind = card.get("card_type")
        stats["input_by_kind"][kind] += 1
        stats["none_fields_normalized"] += normalize_nones(card)
        if kind == "hero_stat":
            # Explicit handling: label/value items, no hero_stat
            # field — a stat_grid in everything but name. Route it
            # through the identical converter + guards.
            card = dict(card, card_type="stat_grid")
            stats["hero_stat_rewritten"] += 1
            log.append({"id": aid, "slug": article.get("slug"),
                        "outcome": "hero_stat_rewritten_to_stat_grid",
                        "card_title": card.get("card_title")})
            kind = "stat_grid"
        # Timeline guard (extractive) — per-card invocation is
        # semantically identical to the polish whole-list call: the
        # guard transforms timeline cards independently.
        if kind == "timeline":
            kept, dropped = guard_timeline_cards([card], body_text,
                                                 pub_year)
            for d in dropped:
                if "whole card dropped" in d:
                    stats["timeline_cards_dropped"] += 1
                else:
                    stats["timeline_items_dropped"] += 1
                log.append({"id": aid, "slug": article.get("slug"),
                            "outcome": "timeline_guard_drop",
                            "detail": d})
            if not kept:
                continue
            card = kept[0]
        out = to_renderable_cards([card])
        if not out:
            stats["converter_dropped_by_kind"][kind] += 1
            log.append({"id": aid, "slug": article.get("slug"),
                        "outcome": "converter_dropped_empty",
                        "kind": kind,
                        "card_title": card.get("card_title")})
            continue
        conv = out[0]
        guarded, retyped = guard_price_compare_cards([conv])
        if retyped:
            stats["price_compare_retyped"] += 1
        conv = guarded[0]
        stats["converted_by_kind"][kind] += 1
        stats["output_by_type"][conv.get("type")] += 1
        converted.append(conv)

    new_cards = keep + converted
    if len(examples) < 5 and new_cards != cards:
        examples.append({"id": aid, "slug": article.get("slug"),
                         "published_at": article.get("published_at"),
                         "before": cards, "after": new_cards})
    return new_cards


def main():
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0,
                    help="max candidate articles to process (0 = all)")
    args = ap.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    recovery_path = os.path.join(
        REPORTS, f"legacy-card-migration-{stamp}.jsonl")
    report_path = os.path.join(
        REPORTS, f"legacy-card-migration-{stamp}-"
                 f"{'apply' if args.apply else 'dryrun'}.json")

    stats = {
        "articles_scanned": 0, "articles_with_legacy": 0,
        "articles_skipped_recent30": 0, "articles_failed": 0,
        "articles_changed": 0, "articles_patched": 0,
        "articles_emptied": 0, "string_encoded_rows": 0,
        "none_fields_normalized": 0, "hero_stat_rewritten": 0,
        "timeline_items_dropped": 0, "timeline_cards_dropped": 0,
        "price_compare_retyped": 0,
        "input_by_kind": Counter(), "converted_by_kind": Counter(),
        "converter_dropped_by_kind": Counter(),
        "output_by_type": Counter(),
    }
    log, examples = [], []
    cutoff30 = datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)

    # Phase 1: find candidate articles.
    candidates = []
    offset = 0
    while True:
        rows = fetch_page(offset)
        if not rows:
            break
        offset += len(rows)
        stats["articles_scanned"] += len(rows)
        for row in rows:
            dc = row.get("data_cards")
            if isinstance(dc, str):
                try:
                    dc = json.loads(dc)
                except Exception:
                    dc = None
            if isinstance(dc, list) and any(is_legacy(c) for c in dc):
                try:
                    pub = datetime.fromisoformat(
                        str(row.get("published_at")).replace("Z", "+00:00"))
                except Exception:
                    pub = None
                if pub is not None and pub >= cutoff30:
                    stats["articles_skipped_recent30"] += 1
                    log.append({"id": row["id"], "slug": row.get("slug"),
                                "outcome": "skipped_published_last_30d"})
                    continue
                candidates.append(row)
        print(f"  scanned {stats['articles_scanned']}, "
              f"candidates {len(candidates)}", flush=True)
        if len(rows) < 1000:
            break
    stats["articles_with_legacy"] = len(candidates)
    if args.limit:
        candidates = candidates[:args.limit]

    # Phase 2: bodies for the timeline guard.
    bodies = fetch_bodies([c["id"] for c in candidates])
    print(f"  bodies fetched: {len(bodies)}", flush=True)

    recovery = None
    if args.apply:
        recovery = open(recovery_path, "a", encoding="utf-8")

    for i, art in enumerate(candidates, 1):
        try:
            new_cards = convert_article(art, bodies.get(art["id"], ""),
                                        stats, examples, log)
        except Exception as e:
            stats["articles_failed"] += 1
            log.append({"id": art["id"], "slug": art.get("slug"),
                        "outcome": "conversion_error",
                        "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        if new_cards is None:
            continue  # anomaly skip already logged
        if new_cards == art.get("data_cards"):
            log.append({"id": art["id"], "slug": art.get("slug"),
                        "outcome": "no_change"})
            continue
        stats["articles_changed"] += 1
        if not new_cards:
            stats["articles_emptied"] += 1
        if args.dry_run:
            continue
        # Recovery record BEFORE the patch (write-ahead).
        recovery.write(json.dumps(
            {"id": art["id"], "slug": art.get("slug"),
             "published_at": art.get("published_at"),
             "before_data_cards": art.get("data_cards")}) + "\n")
        recovery.flush()
        try:
            ok = patch_cards(art["id"], new_cards)
        except Exception as e:
            ok = False
            log.append({"id": art["id"], "slug": art.get("slug"),
                        "outcome": "patch_error",
                        "error": f"{type(e).__name__}: {e}"[:300]})
        if ok:
            stats["articles_patched"] += 1
        else:
            stats["articles_failed"] += 1
            log.append({"id": art["id"], "slug": art.get("slug"),
                        "outcome": "patch_failed"})
        if i % 200 == 0:
            print(f"  processed {i}/{len(candidates)} "
                  f"patched {stats['articles_patched']}", flush=True)

    if recovery:
        recovery.close()

    out = {"mode": "apply" if args.apply else "dry-run",
           "stats": {k: (dict(v) if isinstance(v, Counter) else v)
                     for k, v in stats.items()},
           "examples": examples, "log": log}
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    print(json.dumps(out["stats"], indent=2, default=str))
    print(f"Report: {report_path}")
    if args.apply:
        print(f"Recovery: {recovery_path}")


if __name__ == "__main__":
    main()
