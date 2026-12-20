#!/usr/bin/env python3
"""unsplash_source.py — Unsplash adapter for the image pipeline
(Phase 1). Serves file_context / generic imagery ONLY.

HARD GATING: Unsplash stock can never depict a specific event or
a named person, so fetch_unsplash_image() refuses (returns
(None, reason)) when the event record involves a named person or
a specific event (actors present, identifiers present, or a known
event date). Callers must pass a generic-topic query.

API: official https://api.unsplash.com/search/photos via curl
subprocess (urllib/requests fail through this box's proxy).
Credentials: UNSPLASH_ACCESS_KEY from ~/workspace/.env.unsplash,
loaded the way other pipeline modules load env files.
Attribution per Unsplash API guidelines: photographer name,
photographer profile URL and the photo page URL travel with the
candidate.
"""

import json
import os
import re
import subprocess
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "TheVideshi/1.0 (thevideshi.com)"


def _load_env(path):
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(),
                                      v.strip().strip('"').strip("'"))


_load_env("~/workspace/.env.unsplash")
UNSPLASH_ACCESS_KEY = os.environ.get("UNSPLASH_ACCESS_KEY", "")


def fetch_unsplash_image(query, event_record=None):
    """Search Unsplash for a generic/context photo.

    Returns (candidate, None) on success — candidate in the same
    shape _collect_hero_candidates produces ({img_url, attribution,
    source_name, upload_date, ...}) plus Unsplash attribution
    fields — or (None, reason) when refused or nothing is found.
    """
    # ── HARD GATING ──
    er = event_record or {}
    actors = [a for a in (er.get("actors") or []) if a.get("name")]
    if actors:
        return None, ("refused: event involves named person(s) "
                      + ", ".join(a["name"] for a in actors)
                      + " — Unsplash serves generic context only")
    if er.get("identifiers"):
        return None, ("refused: event has specific identifiers "
                      f"{er.get('identifiers')} — generic context only")
    if er.get("event_date_start"):
        return None, ("refused: event has a specific date "
                      f"{er.get('event_date_start')} — generic "
                      "context only")
    if not query or not str(query).strip():
        return None, "refused: empty query"
    # The query itself must be generic: reject any actor/alias name
    # appearing in it (defense in depth if a caller built the query
    # from a headline about a person).
    q_low = str(query).lower()
    for a in actors:
        if a["name"].lower() in q_low:
            return None, f"refused: query names a person ({a['name']})"

    if not UNSPLASH_ACCESS_KEY:
        return None, "no UNSPLASH_ACCESS_KEY configured"

    url = ("https://api.unsplash.com/search/photos?"
           + urllib.parse.urlencode({
               "query": query, "per_page": 5,
               "orientation": "landscape",
               "content_filter": "high"}))
    try:
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "10", "-A", UA, url,
             "-H", f"Authorization: Client-ID {UNSPLASH_ACCESS_KEY}"],
            capture_output=True, text=True, timeout=15)
        data = json.loads(r.stdout)
    except Exception as e:
        return None, f"unsplash request failed: {type(e).__name__}"
    results = data.get("results") or []
    if not results:
        return None, f"no unsplash results for query {query!r}"
    p = results[0]
    urls = p.get("urls") or {}
    img_url = urls.get("regular") or urls.get("full") or urls.get("raw")
    if not img_url:
        return None, "unsplash result had no usable URL"
    user = p.get("user") or {}
    candidate = {
        "img_url": img_url,
        "attribution": f"Unsplash / {user.get('name', 'Unknown')}",
        "source_name": "unsplash",
        "upload_date": p.get("created_at"),
        "title": p.get("alt_description") or p.get("description") or "",
        "alt": p.get("alt_description") or "",
        "description": p.get("description") or "",
        "width": p.get("width"),
        "height": p.get("height"),
        # Unsplash API-guideline attribution fields
        "photographer_name": user.get("name"),
        "photographer_url": (user.get("links") or {}).get("html"),
        "photo_page_url": (p.get("links") or {}).get("html"),
        "license": "Unsplash License",
        "is_generic": True,
    }
    return candidate, None
