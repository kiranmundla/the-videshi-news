#!/usr/bin/env python3
"""visual_search_record.py — Phase 2 (shadow) step 1: build the
structured VISUAL SEARCH RECORD for an article (Master Brief §2).

    {
      "article_id", "headline", "category",
      "event_name", "event_type",
      "event_date",            # {"start","end","precision"} — the
                               # EVENT's date, never the publish date
      "publication_date",      # kept separate on purpose
      "event_location",        # {"place","city","country"}
      "venue",
      "people": [], "organizations": [], "teams": [],
      "products": [], "event_identifiers": [],
      "official_domains": [], "source_urls": [],
      "search_keywords": [], "sensitive_content": bool
    }

Built ON TOP of image_event_match.extract_event_record (Phase 1) —
this module maps its event record into the spec §2 shape and adds
source URLs / official domains / search keywords / sensitivity. It
does not re-implement extraction.

Date discipline (inherited from Phase 1, restated because it is
the point of the record): event_date comes from the article TEXT
only; published_at is reported separately as publication_date and
is never used as the event date. Image capture dates live on the
candidates, not here.

Cost: deterministic by default. The only LLM exposure is the one
image_event_match already has, gated by VIDESHII_EVENT_LLM=1
(default OFF) — fail-soft, fills empty fields only.

Usage:
  python3 -u visual_search_record.py --slug <slug>
  python3 -u visual_search_record.py --id <uuid>
  python3 -u visual_search_record.py --file pipeline/.state/v3-article-<id>.json
  python3 -u visual_search_record.py --recent 5
Requires SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY in env for the
DB paths (source ~/workspace/.env.supabase first).
"""

import json
import os
import re
import subprocess
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import image_event_match  # noqa: E402  (Phase 1 — reused, not duplicated)

# ── sensitivity heuristic ────────────────────────────────────────
# Stories where a wrong/graphic image does real harm. Conservative
# keyword screen over headline + lead; editors can override.
_SENSITIVE_RE = re.compile(
    r"\b(killed|dead|death|dies|died|murder|suicide|victim|victims|"
    r"crash|accident|attack|terror|rape|assault|abuse|missing|"
    r"trapped|drown|fire kills|shooting|stabbing|hostage|funeral|"
    r"cremation|mortal remains)\b", re.IGNORECASE)

_TEAM_HINTS = re.compile(
    r"^(india|pakistan|sri lanka|bangladesh|australia|england|"
    r"new zealand|south africa|west indies|afghanistan|zimbabwe|"
    r"ireland|netherlands|scotland|nepal|usa|uae)$", re.IGNORECASE)


def _source_urls(article):
    """Article sources as plain URLs. p2_articles.sources is a list
    of {name,url} dicts; staged writer JSONs sometimes carry bare
    URL strings. Both normalize to URLs."""
    out = []
    for s in article.get("sources") or []:
        if isinstance(s, dict) and s.get("url"):
            out.append(str(s["url"]))
        elif isinstance(s, str) and s.startswith("http"):
            out.append(s)
    # Body links are research sources too (spec §3 stage 2 inspects
    # "authorized source pages already collected during research").
    body = str(article.get("body") or "")
    for m in re.finditer(r'href="(https?://[^"]+)"', body):
        u = m.group(1)
        if "thevideshi.com" not in u and u not in out:
            out.append(u)
    return out[:12]


def _domain(url):
    try:
        return urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def _organizations(article, er):
    """Organizations: the event organizer plus registry-resolved
    non-person entities from image_entities. Fail-soft — entity
    resolution is network-backed; any failure just yields fewer
    orgs, never an exception."""
    orgs = []
    if er.get("organizer"):
        orgs.append(er["organizer"])
    actor_names = {a.get("name", "").lower() for a in er.get("actors") or []}
    for e in article.get("image_entities") or []:
        name = e if isinstance(e, str) else (e or {}).get("name")
        if not name or name.lower() in actor_names:
            continue
        try:
            import entity_resolve
            r = entity_resolve.resolve(name, article.get("headline") or "")
            etype = (r or {}).get("type")
        except Exception:
            etype = None
        if etype and etype != "person":
            if name not in orgs:
                orgs.append(name)
    return orgs


_TEAM_NAMES = ["India", "Pakistan", "Sri Lanka", "Bangladesh",
               "Australia", "England", "New Zealand", "South Africa",
               "West Indies", "Afghanistan", "Zimbabwe", "Ireland",
               "Netherlands", "Scotland", "Nepal", "USA", "UAE"]


def _teams(er, headline=""):
    """Teams: the Phase 1 match identifier stores only the
    opponent side ('vs Sri Lanka') by design, so combine it with
    known team names named in the headline."""
    teams = []
    for t in _TEAM_NAMES:
        if re.search(r"\b" + re.escape(t) + r"\b", headline or ""):
            teams.append(t)
    ids = er.get("identifiers") or {}
    m = ids.get("match")
    if m:
        opp = str(m).replace("vs ", "").strip()
        if opp and opp not in teams:
            teams.append(opp)
    return teams


def _event_name(article, er):
    """A search-usable event name: organizer + type, else the
    headline's distinctive core. Never invents facts — worst case
    it is the headline itself."""
    headline = article.get("headline") or ""
    if er.get("organizer") and er.get("event_type") not in (None, "general"):
        return f"{er['organizer']} {er['event_type']}".strip()
    return headline


def _search_keywords(article, er, people, teams):
    """Up to ~6 targeted keyword phrases (spec §3 stage 3 builds
    ≤3 searches from these combinations)."""
    kw = []
    name = _event_name(article, er)
    if name:
        kw.append(name)
    if people:
        kw.append(" ".join(people[:2]))
    if teams and len(teams) >= 2:
        kw.append(f"{teams[0]} vs {teams[1]}")
    loc = er.get("venue") or er.get("city") or er.get("place")
    if name and loc and loc.lower() not in name.lower():
        kw.append(f"{name} {loc}")
    if er.get("event_date_start"):
        kw.append(f"{name} {er['event_date_start']}")
    seen, out = set(), []
    for k in kw:
        k = re.sub(r"\s+", " ", str(k)).strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out[:6]


def build_record(article):
    """Article dict → visual search record (spec §2 shape)."""
    article = article or {}
    er = image_event_match.extract_event_record(article)
    people = [a["name"] for a in er.get("actors") or [] if a.get("name")]
    teams = _teams(er, article.get("headline") or "")
    sources = _source_urls(article)
    try:
        import image_source_routes
        route_domains = image_source_routes.domains_for_category(
            article.get("category") or "")
    except Exception:
        route_domains = []
    src_domains = {_domain(u) for u in sources if _domain(u)}
    official_domains = sorted(src_domains | set(route_domains))
    headline = article.get("headline") or ""
    lead = headline + " " + image_event_match._strip_html(
        str(article.get("body") or ""))[:600]
    pub = str(article.get("published_at") or article.get("published") or "")
    pm = re.search(r"20\d{2}-\d{2}-\d{2}", pub)
    return {
        "article_id": article.get("id") or article.get("topic_id") or "",
        "slug": article.get("slug") or "",
        "headline": headline,
        "category": article.get("category") or "",
        "event_name": _event_name(article, er),
        "event_type": er.get("event_type") or "general",
        "event_date": {
            "start": er.get("event_date_start"),
            "end": er.get("event_date_end"),
            "precision": er.get("date_precision") or "unknown",
        },
        "publication_date": pm.group(0) if pm else None,
        "event_location": {
            "place": er.get("place"), "city": er.get("city"),
            "country": er.get("country"),
        },
        "venue": er.get("venue"),
        "people": people,
        "predecessors": [p.get("name") for p in er.get("predecessors") or []],
        "organizations": _organizations(article, er),
        "teams": teams,
        "products": [],
        "event_identifiers": [
            f"{k}:{v}" for k, v in (er.get("identifiers") or {}).items() if v],
        "official_domains": official_domains,
        "source_urls": sources,
        "search_keywords": _search_keywords(article, er, people, teams),
        "sensitive_content": bool(_SENSITIVE_RE.search(lead)),
        "_event_record": er,  # Phase 1 record, for the scorer
    }


# ── article loading (Supabase via curl; urllib fails via proxy) ──

def _sb_get(path):
    url = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/" + path
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    r = subprocess.run(
        ["curl", "-sS", "--max-time", "30", url,
         "-H", f"apikey: {key}", "-H", f"Authorization: Bearer {key}"],
        capture_output=True, text=True, timeout=40)
    return json.loads(r.stdout)


_SELECT = ("id,slug,headline,subheadline,category,body,sources,"
           "image_url,image_caption,image_attribution,published_at,"
           "image_entities,tags,status")


def fetch_by_slug(slug):
    rows = _sb_get(f"p2_articles?slug=eq.{urllib.parse.quote(slug)}"
                   f"&select={_SELECT}")
    return rows[0] if rows else None


def fetch_by_id(article_id):
    rows = _sb_get(f"p2_articles?id=eq.{article_id}&select={_SELECT}")
    return rows[0] if rows else None


def fetch_recent(n=5, slugs=None):
    if slugs:
        q = ",".join(f'"{s}"' for s in slugs)
        return _sb_get(f"p2_articles?slug=in.({urllib.parse.quote(q, safe=',\"')})"
                       f"&select={_SELECT}")
    return _sb_get("p2_articles?status=eq.published"
                   "&order=published_at.desc"
                   f"&limit={int(n)}&select={_SELECT}")


def main(argv):
    args = argv[1:]
    article = None
    if "--file" in args:
        with open(args[args.index("--file") + 1]) as f:
            article = json.load(f)
    elif "--slug" in args:
        article = fetch_by_slug(args[args.index("--slug") + 1])
    elif "--id" in args:
        article = fetch_by_id(args[args.index("--id") + 1])
    elif "--recent" in args:
        for a in fetch_recent(int(args[args.index("--recent") + 1])):
            print(json.dumps(build_record(a), indent=1, default=str))
        return 0
    if not article:
        print("article not found", file=sys.stderr)
        return 1
    rec = build_record(article)
    rec.pop("_event_record", None)
    print(json.dumps(rec, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
