#!/usr/bin/env python3
"""Guarantee that a published article's BODY carries in-body source links.

Defect (content audit, 2026-12-15): multiple published articles have ZERO
external links in their body HTML — their >=2 legitimate sources exist only
in the metadata `sources` field, so a reader of the article body never
encounters a single outbound source link. 4 of 12 spot-checked articles
were affected (SpiceJet cash-crunch, Kochi Amrita, Modi/G20, Trump/G20),
i.e. systemic, not anecdotal.

Fix, applied at the insert choke point (v3-insert-article.py, alongside
the >=2-source gate) and by backfill-body-source-links.py for the
already-published corpus:

  ensure_body_source_links(body, sources)
    - If the body already has >=1 external link, it is returned untouched.
    - Otherwise each of the article's OWN metadata sources (never
      invented) is linked in the body:
        1. Natural anchor: the outlet's name is wrapped in a link where
           it already appears in the prose — attribution phrases
           ("according to Reuters", "Reuters reported") are preferred.
        2. Any source with no natural anchor goes into a compact final
           line, inserted before the related-coverage block when one is
           present:
             <p><em>Sources: <a href="...">Name</a> · <a ...>Name</a></em></p>
    - No article text is added, removed, or reworded beyond the link
      markup itself (plus the Sources footer line when it is needed).
"""
import html
import re
from urllib.parse import urlparse

_A_HREF_RE = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["']""", re.I)
_TAG_SPLIT_RE = re.compile(r"(<[^>]+>)")

# Text inside these elements is never anchor-eligible.
_SKIP_TAGS = ("a", "script", "style", "h1", "h2", "h3", "h4", "h5", "h6",
              "button")

# Names shorter than this are too ambiguous to anchor in prose (X, ANI,
# PTI, AP...) — those sources go to the footer line instead.
_MIN_ANCHOR_LEN = 4

_ATTRIB_BEFORE_RE = re.compile(
    r"(according to|reported by|reports by|via|per|from|source:|sources:)"
    r"\s*$", re.I)
_ATTRIB_AFTER_RE = re.compile(
    r"\s+(reported|reports|said|says|told|writes|wrote|noted|confirmed|"
    r"announced)\b", re.I)


def _is_external(url):
    """True for http(s) links to a non-thevideshi domain."""
    try:
        p = urlparse((url or "").strip())
    except Exception:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.netloc or "").lower().split(":")[0]
    if not host:
        return False
    return not (host == "thevideshi.com" or host.endswith(".thevideshi.com"))


def external_link_urls(body):
    """All external (non-thevideshi) <a href> targets in the body."""
    if not body:
        return []
    return [u for u in _A_HREF_RE.findall(body) if _is_external(u)]


def count_external_links(body):
    return len(external_link_urls(body))


def _match_name(name):
    """Name as it would appear in prose: trailing parenthetical dropped
    ('Mint (ApoB analysis)' -> 'Mint')."""
    n = re.sub(r"\s*\([^)]*\)\s*$", "", (name or "").strip())
    return n.strip()


def _anchor_tag(url):
    return ('<a href="%s" target="_blank" rel="noopener">'
            % html.escape(url, quote=True))


def _eligibility(tokens):
    """Per-token flag: True for text tokens not nested inside a skip
    element (existing <a>, headings, script/style, button)."""
    flags = []
    depth = 0
    for tok in tokens:
        if tok.startswith("<"):
            flags.append(False)
            low = tok.lower()
            m = re.match(r"<\s*(/?)\s*([a-z0-9]+)", low)
            if m:
                closing, tag = m.group(1), m.group(2)
                if tag in _SKIP_TAGS:
                    if closing:
                        depth = max(0, depth - 1)
                    elif not low.rstrip().endswith("/>"):
                        depth += 1
            continue
        flags.append(depth == 0)
    return flags


def _anchor_first(body, name, url):
    """Wrap the best prose occurrence of `name` in a link to `url`.

    Attribution contexts score higher; earliest occurrence breaks ties.
    Returns the new body, or None if the name never appears in eligible
    text."""
    tokens = _TAG_SPLIT_RE.split(body)
    flags = _eligibility(tokens)
    pattern = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I)
    best = None  # (score, token_idx, start, end)
    prev_text = ""
    for i, tok in enumerate(tokens):
        if tok.startswith("<"):
            continue
        if flags[i]:
            for m in pattern.finditer(tok):
                score = 0
                before = (prev_text[-24:] + tok[:m.start()])[-48:]
                if _ATTRIB_BEFORE_RE.search(before):
                    score += 3
                if _ATTRIB_AFTER_RE.match(tok[m.end():m.end() + 32]):
                    score += 3
                if best is None or score > best[0]:
                    best = (score, i, m.start(), m.end())
        prev_text = tok
    if best is None:
        return None
    _, i, s, e = best
    tok = tokens[i]
    tokens[i] = tok[:s] + _anchor_tag(url) + tok[s:e] + "</a>" + tok[e:]
    return "".join(tokens)


def _insert_footer(body, footer_html):
    """Append the Sources line at the end of the article proper — before
    a trailing related-coverage block when one is present."""
    marker = '<div class="related-coverage">'
    idx = body.rfind(marker)
    if idx > 0:
        return body[:idx] + footer_html + "\n" + body[idx:]
    sep = "" if body.endswith("\n") else "\n"
    return body + sep + footer_html


def ensure_body_source_links(body, sources):
    """Return (new_body, changed, report).

    `sources` is the article's own source list ({name, url} dicts, e.g.
    source_gate.valid_sources output or the normalized metadata list).
    Only those real sources are ever linked — nothing is invented.
    """
    body = body or ""
    report = {"existing_external_links": count_external_links(body),
              "anchored": [], "footer": []}
    if report["existing_external_links"] > 0:
        return body, False, report

    # Dedupe by URL, preserve order; require a usable name + http(s) URL.
    seen_urls, usable = set(), []
    for s in sources or []:
        if not isinstance(s, dict):
            continue
        url = (s.get("url") or "").strip()
        name = (s.get("name") or "").strip()
        if not url or not name or name.startswith("http"):
            # A raw URL is never used as link text (callers normalize
            # names first — see v3-insert-article.normalize_sources).
            continue
        if not url.lower().startswith(("http://", "https://")):
            continue
        key = url.rstrip("/").lower()
        if key in seen_urls:
            continue
        seen_urls.add(key)
        usable.append({"name": name, "url": url})
    report["sources_considered"] = len(usable)
    if not usable:
        return body, False, report

    out = body
    used_names = set()
    footer_sources = []
    for s in usable:
        mname = _match_name(s["name"])
        anchored = None
        if len(mname) >= _MIN_ANCHOR_LEN and mname.lower() not in used_names:
            anchored = _anchor_first(out, mname, s["url"])
        if anchored is not None:
            out = anchored
            used_names.add(mname.lower())
            report["anchored"].append(s["name"])
        else:
            footer_sources.append(s)

    if footer_sources:
        links = " · ".join(
            _anchor_tag(s["url"]) + html.escape(s["name"]) + "</a>"
            for s in footer_sources)
        out = _insert_footer(out, "<p><em>Sources: " + links + "</em></p>")
        report["footer"] = [s["name"] for s in footer_sources]

    return out, out != body, report
