#!/usr/bin/env python3
"""
article-polish.py — Single LLM call per article combining:
  1. Key takeaways (structured JSON for key_takeaways column)
  2. Data cards (stat grids, comparisons, timelines for data_cards column)
  3. Proofread (grammar fixes, irrelevant image detection)

GPT-6-luna primary, Gemini 2.5 Flash fallback.
Called by the writer at insert time. review-articles.py remains as safety net.

Usage:
  python3 -u article-polish.py --article-id <uuid>
  python3 -u article-polish.py --article-id <uuid> --dry-run
  python3 -u article-polish.py --hours 3 --max 20       # Batch catchup
"""

import argparse, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

# ── Env ──
def _load_env(path):
    p = os.path.expanduser(path)
    if not os.path.exists(p):
        return
    with open(p) as f:
        for line in f:
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))

_load_env("~/workspace/.env.supabase")
_load_env("~/workspace/.env.openai")
_load_env("~/workspace/.env.google-ai")

SB_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
OAI_KEY = os.environ.get("OPENAI_API_KEY", "")
GEMINI_KEY = os.environ.get("GOOGLE_AI_API_KEY", "")
SB_HOST = SB_URL.replace("https://", "")


def _safe_run(cmd, **kwargs):
    """subprocess.run that never leaks the command into tracebacks.

    Curl commands embed the Supabase service-role key in -H headers; a bare
    subprocess.TimeoutExpired stringifies the full argv (key included) into
    logs. This wrapper converts timeouts/errors into a sanitized RuntimeError.
    """
    try:
        return subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"subprocess timed out after {kwargs.get('timeout')}s")
    except Exception as e:
        raise RuntimeError(f"subprocess failed: {type(e).__name__}")


def sb_get(endpoint, params=None):
    url = f"https://{SB_HOST}/rest/v1/{endpoint}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    r = _safe_run(
        ["curl", "-s", "--max-time", "60", url,
         "-H", f"apikey: {SB_KEY}",
         "-H", f"Authorization: Bearer {SB_KEY}"],
        capture_output=True, text=True, timeout=70
    )
    return json.loads(r.stdout) if r.stdout.strip() else []


def sb_patch(article_id, data):
    url = f"https://{SB_HOST}/rest/v1/p2_articles?id=eq.{article_id}"
    payload = json.dumps(data)
    r = _safe_run(
        ["curl", "-s", "--max-time", "60", "-X", "PATCH", url,
         "-H", f"apikey: {SB_KEY}",
         "-H", f"Authorization: Bearer {SB_KEY}",
         "-H", "Content-Type: application/json",
         "-H", "Prefer: return=minimal",
         "-d", payload],
        capture_output=True, text=True, timeout=70
    )
    return r.returncode == 0


def extract_images(body):
    images = []
    for m in re.finditer(r'<img[^>]*?(?:alt=["\']([^"\']*)["\'])?[^>]*?(?:src=["\']([^"\']*)["\'])?[^>]*/?>',
                         body, re.IGNORECASE):
        alt = m.group(1) or ""
        src = m.group(2) or ""
        domain = src.split("/")[2] if src.count("/") >= 2 else "unknown"
        images.append({"alt": alt, "src_domain": domain})
    for m in re.finditer(r'!\[([^\]]*)\]\(([^)]+)\)', body):
        src = m.group(2)
        domain = src.split("/")[2] if src.count("/") >= 2 else "unknown"
        images.append({"alt": m.group(1), "src_domain": domain})
    return images


# ── Timeline date guard (extractive-only) ─────────────────────────────
# 2026-10-15: the polish LLM invented timeline dates for the Saudi-court
# article (2023 dates + a dramatic title on a 2026 story). Prompt rules
# alone did not stop it, so timeline cards are now validated
# deterministically before they are saved: every calendar date a timeline
# entry asserts — in its `date` field or inside its event text — must
# appear in, or be directly derivable from, the article body:
#   full (y,m,d) : exact full date in body, OR body has that month-day and
#                  the year is printed in the body / is the publication year
#   month-year   : exact month+year in body, OR the month is mentioned in
#                  the body and the year is the publication year
#   month-day    : that month-day appears in the body (incl. inside a
#                  stated day range such as "17 to 22 October")
#   year         : printed in the body, or the publication year
#   year-range   : the range appears in the body ("2015-2019",
#                  "between 2015 and 2019", "from 2015 to 2019")
# Entries failing the guard are dropped; a timeline left with <2 entries
# is dropped entirely. Non-date labels ("Within 90 days") assert no
# calendar date and are out of scope for this guard.

_TL_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_TL_M = r"(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
_TL_FULL1 = re.compile(_TL_M + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)
_TL_FULL2 = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+" + _TL_M + r",?\s+(\d{4})", re.I)
_TL_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TL_MY = re.compile(_TL_M + r"\s+(\d{4})", re.I)
_TL_MD1 = re.compile(_TL_M + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*,?\s*\d{4})", re.I)
_TL_MD2 = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+" + _TL_M + r"\b(?!,?\s*\d{4})", re.I)
_TL_MDRANGE = re.compile(_TL_M + r"\s+(\d{1,2})\s*[-–—]\s*(\d{1,2})\b", re.I)
_TL_MDRANGE2 = re.compile(r"(\d{1,2})\s*(?:to|and|[-–—])\s*(\d{1,2})\s+" + _TL_M + r"\b", re.I)
_TL_RANGE = re.compile(r"\b(\d{4})\s*[-–—]\s*(\d{4}|\d{2})\b")
_TL_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")
_TL_MONTHNAME = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\b", re.I)


def _tl_mo(name):
    return _TL_MONTHS[name.lower().rstrip(".")]


def _tl_body_facts(body_text):
    """All date facts literally present in the (plain-text) article body."""
    full, month_year, md, years, ranges, bare_months = set(), set(), set(), set(), set(), set()
    for m in _TL_FULL1.finditer(body_text):
        mo, d, y = _tl_mo(m.group(1)), int(m.group(2)), int(m.group(3))
        full.add((y, mo, d)); month_year.add((y, mo)); md.add((mo, d))
    for m in _TL_FULL2.finditer(body_text):
        d, mo, y = int(m.group(1)), _tl_mo(m.group(2)), int(m.group(3))
        full.add((y, mo, d)); month_year.add((y, mo)); md.add((mo, d))
    for m in _TL_ISO.finditer(body_text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        full.add((y, mo, d)); month_year.add((y, mo)); md.add((mo, d))
    for m in _TL_MY.finditer(body_text):
        month_year.add((int(m.group(2)), _tl_mo(m.group(1))))
    for m in _TL_MD1.finditer(body_text):
        md.add((_tl_mo(m.group(1)), int(m.group(2))))
    for m in _TL_MD2.finditer(body_text):
        md.add((_tl_mo(m.group(2)), int(m.group(1))))
    for m in _TL_MDRANGE.finditer(body_text):
        mo, d1, d2 = _tl_mo(m.group(1)), int(m.group(2)), int(m.group(3))
        for d in range(min(d1, d2), max(d1, d2) + 1):
            md.add((mo, d))
    for m in _TL_MDRANGE2.finditer(body_text):
        d1, d2, mo = int(m.group(1)), int(m.group(2)), _tl_mo(m.group(3))
        for d in range(min(d1, d2), max(d1, d2) + 1):
            md.add((mo, d))
    for m in _TL_RANGE.finditer(body_text):
        y1 = int(m.group(1)); y2 = int(m.group(2))
        if y2 < 100:
            y2 = (y1 // 100) * 100 + y2
        ranges.add((y1, y2))
    for m in re.finditer(r"\b(?:between|from)\s+(\d{4})\s+(?:and|to)\s+(\d{4})\b", body_text, re.I):
        ranges.add((int(m.group(1)), int(m.group(2))))
    for m in _TL_YEAR.finditer(body_text):
        years.add(int(m.group(1)))
    for m in _TL_MONTHNAME.finditer(body_text):
        bare_months.add(_TL_MONTHS[m.group(1).lower()])
    years |= {y for (y, _, _) in full} | {y for (y, _) in month_year}
    return {"full": full, "month_year": month_year, "md": md, "years": years,
            "ranges": ranges, "bare_months": bare_months}


def _tl_parse_date(date_str):
    """Parse a timeline entry's date string into spec tuples:
    ('range', y1, y2) | ('full', y, m, d) | ('my', y, m) |
    ('md', m, d) | ('year', y). [] = no calendar date (a label)."""
    s = (date_str or "").strip()
    if not s:
        return []
    rm = _TL_RANGE.search(s)
    if rm and not _TL_ISO.search(s):
        y1 = int(rm.group(1)); y2 = int(rm.group(2))
        if y2 < 100:
            y2 = (y1 // 100) * 100 + y2
        return [("range", y1, y2)]
    m = _TL_FULL1.search(s)
    if m:
        return [("full", int(m.group(3)), _tl_mo(m.group(1)), int(m.group(2)))]
    m = _TL_FULL2.search(s)
    if m:
        return [("full", int(m.group(3)), _tl_mo(m.group(2)), int(m.group(1)))]
    m = _TL_ISO.search(s)
    if m:
        return [("full", int(m.group(1)), int(m.group(2)), int(m.group(3)))]
    m = _TL_MDRANGE.search(s)
    if m:
        return [("md", _tl_mo(m.group(1)), int(m.group(2))),
                ("md", _tl_mo(m.group(1)), int(m.group(3)))]
    m = _TL_MY.search(s)
    if m:
        return [("my", int(m.group(2)), _tl_mo(m.group(1)))]
    m = _TL_MD1.search(s)
    if m:
        return [("md", _tl_mo(m.group(1)), int(m.group(2)))]
    m = _TL_MD2.search(s)
    if m:
        return [("md", _tl_mo(m.group(2)), int(m.group(1)))]
    ym = _TL_YEAR.search(s)
    if ym:
        return [("year", int(ym.group(1)))]
    return []


def _tl_spec_supported(spec, facts, pub_year):
    kind = spec[0]
    if kind == "range":
        return (spec[1], spec[2]) in facts["ranges"]
    if kind == "full":
        _, y, m, d = spec
        return ((y, m, d) in facts["full"]
                or ((m, d) in facts["md"] and (y in facts["years"] or y == pub_year)))
    if kind == "my":
        _, y, m = spec
        return ((y, m) in facts["month_year"]
                or (m in facts["bare_months"] and y == pub_year))
    if kind == "md":
        return (spec[1], spec[2]) in facts["md"]
    if kind == "year":
        return spec[1] in facts["years"] or spec[1] == pub_year
    return False


def _tl_item_unsupported(item, facts, pub_year):
    """Unsupported date descriptors for one timeline item — checks the
    `date` field AND explicit dates written inside the event text."""
    bad = []
    dstr = str(item.get("date", "") or "")
    for sp in _tl_parse_date(dstr):
        if not _tl_spec_supported(sp, facts, pub_year):
            bad.append(dstr)
    ev = str(item.get("event", "") or item.get("text", "") or "")
    ev_specs = []
    for rx in (_TL_FULL1, _TL_FULL2, _TL_ISO, _TL_MY, _TL_RANGE):
        for m in rx.finditer(ev):
            ev_specs.extend(_tl_parse_date(m.group(0)))
    for m in _TL_YEAR.finditer(ev):
        ev_specs.append(("year", int(m.group(1))))
    for sp in ev_specs:
        if not _tl_spec_supported(sp, facts, pub_year):
            bad.append(f"event-date:{sp}")
    return bad


def guard_timeline_cards(cards, body_text, pub_year):
    """Filter generated cards: drop timeline entries whose dates are not
    supported by the article body; drop a timeline card left with <2
    entries. Returns (kept_cards, dropped_descriptions)."""
    facts = _tl_body_facts(body_text)
    kept, dropped = [], []
    for card in cards:
        if not (isinstance(card, dict) and card.get("card_type") == "timeline"):
            kept.append(card)
            continue
        items = []
        for it in card.get("items") or []:
            bad = _tl_item_unsupported(it, facts, pub_year)
            if bad:
                dropped.append(f"{card.get('card_title')!r}: {it.get('date')!r} "
                               f"({'; '.join(map(str, bad))})")
            else:
                items.append(it)
        if len(items) >= 2:
            card = dict(card, items=items)
            kept.append(card)
        else:
            dropped.append(f"{card.get('card_title')!r}: whole card dropped "
                           f"(only {len(items)} supported entr{'y' if len(items) == 1 else 'ies'} left)")
    return kept, dropped


def to_renderable_cards(cards):
    """Convert polish-family cards (card_type + items[]) into the
    type-keyed shapes ArticlePage actually renders (2026-11-15):
    timeline -> key_dates, stat_grid/comparison -> price_compare,
    highlights -> checklist. Before this conversion, polish cards
    were stored but NEVER displayed — ArticlePage has no card_type
    renderer (the Air India 'Flight Frequencies' stat_grid and
    'Journey Time Reduction' comparison were invisible to readers).
    Cards of an unknown kind are dropped: an invisible card is
    worse than none, because run reports count it as enrichment
    readers never receive.

    NOTE (defect #57): stat_grid/comparison land on price_compare
    here only because it is the one table shape ArticlePage renders;
    the polish flow must run guard_price_compare_cards() on this
    output before persisting, so stat/highlight tables that do not
    genuinely compare prices are retyped to checklist."""
    out = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        kind = card.get("card_type")
        title = card.get("card_title") or ""
        items = card.get("items") or []
        if kind == "timeline":
            dates = [{"date": str(it.get("date", "")),
                      "event": str(it.get("event", ""))}
                     for it in items if isinstance(it, dict)]
            if dates:
                out.append({"type": "key_dates", "title": title,
                            "dates": dates})
        elif kind == "stat_grid":
            rows = []
            hero = card.get("hero_stat")
            if isinstance(hero, dict) and hero.get("label"):
                val = str(hero.get("value", ""))
                if hero.get("trend"):
                    val = f"{val} ({hero['trend']})"
                rows.append([str(hero["label"]), val])
            for it in items:
                if isinstance(it, dict):
                    rows.append([str(it.get("label", "")),
                                 str(it.get("value", ""))])
            if rows:
                out.append({"type": "price_compare", "title": title,
                            "headers": ["Item", "Value"], "rows": rows})
        elif kind == "comparison":
            rows = [[str(it.get("name", "")), str(it.get("value", ""))]
                    for it in items if isinstance(it, dict)]
            if rows:
                out.append({"type": "price_compare", "title": title,
                            "headers": ["Item", "Value"], "rows": rows})
        elif kind == "highlights":
            citems = []
            for it in items:
                if isinstance(it, dict):
                    text = str(it.get("text", ""))
                    stat = it.get("stat") or it.get("optional_stat")
                    if stat:
                        text = f"{text} — {stat}" if text else str(stat)
                    if text:
                        citems.append({"text": text})
                elif isinstance(it, str) and it:
                    citems.append({"text": it})
            if citems:
                out.append({"type": "checklist", "title": title,
                            "items": citems})
        # unknown polish kinds: dropped (see docstring)
    return out


# ── price_compare guard (defect #57) ────────────────────────────
# to_renderable_cards maps polish stat_grid/comparison cards onto
# the only table shape ArticlePage renders — type "price_compare" —
# but that type is reserved for genuine price comparisons: named
# products/providers/services priced side by side (PriceCompareTable
# docstring; V3-WRITER-INSTRUCTIONS §3e6, "cost comparisons only").
# A stat/highlight Item/Value table persisted as price_compare
# renders with money framing (💰 header, best-deal highlight row)
# over content that is not prices at all — earnings metrics, match
# scores, ceasefire schedules. The renderable home for stat/highlight
# label+value content is "checklist" (items of {text, note}) — the
# same type highlights cards already convert to. This guard runs on
# the renderable cards in the polish flow: a price_compare card
# stays only when its value cells actually carry prices AND the
# card is structured like a comparison (>=3 columns, or a
# price-cued title); anything else is retyped to checklist with
# title, labels and values preserved verbatim.

_PRICE_VALUE_RE = re.compile(
    r"(\$\s?\d|₹\s?\d|\bRs\.?\s?\d|\bUSD\s?\d|\bINR\s?\d|\bAED\s?\d"
    r"|\bDhs\s?\d|€\s?\d|£\s?\d"
    r"|\d[\d,]*(\.\d+)?\s?/\s?(month|mo|year|yr|day|night|ticket|person|hour)\b"
    r"|\bper\s+(month|year|day|night|ticket|person|hour)\b"
    r"|^\s*free\s*$)", re.IGNORECASE)
# Bare "rate(s)" is deliberately NOT a cue: repo rates, vaccination
# rates and tariff rates are statistics, not prices.
_PRICE_TITLE_RE = re.compile(
    r"\b(price|pricing|fares?|fees?|costs?|charges?)\b", re.IGNORECASE)


def is_genuine_price_compare(card):
    """Deterministic test: does this renderable card actually
    compare prices? Requires price values in at least half the
    non-label cells, plus either a multi-option layout (>=3
    columns) or a title that announces a price card."""
    rows = [r for r in (card.get("rows") or []) if isinstance(r, list)]
    if not rows:
        return False
    cells = [str(c) for r in rows for c in r[1:]]
    if not cells:
        return False
    priced = sum(1 for c in cells if _PRICE_VALUE_RE.search(c))
    if priced * 2 < len(cells):
        return False
    ncols = max(len(card.get("headers") or []),
                max(len(r) for r in rows))
    if ncols >= 3:
        return True
    return bool(_PRICE_TITLE_RE.search(str(card.get("title") or "")))


def price_compare_to_checklist(card):
    """Retype a stat/highlight table as a checklist card, preserving
    the title and every label/value verbatim (label -> text, the
    remaining cells joined into note)."""
    items = []
    for row in card.get("rows") or []:
        if not isinstance(row, list) or not row:
            continue
        item = {"text": str(row[0])}
        vals = [str(c) for c in row[1:] if str(c) != ""]
        if vals:
            item["note"] = " · ".join(vals)
        items.append(item)
    out = {"type": "checklist", "title": card.get("title") or "",
           "items": items}
    if card.get("source_note"):
        out["source_note"] = card["source_note"]
    return out


def guard_price_compare_cards(cards):
    """Retype renderable price_compare cards that are really
    stat/highlight tables. Returns (kept_cards, retyped_titles)."""
    kept, retyped = [], []
    for card in cards:
        if (isinstance(card, dict) and card.get("type") == "price_compare"
                and not is_genuine_price_compare(card)):
            conv = price_compare_to_checklist(card)
            if conv["items"]:
                kept.append(conv)
                retyped.append(card.get("title") or "?")
                continue
        kept.append(card)
    return kept, retyped


PROMPT = """You are a senior news editor and data journalist at The Videshi, an Indian diaspora news site. Do THREE things in ONE response:

## 1. KEY TAKEAWAYS
3-5 concise bullet points summarizing the article in 10 seconds. Each under 20 words, standalone insight.

## 2. DATA CARDS
0-3 structured data cards from the article's facts/numbers. Each card is a rich visual summary. Types:
- "stat_grid": hero_stat (value, label, optional trend "↑ 317%") + 2-4 items (value, label)
- "comparison": 3-6 items (name, value, numeric_value) sorted desc
- "timeline": 3-6 items (date, event) chronological. EXTRACTIVE ONLY: copy each date exactly as the article states it. Never infer a year the article does not print with that month/day, never convert relative references ("in September", "late June", "three weeks later") into specific calendar dates, and never date an event from background knowledge. If the article explicitly dates fewer than 3 events, do NOT emit a timeline card. A timeline card_title must be a plain factual label (e.g. "Timeline of Events") — never an invented dramatic headline.
- "highlights": 3-5 items (text, optional stat)
Each card: card_title (punchy, NOT the headline), card_type, items, placement_hint ("after_lead"/"mid_article"/"before_conclusion"), optional source_note.
Every number MUST come from the article. Every DATE must likewise appear in the article text. If no meaningful stats exist, return empty array.

## 3. PROOFREAD
- Grammar errors only: subject-verb, tense, missing articles, repeated words, broken HTML
- Flag irrelevant inline images (by 1-based index) — CONSERVATIVE, only clearly wrong ones
- Do NOT change factual content (names, numbers, dates, quotes)
- Do NOT rewrite style or structure

Headline: {headline}
Category: {category}
{images_block}
Body: {body_text}

Return ONLY valid JSON:
{{
  "key_takeaways": ["...", "..."],
  "data_cards": [...],
  "proofread": {{
    "images_to_remove": [],
    "text_fixes": [{{"old": "exact text", "new": "fixed text"}}],
    "verdict": "clean|minor|major"
  }}
}}"""


# ── LLM Calls ──

def _call_openai(prompt):
    """GPT-6-luna primary (migrated 2026-12-19; gpt-4o-mini retires 2027-01-14).
    Luna is a reasoning model: no temperature (locked to default), cap is
    max_completion_tokens and must cover reasoning + output, effort pinned low."""
    payload = json.dumps({
        "model": "gpt-6-luna",
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 6000,
        "reasoning_effort": "low",
    })
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp:
        tmp.write(payload)
        tmp_path = tmp.name
    try:
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "60",
             "https://api.openai.com/v1/chat/completions",
             "-H", f"Authorization: Bearer {OAI_KEY}",
             "-H", "Content-Type: application/json",
             "-d", f"@{tmp_path}"],
            capture_output=True, text=True, timeout=70
        )
        os.unlink(tmp_path)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        if "error" in data:
            print(f"     ⚠ GPT error: {data['error'].get('message', '')[:80]}")
            return None
        content = data["choices"][0]["message"]["content"]
        result = json.loads(content)
        usage = data.get("usage", {})
        if usage:
            cost = usage.get("prompt_tokens", 0) * 0.10 / 1e6 + usage.get("completion_tokens", 0) * 0.50 / 1e6
            print(f"     Tokens: {usage.get('prompt_tokens',0)} in + {usage.get('completion_tokens',0)} out = ${cost:.4f}")
        return result
    except Exception as e:
        print(f"     ⚠ GPT error: {e}")
        try:
            os.unlink(tmp_path)
        except:
            pass
        return None


def _call_gemini(prompt):
    """Gemini 2.5 Flash fallback — free tier, thinkingBudget:0 for clean JSON."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_KEY}"
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 2000,
            "temperature": 0.1,
            "thinkingConfig": {"thinkingBudget": 0}
        }
    })
    try:
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "45", "-X", "POST", url,
             "-H", "Content-Type: application/json",
             "-d", payload],
            capture_output=True, text=True, timeout=50
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        if "error" in data:
            print(f"     ⚠ Gemini error: {data['error'].get('message', '')[:80]}")
            return None
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except Exception as e:
        print(f"     ⚠ Gemini error: {e}")
        return None


# ── Main Logic ──

def polish_article(article):
    """Single LLM call for takeaways + data cards + proofread. GPT primary, Gemini fallback."""
    headline = article.get("headline", "")
    category = article.get("category", "")
    body = article.get("body", "") or ""

    body_text = re.sub(r'<[^>]+>', ' ', body)
    body_text = re.sub(r'\s+', ' ', body_text).strip()[:5000]

    images = extract_images(body)
    if images:
        img_lines = [f"  Image {i+1}: alt=\"{img['alt']}\", domain={img['src_domain']}"
                     for i, img in enumerate(images)]
        images_block = "INLINE IMAGES:\n" + "\n".join(img_lines)
    else:
        images_block = "INLINE IMAGES: none"

    prompt = PROMPT.format(
        headline=headline, category=category,
        images_block=images_block, body_text=body_text
    )

    # Try GPT-6-luna first
    if OAI_KEY:
        result = _call_openai(prompt)
        if result:
            return result
        print("     ↳ GPT failed, trying Gemini...")

    # Gemini 2.5 Flash fallback
    if GEMINI_KEY:
        result = _call_gemini(prompt)
        if result:
            print("     (via Gemini)")
            return result

    if not OAI_KEY and not GEMINI_KEY:
        print("     ⚠ No LLM keys available")
    return None


def apply_polish(article, result, dry_run=False):
    """Apply all results to the article in DB."""
    aid = article["id"]
    updates = {}
    changes = []

    # Key takeaways
    takeaways = result.get("key_takeaways", [])
    if takeaways and isinstance(takeaways, list):
        updates["key_takeaways"] = takeaways
        changes.append(f"{len(takeaways)} takeaways")

    # Data cards — preserve any pre-existing non-polish cards (e.g. the
    # movie_review_ratings card from the review pipeline) alongside the
    # polish-generated stat/comparison/timeline cards.
    cards = result.get("data_cards", [])
    existing = article.get("data_cards") or []
    keep = [c for c in existing
            if isinstance(c, dict) and c.get("type") not in (None, "")
            and not (c.get("card_title") and c.get("card_type") and c.get("items"))]
    if cards and isinstance(cards, list):
        valid = [c for c in cards
                 if isinstance(c, dict) and c.get("card_title") and c.get("card_type") and c.get("items")]
        # Timeline guard: never save a timeline entry whose dates are not
        # in the article body (extractive-only; see guard_timeline_cards).
        if valid:
            guard_body = re.sub(r'<[^>]+>', ' ', article.get("body", "") or "")
            guard_body = re.sub(r'\s+', ' ', guard_body).strip()
            try:
                pub_year = int(str(article.get("published_at") or "")[:4])
            except ValueError:
                pub_year = datetime.now(timezone.utc).year
            valid, tl_dropped = guard_timeline_cards(valid, guard_body, pub_year)
            for d in tl_dropped:
                print(f"     ⚠ timeline guard dropped: {d}")
            if tl_dropped:
                changes.append(f"timeline guard dropped {len(tl_dropped)}")
            # Convert to the type-keyed shapes ArticlePage renders;
            # card_type-keyed cards are invisible to readers.
            valid = to_renderable_cards(valid)
            # price_compare guard (defect #57): stat/highlight tables
            # converted above must not persist as price_compare
            # unless they genuinely compare prices — retype to
            # checklist (see guard_price_compare_cards).
            valid, pc_retyped = guard_price_compare_cards(valid)
            for t in pc_retyped:
                print(f"     ⚠ price_compare guard retyped: {t!r} -> checklist")
            if pc_retyped:
                changes.append(f"price_compare guard retyped {len(pc_retyped)}")
        if valid or keep:
            updates["data_cards"] = keep + valid
            changes.append(f"{len(valid)} cards ({', '.join(c.get('type', '?') for c in valid)})"
                           + (f" + kept {len(keep)} existing" if keep else ""))

    # Proofread — apply to body
    proofread = result.get("proofread", {})
    body = article.get("body", "") or ""
    body_changed = False

    to_remove = proofread.get("images_to_remove", [])
    if to_remove:
        img_matches = list(re.finditer(
            r'<figure[^>]*>.*?</figure>|<img[^>]*/?>|!\[[^\]]*\]\([^)]+\)',
            body, re.DOTALL))
        for idx in sorted(to_remove, reverse=True):
            if 1 <= idx <= len(img_matches):
                m = img_matches[idx - 1]
                body = body[:m.start()] + body[m.end():]
                body_changed = True
                changes.append(f"removed image {idx}")

    fixes = proofread.get("text_fixes", [])
    n_fixed = 0
    for fix in fixes[:10]:
        old, new = fix.get("old", ""), fix.get("new", "")
        if old and old in body:
            body = body.replace(old, new, 1)
            body_changed = True
            n_fixed += 1
    if n_fixed:
        changes.append(f"{n_fixed} text fixes")

    if body_changed:
        updates["body"] = body

    updates["enriched_at"] = datetime.now(timezone.utc).isoformat()

    verdict = proofread.get("verdict", "clean")
    if changes:
        print(f"     ✅ {', '.join(changes)} | {verdict}")
    else:
        print(f"     ✅ clean | {verdict}")

    if not dry_run and updates:
        if not sb_patch(aid, updates):
            print(f"     ⚠ DB patch failed")
            return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--article-id", type=str, help="Single article ID")
    parser.add_argument("--hours", type=int, default=3, help="Look back N hours")
    parser.add_argument("--max", type=int, default=20, help="Max articles")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    print(f"═══ Article Polish ═══")
    print(f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")

    if args.article_id:
        articles = sb_get("p2_articles", {
            "id": f"eq.{args.article_id}",
            "select": "id,headline,slug,category,body,published_at,data_cards"
        })
    else:
        cutoff = quote((datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat(), safe='')
        articles = sb_get("p2_articles", {
            "status": "eq.published",
            "published_at": f"gte.{cutoff}",
            "enriched_at": "is.null",
            "select": "id,headline,slug,category,body,published_at,data_cards",
            "order": "published_at.desc",
            "limit": str(args.max)
        })

    print(f"Found {len(articles)} articles\n")

    polished = errors = 0
    for article in articles:
        print(f"  📰 {article.get('headline', '')[:75]}")
        result = polish_article(article)
        if not result:
            errors += 1
            continue
        if apply_polish(article, result, dry_run=args.dry_run):
            polished += 1
        else:
            errors += 1
        print()

    print(f"═══ Done: {polished} polished, {errors} errors ═══")


if __name__ == "__main__":
    main()
