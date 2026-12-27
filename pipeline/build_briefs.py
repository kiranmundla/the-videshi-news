#!/usr/bin/env python3
"""Diaspora Briefs rail builder (Kiran, 2026-12-27).

Replaces the Visual Stories strip on the homepage. Visual Stories was
fed by /data/article-cards.json, a hand-refreshed card file that went
stale (16 cards, none from December). Diaspora Briefs is assembled
fresh on every prebuild from content the pipeline has already
verified, so it cannot silently age:

  - DEADLINE cards come from pipeline/deadline-registry.json via
    deadline_watch (the registry is the reminder; each card links to
    its covering article when we have published one, else to the
    primary source).
  - ARTICLE cards come from p2_articles published in the last 48h,
    minus flag-quarantined slugs, ordered by the Dec 25 category
    priority, max 2 per category. Brief text is the article's own
    first key takeaway (or subheadline); data rows come from the
    article's first data_card (price_compare / checklist only).
  - Images: a card carries its article's own published hero image
    when the article has one. That image already passed the image
    pipeline's verification for the article itself, and quarantined
    articles are excluded before this point; articles with an honest
    null hero produce text-only cards.

Output: public/data/diaspora-briefs.json
  {"generated_at": ISO, "briefs": [card, ...]}
Card: {"kind", "kicker", "title", "brief", "rows", "url",
       "days_left", "category", "image_url"}

Runs standalone (python3 -u build_briefs.py) and at the end of
prebuild-feeds.py main() (failure there must never break the feeds).
All Supabase access via curl (urllib/requests fail through this
host's proxy).
"""

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(PIPELINE_DIR)
OUT_PATH = os.path.join(REPO_DIR, "public", "data", "diaspora-briefs.json")
ARTICLE_BASE = "https://www.thevideshi.com/articles/"

sys.path.insert(0, PIPELINE_DIR)
import deadline_watch as DW  # noqa: E402

CATEGORY_PRIORITY = [
    "immigration", "entertainment", "sports", "news", "technology",
    "nri-world", "markets-finance", "travel", "food", "lifestyle-health",
]
TOTAL_CAP = 10
PER_CATEGORY_CAP = 2
ARTICLE_WINDOW_HOURS = 48
COVER_WINDOW_DAYS = 14
MAX_ROWS = 4


# ── Pure helpers ────────────────────────────────────────────────────────────

def trim_text(text, limit):
    """Trim to `limit` chars at a word boundary, with an ellipsis."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return cut + "…"


def first_sentence(text, limit=180):
    """First sentence of `text`, trimmed to ~`limit` chars."""
    text = " ".join(str(text or "").split())
    m = re.search(r"[.!?](\s|$)", text)
    if m and m.start() + 1 <= limit:
        return text[:m.start() + 1]
    return trim_text(text, limit)


def _as_list(value):
    """data_cards / key_takeaways may arrive as JSON text or parsed."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return []
    return value if isinstance(value, list) else []


def extract_rows(data_cards):
    """Rows from the FIRST data card only.

    price_compare: [row[0], row[-1]] for up to 3 rows.
    checklist: [item.text, item.note] for up to 3 items that have both.
    Any other type (or no card) -> [].
    """
    cards = _as_list(data_cards)
    if not cards or not isinstance(cards[0], dict):
        return []
    card = cards[0]
    ctype = card.get("type")
    if ctype == "price_compare":
        rows = []
        for row in card.get("rows") or []:
            if isinstance(row, list) and len(row) >= 2:
                rows.append([str(row[0]), str(row[-1])])
            if len(rows) >= 3:
                break
        return rows
    if ctype == "checklist":
        rows = []
        for item in card.get("items") or []:
            if isinstance(item, dict) and item.get("text") \
                    and item.get("note"):
                rows.append([str(item["text"]), str(item["note"])])
            if len(rows) >= 3:
                break
        return rows
    return []


def hero_image(url):
    """The article's own published hero, or None.

    The hero already passed the image pipeline's verification for
    that article; the rail never invents or substitutes an image.
    """
    if not url or not str(url).startswith("https://"):
        return None
    return url


def _keyword_hit(headline, keywords):
    lowered = (headline or "").lower()
    for kw in keywords or []:
        kw = str(kw).lower().strip()
        if kw and re.search(r"\b" + re.escape(kw) + r"\b", lowered):
            return True
    return False


def find_covering_article(entry, articles):
    """First (most recent) article whose headline matches the entry's
    match_keywords on word boundaries — same rule as the deadline
    watcher's coverage check, but returns the article (for its slug)."""
    for art in articles:
        if _keyword_hit(art.get("headline"), entry.get("match_keywords")):
            return art
    return None


def _fmt_date(d):
    return f"{d:%b} {d.day}, {d.year}"


def build_deadline_cards(entries, today, recent_articles):
    """Deadline cards for every registry entry inside its lead window,
    covered or not, soonest first."""
    out = []
    for entry in entries:
        due = DW.next_occurrence(entry, today)
        if due is None:
            continue
        days = (due - today).days
        lead = entry.get("lead_days", DW.DEFAULT_LEAD_DAYS)
        if days > lead:
            continue
        covering = find_covering_article(entry, recent_articles)
        src = entry.get("primary_source") or {}
        if covering:
            url = ARTICLE_BASE + covering["slug"]
            category = covering.get("category") or entry.get("category",
                                                             "news")
            kicker = "DEADLINE · " + category.upper()
        else:
            url = src.get("url", "")
            category = entry.get("category", "news")
            kicker = "DEADLINE"
        out.append({
            "kind": "deadline",
            "kicker": kicker,
            "title": entry.get("name", entry["id"]),
            "brief": first_sentence(entry.get("notes", "")),
            "rows": [["Deadline", _fmt_date(due)],
                     ["Days left", str(days)]],
            "url": url,
            "days_left": days,
            "category": category,
            "image_url": None,
            "_slug": covering["slug"] if covering else None,
        })
    out.sort(key=lambda c: c["days_left"])
    return out


def build_article_cards(articles, flagged_slugs, used_slugs):
    """Article cards: unflagged, not already used by a deadline card,
    category-priority order (then newest first), max 2 per category."""
    pool = [a for a in articles
            if a.get("slug")
            and a["slug"] not in flagged_slugs
            and a["slug"] not in used_slugs]
    pool.sort(key=lambda a: a.get("published_at") or "", reverse=True)
    prio = {c: i for i, c in enumerate(CATEGORY_PRIORITY)}
    pool.sort(key=lambda a: prio.get(a.get("category"),
                                     len(CATEGORY_PRIORITY)))
    out = []
    per_cat = {}
    for a in pool:
        cat = a.get("category") or "news"
        if per_cat.get(cat, 0) >= PER_CATEGORY_CAP:
            continue
        per_cat[cat] = per_cat.get(cat, 0) + 1
        takeaways = _as_list(a.get("key_takeaways"))
        brief_src = takeaways[0] if takeaways else a.get("subheadline") or ""
        out.append({
            "kind": "article",
            "kicker": cat.upper(),
            "title": a.get("headline", ""),
            "brief": trim_text(brief_src, 200),
            "rows": extract_rows(a.get("data_cards"))[:MAX_ROWS],
            "url": ARTICLE_BASE + a["slug"],
            "days_left": None,
            "category": cat,
            "image_url": hero_image(a.get("image_url")),
            "_slug": a["slug"],
        })
    return out


def assemble(deadline_cards, article_cards, cap=TOTAL_CAP):
    """Deadlines first, then articles; total cap. Internal _slug keys
    are stripped from the output."""
    out = []
    for card in list(deadline_cards) + list(article_cards):
        card = {k: v for k, v in card.items() if not k.startswith("_")}
        out.append(card)
        if len(out) >= cap:
            break
    return out


# ── Supabase fetch (curl only) ──────────────────────────────────────────────

def _fetch_articles(select, since_iso, limit):
    sb, key = DW._sb_env()
    cmd = (["curl", "-sS", "--fail", "-G",
            f"{sb}/rest/v1/p2_articles",
            "--data-urlencode", f"select={select}",
            "--data-urlencode", "status=eq.published",
            "--data-urlencode", f"published_at=gte.{since_iso}",
            "--data-urlencode", "order=published_at.desc",
            "--data-urlencode", f"limit={limit}",
            "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout)


def fetch_recent_articles(now):
    cutoff = (now - timedelta(hours=ARTICLE_WINDOW_HOURS)).isoformat()
    return _fetch_articles(
        "slug,headline,subheadline,category,image_url,"
        "key_takeaways,data_cards,published_at", cutoff, 200)


def fetch_cover_articles(today):
    cutoff = (datetime.combine(today, datetime.min.time(),
                               tzinfo=timezone.utc)
              - timedelta(days=COVER_WINDOW_DAYS)).isoformat()
    return _fetch_articles("slug,headline,category,published_at",
                           cutoff, 1000)


# ── Main ────────────────────────────────────────────────────────────────────

def build_briefs(today=None, now=None):
    today = today or date.today()
    now = now or datetime.now(timezone.utc)
    entries = DW.load_registry()
    recent = fetch_recent_articles(now)
    cover_pool = fetch_cover_articles(today)
    deadlines = build_deadline_cards(entries, today, cover_pool)
    used = {c["_slug"] for c in deadlines if c.get("_slug")}
    import flag_quarantine
    flagged = flag_quarantine.flagged_slugs()
    articles = build_article_cards(recent, flagged, used)
    return assemble(deadlines, articles)


def main(argv=None):
    briefs = build_briefs()
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "briefs": briefs}
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, OUT_PATH)
    for b in briefs:
        print(f"  🗞 {b['kicker']}: {b['title'][:80]}")
    print(f"Diaspora Briefs: {len(briefs)} card(s) -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
