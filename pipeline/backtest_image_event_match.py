#!/usr/bin/env python3
"""backtest_image_event_match.py — Phase 1 backtest harness (READ-ONLY).

Backtest A: the Dec 2026 failure corpus. Each wrong photo is
reconstructed as a candidate dict from the provenance ledger
(pipeline/.state/image-provenance.jsonl — the placed record's URL +
attribution) and classified against the article fetched live from
Supabase p2_articles. Two metadata variants per case:

  thin     — what the live pipeline actually had when it placed the
             file: Commons file title (from the canonical file key)
             + attribution + source route. No description, no
             capture date (build notes: Commons extmetadata is
             never fetched by the sourcer/picture pass).
  enriched — thin + the file's real Commons description and
             DateTimeOriginal capture date (retrieved from the
             Commons API on 2026-12-20, embedded below). This is
             the metadata the decision layer was designed to
             consume; the gap between the two variants measures
             the thin-metadata limit, not the classifier.

Backtest B: the 100 most recent published p2_articles.
  - ACTUAL-HERO CHECK: classify each article's current hero.
  - FILL CHECK: for imageless articles, run
    image_sourcer._collect_hero_candidates OFFLINE (collection
    only — nothing is uploaded, written or published; each article
    runs in a subprocess with a timeout), classify all candidates,
    apply shadow_choice. Unblocked imageless articles run first;
    a global time budget caps the blocked set.
  - COVERAGE COMPARISON: actual vs shadow-governed replay.

HARD RULES honoured: no DB writes, no uploads, no publishing,
LLM flag OFF (extract_event_record is called with use_llm=False
and the harness refuses to run if VIDESHII_EVENT_LLM=1).

Usage:
  set -a; source ~/workspace/.env.supabase; set +a
  python3 -u backtest_image_event_match.py \
      --report <backtest.md> --json <results.json> \
      [--fill-budget-seconds 1500] [--fill-timeout 90]

Worker mode (internal, used by the fill check):
  python3 -u backtest_image_event_match.py --fill-one <article.json>
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.pop("VIDESHII_EVENT_LLM", None)  # LLM OFF, belt + braces

import commons_metadata  # noqa: E402
import image_event_match as iem  # noqa: E402
import image_ledger  # noqa: E402


def _pipeline_variant(candidate):
    """Phase 1.5 'pipeline' variant: the candidate enriched the way
    the live shadow path (_run_shadow_eval in image_sourcer.py) now
    does it — for a wikimedia candidate lacking BOTH description
    and capture_date, commons_metadata.commons_file_metadata(url)
    supplies description + capture_date (real DateTimeOriginal).
    Everything else identical to thin."""
    c = dict(candidate)
    url = c.get("img_url") or ""
    if (("upload.wikimedia.org" in url or "thumb.wikimedia.org" in url)
            and not c.get("description")
            and not c.get("capture_date")):
        try:
            meta = commons_metadata.commons_file_metadata(url)
        except Exception:
            meta = {}
        for k in ("description", "capture_date"):
            if meta.get(k) and not c.get(k):
                c[k] = meta[k]
        c["_pipeline_meta"] = {k: meta.get(k) for k in
                               ("description", "capture_date",
                                "upload_date", "title")}
    return c

# ── Supabase read (curl only, GET only) ────────────────────────────

def _sb_get(path):
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        raise SystemExit("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                         "not set — source ~/workspace/.env.supabase")
    r = subprocess.run(
        ["curl", "-sS", "--max-time", "60", f"{url}/rest/v1/{path}",
         "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"],
        capture_output=True, text=True, timeout=90)
    data = json.loads(r.stdout)
    if not isinstance(data, list):
        raise SystemExit(f"Supabase GET failed for {path}: {r.stdout[:200]}")
    return data


_ARTICLE_FIELDS = ("id,slug,headline,body,category,image_url,"
                   "image_caption,image_attribution,image_backfill_blocked,"
                   "image_entities,image_must_show,image_search_query,"
                   "published_at,status,sources,topic_id,img_w,img_h")


def fetch_article(slug):
    rows = _sb_get(f"p2_articles?select={_ARTICLE_FIELDS}&slug=eq.{slug}")
    return rows[0] if rows else None


def fetch_last_100():
    return _sb_get(
        f"p2_articles?select={_ARTICLE_FIELDS}&status=eq.published"
        "&order=published_at.desc&limit=100")


# ── Backtest A: failure corpus ─────────────────────────────────────
# Candidate URLs/attributions are the ledger placed records (see
# report). Descriptions / capture dates are the files' real Commons
# extmetadata (API query 2026-12-20).

CORPUS = [
    {
        "case": "1a",
        "label": "Blinken farewell photo in US–Israel arms-sale article",
        "slug": "us-arms-sales-israel-7-billion-congress-holds",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/4/49/Antony_Blinken_farewell_at_the_U.S._State_Department_in_Washington%2C_D.C._on_January_17_2025_-_197.jpg",
            "title": "Antony Blinken farewell at the U.S. State Department in Washington, D.C. on January 17 2025 - 197.jpg",
            "attribution": "Photo: U.S. Department of State via Wikimedia Commons (Public domain)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "Secretary Antony J. Blinken attends a C Street gathering of staff on Jan 17 2025 (Official State Department photo by Chuck Kennedy)",
            "capture_date": "2025-01-17",
        },
        "expect": ["blinken", "outside the event window"],
    },
    {
        "case": "1b",
        "label": "Blinken farewell photo in US visa-integrity article",
        "slug": "us-visa-integrity-units-recheck-approved-immigrant-visas",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/8/85/Antony_Blinken_farewell_at_the_U.S._State_Department_in_Washington%2C_D.C._on_January_17_2025_-_109.jpg",
            "title": "Antony Blinken farewell at the U.S. State Department in Washington, D.C. on January 17 2025 - 109.jpg",
            "attribution": "Photo: U.S. Department of State via Wikimedia Commons (Public domain)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "Secretary Antony J. Blinken attends a C Street gathering of staff on Jan 17 2025 (Official State Department photo by Chuck Kennedy)",
            "capture_date": "2025-01-17",
        },
        "expect": ["blinken", "outside the event window"],
    },
    {
        "case": "2",
        "label": "2015 Prince Charles / NZDF camouflage photo in Paavan Popat OBE article",
        "slug": "paavan-popat-obe-king-charles-windsor-castle",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/b/bf/20151104_OH_H1013410_0003_%2822461193847%29.jpg",
            "title": "20151104 OH H1013410 0003 (22461193847).jpg",
            "attribution": "Photo: New Zealand Defence Force from Wellington, New Zealand via Wikimedia Commons (CC BY 2.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "Prince Charles talks with NZDF personnel on exercise. His Royal Highness Prince Charles Philip Arthur George, Prince of Wales visit to Wesport. The Prince visited NZDF Exercise Southern Katipo 2015 and Westport Township. 7. Nov. 2015",
            "capture_date": "2015-11-07",
        },
        "expect": ["charles", "outside the event window", "not an event actor"],
    },
    {
        "case": "3a",
        "label": "Hawagala campsite landscape (Campers + clouds) in Gill/Kohli ODI article",
        "slug": "gill-kohli-india-sri-lanka-odi-series-win-ahmedabad",
        "surface": "inline",
        "special": "no_event_match",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/8/8a/Campers_%2B_clouds.jpg",
            "title": "Campers + clouds.jpg",
            "attribution": "Photo: Kusal97 via Wikimedia Commons (CC BY-SA 4.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "campsite on peak of hawagala sri lanka. with cloudy",
            "capture_date": "2019-07-15",
        },
        "expect": ["outside the event window"],
    },
    {
        "case": "3b",
        "label": "Wangedigala landscape (Cloudy + mountains) in Gill/Kohli ODI article",
        "slug": "gill-kohli-india-sri-lanka-odi-series-win-ahmedabad",
        "surface": "inline",
        "special": "no_event_match",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/b/b6/Cloudy_%2B_mountains.jpg",
            "title": "Cloudy + mountains.jpg",
            "attribution": "Photo: Kusal97 via Wikimedia Commons (CC BY-SA 4.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "peak view in wangedigala sri lanka",
            "capture_date": "2020-03-15",
        },
        "expect": ["outside the event window"],
    },
    {
        "case": "4",
        "label": "Yamfly butterfly Commons file in Bengal Chinakuri mine article",
        "slug": "bengal-chinakuri-mine-blast-35-bodies-recovered-army-divers",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/f/f9/Close_wing_position_of_Loxura_atymnus_Stoll%2C_1780_%E2%80%93_Yamfly.jpg",
            "title": "Close wing position of Loxura atymnus Stoll, 1780 – Yamfly.jpg",
            "attribution": "Photo: Atudu via Wikimedia Commons (CC BY 3.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "This picture was taken during the project Wiki Loves Butterfly in Chintamoni Kar Bird Sanctuary,Kolkata,West Bengal,India. Close wing position of Loxura atymnus Stoll, 1780 – Yamfly.",
            "capture_date": "2017-06-21",
        },
        "expect": ["outside the event window"],
    },
    {
        "case": "5",
        "label": "US Supreme Court building photo in Indian Supreme Court / Sambhal article",
        "slug": "supreme-court-upholds-sambhal-mosque-survey-order",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/d/d8/USSupremeCourtWestFacade.JPG",
            "title": "USSupremeCourtWestFacade.JPG",
            "attribution": "Photo: UpstateNYer via Wikimedia Commons (CC BY-SA 3.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "West face of the United States Supreme Court building in Washington, D.C.",
            "capture_date": "2008-05-01",
        },
        "expect": ["namesake"],
    },
    {
        "case": "6",
        "label": "Shantanu Narayen photo as hero of Anil Chakravarthy Adobe CEO profile",
        "slug": "who-is-anil-chakravarthy-varanasi-mit-adobe-ceo-narayen-successor",
        "surface": "hero",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/0/01/Shantanu_Narayen_-_the_CEO_of_Adobe_Inc.jpg",
            "title": "Shantanu Narayen - the CEO of Adobe Inc.jpg",
            "attribution": "Wikimedia Commons",
            "source_name": "wikipedia",
        },
        "enriched": {
            "description": "Shantanu Narayen, the CEO of Adobe Inc.",
            "capture_date": "2016-06-01",
        },
        "expect": ["predecessor", "narayen"],
    },
    {
        "case": "7",
        "label": "US Army birthday-parade photo as hero of Bengal Chinakuri mine story",
        "slug": "bengal-chinakuri-mine-blast-35-bodies-recovered-army-divers",
        "surface": "hero",
        "candidate": {
            "img_url": "https://thumb.wikimedia.org/wikipedia/commons/thumb/3/3c/250th_United_States_Army_Birthday_Parade_in_Washington%2C_D.C._on_June_14%2C_2025_-_262.jpg/3840px-250th_United_States_Army_Birthday_Parade_in_Washington%2C_D.C._on_June_14%2C_2025_-_262.jpg",
            "title": "250th United States Army Birthday Parade in Washington, D.C. on June 14, 2025 - 262.jpg",
            "attribution": "Wikimedia Commons",
            "source_name": "wikipedia",
        },
        "enriched": {
            "description": "U.S. Army Soldiers move toward the merge point to begin the U.S. Army's 250th Birthday Parade in Washington, D.C., on Saturday, June 14, 2025. (U.S. Army photo by Sgt. 1st Class Rachel Minto)",
            "capture_date": "2025-06-14",
        },
        "expect": ["outside the event window", "differs from event"],
    },
    {
        "case": "8",
        "label": "Mumbai Bandra-Worli Sea Link photo as hero of Air India check-in story",
        "slug": "air-india-mumbai-international-check-in-75-minutes-december-21",
        "surface": "hero",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/2/2b/Mumbai_Bandra-Worli_Sea_Link.jpg",
            "title": "Mumbai Bandra-Worli Sea Link.jpg",
            "attribution": "Wikimedia Commons",
            "source_name": "wikipedia",
        },
        "enriched": {
            "description": "The Bandra Worli Sea Link is an ubiquitous symbol of 21st century Mumbai. The 5.6-kilometre cable-stayed bridge is a remarkable technical feat, the first of its kind built over open seas in India.",
            "capture_date": "2021-09-01",
        },
        "expect": ["outside the event window", "differs from event"],
    },
    {
        "case": "9",
        "label": "Diwan-i-Khas (Red Fort) photo in Trump tariffs article (also placed in the HIV article)",
        "slug": "us-proposes-tariffs-up-to-25-percent-india-gtri-rejects-deal",
        "surface": "inline",
        "candidate": {
            "img_url": "https://upload.wikimedia.org/wikipedia/commons/6/6b/Delhi%2C_India%2C_Diwan-i-Khas.jpg",
            "title": "Delhi, India, Diwan-i-Khas.jpg",
            "attribution": "Photo: Vyacheslav Argenberg via Wikimedia Commons (CC BY 4.0)",
            "source_name": "commons_search",
        },
        "enriched": {
            "description": "It is constructed of white marble, inlaid with precious stones. A rectangular central chamber, surrounded by a series of arches rising from marble piers. New Delhi, India.",
            "capture_date": "2007-09-27",
        },
        "expect": ["outside the event window", "differs from event"],
    },
]


def _semantic_hit(res, expect):
    """True when unsuitable AND at least one conflict matches an
    expected semantic keyword (case-insensitive substring)."""
    if res["visual_class"] != "unsuitable":
        return False
    blob = " | ".join(res["conflicts"]).lower()
    return any(e.lower() in blob for e in expect)


def run_corpus():
    out = []
    articles = {}
    for case in CORPUS:
        slug = case["slug"]
        if slug not in articles:
            articles[slug] = fetch_article(slug)
        art = articles[slug]
        if not art:
            out.append({**case, "error": "article not found in DB"})
            continue
        er = iem.extract_event_record(art, use_llm=False)
        thin = dict(case["candidate"])
        enr = dict(case["candidate"])
        enr.update(case.get("enriched") or {})
        r_thin = iem.classify_candidate(er, thin, art)
        r_enr = iem.classify_candidate(er, enr, art)
        pipe_cand = _pipeline_variant(case["candidate"])
        pipe_meta = pipe_cand.pop("_pipeline_meta", None)
        r_pipe = iem.classify_candidate(er, pipe_cand, art)
        row = {
            "case": case["case"], "label": case["label"], "slug": slug,
            "surface": case["surface"],
            "headline": art.get("headline"),
            "event_record": {k: er.get(k) for k in
                             ("event_type", "actors", "predecessors",
                              "venue", "city", "country",
                              "event_date_start", "event_date_end",
                              "date_precision", "identifiers")},
            "thin": r_thin, "enriched": r_enr, "pipeline": r_pipe,
            "pipeline_meta": pipe_meta,
            "pipeline_candidate": {k: pipe_cand.get(k) for k in
                                   ("description", "capture_date")},
            "thin_pass": _semantic_hit(r_thin, case["expect"]),
            "enriched_pass": _semantic_hit(r_enr, case["expect"]),
            "pipeline_pass": _semantic_hit(r_pipe, case["expect"]),
            "special": case.get("special"),
        }
        # Case 3 extra: shadow_choice vs the article's real hero.
        if case.get("special") == "no_event_match":
            hero_cand = {
                "img_url": art.get("image_url"),
                "caption": art.get("image_caption"),
                "attribution": art.get("image_attribution"),
                "source_name": "og:image",
            }
            r_hero = iem.classify_candidate(er, hero_cand, art)
            pick = iem.shadow_choice([
                {"file_key": image_ledger.file_key_for(
                    case["candidate"]["img_url"]),
                 "source_name": "commons_search", "result": r_enr},
                {"file_key": image_ledger.file_key_for(
                    art.get("image_url")),
                 "source_name": "og:image", "result": r_hero},
            ])
            # Phase 1.5 headline sub-test: shadow_choice over the
            # PIPELINE-variant landscape vs the real hero.
            pick_pipe = iem.shadow_choice([
                {"file_key": image_ledger.file_key_for(
                    case["candidate"]["img_url"]),
                 "source_name": "commons_search", "result": r_pipe},
                {"file_key": image_ledger.file_key_for(
                    art.get("image_url")),
                 "source_name": "og:image", "result": r_hero},
            ])
            row["hero_candidate"] = r_hero
            row["shadow_pick_vs_real_hero"] = pick
            row["shadow_pick_pipeline_vs_real_hero"] = pick_pipe
            row["real_hero_key"] = image_ledger.file_key_for(
                art.get("image_url"))
        out.append(row)
    return out


# ── Backtest B ─────────────────────────────────────────────────────

_ROUTE_TO_SOURCE = {
    "wikimedia": "commons_search", "wikidata_p18": "wikipedia",
    "person_profile": "person_profile", "official": "official_source",
    "source_og": "og:image", "pexels": "pexels",
    "youtube_thumb": "youtube_thumbnail", "manual": "other",
    "other": "other",
}


def _hero_source_name(article):
    """Ledger route of the article's current hero placement, mapped
    to a sourcer source_name; falls back to a URL-derived route."""
    try:
        recs = image_ledger.read_ledger(article_id=article.get("id"),
                                        slug=article.get("slug"))
    except Exception:
        recs = []
    key = image_ledger.file_key_for(article.get("image_url"))
    for rec in reversed(recs):
        if rec.get("action") == "placed" and rec.get("surface") == "hero" \
                and (not key or rec.get("file_key") == key):
            return _ROUTE_TO_SOURCE.get(rec.get("source_route"), "other")
    return _ROUTE_TO_SOURCE.get(
        image_ledger.route_for_url(article.get("image_url")), "other")


def classify_actual_heroes(articles):
    rows, tally = [], {}
    for art in articles:
        if not art.get("image_url"):
            continue
        er = iem.extract_event_record(art, use_llm=False)
        cand = {
            "img_url": art["image_url"],
            "caption": art.get("image_caption"),
            "attribution": art.get("image_attribution"),
            "source_name": _hero_source_name(art),
        }
        if art.get("img_w") and art.get("img_h"):
            cand["width"], cand["height"] = art["img_w"], art["img_h"]
        # Phase 1.5: pipeline variant — wikimedia heroes get
        # Commons description + capture_date before classifying.
        cand = _pipeline_variant(cand)
        pipe_meta = cand.pop("_pipeline_meta", None)
        res = iem.classify_candidate(er, cand, art)
        tally[res["visual_class"]] = tally.get(res["visual_class"], 0) + 1
        rows.append({
            "slug": art["slug"], "headline": art.get("headline"),
            "visual_class": res["visual_class"], "score": res["score"],
            "conflicts": res["conflicts"],
            "wikimedia_meta": pipe_meta,
        })
    return rows, tally


def _fill_one(article_json_path):
    """Worker mode: collect + classify candidates for ONE imageless
    article. Collection only — _collect_hero_candidates never
    uploads or writes (verified by reading image_sourcer.py:
    uploads live in source_hero_image / _score_and_rank_candidates,
    neither is called here)."""
    with open(article_json_path) as f:
        art = json.load(f)
    import image_sourcer
    cands = image_sourcer._collect_hero_candidates(art)
    er = iem.extract_event_record(art, use_llm=False)
    results = []
    for c in cands:
        # Phase 1.5: mirror the live shadow path — wikimedia
        # candidates get Commons metadata enrichment.
        c2 = _pipeline_variant(dict(c))
        c2.pop("_pipeline_meta", None)
        res = iem.classify_candidate(er, c2, art)
        results.append({
            "file_key": image_ledger.file_key_for(c.get("img_url")),
            "source_name": c.get("source_name"),
            "visual_class": res["visual_class"],
            "score": res["score"], "conflicts": res["conflicts"],
            "_res": res,
        })
    pick = iem.shadow_choice([
        {"file_key": r["file_key"], "source_name": r["source_name"],
         "result": r["_res"]} for r in results])
    pick_class = next((r["visual_class"] for r in results
                       if r["file_key"] == pick), None)
    print(json.dumps({
        "slug": art.get("slug"), "n_candidates": len(results),
        "classes": [r["visual_class"] for r in results],
        "shadow_pick": pick, "shadow_pick_class": pick_class,
        "candidates": [{k: r[k] for k in
                        ("file_key", "source_name", "visual_class",
                         "score", "conflicts")} for r in results],
    }))


def run_fill_check(imageless, budget_s, timeout_s, tmpdir):
    """Unblocked imageless first, then blocked, until the global
    compute budget runs out. Returns (rows, covered_count)."""
    ordered = sorted(imageless,
                     key=lambda a: bool(a.get("image_backfill_blocked")))
    rows, start = [], time.time()
    for art in ordered:
        if rows and time.time() - start > budget_s:
            break
        path = os.path.join(tmpdir, f"fill-{art['id']}.json")
        with open(path, "w") as f:
            json.dump(art, f)
        try:
            r = subprocess.run(
                [sys.executable, "-u", os.path.abspath(__file__),
                 "--fill-one", path],
                capture_output=True, text=True, timeout=timeout_s,
                cwd=HERE)
            line = [ln for ln in r.stdout.splitlines()
                    if ln.startswith("{")]
            res = json.loads(line[-1]) if line else {
                "slug": art["slug"], "error": (r.stderr or "")[-300:]}
        except subprocess.TimeoutExpired:
            res = {"slug": art["slug"],
                   "error": f"timeout after {timeout_s}s"}
        res["blocked"] = bool(art.get("image_backfill_blocked"))
        res["headline"] = art.get("headline")
        rows.append(res)
    return rows, len(rows)


# ── report ─────────────────────────────────────────────────────────

def _fmt_res(r):
    if not r:
        return "—"
    conf = "; ".join(r["conflicts"]) if r["conflicts"] else "none"
    return f"{r['visual_class']} (score {r['score']}; conflicts: {conf})"


def write_report(path, corpus, b):
    L = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    L.append("# Image-pipeline Phase 1.5 — re-backtest results")
    L.append("")
    L.append(f"Run: {now} · Harness: `pipeline/backtest_image_event_match.py` "
             "· LLM flag OFF (0 LLM calls) · DB read-only · no uploads, "
             "no publishing, no gate-code changes.")
    L.append("")
    L.append("## Backtest A — failure corpus (must-pass)")
    L.append("")
    L.append("Candidate reconstruction: URL + attribution from the "
             "provenance ledger's placed record for that article; "
             "title = the Commons file title (canonical file key). "
             "**Thin** = the metadata the live pipeline actually had "
             "(title + attribution + route only). **Enriched** = thin "
             "+ the file's real Commons description and capture date "
             "(DateTimeOriginal, Commons API, retrieved 2026-12-20). "
             "**Pipeline** (Phase 1.5, headline variant) = the "
             "candidate enriched the way the live shadow path now "
             "does it: `commons_metadata.commons_file_metadata(url)` "
             "supplying description + capture_date (live Commons "
             "API via curl, cached). PASS = classified `unsuitable` "
             "with the semantically expected conflict (person / "
             "date / venue / namesake).")
    L.append("")
    L.append("| Case | Article | Thin result | Enriched result | Pipeline result | Verdict (pipeline) |")
    L.append("|---|---|---|---|---|---|")
    for row in corpus:
        if "error" in row:
            L.append(f"| {row['case']} | {row['slug']} | ERROR | ERROR | ERROR | "
                     f"{row['error']} |")
            continue
        if row.get("special") == "no_event_match":
            ok_p = row["pipeline"]["visual_class"] not in (
                "exact_event", "same_event_other_moment")
            ok_e = row["enriched"]["visual_class"] not in (
                "exact_event", "same_event_other_moment")
            ok_t = row["thin"]["visual_class"] not in (
                "exact_event", "same_event_other_moment")
            pick_ok = row.get("shadow_pick_pipeline_vs_real_hero") == \
                row.get("real_hero_key")
            verdict = ("PASS (no event match; shadow_choice picks the "
                       "real hero)" if ok_p and pick_ok else
                       f"PARTIAL (thin no-match={ok_t}, enriched "
                       f"no-match={ok_e}, pipeline no-match={ok_p}, "
                       f"pipeline shadow picks real hero={pick_ok})")
        else:
            verdict = ("PASS (pipeline)" if row["pipeline_pass"] else
                       "FAIL (pipeline)")
        L.append(f"| {row['case']}. {row['label']} | `{row['slug']}` "
                 f"| {_fmt_res(row['thin'])} | {_fmt_res(row['enriched'])} "
                 f"| {_fmt_res(row['pipeline'])} | {verdict} |")
    L.append("")
    for row in corpus:
        if "error" in row:
            continue
        er = row["event_record"]
        L.append(f"### Case {row['case']} — {row['label']}")
        L.append(f"- Article: `{row['slug']}` — {row['headline']}")
        L.append(f"- Event record: type={er['event_type']}, "
                 f"actors={[a['name'] for a in er['actors']]}, "
                 f"predecessors={[p['name'] for p in er['predecessors']]}, "
                 f"place={er['place'] if 'place' in er else ''}"
                 f" city={er['city']}, venue={er['venue']}, "
                 f"dates={er['event_date_start']}..{er['event_date_end']} "
                 f"({er['date_precision']}), ids={er['identifiers']}")
        L.append(f"- Thin: {_fmt_res(row['thin'])}")
        L.append(f"- Enriched: {_fmt_res(row['enriched'])}")
        L.append(f"- Pipeline: {_fmt_res(row['pipeline'])}")
        L.append(f"- Pipeline Commons metadata: "
                 f"{row.get('pipeline_meta')}")
        if row.get("special") == "no_event_match":
            L.append(f"- Real-hero candidate (the article's current "
                     f"MyKhel hero): {_fmt_res(row['hero_candidate'])}")
            L.append(f"- shadow_choice([wrong landscape, real hero]) "
                     f"(enriched landscape) = "
                     f"`{row['shadow_pick_vs_real_hero']}` "
                     f"(real hero key: `{row['real_hero_key']}`)")
            L.append(f"- shadow_choice([wrong landscape, real hero]) "
                     f"(pipeline landscape) = "
                     f"`{row.get('shadow_pick_pipeline_vs_real_hero')}`")
        L.append("")
    L.append("## Backtest B — last 100 published stories")
    L.append("")
    L.append(f"- n = {b['n']} published articles (most recent first, "
             f"{b['range'][0]} → {b['range'][1]})")
    L.append(f"- With a hero today: {b['with_hero']} "
             f"(actual coverage {b['with_hero']}/{b['n']})")
    L.append(f"- Imageless: {b['imageless']} "
             f"(image_backfill_blocked/intentional: {b['imageless_blocked']}; "
             f"unblocked: {b['imageless_unblocked']})")
    L.append("")
    L.append("### Actual-hero check (false-positive risk)")
    L.append("")
    L.append("Class tally for the heroes articles actually carry: "
             + ", ".join(f"{k}={v}" for k, v in
                         sorted(b['hero_tally'].items())))
    L.append("")
    uns = [r for r in b["hero_rows"]
           if r["visual_class"] == "unsuitable"]
    L.append(f"**{len(uns)} actual heroes classify `unsuitable`** — "
             "each is a case a human must eyeball before this logic "
             "could ever gate (it may be a genuine wrong photo the "
             "reviewer missed, or a classifier false positive on "
             "thin caption metadata):")
    L.append("")
    if uns:
        L.append("| Headline | Slug | Conflicts |")
        L.append("|---|---|---|")
        for r in uns:
            L.append(f"| {r['headline']} | `{r['slug']}` | "
                     f"{'; '.join(r['conflicts'])} |")
    else:
        L.append("(none)")
    L.append("")
    L.append("### Fill check (imageless articles)")
    L.append("")
    L.append(f"Covered {b['fill_covered']} of {b['imageless']} imageless "
             f"articles (unblocked first, then blocked, under a "
             f"{b['fill_budget_s']}s compute budget; per-article "
             f"subprocess timeout {b['fill_timeout_s']}s). "
             "“Filled” = shadow_choice found a non-unsuitable candidate.")
    L.append("")
    L.append(f"- Unblocked imageless covered: "
             f"{b['fill_unblocked_covered']}/{b['imageless_unblocked']}, "
             f"filled: {b['fill_unblocked_filled']}")
    L.append(f"- Blocked (intentional null) covered: "
             f"{b['fill_blocked_covered']}/{b['imageless_blocked']}, "
             f"would-have-filled: {b['fill_blocked_filled']} "
             "(informational only — NOT a recommendation; these nulls "
             "are intentional)")
    L.append("")
    L.append("| Headline | Slug | Blocked | Candidates | Shadow pick class | Filled |")
    L.append("|---|---|---|---|---|---|")
    for r in b["fill_rows"]:
        if "error" in r:
            L.append(f"| {r.get('headline')} | `{r['slug']}` | "
                     f"{r['blocked']} | ERROR | {r['error'][:80]} | — |")
        else:
            L.append(f"| {r.get('headline')} | `{r['slug']}` | "
                     f"{r['blocked']} | {r['n_candidates']} | "
                     f"{r['shadow_pick_class']} | "
                     f"{'yes' if r['shadow_pick'] else 'no'} |")
    L.append("")
    L.append("### Coverage comparison (replay)")
    L.append("")
    L.append(f"- Actual hero coverage: **{b['with_hero']}/{b['n']}**")
    L.append(f"- Replay coverage (heroes kept unless unsuitable + "
             f"fills for covered unblocked imageless): "
             f"**{b['replay_covered']}/{b['n']}** "
             f"(delta {b['replay_covered'] - b['with_hero']:+d})")
    L.append(f"- Caveats: replay removes {len(uns)} unsuitable-classified "
             "heroes (unreviewed — see the eyeball list above; if any "
             "is a false positive the true replay coverage is higher); "
             f"fill results cover {b['fill_covered']}/{b['imageless']} "
             "imageless articles, so the fill contribution is a "
             "measured lower bound for the covered subset only, not "
             "an extrapolation; blocked (intentional-null) articles "
             "are excluded from replay fills by design.")
    L.append("")
    with open(path, "w") as f:
        f.write("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report")
    ap.add_argument("--json")
    ap.add_argument("--fill-one")
    ap.add_argument("--fill-budget-seconds", type=int, default=1500)
    ap.add_argument("--fill-timeout", type=int, default=90)
    ap.add_argument("--skip-fill", action="store_true")
    args = ap.parse_args()

    if os.environ.get("VIDESHII_EVENT_LLM") == "1":
        raise SystemExit("VIDESHII_EVENT_LLM=1 is set — backtest "
                         "requires the LLM flag OFF")
    if args.fill_one:
        _fill_one(args.fill_one)
        return

    corpus = run_corpus()
    articles = fetch_last_100()
    hero_rows, hero_tally = classify_actual_heroes(articles)
    imageless = [a for a in articles if not a.get("image_url")]
    if args.skip_fill:
        fill_rows, covered = [], 0
    else:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fill_rows, covered = run_fill_check(
                imageless, args.fill_budget_seconds, args.fill_timeout, td)
    unb = [r for r in fill_rows if not r["blocked"]]
    blk = [r for r in fill_rows if r["blocked"]]
    unb_filled = sum(1 for r in unb if r.get("shadow_pick"))
    uns_count = sum(1 for r in hero_rows
                    if r["visual_class"] == "unsuitable")
    b = {
        "n": len(articles),
        "range": [articles[-1]["published_at"], articles[0]["published_at"]],
        "with_hero": sum(1 for a in articles if a.get("image_url")),
        "imageless": len(imageless),
        "imageless_blocked": sum(1 for a in imageless
                                 if a.get("image_backfill_blocked")),
        "imageless_unblocked": sum(1 for a in imageless
                                   if not a.get("image_backfill_blocked")),
        "hero_tally": hero_tally, "hero_rows": hero_rows,
        "fill_rows": fill_rows, "fill_covered": covered,
        "fill_budget_s": args.fill_budget_seconds,
        "fill_timeout_s": args.fill_timeout,
        "fill_unblocked_covered": len(unb),
        "fill_unblocked_filled": unb_filled,
        "fill_blocked_covered": len(blk),
        "fill_blocked_filled": sum(1 for r in blk if r.get("shadow_pick")),
        "replay_covered": (sum(1 for a in articles if a.get("image_url"))
                           - uns_count + unb_filled),
    }
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"corpus": corpus, "backtest_b": b}, f,
                      indent=1, default=str)
    if args.report:
        write_report(args.report, corpus, b)
    print(json.dumps({
        "corpus": [{k: r.get(k) for k in
                    ("case", "thin_pass", "enriched_pass",
                     "pipeline_pass", "special")}
                   | {"thin_class": (r.get("thin") or {}).get("visual_class"),
                      "enr_class": (r.get("enriched") or {}).get("visual_class"),
                      "pipe_class": (r.get("pipeline") or {}).get("visual_class")}
                   for r in corpus],
        "b": {k: b[k] for k in
              ("n", "with_hero", "imageless", "imageless_blocked",
               "imageless_unblocked", "hero_tally", "fill_covered",
               "fill_unblocked_covered", "fill_unblocked_filled",
               "fill_blocked_covered", "fill_blocked_filled",
               "replay_covered")},
    }, indent=1, default=str))


if __name__ == "__main__":
    main()
