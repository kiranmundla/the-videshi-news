#!/usr/bin/env python3
"""
review-articles.py — Automated editorial QA for published articles.

Catches what Kiran catches manually:
  1. Structural checks (no LLM, fast):
     - Duplicate embeds (inline + social_embeds)
     - Generic hero images (Pexels/Unsplash stock)
     - Embed placement (all clustered at bottom)
     - Missing key takeaways
     - Duplicate pull quotes
     - Irrelevant YouTube embeds (title mismatch)
     - Caption grounding (venue claims vs Commons filename)
     - Hero party mismatch (wrong-party person on candidate story)
  2. LLM editorial review (GPT-6-luna, cheap):
     - Diaspora angle strength
     - Headline quality
     - Content gaps / suggestions
     - Missing obvious embed opportunities

Usage:
  python3 -u review-articles.py --hours 12              # review last 12h
  python3 -u review-articles.py --hours 24 --apply      # review + save report
  python3 -u review-articles.py --article-ids ID1,ID2   # specific articles

Env: ~/workspace/.env.supabase, ~/workspace/.env.openai
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlparse

# ── Env ──
def _load_env(path):
    env = {}
    p = os.path.expanduser(path)
    if not os.path.exists(p):
        return env
    with open(p) as f:
        for line in f:
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("\"'")
    return env

_sb = _load_env("~/workspace/.env.supabase")
_oai = _load_env("~/workspace/.env.openai")

SB_URL = _sb.get("SUPABASE_URL", "").rstrip("/").replace("https://", "")
SB_KEY = _sb.get("SUPABASE_SERVICE_ROLE_KEY", "")
OAI_KEY = _oai.get("OPENAI_API_KEY", "")

# ── LLM review dedup (avoid re-reviewing same article) ──
_REVIEWED_STATE_FILE = os.path.expanduser("~/workspace/the-videshi-news/pipeline/.reviewed-articles.json")

def _load_reviewed():
    """Load set of already-LLM-reviewed article IDs."""
    if not os.path.exists(_REVIEWED_STATE_FILE):
        return set()
    try:
        with open(_REVIEWED_STATE_FILE) as f:
            return set(json.load(f))
    except:
        return set()

def _save_reviewed(state):
    """Save reviewed article IDs."""
    with open(_REVIEWED_STATE_FILE, "w") as f:
        json.dump(list(state), f)

def sb_get(endpoint, params=None):
    url = f"https://{SB_URL}/rest/v1/{endpoint}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    r = subprocess.run(
        ["curl", "-s", "-w", "\n%{http_code}", url,
         "-H", f"apikey: {SB_KEY}",
         "-H", f"Authorization: Bearer {SB_KEY}"],
        capture_output=True, text=True, timeout=30
    )
    # Fail loudly on transport errors instead of silently returning [] —
    # an empty result previously masked a curl failure as "0 articles found".
    out = (r.stdout or "").strip()
    body, _, http_code = out.rpartition("\n")
    if r.returncode != 0 or http_code.strip() != "200":
        raise RuntimeError(
            f"sb_get {endpoint} failed: curl rc={r.returncode} "
            f"http={http_code.strip()!r} stderr={(r.stderr or '').strip()[:200]}"
        )
    return json.loads(body) if body.strip() else []


def sb_patch(article_id, updates):
    """PATCH one p2_articles row via curl. Returns True on HTTP 2xx."""
    url = f"https://{SB_URL}/rest/v1/p2_articles?id=eq.{article_id}"
    r = subprocess.run(
        ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
         "-X", "PATCH", url,
         "-H", f"apikey: {SB_KEY}",
         "-H", f"Authorization: Bearer {SB_KEY}",
         "-H", "Content-Type: application/json",
         "-H", "Prefer: return=minimal",
         "-d", json.dumps(updates)],
        capture_output=True, text=True, timeout=30
    )
    return r.returncode == 0 and (r.stdout or "").strip()[:1] == "2"


# ── Removal feedback (2026-12-20, image-pipeline Phase 1) ──────────
# Every image this script nulls/removes for being wrong MUST be
# recorded through image_ledger.record_removal (producer
# "review-articles"), which also writes the file's canonical key
# into the placing entity's registry blocked_files
# (image_ledger._removal_feedback → entity_resolve.add_blocked_file).
# Before this wiring the script had no strip path at all and no
# ledger reference: strips happened only in the reviewer agent job
# via direct Supabase PATCH, and removals were not reliably fed back
# (2,104 placements vs 21 removals in the ledger as of 2026-12-20;
# the Blinken farewell photo was placed/stripped 3× Dec 18–19).

def record_image_removal(article, surface, removed_url, reason):
    """Record one strip in the provenance ledger and verify the
    record landed by reading the ledger back. Returns the ledger
    record, or None on failure (a ledger failure never propagates,
    matching image_ledger's best-effort doctrine — but the caller
    logs the failure so a silent miss is visible in the run output).
    """
    if not removed_url:
        return None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import image_ledger
        entities = article.get("image_entities") or []
        entity = next((e for e in entities
                       if isinstance(e, str) and e.strip()), None)
        rec = image_ledger.record_removal(
            article_id=article.get("id"),
            slug=article.get("slug"),
            surface=surface,
            removed_url=removed_url,
            producer="review-articles",
            reason=reason,
            entity=entity)
        if rec is None:
            print(f"     ⚠️  record_removal returned None for "
                  f"{removed_url[:80]}")
            return None
        # Verify by reading the ledger back.
        back = [r for r in image_ledger.read_ledger(
                    article_id=article.get("id"))
                if r.get("action") == "removed"
                and r.get("file_key") == rec.get("file_key")]
        if not back:
            print(f"     ⚠️  removal NOT found on ledger read-back: "
                  f"{removed_url[:80]}")
            return None
        print(f"     📒 Removal recorded in image ledger "
              f"(file_key: {rec.get('file_key')})")
        return rec
    except Exception as e:
        print(f"     ⚠️  record_removal failed for "
              f"{removed_url[:80]}: {e}")
        return None


def strip_generic_stock_hero(article):
    """Null a generic-stock hero (the check_hero_image defect class:
    Pexels/Unsplash/Pixabay/Shutterstock) and record the removal.
    Uses the intentional-null payload (image_backfill_blocked=true)
    so the backfill cycle cannot re-apply the same photo. Returns
    True when the hero was stripped and the removal recorded."""
    img = article.get("image_url") or article.get("hero_image_url") or ""
    if not img:
        return False
    if not any(s in img.lower() for s in
               ["pexels.com", "unsplash.com", "pixabay.com",
                "shutterstock.com"]):
        return False
    if not sb_patch(article["id"], {
            "image_url": None, "image_caption": "",
            "image_attribution": "", "image_backfill_blocked": True}):
        print(f"     ❌ Hero strip PATCH failed for {article['id']}")
        return False
    rec = record_image_removal(
        article, "hero", img,
        "Generic stock hero image stripped by review-articles "
        "(--strip-generic-heroes)")
    print(f"     🗑  Stripped generic stock hero: {img[:80]}")
    return rec is not None


# ── Structural checks (no LLM) ──

def check_duplicate_embeds(article):
    """Check if embeds exist in both inline tags and social_embeds array.

    Only flag when the inline copy actually renders as an embed: a bare URL on
    its own line (frontend detectSocialUrl) or a <youtube>ID</youtube> tag.
    A URL buried inside <a href> or blockquote text is dead text, not a
    rendered embed, so its social_embeds copy is the only render — no dup.
    (aligned with Fix 3 in enrich-on-publish.py, 2026-10-11)
    """
    issues = []
    body = article.get("body", "") or ""
    embeds = article.get("social_embeds") or []
    if isinstance(embeds, str):
        try:
            embeds = json.loads(embeds)
        except:
            embeds = []
    # <youtube> tags hold a bare ID *or* a full watch URL (frontend
    # extractYouTubeId accepts both) — extract the ID from either form.
    # The bare-ID-only regex missed URL-form tags, so a video present in
    # both places rendered twice undetected (Sacramento ICE/murder
    # article, 2026-10-22).
    body_yt_ids = set()
    for _c in re.findall(r'<youtube>(.*?)</youtube>', body, re.S):
        _c = _c.strip()
        _m = (re.search(r'(?:v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})', _c)
              or re.match(r'^([A-Za-z0-9_-]{11})$', _c))
        if _m:
            body_yt_ids.add(_m.group(1))

    for e in embeds:
        eurl = e.get("url", "") if isinstance(e, dict) else str(e)
        if not eurl:
            continue
        bare_line = bool(re.search(r'(?m)^\s*' + re.escape(eurl) + r'\s*$', body))
        m = re.search(r'(?:v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})', eurl)
        if bare_line or (m and m.group(1) in body_yt_ids):
            issues.append(f"Duplicate embed: {eurl[:60]} appears both inline and in social_embeds")
    return issues


def check_hero_image(article):
    """Flag generic stock images."""
    issues = []
    img = article.get("image_url") or article.get("hero_image_url") or ""
    if not img:
        issues.append("No hero image")
    elif any(s in img.lower() for s in ["pexels.com", "unsplash.com", "pixabay.com", "shutterstock.com"]):
        issues.append(f"Generic stock hero image: {img[:80]}")
    return issues


def check_embed_placement(article):
    """Check if all embeds are clustered at the bottom."""
    issues = []
    body = article.get("body", "") or ""
    
    embed_positions = []
    for pattern in [r'<youtube>', r'<twitter>', r'instagram\.com/p/', r'x\.com/\w+/status/']:
        for m in re.finditer(pattern, body, re.IGNORECASE):
            embed_positions.append(m.start())
    
    if not embed_positions:
        return issues
    
    body_len = len(body)
    if body_len == 0:
        return issues
    
    # If all embeds are in the bottom 30% of the article
    all_bottom = all(pos / body_len > 0.7 for pos in embed_positions)
    if all_bottom and len(embed_positions) >= 1:
        issues.append(f"All {len(embed_positions)} embed(s) placed in the bottom 30% — move higher for engagement")
    
    # Check clustering — are any two embeds within 200 chars of each other?
    sorted_pos = sorted(embed_positions)
    for i in range(len(sorted_pos) - 1):
        if sorted_pos[i+1] - sorted_pos[i] < 200:
            issues.append("Two embeds clustered within 200 chars of each other")
            break
    
    return issues


def check_key_takeaways(article):
    """Check if key takeaways are present."""
    body = article.get("body", "") or ""
    if "key-takeaways" not in body and len(body.split()) > 300:
        return ["Missing key takeaways section (article is 300+ words)"]
    return []


def check_duplicate_pull_quotes(article):
    """Check for duplicate pull quotes."""
    body = article.get("body", "") or ""
    quotes = re.findall(r'<blockquote class="pull-quote"><p>"([^"]+)"', body)
    if len(quotes) != len(set(quotes)):
        return ["Duplicate pull quote found"]
    return []


def check_youtube_relevance(article):
    """Basic check: does YouTube title relate to the headline?"""
    issues = []
    body = article.get("body", "") or ""
    headline = (article.get("headline", "") or "").lower()
    
    yt_urls = re.findall(r'<youtube>(https?://[^<]+)</youtube>', body)
    for yt_url in yt_urls:
        vid_id = re.search(r'[?&]v=([a-zA-Z0-9_-]+)', yt_url)
        if not vid_id:
            continue
        try:
            r = subprocess.run(
                ["curl", "-sA", "TheVideshi/1.0",
                 f"https://www.youtube.com/oembed?url={yt_url}&format=json"],
                capture_output=True, text=True, timeout=10
            )
            data = json.loads(r.stdout)
            yt_title = data.get("title", "").lower()
            # Check overlap — at least 2 significant words should match
            hw = {w for w in headline.split() if len(w) > 3}
            yw = {w for w in yt_title.split() if len(w) > 3}
            overlap = hw & yw
            if len(overlap) < 1 and len(hw) > 2:
                issues.append(f"Possibly irrelevant YouTube: \"{data.get('title', '?')[:60]}\" vs headline")
        except:
            pass
    return issues


# ── LLM review ──

def _venue_grounding_issues(caption, img, label):
    """Flag one caption/image pair where the caption names a venue that the
    image's own Wikimedia filename does not fully support.

    Full-support (subset) test, not any-overlap: "Salt Lake Stadium" captioned
    on a file named "Salt_Lake_City, Utah" shares 'salt'/'lake' yet is a
    different place entirely (University of Utah stadium tower, caught live
    2026-10-13) — partial overlap is exactly how wrong-venue photos pass.
    """
    issues = []
    if not img or not caption:
        return issues
    if "wikimedia.org" not in img.lower():
        return issues
    m = re.search(r'/([^/?#]+\.(?:jpe?g|png|webp|gif))', img, re.I)
    if not m:
        return issues
    fname = unquote(m.group(1)).lower()
    fname_words = set(re.findall(r'[a-z]{4,}', fname))
    first = re.split(r'(?<=[.!?])\s+', caption.strip())[0]
    venue_kinds = (r'Stadium|Arena|Ground|School|Temple|Station|Airport|Bridge|'
                   r'Museum|Park|Hall|College|University|Fort|Palace|Gardens?')
    for vm in re.finditer(
            r'\b([A-Z][\w&.\'-]*(?:\s+[A-Z][\w&.\'-]*)*)\s+(' + venue_kinds + r')\b',
            first):
        venue_words = set(re.findall(r'[a-z]{4,}', vm.group(0).lower()))
        if venue_words and not venue_words.issubset(fname_words):
            issues.append(
                f"{label} names venue '{vm.group(0)}' not supported by the "
                f"image file name ({m.group(1)[:60]}…) — verify the venue "
                f"or reword")
    return issues


def check_caption_grounding(article):
    """Flag captions (hero AND inline body figures) that assert venue facts
    not supported by the image's own source metadata (Wikimedia Commons
    filename).

    Catches invented venue claims — e.g. a c.1940s photo whose Commons title
    says "Hyderabad Public School" being captioned as "Wankhede Stadium",
    and a Salt Lake City, Utah photo captioned as Kolkata's Salt Lake
    Stadium (2026-10-13: the inline-figure case was invisible to the old
    hero-only check, and the article query never selected image_caption,
    so the hero check never ran either).
    The caption bar is: describe what the image ACTUALLY shows, per its source.
    """
    issues = []
    issues.extend(_venue_grounding_issues(
        article.get("image_caption") or "", article.get("image_url") or "",
        "Caption"))
    body = article.get("body") or ""
    for fig in re.findall(r'<figure[^>]*>(.*?)</figure>', body, re.S | re.I):
        src_m = re.search(r'<img[^>]+src="([^"]+)"', fig, re.I)
        cap_m = re.search(r'<figcaption[^>]*>(.*?)</figcaption>', fig, re.S | re.I)
        if not src_m:
            continue
        caption = ""
        if cap_m:
            caption = re.sub(r'<[^>]+>', '', cap_m.group(1)).strip()
        if not caption:
            alt_m = re.search(r'<img[^>]+alt="([^"]*)"', fig, re.I)
            caption = alt_m.group(1).strip() if alt_m else ""
        issues.extend(_venue_grounding_issues(caption, src_m.group(1),
                                              "Inline caption"))
    return issues


def check_hero_party_mismatch(article):
    """Flag when the headline is about one party's candidates on the ballot and
    the hero caption identifies the pictured person with the opposing party
    (e.g. a Democrat pictured on a "Republicans on the ballot" story).

    Narrow on purpose: only fires for candidate/ballot/election headlines, so
    reaction stories ("GOP reacts to Democratic proposal") don't false-positive.
    """
    issues = []
    headline = (article.get("headline") or "").lower()
    caption = (article.get("image_caption") or "").lower()
    if not headline or not caption:
        return issues
    if not re.search(r'\b(ballot|candidates?|nominees?|elections?|running for|contesting)\b', headline):
        return issues
    headline_party = None
    if re.search(r'\brepublicans?\b|\bgop\b', headline):
        headline_party = "republican"
    elif re.search(r'\bdemocrats?\b', headline):
        headline_party = "democrat"
    if not headline_party:
        return issues
    other = "democrat" if headline_party == "republican" else "republican"
    if re.search(r'\b' + other + r's?\b', caption):
        issues.append(
            f"Headline is about {headline_party} candidates but the hero caption "
            f"identifies a {other} — verify the pictured person belongs to the "
            f"story's subject")
    return issues


def is_trailer_brief(article):
    """Trailer/teaser briefs (from trailer-watch.py) are ~75-word format pieces,
    not full articles — they get their own rubric, not the long-form one."""
    tags = [str(t).lower() for t in (article.get("tags") or [])]
    headline = (article.get("headline") or "").lower()
    return "trailers" in tags or bool(re.search(r"(teaser|trailer)\s+out\b", headline))


TRAILER_BRIEF_RUBRIC = """You are an editorial QA reviewer for The Videshi, an Indian diaspora news site.
This is a TRAILER BRIEF — a deliberately short (~75-word) format announcing a trailer/teaser drop. Do NOT penalize brevity, thin takeaways, or lack of long-form structure. Score it on whether it does its one job well.

Score 8-10 when ALL of these hold:
1. Film/show name is correct and the kind (teaser vs trailer) matches the video.
2. Drop date and source channel are stated.
3. A <youtube> embed is present for the trailer.
4. Headline follows the "Film Teaser/Trailer Out" format.
5. No fluff, no factual errors, no forced angles.

Deduct only for real problems: wrong film name, wrong video embedded, missing embed, factual errors, or clickbait headline."""


def _llm_json(prompt, model="gpt-6-luna"):
    """One OpenAI chat-completions JSON call. Returns parsed dict or None.
    Migrated 2026-12-19 from gpt-4o-mini (retires 2027-01-14). Luna is a
    reasoning model: no temperature, max_completion_tokens covers reasoning
    + output (3x the old cap), effort pinned low."""
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_completion_tokens": 1500,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"}
    })
    try:
        r = subprocess.run(
            ["curl", "-s", "https://api.openai.com/v1/chat/completions",
             "-H", f"Authorization: Bearer {OAI_KEY}",
             "-H", "Content-Type: application/json",
             "-d", payload],
            capture_output=True, text=True, timeout=60
        )
        data = json.loads(r.stdout)
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)
    except Exception as e:
        print(f"     LLM error: {e}")
        return None


def _breaking_rubric_violation(review):
    """True when a breaking-news review still pushes diaspora/NRI angles,
    i.e. the model ignored the breaking-note rubric (Seemapuri/Kramatorsk pattern)."""
    texts = (review.get("suggestions") or []) + (review.get("embed_opportunities") or [])
    return any(re.search(r"diaspora|\bnri\b", str(t), re.I) for t in texts if t)


def llm_review(article, model="gpt-6-luna"):
    """GPT-6-luna editorial review — costs ~$0.001 per article."""
    if not OAI_KEY:
        return None
    
    headline = article.get("headline", "")
    category = article.get("category", "")
    article_type = (article.get("article_type") or "").lower()
    body = article.get("body", "") or ""
    # Strip HTML from the FULL body first, then take a cost excerpt cut at
    # a sentence boundary. The old order (raw HTML truncated to 3000 chars,
    # then only 2000 chars of text sent, mislabeled "first 3000 chars") cut
    # the text mid-sentence — on the 2026-12-20 Ro Khanna article the cut
    # landed exactly after "The Wall Street" and the reviewer LLM flagged
    # its own truncated input as an article truncation defect (scored 4/10
    # for a "critical structural defect" that did not exist). The excerpt
    # is now labeled with its true extent and the prompts forbid flagging
    # truncation based on where the excerpt ends.
    # The related-coverage block is post-insert boilerplate, not article
    # content — drop it before review so it neither inflates the excerpt
    # budget nor gets reviewed as body text. It is always appended last.
    body = body.split('<div class="related-coverage"')[0]
    _full_text = re.sub(r'<[^>]+>', ' ', body)
    _full_text = re.sub(r'\s+', ' ', _full_text).strip()
    if len(_full_text) > 6000:
        _cut = _full_text.rfind('. ', 0, 6000)
        _excerpt = _full_text[:_cut + 1] if _cut > 1000 else _full_text[:6000]
        body_text = (
            _excerpt
            + f"\n[EXCERPT ONLY: first {len(_excerpt)} of {len(_full_text)} "
              "characters shown for review. The article continues beyond "
              "this excerpt — do NOT flag truncation, a missing ending, or "
              "missing content based on where the excerpt stops.]"
        )
    else:
        body_text = _full_text
    
    has_yt = bool(re.search(r'<youtube>', body))
    has_tw = bool(re.search(r'x\.com/\w+/status/|twitter\.com/\w+/status/', body))
    has_ig = bool(re.search(r'instagram\.com/p/', body))
    embeds_summary = f"YouTube: {'yes' if has_yt else 'no'}, Tweet: {'yes' if has_tw else 'no'}, Instagram: {'yes' if has_ig else 'no'}"
    
    if is_trailer_brief(article):
        prompt = f"""{TRAILER_BRIEF_RUBRIC}

Article:
Headline: {headline}
Category: {category}
Current embeds: {embeds_summary}
Body: {body_text}

Respond as JSON: {{"quality_score": 1-10, "suggestions": ["specific suggestion 1", ...], "embed_opportunities": ["specific embed idea if any"]}}"""
    else:
        breaking_note = ""
        if article_type == "breaking":
            breaking_note = (
                "\nIMPORTANT: This is a BREAKING news article. Score it on reporting "
                "quality — accuracy, attribution, completeness, clarity, timeliness. "
                "Do NOT penalize it for lacking diaspora/NRI angles, investment angles, "
                "or lifestyle takeaways; those belong in features and analysis, not "
                "breaking news. Never suggest adding NRI property/investment angles "
                "to tragedy or disaster coverage. Self-check before responding: "
                "if any of your suggestions or embed ideas mention diaspora or "
                "NRI angles, DELETE them — they are forbidden for breaking news.\n"
            )
        diaspora_focus = (
            "1. Reporting quality only: accuracy, attribution, completeness, clarity. "
            "Skip the diaspora-angle check for breaking news.\n"
            if article_type == "breaking" else
            "1. Is the diaspora/NRI angle strong enough? (This is the site's USP)\n"
        )
        prompt = f"""You are an editorial QA reviewer for The Videshi, an Indian diaspora news site for NRIs.
Review this article critically and give 2-4 specific, actionable suggestions to improve it.
{breaking_note}
Focus on:
{diaspora_focus}\
2. Does at least one key takeaway answer "what does this mean for ME?" with concrete specifics — dollar/rupee amounts, dates, deadlines, eligibility, action steps? (Generic "fees are increasing" without numbers is a miss for immigration, markets-finance, nri-world, travel, and lifestyle-health stories.)
3. Would a specific social embed make this better? (e.g. "embed the official USCIS tweet about this policy")
4. Is the headline compelling and specific?
5. Any factual gaps or missing context that a reader would want?
6. Is the content structure good? (progression, depth)

Do NOT suggest generic improvements like "add more sources" or "make it more engaging."
Only suggest things that would concretely improve THIS specific article.

If the article is good, say so — don't force suggestions.

Article:
Headline: {headline}
Category: {category}
Current embeds: {embeds_summary}
Body: {body_text}

Respond as JSON: {{"quality_score": 1-10, "suggestions": ["specific suggestion 1", ...], "embed_opportunities": ["specific embed idea if any"]}}"""

    review = _llm_json(prompt, model)

    # Breaking-news rubric enforcement: retry once if the model ignored the
    # breaking note and still demanded diaspora/NRI angles. Flag it if the
    # retry also violates, so a low score is never a silent rubric miss.
    if review and article_type == "breaking" and _breaking_rubric_violation(review):
        retry_prompt = (
            "Your previous review of this BREAKING news article violated the rubric "
            "by suggesting diaspora/NRI angles. Re-score it on REPORTING QUALITY "
            "ONLY: accuracy, attribution, completeness, clarity, timeliness. "
            "Provide only suggestions that improve reporting quality. "
            "Never suggest diaspora or NRI angles for breaking news; never suggest "
            "NRI property/investment angles on tragedy or disaster coverage. "
            "A well-attributed breaking wire with no diaspora angle is a 7-9, not a 4.\n\n"
            f"Article:\nHeadline: {headline}\nCategory: {category}\n"
            f"Current embeds: {embeds_summary}\nBody: {body_text}\n\n"
            'Respond as JSON: {"quality_score": 1-10, "suggestions": ["..."], '
            '"embed_opportunities": ["..."]}'
        )
        retry = _llm_json(retry_prompt, model)
        if retry:
            review = retry
            if _breaking_rubric_violation(review):
                review["rubric_violation"] = True
                print(f"     ⚠️  Breaking-rubric violation persists after retry (model ignored rubric twice)")

    return review


# ── Main ──

# ─── Source provenance (2026-11-15) ─────────────────────────────────
# Announcement-driven stories must trace to the announcer or a wire
# carrying the announcement — not only to secondary write-ups. The
# Air India case: the restoration article's three sources were a
# trade blog and ANI / Hindustan Times stories republished on
# unrelated aggregator domains (apnamatvchannel.com,
# prudigitalmedia.com); the airline's own announcement was never
# cited. Domain-based on purpose: a wire's NAME on an aggregator
# domain is not the wire.

_WIRE_DOMAINS = {
    "ptinews.com", "aninews.in", "ani.in", "reuters.com",
    "apnews.com", "bloomberg.com", "afp.com", "ians.in",
}
_PRIMARY_DOMAINS = {
    "hindustantimes.com", "timesofindia.indiatimes.com",
    "indiatimes.com", "thehindu.com", "indianexpress.com",
    "ndtv.com", "indiatoday.in", "livemint.com",
    "economictimes.indiatimes.com", "business-standard.com",
    "theprint.in", "deccanherald.com", "tribuneindia.com",
    "espncricinfo.com", "cricbuzz.com", "bbc.com", "bbc.co.uk",
    "nytimes.com", "washingtonpost.com", "wsj.com",
    "theguardian.com", "cnn.com", "aljazeera.com",
}
_ANNOUNCEMENT_RE = re.compile(
    r"\b(announc\w+|unveil\w+|press release|in a statement|"
    r"statement (?:on|said)|said on (?:sunday|monday|tuesday|"
    r"wednesday|thursday|friday|saturday))\b", re.I)


def _source_domain(url):
    try:
        host = urlparse(url or "").netloc.lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _domain_matches(domain, known):
    return any(domain == d or domain.endswith("." + d) for d in known)


def check_source_provenance(article):
    """Flag announcement-driven articles whose sources are ALL
    secondary/aggregator domains — no originator, wire, government,
    or primary-outlet source."""
    issues = []
    text = " ".join([article.get("headline") or "",
                     re.sub(r"<[^>]+>", " ", article.get("body") or "")])
    if not _ANNOUNCEMENT_RE.search(text):
        return issues
    sources = article.get("sources") or []
    domains = [_source_domain(s.get("url") or s.get("link") or "")
               for s in sources if isinstance(s, dict)]
    domains = [d for d in domains if d]
    if not domains:
        return issues
    for d in domains:
        if (_domain_matches(d, _WIRE_DOMAINS)
                or _domain_matches(d, _PRIMARY_DOMAINS)
                or d.endswith(".gov") or d.endswith(".gov.in")
                or d.endswith(".nic.in")):
            return issues
    issues.append(
        "Announcement story with no originator/wire/primary source — "
        f"all {len(domains)} source(s) are secondary domains "
        f"({', '.join(sorted(set(domains)))}); cite the announcer's "
        "own release/statement or a wire carrying it (PTI/ANI/Reuters) "
        "on its own domain")
    return issues


def _content_words(sentence):
    return {w for w in re.findall(r"[a-z]+", (sentence or "").lower())
            if len(w) >= 4}


def check_caption_lede_append(article):
    """Flag captions that append the article's lede (or a takeaway
    sentence) to a photo description — the caption then attributes
    the current event to whatever the photo actually shows. Caught
    externally by GPT's enrichment review (2026-11-15): the
    Microsoft 365 phishing article captioned a campus aerial and a
    2004 Xbox conference photo with the phishing lede verbatim; the
    JLR earnings article did the same onto a 2014 press-conference
    photo. A caption's job is to describe the image; a context
    sentence must be about the depicted subject, never a copy of
    the lede."""
    issues = []
    body = article.get("body") or ""
    takeaways_text = " ".join(re.findall(
        r'<div class="key-takeaways">(.*?)</div>', body, re.S | re.I))
    prose = re.sub(r'<div class="key-takeaways">.*?</div>', " ", body,
                   flags=re.S | re.I)
    prose = re.sub(r"<[^>]+>", " ", prose)
    prose = re.sub(r"\s+", " ", prose).strip()
    ref_sentences = [s.strip() for s in
                     re.split(r"(?<=[.!?])\s+", prose) if s.strip()]
    refs = []
    if ref_sentences:
        refs.append(ref_sentences[0])  # the lede
    tk = re.sub(r"<[^>]+>", " ", takeaways_text)
    refs.extend(s.strip() for s in
                re.split(r"(?<=[.!?])\s+", tk) if s.strip())
    ref_words = [_content_words(s) for s in refs]
    ref_words = [w for w in ref_words if len(w) >= 6]
    if not ref_words:
        return issues

    captions = []
    if article.get("image_caption"):
        captions.append(("Caption", article["image_caption"]))
    for fig in re.findall(r"<figure[^>]*>(.*?)</figure>", body,
                          re.S | re.I):
        cap_m = re.search(r"<figcaption[^>]*>(.*?)</figcaption>",
                          fig, re.S | re.I)
        caption = ""
        if cap_m:
            caption = re.sub(r"<[^>]+>", "", cap_m.group(1)).strip()
        if not caption:
            alt_m = re.search(r'<img[^>]+alt="([^"]*)"', fig, re.I)
            caption = alt_m.group(1).strip() if alt_m else ""
        if caption:
            captions.append(("Inline caption", caption))

    for label, caption in captions:
        sentences = [s.strip() for s in
                     re.split(r"(?<=[.!?])\s+", caption) if s.strip()]
        for s in sentences[1:]:
            sw = _content_words(s)
            if len(sw) < 6:
                continue
            if any(len(sw & rw) / len(sw) >= 0.75 for rw in ref_words):
                issues.append(
                    f"{label} appends the article's lede/takeaway "
                    f"sentence to the photo description: "
                    f"'{s[:80]}…' — captions describe the image; "
                    "drop the appended claim or re-source the photo")
                break
    return issues


def review_article(article, run_llm=True):
    """Run all checks on one article. Returns dict of issues and suggestions."""
    result = {
        "id": article["id"],
        "headline": article.get("headline", "")[:80],
        "slug": article.get("slug", ""),
        "category": article.get("category", ""),
        "structural_issues": [],
        "llm_review": None,
    }
    
    # Structural checks
    result["structural_issues"].extend(check_duplicate_embeds(article))
    result["structural_issues"].extend(check_hero_image(article))
    result["structural_issues"].extend(check_embed_placement(article))
    result["structural_issues"].extend(check_key_takeaways(article))
    result["structural_issues"].extend(check_duplicate_pull_quotes(article))
    result["structural_issues"].extend(check_youtube_relevance(article))
    result["structural_issues"].extend(check_caption_grounding(article))
    result["structural_issues"].extend(check_hero_party_mismatch(article))
    result["structural_issues"].extend(check_source_provenance(article))
    result["structural_issues"].extend(check_caption_lede_append(article))

    # LLM review
    if run_llm:
        result["llm_review"] = llm_review(article)
    
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, default=12, help="Review articles from last N hours")
    parser.add_argument("--max", type=int, default=10, help="Max articles to review")
    parser.add_argument("--article-ids", type=str, help="Comma-separated article IDs")
    parser.add_argument("--no-llm", action="store_true", help="Skip LLM review (structural only)")
    parser.add_argument("--apply", action="store_true", help="Save report to file")
    parser.add_argument("--strip-generic-heroes", action="store_true",
                        help="Also null generic-stock heroes (Pexels/Unsplash/"
                             "Pixabay/Shutterstock) with image_backfill_blocked=true "
                             "and record each removal via image_ledger.record_removal")
    args = parser.parse_args()
    
    print(f"═══ Article Quality Review ═══")
    print(f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    
    # Fetch articles
    if args.article_ids:
        ids = [i.strip() for i in args.article_ids.split(",")]
        articles = []
        for aid in ids:
            a = sb_get("p2_articles", {
                "id": f"eq.{aid}",
                "select": "id,headline,slug,category,article_type,body,social_embeds,image_url,image_caption,image_entities,published_at"
            })
            articles.extend(a)
    else:
        cutoff = quote((datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat(), safe='')
        articles = sb_get("p2_articles", {
            "status": "eq.published",
            "published_at": f"gte.{cutoff}",
            "select": "id,headline,slug,category,article_type,body,social_embeds,image_url,image_caption,image_entities,published_at",
            "order": "published_at.desc",
            "limit": str(args.max)
        })
    
    print(f"Found {len(articles)} articles to review\n")
    
    # Load reviewed state to skip redundant LLM calls
    reviewed_state = _load_reviewed()
    
    results = []
    llm_skipped = 0
    for article in articles:
        headline = article.get("headline", "")[:75]
        aid = article.get("id", "")
        
        # Decide whether to run LLM: skip if already reviewed (unless --article-ids forces it)
        skip_llm = args.no_llm
        if not skip_llm and not args.article_ids and aid in reviewed_state:
            skip_llm = True
            llm_skipped += 1
        
        print(f"  📰 {headline}" + (" (LLM cached)" if skip_llm and not args.no_llm else ""))
        
        result = review_article(article, run_llm=not skip_llm)
        results.append(result)

        # Removal-feedback wiring (2026-12-20): when this script
        # itself strips an image, the strip is recorded through
        # image_ledger.record_removal (see record_image_removal).
        if args.strip_generic_heroes:
            if strip_generic_stock_hero(article):
                result["structural_issues"].append(
                    "Generic stock hero stripped and removal recorded "
                    "in image ledger")
        
        # Mark as reviewed if LLM ran successfully
        if not skip_llm and result.get("llm_review"):
            reviewed_state.add(aid)
        
        # Print structural issues
        if result["structural_issues"]:
            for issue in result["structural_issues"]:
                print(f"     ⚠️  {issue}")
        
        # Print LLM review
        llm = result.get("llm_review")
        if llm:
            score = llm.get("quality_score", "?")
            print(f"     Score: {score}/10")
            for s in llm.get("suggestions", []):
                print(f"     💡 {s}")
            for e in llm.get("embed_opportunities", []):
                if e:
                    print(f"     🔗 {e}")
        
        print()
    
    # Summary
    total_issues = sum(len(r["structural_issues"]) for r in results)
    avg_score = 0
    scored = [r for r in results if r.get("llm_review") and r["llm_review"].get("quality_score")]
    if scored:
        avg_score = sum(r["llm_review"]["quality_score"] for r in scored) / len(scored)
    
    print(f"═══ Summary ═══")
    print(f"Articles reviewed: {len(results)}")
    if llm_skipped:
        print(f"LLM reviews skipped (already reviewed): {llm_skipped}")
    print(f"Structural issues found: {total_issues}")
    if scored:
        print(f"Average quality score: {avg_score:.1f}/10")
    
    # Articles needing attention (score < 7 or structural issues)
    attention = [r for r in results if 
                 (r.get("llm_review") and r["llm_review"].get("quality_score", 10) < 7) or
                 len(r["structural_issues"]) > 0]
    if attention:
        print(f"Articles needing attention: {len(attention)}")
        for r in attention:
            print(f"  • {r['headline']}")
    
    # Save report
    if args.apply:
        report_dir = os.path.expanduser("~/workspace/the-videshi-news/pipeline/reports")
        os.makedirs(report_dir, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        report_path = os.path.join(report_dir, f"review-{ts}.json")
        with open(report_path, "w") as f:
            json.dump(results, f, indent=2, default=str)
        print(f"\nReport saved: {report_path}")

    # Flag-quarantine refresh (Phase 2 hardening, 2026-12-22): rebuild
    # .state/flagged-articles.json from all review reports so the
    # newsletter / WhatsApp digest / social staging paths exclude
    # articles whose most recent score is < 5. Best-effort — a
    # quarantine failure must never fail the review run; consumers
    # also refresh lazily when a newer report exists.
    try:
        import flag_quarantine
        fq_state = flag_quarantine.refresh()
        print(f"Flag quarantine: {len(fq_state)} article(s) flagged "
              f"(score < 5)")
    except Exception as e:
        print(f"Flag quarantine refresh skipped: {e}")

    # Persist reviewed state
    _save_reviewed(reviewed_state)
    
    return results


if __name__ == "__main__":
    main()
