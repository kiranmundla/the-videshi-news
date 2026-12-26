#!/usr/bin/env python3
"""Story-chain follow-up register (Kiran, approved 2026-12-25).

The problem this solves: a story is a CHAIN, not an article. We covered
King's advance bookings on Dec 23; the film released Dec 24, reviews and
Day 1 box office followed — and nothing in the pipeline was assigned to
look, so a visitor on Dec 25 met a stale advance-booking piece. Source
panels fix missing a story the FIRST time; this register fixes missing
what happens NEXT.

Design (mirrors the panel lane / panel coverage audit patterns):
  - A chain = one entity (a film, a policy change) + an ordered list of
    beats generated from a template anchored on real dates.
  - The writer registers a chain at insert time via a `followups` spec
    in the article JSON (see V3-WRITER-INSTRUCTIONS.md §3e1); the
    inserter marks the beat the article itself covers as done.
  - A follow-up article carries `followup_of` (entity) + `followup_beat`
    (beat type): the inserter closes that beat, prepends a dated update
    line to the PREVIOUS stage article linking forward, and appends a
    back-link to the new piece. Both edits are marker-guarded and
    idempotent.
  - v3-select.py Step 6e surfaces due beats as priority candidates
    (followup_pick) so the writer claims them first in their category.
  - panel-coverage-audit.py flags beats overdue > 24h (report-only).

Beat status is stored as open/done/superseded; "due" is DERIVED (an open
beat whose due_date has arrived) so the file never goes stale between
runs. Milestone/OTT beats have no due_date until an anchor is known —
they sit open and never surface as due.

State: pipeline/.state/story-followups.json (gitignored runtime state,
same as the candidates backup and the writer claim file). All writes are
atomic (tmp + os.replace), like write_candidates in v3-select.py.

CLI:
  python3 -u story_followups.py list
  python3 -u story_followups.py due [--date YYYY-MM-DD]
  python3 -u story_followups.py overdue [--hours 24]
  python3 -u story_followups.py register --entity King --template film \
      --category entertainment --release-date 2026-12-24 \
      [--beat advance_bookings --slug <slug> --headline <headline>]
  python3 -u story_followups.py mark-done --entity King --beat review \
      --slug <slug> [--headline <headline>]
  python3 -u story_followups.py backfill-films [--since 2026-12-05] \
      [--window-start 2026-12-18] [--window-end 2027-01-08]
  python3 -u story_followups.py apply-links --entity King
"""

import argparse
import html
import json
import os
import re
import subprocess
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(PIPELINE_DIR, ".state", "story-followups.json")
REPO_DIR = os.path.dirname(PIPELINE_DIR)

# ── Beat templates ──────────────────────────────────────────────────────────
# Each beat: (type, label, due-date rule). The rule is resolved against the
# chain's anchors by _due_date(). None = no fixed date (contingent beat).

FILM_TEMPLATE = [
    ("advance_bookings", "Advance bookings", ("release_date", -3)),
    ("review", "Release-day review", ("release_date", 0)),
    ("day1_boxoffice", "Day 1 box office", ("release_date", 1)),
    ("first_weekend_boxoffice", "First-weekend box office",
     ("release_date", 4)),
    ("post_release_developments", "Post-release developments",
     ("release_date", 2)),
    ("milestone", "Box-office milestone (₹100/200 Cr)", None),
    ("ott_release", "OTT / streaming release", None),
]

# Beats with an ACTIVE WINDOW: an open beat of a windowed type surfaces
# as due only from its due_date through due_date + window days; after
# that it is 'expired' — neither due nor overdue. The developments beat
# (2026-12-26) exists because King's post-release re-cut (a sequence
# dropped after legal notices, a revised cut in theatres within days)
# was nobody's assignment: it is due release+2d, when trade press
# reports the first fallout, and its window is 10 days — after that a
# re-edit/legal/OTT item is either covered or stale news.
BEAT_WINDOWS = {"post_release_developments": 10}

# Extra research guidance the selector appends to a follow-up
# candidate's description for beats whose shape is not obvious from
# the label alone.
BEAT_HINTS = {
    "post_release_developments": (
        "Check the trade press (Bollywood Hungama, Pinkvilla, Variety, "
        "Sacnilk, 123telugu/Behindwoods for regional releases) for "
        "post-release developments since release day: re-edits or "
        "trims, sequences cut, legal notices, bans or protests, and "
        "OTT release-date or streaming-cut announcements. If a real "
        "development exists, write it as its own piece at the full "
        "standard; if nothing has developed, report the beat held "
        "with that finding — the beat stays open until its window "
        "closes."),
}

POLICY_TEMPLATE = [
    ("announcement", "Announcement", ("announcement_date", 0)),
    ("primary_document", "Primary document / rule text published",
     ("announcement_date", 2)),
    ("agency_adoption", "Agency adoption (e.g. USCIS honors the chart)",
     ("announcement_date", 7)),
    ("effective_date", "Effective date",
     ("effective_date", 0, ("announcement_date", 30))),
    ("deadline_reminder", "Deadline reminder",
     ("effective_date", -7, ("announcement_date", 23))),
]

TEMPLATES = {"film": FILM_TEMPLATE, "policy": POLICY_TEMPLATE}

BEAT_LABELS = {t: label for tmpl in TEMPLATES.values() for t, label, _ in tmpl}


def beat_label(beat_type):
    return BEAT_LABELS.get(beat_type, beat_type.replace("_", " ").title())


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _due_date(rule, anchors):
    """Resolve a beat's due-date rule against the chain anchors.

    Rule forms: (anchor_key, day_offset) or
    (anchor_key, day_offset, (fallback_key, fallback_offset)) — the
    fallback applies when the primary anchor is absent.
    """
    if rule is None:
        return None
    key, offset = rule[0], rule[1]
    base = _parse_date(anchors.get(key))
    if base is None and len(rule) > 2:
        fb_key, fb_offset = rule[2]
        base = _parse_date(anchors.get(fb_key))
        if base is not None:
            return base + timedelta(days=fb_offset)
        return None
    if base is None:
        return None
    return base + timedelta(days=offset)


def build_beats(template, anchors):
    """Generate the ordered beat list for a template + anchors."""
    beats = []
    for beat_type, _label, rule in TEMPLATES[template]:
        due = _due_date(rule, anchors)
        beats.append({
            "type": beat_type,
            "due_date": due.isoformat() if due else None,
            "status": "open",
            "published_slug": None,
            "published_headline": None,
            "done_at": None,
        })
    return beats


# ── Register I/O ────────────────────────────────────────────────────────────

def load_register(path=STATE_PATH):
    try:
        with open(path) as fh:
            reg = json.load(fh)
        if isinstance(reg, dict) and isinstance(reg.get("entities"), list):
            return reg
    except (OSError, ValueError):
        pass
    return {"version": 1, "entities": []}


def save_register(reg, path=STATE_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(reg, fh, indent=2)
    os.replace(tmp, path)


def _norm_entity(name):
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def find_entry(reg, entity):
    key = _norm_entity(entity)
    for entry in reg.get("entities", []):
        if _norm_entity(entry.get("entity")) == key:
            return entry
    return None


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def register_chain(reg, entity, category, template, anchors,
                   current_beat=None, current_slug=None,
                   current_headline=None):
    """Register (or refresh) a chain for an entity. Idempotent: an
    existing entity keeps its beats and done-state; missing beats from
    the template are appended, anchors are merged. When current_beat is
    given, that beat is marked done with the publishing article's slug.
    Returns the entry."""
    if template not in TEMPLATES:
        raise ValueError(f"unknown template: {template!r}")
    entry = find_entry(reg, entity)
    if entry is None:
        entry = {
            "entity": entity,
            "category": category,
            "template": template,
            "anchors": dict(anchors or {}),
            "registered_at": _now_iso(),
            "updated_at": _now_iso(),
            "beats": build_beats(template, anchors or {}),
        }
        reg.setdefault("entities", []).append(entry)
    else:
        entry["anchors"].update(anchors or {})
        have = {b["type"] for b in entry["beats"]}
        for beat in build_beats(entry["template"], entry["anchors"]):
            if beat["type"] not in have:
                entry["beats"].append(beat)
        # Recompute due dates for still-open beats from merged anchors.
        rules = {t: r for t, _l, r in TEMPLATES[entry["template"]]}
        for beat in entry["beats"]:
            if beat["status"] == "open":
                due = _due_date(rules.get(beat["type"]), entry["anchors"])
                beat["due_date"] = due.isoformat() if due else None
        entry["updated_at"] = _now_iso()
    if current_beat:
        mark_beat_done(reg, entity, current_beat, current_slug,
                       current_headline)
    return entry


def mark_beat_done(reg, entity, beat_type, slug=None, headline=None):
    """Close a beat with the article that covers it. Returns the beat
    dict, or None when the entity/beat is unknown."""
    entry = find_entry(reg, entity)
    if entry is None:
        return None
    for beat in entry["beats"]:
        if beat["type"] == beat_type:
            beat["status"] = "done"
            beat["published_slug"] = slug
            beat["published_headline"] = headline
            beat["done_at"] = _now_iso()
            entry["updated_at"] = _now_iso()
            return beat
    return None


def effective_status(beat, today=None):
    """open/done/superseded as stored, with 'due' derived for an open
    beat whose due_date has arrived (due_date <= today). A beat of a
    BEAT_WINDOWS type is 'expired' once today passes
    due_date + window days — it no longer surfaces as due or overdue."""
    status = beat.get("status", "open")
    if status != "open":
        return status
    due = _parse_date(beat.get("due_date"))
    if due is None:
        return "open"
    today = today or date.today()
    window = BEAT_WINDOWS.get(beat.get("type"))
    if window is not None and today > due + timedelta(days=window):
        return "expired"
    if due <= today:
        return "due"
    return "open"


def due_beats(reg, today=None):
    """[(entry, beat)] with effective status 'due', most overdue first."""
    today = today or date.today()
    out = []
    for entry in reg.get("entities", []):
        for beat in entry.get("beats", []):
            if effective_status(beat, today) == "due":
                out.append((entry, beat))
    out.sort(key=lambda eb: eb[1].get("due_date") or "9999")
    return out


def overdue_beats(reg, now=None, hours=24):
    """Open beats whose due_date is more than `hours` past, with the
    overdue amount — the staleness check's raw material (report-only)."""
    now = now or datetime.now(timezone.utc)
    out = []
    for entry in reg.get("entities", []):
        for beat in entry.get("beats", []):
            if beat.get("status") != "open":
                continue
            if effective_status(beat, now.date()) == "expired":
                continue  # windowed beat past its window — not overdue
            due = _parse_date(beat.get("due_date"))
            if due is None:
                continue
            due_dt = datetime(due.year, due.month, due.day,
                              tzinfo=timezone.utc)
            overdue_h = (now - due_dt).total_seconds() / 3600.0
            if overdue_h > hours:
                out.append({
                    "entity": entry.get("entity"),
                    "category": entry.get("category"),
                    "beat": beat["type"],
                    "beat_label": beat_label(beat["type"]),
                    "due_date": beat["due_date"],
                    "days_overdue": round(overdue_h / 24.0, 1),
                })
    out.sort(key=lambda r: -r["days_overdue"])
    return out


def previous_stage(entry, beat_type):
    """The latest DONE beat before beat_type in template order — the
    previous stage article of the chain. Returns the beat dict or None."""
    types = [t for t, _l, _r in TEMPLATES[entry["template"]]]
    if beat_type not in types:
        return None
    idx = types.index(beat_type)
    prev = None
    for beat in entry.get("beats", []):
        if (beat["type"] in types and types.index(beat["type"]) < idx
                and beat.get("status") == "done"
                and beat.get("published_slug")):
            if prev is None or (types.index(beat["type"])
                                > types.index(prev["type"])):
                prev = beat
    return prev


def next_stage(entry, beat_type):
    """The earliest DONE beat after beat_type in template order."""
    types = [t for t, _l, _r in TEMPLATES[entry["template"]]]
    if beat_type not in types:
        return None
    idx = types.index(beat_type)
    nxt = None
    for beat in entry.get("beats", []):
        if (beat["type"] in types and types.index(beat["type"]) > idx
                and beat.get("status") == "done"
                and beat.get("published_slug")):
            if nxt is None or (types.index(beat["type"])
                               < types.index(nxt["type"])):
                nxt = beat
    return nxt


# ── Article-JSON hooks (called by v3-insert-article.py) ────────────────────

_SPEC_META_KEYS = {"entity", "template", "beat", "category"}


def parse_followup_of(article):
    """Extract (entity, beat_type) from an article JSON's follow-up
    fields. Accepts `followup_of` as a plain entity string plus
    `followup_beat`, or as an object {"entity": ..., "beat": ...}.
    Returns None when the article is not a follow-up piece."""
    fo = article.get("followup_of")
    if not fo:
        return None
    if isinstance(fo, dict):
        entity = fo.get("entity")
        beat = fo.get("beat") or article.get("followup_beat")
    else:
        entity = str(fo)
        beat = article.get("followup_beat")
    if entity and beat:
        return (entity, beat)
    return None


def register_from_spec(article, path=STATE_PATH):
    """Register a chain from an article JSON's `followups` spec:
    {"entity", "template", "beat" (the beat THIS article covers),
     ...anchor dates}. Loads, mutates and saves the register.
    Returns the entry, or None for a missing/malformed spec."""
    spec = article.get("followups")
    if not isinstance(spec, dict) or not spec.get("entity") \
            or spec.get("template") not in TEMPLATES:
        return None
    anchors = {k: v for k, v in spec.items() if k not in _SPEC_META_KEYS}
    reg = load_register(path)
    entry = register_chain(
        reg, spec["entity"],
        spec.get("category") or article.get("category"),
        spec["template"], anchors,
        current_beat=spec.get("beat"),
        current_slug=article.get("slug"),
        current_headline=article.get("headline"))
    save_register(reg, path)
    return entry


def close_beat_for_article(article, path=STATE_PATH):
    """Close the beat a follow-up article covers. Returns
    (entry, prev_beat) — prev_beat is the previous stage's beat dict
    (slug + headline) or None. Returns (None, None) when the article
    carries no followup fields or the entity is unregistered."""
    parsed = parse_followup_of(article)
    if not parsed:
        return None, None
    entity, beat_type = parsed
    reg = load_register(path)
    entry = find_entry(reg, entity)
    if entry is None:
        return None, None
    prev = previous_stage(entry, beat_type)
    mark_beat_done(reg, entity, beat_type, article.get("slug"),
                   article.get("headline"))
    save_register(reg, path)
    return entry, prev


def previous_stage_for_article(article, path=STATE_PATH):
    """Previous stage beat for a follow-up article, WITHOUT closing
    anything (used pre-insert to add the back-link)."""
    parsed = parse_followup_of(article)
    if not parsed:
        return None
    entity, beat_type = parsed
    entry = find_entry(load_register(path), entity)
    if entry is None:
        return None
    return previous_stage(entry, beat_type)


# ── Forward link / back-link (pure body transforms, idempotent) ────────────

def _fmt_date(d):
    return d.strftime("%b ") + str(d.day)


def update_line_html(new_slug, new_headline, when=None):
    """The dated update line prepended to the PREVIOUS stage article."""
    when = when or date.today()
    return (
        f'<div class="followup-update" data-followup-update='
        f'"{html.escape(new_slug, quote=True)}"><p><strong>Update '
        f'{_fmt_date(when)}:</strong> <a href="/articles/'
        f'{html.escape(new_slug, quote=True)}">'
        f'{html.escape(html.unescape(new_headline or ""))}</a></p></div>')


def apply_update_line(body, new_slug, new_headline, when=None):
    """Prepend the update line to a body. Idempotent: a body already
    carrying the marker for new_slug is returned unchanged."""
    body = body or ""
    if f'data-followup-update="{new_slug}"' in body:
        return body, False
    line = update_line_html(new_slug, new_headline, when)
    return line + "\n" + body, True


def backlink_html(prev_slug, prev_headline):
    return (
        f'<p class="followup-backlink" data-followup-backlink='
        f'"{html.escape(prev_slug, quote=True)}"><em>Earlier in this '
        f'story: <a href="/articles/{html.escape(prev_slug, quote=True)}">'
        f'{html.escape(html.unescape(prev_headline or ""))}</a></em></p>')


def apply_backlink(body, prev_slug, prev_headline):
    """Append the back-link line to the NEW article's body (the
    related-coverage block is appended after insert, so this sits just
    before it). Idempotent via its marker."""
    body = body or ""
    if f'data-followup-backlink="{prev_slug}"' in body:
        return body, False
    return body + "\n" + backlink_html(prev_slug, prev_headline), True


# ── Supabase helpers (curl only — urllib/requests fail via this proxy) ─────

def _sb_env():
    env = {}
    p = os.path.expanduser("~/workspace/.env.supabase")
    if os.path.exists(p):
        with open(p) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", "")


def _sb_get(path, params=()):
    sb, key = _sb_env()
    flat = []
    for k, v in params:
        flat += ["--data-urlencode", f"{k}={v}"]
    cmd = (["curl", "-sS", "--fail", "-G", f"{sb}/rest/v1/{path}"] + flat
           + ["-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout)


def _sb_patch(path, params, data):
    sb, key = _sb_env()
    qs = urllib.parse.urlencode([(k, v) for k, v in params])
    cmd = (["curl", "-sS", "--fail", "-X", "PATCH",
            f"{sb}/rest/v1/{path}?{qs}",
            "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}",
            "-H", "Content-Type: application/json",
            "-H", "Prefer: return=minimal", "-d", json.dumps(data)])
    subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    return True


def apply_forward_link(prev_slug, new_slug, new_headline, when=None):
    """Prepend the dated update line to the previous stage article's
    body in p2_articles. Returns True when a line was added."""
    rows = _sb_get("p2_articles",
                   [("select", "id,body"), ("slug", f"eq.{prev_slug}"),
                    ("limit", "1")])
    if not rows:
        return False
    new_body, changed = apply_update_line(rows[0].get("body") or "",
                                          new_slug, new_headline, when)
    if changed:
        _sb_patch("p2_articles", [("id", f"eq.{rows[0]['id']}")],
                  {"body": new_body})
    return changed


def apply_backlink_to_article(slug, prev_slug, prev_headline):
    """Append the back-link to an already-published article's body
    (used by the backfill; the inserter does this pre-insert instead)."""
    rows = _sb_get("p2_articles",
                   [("select", "id,body"), ("slug", f"eq.{slug}"),
                    ("limit", "1")])
    if not rows:
        return False
    new_body, changed = apply_backlink(rows[0].get("body") or "",
                                       prev_slug, prev_headline)
    if changed:
        _sb_patch("p2_articles", [("id", f"eq.{rows[0]['id']}")],
                  {"body": new_body})
    return changed


def apply_chain_links(entity, path=STATE_PATH):
    """For every consecutive pair of DONE beats in an entity's chain,
    ensure the earlier article carries the forward update line and the
    later article carries the back-link. Returns the list of actions
    taken. This is exactly what the inserter does incrementally at
    publish time, run here over an already-published chain."""
    reg = load_register(path)
    entry = find_entry(reg, entity)
    if entry is None:
        return []
    actions = []
    types = [t for t, _l, _r in TEMPLATES[entry["template"]]]
    done = [b for b in entry["beats"]
            if b.get("status") == "done" and b.get("published_slug")]
    done.sort(key=lambda b: types.index(b["type"]))
    for earlier, later in zip(done, done[1:]):
        when = _parse_date(later.get("done_at")) or date.today()
        if apply_forward_link(earlier["published_slug"],
                              later["published_slug"],
                              later.get("published_headline"), when):
            actions.append(
                f"update line on {earlier['published_slug']} "
                f"-> {later['published_slug']}")
        if apply_backlink_to_article(later["published_slug"],
                                     earlier["published_slug"],
                                     earlier.get("published_headline")):
            actions.append(
                f"back-link on {later['published_slug']} "
                f"-> {earlier['published_slug']}")
    return actions


# ── Backfill: films with release dates in a window ──────────────────────────

def _title_tokens(title):
    return {t for t in re.findall(r"[a-z0-9]+", (title or "").lower())
            if len(t) > 2}


def _film_beat_for_article(film_title, art):
    """Classify a published article as a film-chain beat, or None.
    Deliberately conservative: slug/headline must name the film and a
    stage keyword."""
    slug = (art.get("slug") or "").lower()
    head = (art.get("headline") or "").lower()
    toks = _title_tokens(film_title)
    if not toks or not (toks & set(re.findall(r"[a-z0-9]+", slug))):
        return None
    text = slug + " " + head
    if "advance" in text and ("booking" in text or "sales" in text):
        return "advance_bookings"
    if "review" in slug:
        return "review"
    if "box-office" in slug or "box office" in head:
        return "day1_boxoffice"
    return None


def backfill_films(since="2026-12-05", window_start="2026-12-18",
                   window_end="2027-01-08", path=STATE_PATH):
    """Register chains for major films whose release_date (per
    public/data/movies.json) falls in the window AND which have at
    least one published article since `since`. Beats already covered
    by a published article are reconciled to done with its slug.
    Returns a summary list of what was registered."""
    movies_path = os.path.join(REPO_DIR, "public", "data", "movies.json")
    with open(movies_path) as fh:
        movies = json.load(fh).get("movies", [])
    ws, we = _parse_date(window_start), _parse_date(window_end)
    films = []
    for m in movies:
        rd = _parse_date(m.get("release_date"))
        if rd and ws <= rd <= we:
            films.append((m.get("title"), rd))
    if not films:
        return []
    rows = _sb_get("p2_articles", [
        ("select", "headline,slug,published_at"),
        ("status", "eq.published"), ("category", "eq.entertainment"),
        ("published_at", f"gte.{since}T00:00:00Z"),
        ("order", "published_at.asc"), ("limit", "500")])
    reg = load_register(path)
    summary = []
    for title, rd in films:
        covered = {}
        for art in rows:
            beat = _film_beat_for_article(title, art)
            if beat and beat not in covered:
                covered[beat] = art
        if not covered:
            continue
        entry = register_chain(reg, title, "entertainment", "film",
                               {"release_date": rd.isoformat()})
        for beat_type, art in covered.items():
            # Earliest box-office piece on/after release day counts as
            # the Day 1 piece; later ones would be weekend/milestone.
            mark_beat_done(reg, title, beat_type, art.get("slug"),
                           art.get("headline"))
        summary.append({"entity": title, "release_date": rd.isoformat(),
                        "beats_done": sorted(covered)})
    save_register(reg, path)
    return summary


# ── CLI ─────────────────────────────────────────────────────────────────────

def _print_chain(entry, today=None):
    print(f"{entry['entity']} [{entry.get('category')}/"
          f"{entry.get('template')}] anchors={entry.get('anchors')}")
    for beat in entry.get("beats", []):
        eff = effective_status(beat, today)
        slug = beat.get("published_slug") or ""
        print(f"  {beat['type']:<26} due={beat.get('due_date') or '—':<12} "
              f"status={eff:<10} {slug}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_due = sub.add_parser("due")
    p_due.add_argument("--date")
    p_ov = sub.add_parser("overdue")
    p_ov.add_argument("--hours", type=float, default=24)
    p_reg = sub.add_parser("register")
    p_reg.add_argument("--entity", required=True)
    p_reg.add_argument("--template", required=True, choices=list(TEMPLATES))
    p_reg.add_argument("--category", required=True)
    p_reg.add_argument("--release-date")
    p_reg.add_argument("--announcement-date")
    p_reg.add_argument("--effective-date")
    p_reg.add_argument("--beat")
    p_reg.add_argument("--slug")
    p_reg.add_argument("--headline")
    p_md = sub.add_parser("mark-done")
    p_md.add_argument("--entity", required=True)
    p_md.add_argument("--beat", required=True)
    p_md.add_argument("--slug", required=True)
    p_md.add_argument("--headline")
    p_bf = sub.add_parser("backfill-films")
    p_bf.add_argument("--since", default="2026-12-05")
    p_bf.add_argument("--window-start", default="2026-12-18")
    p_bf.add_argument("--window-end", default="2027-01-08")
    p_al = sub.add_parser("apply-links")
    p_al.add_argument("--entity", required=True)
    args = ap.parse_args(argv)

    if args.cmd == "list":
        reg = load_register()
        if not reg["entities"]:
            print("(register empty)")
        for entry in reg["entities"]:
            _print_chain(entry)
        return 0
    if args.cmd == "due":
        today = _parse_date(args.date) or date.today()
        reg = load_register()
        due = due_beats(reg, today)
        if not due:
            print(f"No due beats as of {today.isoformat()}")
        for entry, beat in due:
            print(f"DUE {entry['entity']} — {beat_label(beat['type'])} "
                  f"(due {beat['due_date']})")
        return 0
    if args.cmd == "overdue":
        rows = overdue_beats(load_register(), hours=args.hours)
        if not rows:
            print(f"No beats overdue by more than {args.hours:g}h")
        for r in rows:
            print(f"OVERDUE {r['entity']} — {r['beat_label']} "
                  f"(due {r['due_date']}, {r['days_overdue']}d overdue)")
        return 0
    if args.cmd == "register":
        anchors = {}
        if args.release_date:
            anchors["release_date"] = args.release_date
        if args.announcement_date:
            anchors["announcement_date"] = args.announcement_date
        if args.effective_date:
            anchors["effective_date"] = args.effective_date
        reg = load_register()
        entry = register_chain(reg, args.entity, args.category,
                               args.template, anchors,
                               current_beat=args.beat,
                               current_slug=args.slug,
                               current_headline=args.headline)
        save_register(reg)
        _print_chain(entry)
        return 0
    if args.cmd == "mark-done":
        reg = load_register()
        beat = mark_beat_done(reg, args.entity, args.beat, args.slug,
                              args.headline)
        if beat is None:
            print(f"No such entity/beat: {args.entity} / {args.beat}")
            return 1
        save_register(reg)
        print(f"Done: {args.entity} — {args.beat} -> {args.slug}")
        return 0
    if args.cmd == "backfill-films":
        summary = backfill_films(args.since, args.window_start,
                                 args.window_end)
        print(json.dumps(summary, indent=2))
        return 0
    if args.cmd == "apply-links":
        for action in apply_chain_links(args.entity):
            print(f"  {action}")
        print("apply-links complete")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
