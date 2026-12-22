#!/usr/bin/env python3
"""image_source_routes.py — Phase 2 (shadow): category source
routing table (Master Brief §4), cross-checked against
IMAGE-SOURCE-REGISTRY.md (2026-12-22 deep research).

DATA-DRIVEN and editable: this module is only a table + lookups.
Each route:

  {"domain", "name", "rights", "notes"}

rights is one of:
  rehost_ok       — licence/permission basis supports downloading
                    and serving the file from our own site for
                    editorial use (conditions in notes).
  embed_only      — display ONLY via the platform's official embed.
                    Downloading / screenshotting / re-hosting is
                    NOT licensed (registry §D).
  discovery_only  — use to FIND the event's imagery and its
                    official owner; republication rights are NOT
                    granted by the page existing. The image may
                    only be used via a licence, a press kit's
                    stated terms, or written permission.
  unknown         — no licence basis established; treat as
                    discovery_only until a human records evidence.

Cross-check summary (registry facts applied):
  - US federal works are public domain (17 USC §105): whitehouse,
    state, USCIS, DHS, Congress, NASA → rehost_ok.
  - UK Crown copyright under OGL v3.0 → rehost_ok (attribution;
    does NOT cover third-party photos in department feeds).
  - Canada is the trap: PM/federal photos are Crown copyright,
    ALL RIGHTS RESERVED unless a per-image CC/OGL statement
    exists → pm.gc.ca and IRCC are `unknown`, never assumed open.
  - PIB: no explicit licence text on the gallery; editorial
    dissemination is the established basis, credit PIB → rehost_ok
    with that note. Other Indian gov galleries without stated
    terms → unknown.
  - BCCI/IPL/ICC galleries: discovery_only. The free BCCI media
    images flow through the ACCREDITATION channel for bona fide
    media — that is a permission pipeline, not a website licence.
  - Bollywood Hungama's CC BY 3.0 covers ONLY its own
    photographers' Bollywood party/event photos — safest consumed
    via the Commons-cleared copies → route points at Commons.
  - Airline/studio/corporate newsrooms: press material supplied
    to publicise that organisation — discovery_only here; the
    press kit's own terms or a PR email are the permission
    record, recorded per-asset in the rights store.
  - Social platforms (X/IG/FB/YT/Threads/TikTok): embed_only.
"""

import urllib.parse

# ── route groups (spec §4) ───────────────────────────────────────

INDIA_GOV = [
    {"domain": "pib.gov.in", "name": "PIB Photo Division / releases",
     "rights": "rehost_ok",
     "notes": "Free government publicity photos for media dissemination; dated captions + Photo ID (best provenance). Credit PIB. No explicit licence text on gallery."},
    {"domain": "pmindia.gov.in", "name": "PM India galleries",
     "rights": "rehost_ok",
     "notes": "Government dissemination basis as PIB; credit source."},
    {"domain": "presidentofindia.nic.in", "name": "President of India",
     "rights": "unknown",
     "notes": "Check the site's copyright policy per asset."},
    {"domain": "mea.gov.in", "name": "Ministry of External Affairs",
     "rights": "rehost_ok",
     "notes": "Government dissemination basis; best free source for bilateral/visit imagery. Credit MEA."},
    {"domain": "isro.gov.in", "name": "ISRO",
     "rights": "unknown",
     "notes": "Government site; per-asset policy check before re-host."},
]

INTERNATIONAL_GOV = [
    {"domain": "whitehouse.gov", "name": "White House",
     "rights": "rehost_ok",
     "notes": "US federal works PD (17 USC §105). Recent metadata purports to bar manipulation/endorsement use — editorial publication is the stated purpose; never in ads/political promotion."},
    {"domain": "state.gov", "name": "US State Department",
     "rights": "rehost_ok", "notes": "US federal works PD. Credit State Dept."},
    {"domain": "pm.gc.ca", "name": "PM of Canada",
     "rights": "unknown",
     "notes": "REGISTRY TRAP: Crown copyright, all rights reserved, despite OGL-Canada for data. Per-image licence check ONLY."},
    {"domain": "audiovisual.ec.europa.eu", "name": "EU Audiovisual Service",
     "rights": "unknown",
     "notes": "EU reuse policy varies per asset; check asset terms."},
    {"domain": "un.org", "name": "UN Media",
     "rights": "unknown",
     "notes": "UN photos are licensed, not open; check per-asset terms."},
    {"domain": "gov.uk", "name": "GOV.UK / UK departments",
     "rights": "rehost_ok",
     "notes": "Crown copyright under OGL v3.0 with attribution. Does NOT cover third-party photos credited to outside photographers/agencies in department feeds."},
]

IMMIGRATION = [
    {"domain": "uscis.gov", "name": "USCIS",
     "rights": "rehost_ok", "notes": "US federal works PD."},
    {"domain": "dhs.gov", "name": "DHS",
     "rights": "rehost_ok", "notes": "US federal works PD."},
    {"domain": "travel.state.gov", "name": "State Dept Consular Affairs",
     "rights": "rehost_ok",
     "notes": "US federal works PD. NOTE: travel.state.gov returns 403 from this server — browser-only access."},
    {"domain": "congress.gov", "name": "Congress.gov",
     "rights": "rehost_ok", "notes": "US federal works PD; member press photos vary — check the member page."},
    {"domain": "canada.ca", "name": "IRCC / Government of Canada",
     "rights": "unknown",
     "notes": "Crown copyright; per-image licence check (see pm.gc.ca trap)."},
    {"domain": "cgisf.gov.in", "name": "Indian Consulate San Francisco",
     "rights": "unknown",
     "notes": "Consulate galleries carry no posted licence; diaspora papers credit CGI in practice. Standing written permission from the press officer is the mitigation — do not auto-contact."},
]

AVIATION = [
    {"domain": "airindia.com", "name": "Air India newsroom",
     "rights": "discovery_only", "notes": "Press material for coverage of Air India; kit terms are the permission record."},
    {"domain": "news.qantas.com", "name": "Qantas Newsroom + gallery",
     "rights": "discovery_only", "notes": "Has /gallery and /gallery/fleet-and-cabins; editorial permission per kit terms."},
    {"domain": "emirates.com", "name": "Emirates Media Centre",
     "rights": "discovery_only", "notes": "Press releases/media centre; per-kit terms."},
    {"domain": "qatarairways.com", "name": "Qatar Airways press releases",
     "rights": "discovery_only", "notes": "Per-kit terms."},
    {"domain": "airbus.com", "name": "Airbus Media Centre",
     "rights": "discovery_only", "notes": "Media centre assets under Airbus media terms."},
    {"domain": "boeing.mediaroom.com", "name": "Boeing Media Room",
     "rights": "discovery_only", "notes": "Boeing media terms apply per asset."},
]

SPORTS = [
    {"domain": "bcci.tv", "name": "BCCI",
     "rights": "discovery_only",
     "notes": "Galleries are DISCOVERY ONLY. Free BCCI media images flow via accreditation to bona fide media — a permission pipeline, not a site licence. Never assume republication."},
    {"domain": "iplt20.com", "name": "IPL",
     "rights": "discovery_only",
     "notes": "Same as BCCI: accreditation channel only; site content otherwise needs prior written consent."},
    {"domain": "icc-cricket.com", "name": "ICC",
     "rights": "discovery_only",
     "notes": "Media-zone assets for accredited media per event terms; archive = paid licence programme."},
]

ENTERTAINMENT = [
    {"domain": "netflix.com", "name": "Netflix Media Center",
     "rights": "discovery_only",
     "notes": "Press assets for coverage of that title only; media-center terms apply."},
    {"domain": "youtube.com", "name": "Official YouTube channels",
     "rights": "embed_only",
     "notes": "Embed the player (expressly licensed). NEVER download a thumbnail as an article image."},
    {"domain": "instagram.com", "name": "Official Instagram accounts",
     "rights": "embed_only",
     "notes": "Embed public posts only; downloading/re-hosting needs the poster's permission (narrow celebrity-social whitelist exception lives in the social pipeline, not here)."},
    {"domain": "commons.wikimedia.org", "name": "Bollywood Hungama CC subset via Commons",
     "rights": "rehost_ok",
     "notes": "ONLY Bollywood Hungama's own photographers' Bollywood party/event photos in India, CC BY 3.0 with attribution + source link, safest via the Commons-cleared file page (VRT ticket on file). NOT posters, stills, screenshots."},
]

TECH_BUSINESS = [
    {"domain": "about.fb.com", "name": "Meta newsroom", "rights": "discovery_only", "notes": "Press kit terms per asset."},
    {"domain": "blogs.microsoft.com", "name": "Microsoft blogs", "rights": "discovery_only", "notes": "Press kit terms per asset."},
    {"domain": "blog.google", "name": "Google blog", "rights": "discovery_only", "notes": "Press kit terms per asset."},
    {"domain": "apple.com", "name": "Apple Newsroom", "rights": "discovery_only", "notes": "Newsroom images for editorial coverage of Apple; Apple terms apply."},
    {"domain": "nvidianews.nvidia.com", "name": "NVIDIA newsroom", "rights": "discovery_only", "notes": "Press kit terms per asset."},
    {"domain": "openai.com", "name": "OpenAI news", "rights": "discovery_only", "notes": "Per-asset terms."},
    {"domain": "anthropic.com", "name": "Anthropic news", "rights": "discovery_only", "notes": "Per-asset terms."},
    {"domain": "images.nasa.gov", "name": "NASA Images",
     "rights": "rehost_ok",
     "notes": "NASA generally does not assert copyright; credit NASA; no implied endorsement; check item page for contractor/third-party material."},
    {"domain": "dvidshub.net", "name": "DVIDS (US DoD)",
     "rights": "rehost_ok",
     "notes": "Public domain by law unless otherwise specified on the asset page; credit photographer/unit as requested. API available (key)."},
]

DIASPORA_COMMUNITY = [
    {"domain": "cgisf.gov.in", "name": "CGI San Francisco gallery", "rights": "unknown",
     "notes": "Dated events/photo gallery; no posted licence — standing written permission is the mitigation."},
    {"domain": "indiainnewyork.gov.in", "name": "CGI New York", "rights": "unknown",
     "notes": "No posted licence; permission pipeline."},
    {"domain": "cgihouston.gov.in", "name": "CGI Houston", "rights": "unknown",
     "notes": "No posted licence; permission pipeline."},
    {"domain": "cgichicago.gov.in", "name": "CGI Chicago", "rights": "unknown",
     "notes": "No posted licence; permission pipeline."},
    {"domain": "indianembassyusa.gov.in", "name": "Indian Embassy Washington DC", "rights": "unknown",
     "notes": "No posted licence; permission pipeline."},
]

SOCIAL_EMBED_ONLY = [
    {"domain": "x.com", "name": "X", "rights": "embed_only",
     "notes": "Embed only — and even X embedding's sublicense is contested (Lynk Media v. Independent, S.D.N.Y. 2025). Never screenshot/re-host."},
    {"domain": "twitter.com", "name": "X (twitter.com)", "rights": "embed_only",
     "notes": "As x.com."},
    {"domain": "threads.com", "name": "Threads", "rights": "embed_only",
     "notes": "Canonical domain is threads.com. Embed only."},
    {"domain": "facebook.com", "name": "Facebook", "rights": "embed_only",
     "notes": "Embed only; some social plugins being discontinued (Feb 2026) — embeds can rot."},
    {"domain": "tiktok.com", "name": "TikTok", "rights": "embed_only",
     "notes": "Embed only."},
]

# ── named sources (handle/account-based, not domain routes) ────
# These are specific ACCOUNTS whose posts carry their own rights
# basis. They are NOT domain routes: route_for_domain("x.com")
# stays embed_only for X in general. Consumers that can work with
# a named account (pbshabd_source.py) look these up via
# named_sources_for_category().

NAMED_SOURCES = [
    {"domain": "pib.gov.in", "handle": "PIBPhotoDivision",
     "name": "PIB Photo Division (adapter: pib_source.py)",
     "rights": "rehost_ok",
     "categories": ["news", "immigration", "nri-world"],
     "notes": "Government of India publicity photos with Photo "
              "IDs, published for media dissemination; credit "
              "'PIB'. Adapter fetches gallery sets + release "
              "photos and writes per-asset rights records; the "
              "pib.gov.in domain route also exists under INDIA_GOV "
              "for page-level og:image discovery."},
    {"domain": "x.com", "handle": "PBSHABD",
     "name": "PB-SHABD (Prasar Bharati news wire) on X",
     "rights": "rehost_ok",
     "categories": ["news", "nri-world", "immigration", "sports",
                    "entertainment"],
     "notes": ("Owner decision 2026-12-22: downloading and using "
               "images/videos posted by @PBSHABD is approved for "
               "The Videshi (rights-store status: "
               "permission_granted; evidence recorded per asset "
               "by pbshabd_source.py). PB-SHABD publishes logo-free "
               "with no credit required for media use; direct "
               "platform registration is closed to us (India-based "
               "publisher documents required), so the social-post "
               "route is the approved channel. This exception is "
               "for @PBSHABD ONLY — every other X account remains "
               "embed_only (see SOCIAL_EMBED_ONLY).")},
]

LAST_RESORT = [
    {"domain": "commons.wikimedia.org", "name": "Wikimedia Commons (general)",
     "rights": "rehost_ok",
     "notes": "Per-file CC/PD licence governs (attribution + licence link; BY-SA sharealike). LAST-RESORT ONLY in the v2 flow (spec §7): never auto-selected; identity must be verified — captions are volunteer-supplied."},
    {"domain": "unsplash.com", "name": "Unsplash",
     "rights": "rehost_ok",
     "notes": "LAST-RESORT ONLY, generic illustration only. Licence excludes recognisable people/trademarks/artworks; never depict a named person or event."},
    {"domain": "images.pexels.com", "name": "Pexels",
     "rights": "rehost_ok",
     "notes": "LAST-RESORT ONLY, generic illustration only; no verified captions/dates/releases."},
]

# Category → ordered route groups (spec §4 routing).
CATEGORY_ROUTES = {
    "news": INDIA_GOV + INTERNATIONAL_GOV,
    "nri-world": INDIA_GOV + INTERNATIONAL_GOV + DIASPORA_COMMUNITY,
    "immigration": IMMIGRATION + INTERNATIONAL_GOV,
    "travel": AVIATION + INTERNATIONAL_GOV,
    "sports": SPORTS,
    "entertainment": ENTERTAINMENT,
    "technology": TECH_BUSINESS,
    "markets-finance": TECH_BUSINESS + INTERNATIONAL_GOV,
    "food": DIASPORA_COMMUNITY,
    "lifestyle-health": DIASPORA_COMMUNITY + TECH_BUSINESS,
}

_ALL_GROUPS = [INDIA_GOV, INTERNATIONAL_GOV, IMMIGRATION, AVIATION,
               SPORTS, ENTERTAINMENT, TECH_BUSINESS,
               DIASPORA_COMMUNITY, SOCIAL_EMBED_ONLY, LAST_RESORT]


def named_sources_for_category(category):
    """Named (account-based) sources routed to a category."""
    return [s for s in NAMED_SOURCES
            if category in (s.get("categories") or [])]


def routes_for_category(category):
    """Ordered route list for a site category (deduplicated by
    domain — or by handle for named sources — first occurrence
    wins). Named sources for the category are appended after the
    domain routes."""
    seen, out = set(), []
    for r in list(CATEGORY_ROUTES.get(category or "", [])) \
            + named_sources_for_category(category or ""):
        key = r.get("handle") or r["domain"]
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def domains_for_category(category):
    return [r["domain"] for r in routes_for_category(category)]


def _host(url_or_domain):
    s = str(url_or_domain or "")
    if "://" in s:
        s = urllib.parse.urlparse(s).netloc
    return s.lower().replace("www.", "").split(":")[0]


def route_for_domain(url_or_domain):
    """Best route matching a URL/domain (exact or subdomain)."""
    host = _host(url_or_domain)
    if not host:
        return None
    for group in _ALL_GROUPS:
        for r in group:
            if host == r["domain"] or host.endswith("." + r["domain"]):
                return r
    return None


def rights_for_domain(url_or_domain):
    r = route_for_domain(url_or_domain)
    return r["rights"] if r else "unknown"


def is_last_resort(url_or_domain):
    host = _host(url_or_domain)
    return any(host == r["domain"] or host.endswith("." + r["domain"])
               for r in LAST_RESORT)


if __name__ == "__main__":
    import json
    import sys
    cat = sys.argv[1] if len(sys.argv) > 1 else "news"
    print(json.dumps(routes_for_category(cat), indent=1))
