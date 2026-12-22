#!/usr/bin/env python3
"""
The Videshi Daily Briefing
Sends a short daily news digest to all newsletter subscribers via Resend.
Skips Sundays — the weekly edition covers that day.

Structure (revised 2026-10-08):
  1. TOP STORY — one story with hero image + a fresh "why it matters" take
  2. QUICK HITS — 4-5 more stories, one line each, ranked by importance
  3. DEADLINE ALERT — deadlines from src/data/deadlines.ts due in the next
     14 days (omitted when none)

Usage:
  python3 send-newsletter-daily.py              # Send to all subscribers
  python3 send-newsletter-daily.py --test       # Send only to editor@thevideshi.com
  python3 send-newsletter-daily.py --dry-run    # Build HTML and save locally, don't send
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flag_quarantine  # noqa: E402  (flagged-article exclusion)

# ── Config ──────────────────────────────────────────────────────────────────

SUPABASE_URL = "https://lboecaekpynbpyijrbfz.supabase.co"
FROM_ADDRESS = "The Videshi <noreply@thevideshi.com>"
SITE_URL = "https://thevideshi.com"
UNSUB_SECRET = "videshi-unsub-2026"


# ── Helpers ─────────────────────────────────────────────────────────────────

def load_env(path):
    """Load a .env file into a dict."""
    env = {}
    p = Path(path).expanduser()
    if not p.exists():
        return env
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def supabase_get(path, params=None):
    """GET from Supabase REST API."""
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
    }
    url = f"{SUPABASE_URL}/rest/v1/{path}"
    resp = requests.get(url, headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def make_unsub_token(email):
    """HMAC-SHA256 token for unsubscribe verification."""
    return hmac.new(
        UNSUB_SECRET.encode(), email.lower().encode(), hashlib.sha256
    ).hexdigest()[:16]


def summarise(body_md, max_sentences=2):
    """Extract first N sentences from markdown body as plain text."""
    if not body_md:
        return ""
    # Strip markdown images, links, headers, bold/italic
    text = re.sub(r"!\[.*?\]\(.*?\)", "", body_md)
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    text = re.sub(r"#{1,6}\s*", "", text)
    text = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", text)
    # Strip HTML tags (e.g. <div class="key-takeaways"><ul><li>...)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    # Get sentences
    sentences = re.split(r"(?<=[.!?])\s+", text)
    # Filter out very short fragments
    sentences = [s for s in sentences if len(s) > 30]
    return " ".join(sentences[:max_sentences]).strip()


OPENAI_API_KEY = ""  # set in main()


def write_why_it_matters(article):
    """Generate a fresh 2-3 sentence editorial 'why it matters' take via GPT-4o-mini.

    Falls back to the article subheadline when OpenAI is unavailable.
    """
    headline = article.get("headline", "")
    context = summarise(article.get("body", ""), 3) or article.get("subheadline", "")

    if OPENAI_API_KEY:
        try:
            prompt = (
                "You are the editor of The Videshi, a daily briefing for the Indian "
                "diaspora in the US. Write a sharp 2-3 sentence \"why it matters\" take "
                "on this story — what it means for the reader, the practical implication "
                "or the bigger picture.\n"
                "Rules: Do NOT restate the headline. Do NOT summarize the article. "
                "Be direct and specific. No cliches, no hype, no \"in today's world\". "
                "Plain, confident editorial voice.\n\n"
                f"Headline: {headline}\n"
                f"Context: {context}"
            )
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {OPENAI_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 150,
                    "temperature": 0.7,
                },
                timeout=30,
            )
            r.raise_for_status()
            take = r.json()["choices"][0]["message"]["content"].strip()
            # Strip surrounding quotes if the model wrapped it
            take = re.sub(r'^["\u201c\u201d]+|["\u201c\u201d]+$', "", take).strip()
            if len(take) > 40:
                return take
        except Exception as e:
            print(f"  ⚠ why-it-matters generation failed ({e}) — using fallback")

    # Fallback: subheadline or summary
    return article.get("subheadline", "") or context


def parse_deadlines(days_ahead=14):
    """Parse DEADLINES from src/data/deadlines.ts.

    Returns deadlines due within the next `days_ahead` days (inclusive),
    sorted by date ascending. Each is a dict with title, date (YYYY-MM-DD),
    blurb, sourceName, sourceUrl.
    """
    ts_path = (
        Path(__file__).resolve().parent.parent / "src" / "data" / "deadlines.ts"
    )
    if not ts_path.exists():
        print(f"  ⚠ deadlines file not found: {ts_path}")
        return []

    text = ts_path.read_text()
    deadlines = []
    # Entries have no nested braces, so a flat block match is safe
    for block in re.findall(r"\{[^{}]*\}", text):
        id_m = re.search(r'id:\s*"([^"]+)"', block)
        title_m = re.search(r'title:\s*"([^"]+)"', block)
        date_m = re.search(r'date:\s*"(\d{4}-\d{2}-\d{2})"', block)
        blurb_m = re.search(r'blurb:\s*"((?:[^"\\]|\\.)*)"', block, re.DOTALL)
        src_name_m = re.search(r'sourceName:\s*"([^"]+)"', block)
        src_url_m = re.search(r'sourceUrl:\s*"([^"]+)"', block)
        if id_m and title_m and date_m:
            deadlines.append({
                "id": id_m.group(1),
                "title": title_m.group(1),
                "date": date_m.group(1),
                "blurb": (blurb_m.group(1).replace("\\n", " ").strip()
                          if blurb_m else ""),
                "sourceName": src_name_m.group(1) if src_name_m else "",
                "sourceUrl": src_url_m.group(1) if src_url_m else "",
            })

    # PT "today" for the window
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    cutoff = today + timedelta(days=days_ahead)

    upcoming = []
    for d in deadlines:
        try:
            ddate = datetime.strptime(d["date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        if today <= ddate <= cutoff:
            d["_date_obj"] = ddate
            d["_days_until"] = (ddate - today).days
            upcoming.append(d)

    upcoming.sort(key=lambda d: d["_date_obj"])
    return upcoming


def format_deadline_when(days_until):
    """Human-friendly 'when' label: today / tomorrow / in N days."""
    if days_until == 0:
        return "today"
    if days_until == 1:
        return "tomorrow"
    return f"in {days_until} days"


# ── Data fetching ───────────────────────────────────────────────────────────

def fetch_subscribers():
    """Get all newsletter subscribers who have not unsubscribed."""
    return supabase_get("newsletter_subscribers", {
        "select": "id,email,subscribed_at",
        "unsubscribed_at": "is.null",
    })


def fetch_daily_articles(since_iso):
    """Fetch published articles from the last 24 hours, excluding already-newslettered ones."""
    params = {
        "select": "id,slug,headline,subheadline,category,image_url,body,published_at,is_editorial,is_featured",
        "status": "eq.published",
        "published_at": f"gte.{since_iso}",
        "newslettered_at": "is.null",
        "order": "published_at.desc",
        "limit": "30",
    }
    result = supabase_get("p2_articles", params)
    # Fallback: if newslettered_at column doesn't exist yet, retry without the filter
    if isinstance(result, dict) and result.get("code") == "42703":
        print("  ⚠ newslettered_at column not found — fetching without dedup filter")
        params.pop("newslettered_at", None)
        result = supabase_get("p2_articles", params)
    return result


def mark_newslettered(article_ids):
    """Mark articles as sent in newsletter so they aren't repeated."""
    from datetime import datetime, timezone
    now_iso = datetime.now(timezone.utc).isoformat()
    for aid in article_ids:
        try:
            requests.patch(
                f"{SUPABASE_URL}/rest/v1/p2_articles?id=eq.{aid}",
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal",
                },
                json={"newslettered_at": now_iso},
                timeout=10,
            )
        except Exception:
            pass  # non-fatal — dedup is best-effort


def score_article(a):
    """Score an article by quality signals (higher = better pick for newsletter).
    No viewer data yet, so we use editorial quality heuristics."""
    score = 0
    body = a.get("body", "") or ""
    headline = a.get("headline", "") or ""
    subheadline = a.get("subheadline", "") or ""

    # Body length — meatier articles score higher
    word_count = len(body.split())
    if word_count >= 700:
        score += 3
    elif word_count >= 500:
        score += 2
    elif word_count >= 300:
        score += 1

    # Has image — polished article
    if a.get("image_url"):
        score += 2

    # Has subheadline — editorial effort
    if subheadline and len(subheadline) > 20:
        score += 1

    # Headline quality — specifics (numbers, names, quotes) signal strong writing
    if re.search(r'\d', headline):
        score += 1  # contains a number
    if len(headline) >= 40 and len(headline) <= 160:
        score += 1  # good headline length

    # Source count — more sources = better researched
    source_mentions = body.lower().count("according to") + body.lower().count("reported") + body.lower().count("sources say")
    if source_mentions >= 2:
        score += 1

    # Editor's Desk editorial — massive boost, these are hand-written
    if a.get("is_editorial"):
        score += 50

    # Featured articles get a boost
    if a.get("is_featured"):
        score += 5

    return score


def pick_stories(articles, quick_hit_count=5):
    """Pick a top story + N quick hits, ranked by quality score.

    No category grouping — pure importance ranking.
    Returns (top_story, quick_hits).
    """
    # Sort by score (desc), then recency as tiebreaker
    scored = sorted(
        articles,
        key=lambda a: (score_article(a), a.get("published_at", "")),
        reverse=True,
    )

    # Top story: editorial always wins, otherwise best-scoring with an image
    top = None
    for a in scored:
        if a.get("is_editorial") and a.get("image_url") and a.get("slug"):
            top = a
            break
    if not top:
        for a in scored:
            if a.get("image_url") and a.get("slug"):
                top = a
                break
    # Last resort: best-scoring article even without image
    if not top and scored:
        top = scored[0] if scored[0].get("slug") else None

    top_id = top["id"] if top else None

    quick_hits = []
    for a in scored:
        if not a.get("slug") or a["id"] == top_id:
            continue
        quick_hits.append(a)
        if len(quick_hits) >= quick_hit_count:
            break

    return top, quick_hits


# ── HTML email builder ──────────────────────────────────────────────────────

def esc(text):
    """Minimal HTML escape for text content."""
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def build_daily_html(top, why_it_matters, quick_hits, deadlines, date_label, unsub_url):
    """Build the daily briefing HTML email.

    Blocks:
      1. TOP STORY — hero image + headline + "why it matters" take
      2. QUICK HITS — numbered list, one line each
      3. DEADLINE ALERT — upcoming deadlines (omitted when none)
    """

    # ── Block 1: Top story ──
    top_html = ""
    if top:
        top_url = f"{SITE_URL}/articles/{top['slug']}"
        top_img = top.get("image_url", "")
        editorial_tag = (
            '<span style="font-size: 11px; font-weight: 700; color: #c9a84c; '
            'letter-spacing: 1.5px; text-transform: uppercase;">&#9997;&#65039; '
            "Editor's Desk &mdash; Top Story</span>"
            if top.get("is_editorial")
            else '<span style="font-size: 11px; font-weight: 700; color: #c9a84c; '
            'letter-spacing: 1.5px; text-transform: uppercase;">Top Story</span>'
        )

        top_html = f"""
        <tr>
          <td style="padding: 0 24px 8px 24px;">
            <table width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td style="padding-bottom: 12px;">
                  {editorial_tag}
                </td>
              </tr>
              {"<tr><td style='padding-bottom: 16px;'><a href='" + top_url + "' target='_blank'><img src='" + top_img + "' alt='' width='100%' style='display: block; border-radius: 8px; max-width: 100%; height: auto;' /></a></td></tr>" if top_img else ""}
              <tr>
                <td>
                  <a href="{top_url}" target="_blank" style="font-size: 20px; font-weight: 700; color: #1a1a2e; text-decoration: none; line-height: 1.3;">
                    {esc(top['headline'])}
                  </a>
                </td>
              </tr>
              <tr>
                <td style="padding-top: 14px;">
                  <table width="100%" cellpadding="0" cellspacing="0" border="0">
                    <tr>
                      <td style="border-left: 3px solid #c9a84c; padding: 4px 0 4px 14px;">
                        <div style="font-size: 11px; font-weight: 700; color: #c9a84c; letter-spacing: 1.2px; text-transform: uppercase; padding-bottom: 6px;">
                          Why it matters
                        </div>
                        <div style="font-size: 14px; color: #333; line-height: 1.6; font-style: italic;">
                          {esc(why_it_matters)}
                        </div>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>
              <tr>
                <td style="padding-top: 16px; padding-bottom: 8px;">
                  <a href="{top_url}" target="_blank" style="display: inline-block; padding: 10px 24px; background-color: #c9a84c; color: #ffffff; font-size: 14px; font-weight: 600; text-decoration: none; border-radius: 6px;">
                    Read more &rarr;
                  </a>
                </td>
              </tr>
            </table>
          </td>
        </tr>
        """

    # ── Block 2: Quick hits ──
    quick_hits_html = ""
    if quick_hits:
        rows = ""
        for i, s in enumerate(quick_hits, 1):
            url = f"{SITE_URL}/articles/{s['slug']}"
            one_liner = summarise(s.get("body", ""), 1) or s.get("subheadline", "")
            if len(one_liner) > 160:
                one_liner = one_liner[:157].rsplit(" ", 1)[0] + "…"
            rows += f"""
              <tr>
                <td style="padding: 10px 0; border-bottom: 1px solid #f0f0f0;">
                  <table width="100%" cellpadding="0" cellspacing="0" border="0">
                    <tr>
                      <td width="28" style="vertical-align: top; font-size: 14px; font-weight: 700; color: #c9a84c;">
                        {i}.
                      </td>
                      <td style="vertical-align: top;">
                        <a href="{url}" target="_blank" style="font-size: 15px; font-weight: 600; color: #1a1a2e; text-decoration: none; line-height: 1.35;">
                          {esc(s['headline'])}
                        </a>
                        <div style="font-size: 13px; color: #666; line-height: 1.45; padding-top: 3px;">
                          {esc(one_liner)}
                        </div>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>
            """

        quick_hits_html = f"""
          <!-- QUICK HITS -->
          <tr>
            <td style="padding: 12px 24px 8px 24px;">
              <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <td style="padding-bottom: 6px;">
                    <span style="font-size: 11px; font-weight: 700; color: #c9a84c; letter-spacing: 1.5px; text-transform: uppercase;">
                      &#9889; Quick Hits
                    </span>
                  </td>
                </tr>
                {rows}
              </table>
            </td>
          </tr>
        """

    # ── Block 3: Deadline alert ──
    deadline_html = ""
    if deadlines:
        d_rows = ""
        for d in deadlines:
            ddate = d["_date_obj"].strftime("%b %d")
            when = format_deadline_when(d["_days_until"])
            src = (
                f' <a href="{d["sourceUrl"]}" target="_blank" '
                f'style="color: #8a6d1f; font-size: 11px;">({esc(d["sourceName"])})</a>'
                if d["sourceUrl"]
                else ""
            )
            d_rows += f"""
              <tr>
                <td style="padding: 8px 0; border-bottom: 1px solid #f0e6c8;">
                  <div style="font-size: 14px; font-weight: 700; color: #1a1a2e;">
                    {esc(d['title'])}
                  </div>
                  <div style="font-size: 12px; font-weight: 700; color: #8a6d1f; padding-top: 2px;">
                    {ddate} &middot; {when}
                  </div>
                  <div style="font-size: 13px; color: #555; line-height: 1.45; padding-top: 3px;">
                    {esc(d['blurb'])}{src}
                  </div>
                </td>
              </tr>
            """

        deadline_html = f"""
          <!-- DEADLINE ALERT -->
          <tr>
            <td style="padding: 12px 24px 16px 24px;">
              <table width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <td style="background-color: #fdf6e3; border: 1px solid #f0e6c8; border-radius: 8px; padding: 14px 16px 6px 16px;">
                    <table width="100%" cellpadding="0" cellspacing="0" border="0">
                      <tr>
                        <td style="padding-bottom: 6px;">
                          <span style="font-size: 11px; font-weight: 700; color: #8a6d1f; letter-spacing: 1.5px; text-transform: uppercase;">
                            &#9200; Deadlines That Matter
                          </span>
                        </td>
                      </tr>
                      {d_rows}
                    </table>
                  </td>
                </td>
              </tr>
            </table>
          </td>
        </tr>
        """

    # Quick links row (compact text links)
    quick_links_html = f"""
          <!-- QUICK LINKS -->
          <tr>
            <td style="padding: 4px 24px 24px 24px;">
              <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-top: 1px solid #eee;">
                <tr>
                  <td style="padding-top: 16px; text-align: center; font-size: 13px; color: #999;">
                    <a href="{SITE_URL}/travel" target="_blank" style="color: #c9a84c; text-decoration: none; font-weight: 600;">✈️ Travel</a>
                    &nbsp;&nbsp;·&nbsp;&nbsp;
                    <a href="{SITE_URL}/immigration" target="_blank" style="color: #c9a84c; text-decoration: none; font-weight: 600;">🛂 Immigration</a>
                    &nbsp;&nbsp;·&nbsp;&nbsp;
                    <a href="{SITE_URL}/events" target="_blank" style="color: #c9a84c; text-decoration: none; font-weight: 600;">🎉 Events</a>
                    &nbsp;&nbsp;·&nbsp;&nbsp;
                    <a href="{SITE_URL}/your-hub" target="_blank" style="color: #c9a84c; text-decoration: none; font-weight: 600;">📍 Your Hub</a>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
    """

    # Full email
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>The Videshi Daily</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f4f4f7; font-family: Arial, Helvetica, sans-serif; -webkit-font-smoothing: antialiased;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color: #f4f4f7;">
    <tr>
      <td align="center" style="padding: 24px 12px;">
        <table width="600" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; width: 100%; background-color: #ffffff; border-radius: 12px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,0.06);">

          <!-- HEADER -->
          <tr>
            <td style="background-color: #1a1a2e; padding: 22px 24px; text-align: center;">
              <div style="font-size: 26px; font-weight: 700; color: #ffffff; letter-spacing: 1px;">
                The Videshi
              </div>
              <div style="font-size: 12px; color: #c9a84c; margin-top: 5px; letter-spacing: 0.5px;">
                Your daily Indian diaspora briefing
              </div>
              <div style="font-size: 11px; color: #aaa; margin-top: 6px;">
                {date_label}
              </div>
            </td>
          </tr>

          <!-- SPACER -->
          <tr><td style="height: 16px;"></td></tr>

          <!-- TOP STORY -->
          {top_html}

          {quick_hits_html}

          {deadline_html}

          {quick_links_html}

          <!-- FOOTER -->
          <tr>
            <td style="background-color: #1a1a2e; padding: 20px 24px; text-align: center;">
              <div style="font-size: 14px; font-weight: 700; color: #ffffff; margin-bottom: 6px;">
                The Videshi
              </div>
              <div style="font-size: 11px; color: #aaa; margin-bottom: 10px;">
                Your daily source for Indian diaspora news
              </div>
              <div style="margin-bottom: 12px;">
                <table cellpadding="0" cellspacing="0" border="0" align="center">
                  <tr>
                    <td style="padding: 0 8px;"><a href="https://x.com/thevideshi" target="_blank"><img src="https://cdn.simpleicons.org/x/c9a84c" alt="X" width="20" height="20" style="display: block;" /></a></td>
                    <td style="padding: 0 8px;"><a href="https://www.threads.com/@the.videshi" target="_blank"><img src="https://cdn.simpleicons.org/threads/c9a84c" alt="Threads" width="20" height="20" style="display: block;" /></a></td>
                    <td style="padding: 0 8px;"><a href="https://www.instagram.com/the.videshi" target="_blank"><img src="https://cdn.simpleicons.org/instagram/c9a84c" alt="Instagram" width="20" height="20" style="display: block;" /></a></td>
                    <td style="padding: 0 8px;"><a href="https://www.youtube.com/@the.videshi" target="_blank"><img src="https://cdn.simpleicons.org/youtube/c9a84c" alt="YouTube" width="20" height="20" style="display: block;" /></a></td>
                    <td style="padding: 0 8px;"><a href="https://whatsapp.com/channel/0029VbDgeZ384OmDKJX0hn16" target="_blank"><img src="https://cdn.simpleicons.org/whatsapp/c9a84c" alt="WhatsApp" width="20" height="20" style="display: block;" /></a></td>
                  </tr>
                </table>
              </div>
              <div style="border-top: 1px solid #333; padding-top: 10px;">
                <a href="{SITE_URL}" target="_blank" style="color: #c9a84c; text-decoration: none; font-size: 11px;">thevideshi.com</a>
              </div>
              <div style="margin-top: 10px;">
                <a href="{unsub_url}" target="_blank" style="color: #777; text-decoration: underline; font-size: 10px;">
                  Unsubscribe
                </a>
              </div>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return html


# ── Send via Resend ─────────────────────────────────────────────────────────

def send_email(to_email, subject, html_body, resend_key, unsub_url, unsub_api_url):
    """Send one email via Resend API.

    unsub_url: footer link -> /unsubscribe confirm page (human clicks).
    unsub_api_url: List-Unsubscribe header -> /api/unsubscribe (RFC 8058
      one-click POST from Gmail/Apple). Kept separate because the API
      endpoint must never unsubscribe on GET (mailbox scanners prefetch).
    """
    resp = requests.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {resend_key}",
            "Content-Type": "application/json",
        },
        json={
            "from": FROM_ADDRESS,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            "headers": {
                "List-Unsubscribe": f"<{unsub_api_url}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="The Videshi Daily Briefing")
    parser.add_argument("--test", action="store_true", help="Send only to editor@thevideshi.com")
    parser.add_argument("--dry-run", action="store_true", help="Build HTML and save locally, don't send")
    args = parser.parse_args()

    # Sunday check — weekly edition runs on Sundays instead
    now = datetime.now(timezone.utc)
    # Use PT for day-of-week check
    from zoneinfo import ZoneInfo
    now_pt = now.astimezone(ZoneInfo("America/Los_Angeles"))
    if now_pt.weekday() == 6 and not args.test and not args.dry_run:
        print("☀️ Sunday — skipping daily (weekly edition runs today)")
        sys.exit(0)

    # Load env
    supabase_env = load_env("~/workspace/.env.supabase")
    resend_env = load_env("~/workspace/.env.resend")
    openai_env = load_env("~/workspace/.env.openai")

    global SUPABASE_KEY, OPENAI_API_KEY
    SUPABASE_KEY = supabase_env.get("SUPABASE_SERVICE_ROLE_KEY", "")
    resend_key = resend_env.get("RESEND_API_KEY", "")
    OPENAI_API_KEY = openai_env.get("OPENAI_API_KEY", "")

    if not SUPABASE_KEY:
        print("❌ SUPABASE_SERVICE_ROLE_KEY not found in .env.supabase")
        sys.exit(1)
    if not resend_key and not args.dry_run:
        print("❌ RESEND_API_KEY not found in .env.resend")
        sys.exit(1)

    # Date range: past 24 hours
    since = now - timedelta(hours=24)
    since_iso = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_label = now_pt.strftime("%A, %B %d, %Y")  # e.g. "Wednesday, May 27, 2026"

    print(f"📰 The Videshi Daily Briefing")
    print(f"   Date: {date_label}")
    print()

    # Fetch articles
    print("📥 Fetching articles…")
    articles = fetch_daily_articles(since_iso)
    print(f"   Found {len(articles)} published articles in the past 24h")

    # Flag quarantine (2026-12-22): never amplify an article whose
    # most recent review score is < 5 — it stays live on the site
    # pending Kiran's pull-or-clean call, but not in the briefing.
    if isinstance(articles, list):
        articles = flag_quarantine.filter_unflagged(
            articles, context="newsletter")

    if not articles:
        print("⚠ No articles in the past 24h — skipping daily briefing.")
        sys.exit(0)

    # Pick top story + quick hits (ranked by importance, no category grouping)
    top, quick_hits = pick_stories(articles)
    if top:
        print(f"   Top story: [{top.get('category', '?')}] {top['headline'][:65]}…")
    print(f"   Quick hits: {len(quick_hits)}")
    for s in quick_hits:
        print(f"     - {s['headline'][:70]}…")

    # Generate the "why it matters" take for the top story
    why_it_matters = ""
    if top:
        print("✍️  Writing 'why it matters' take…")
        why_it_matters = write_why_it_matters(top)
        print(f"   {why_it_matters[:90]}…")

    # Upcoming deadlines (next 14 days)
    deadlines = parse_deadlines(days_ahead=14)
    print(f"⏰ {len(deadlines)} deadline(s) in the next 14 days")
    for d in deadlines:
        print(f"     {d['date']} — {d['title'][:60]}")

    # Build subject
    subject = f"The Videshi Daily — {now_pt.strftime('%B %d, %Y')}"

    # Get subscribers
    if args.test:
        subscribers = [{"email": "editor@thevideshi.com"}]
        print(f"\n🧪 TEST MODE — sending only to editor@thevideshi.com")
    elif args.dry_run:
        subscribers = []
        print(f"\n🔍 DRY RUN — building HTML only")
    else:
        print("📥 Fetching subscribers…")
        subscribers = fetch_subscribers()
        print(f"   {len(subscribers)} subscriber(s)")

    if not subscribers and not args.dry_run:
        print("⚠ No subscribers — nothing to send.")
        sys.exit(0)

    # Build preview HTML
    preview_unsub = f"{SITE_URL}/unsubscribe?email=preview@example.com&token=preview"
    preview_html = build_daily_html(top, why_it_matters, quick_hits, deadlines, date_label, preview_unsub)

    if args.dry_run:
        out_dir = Path(__file__).parent / "newsletter-previews"
        out_dir.mkdir(exist_ok=True)
        out_path = out_dir / f"daily-{now.strftime('%Y-%m-%d')}.html"
        out_path.write_text(preview_html)
        print(f"\n✅ HTML saved to {out_path}")
        print(f"   Subject: {subject}")
        return

    # Send to each subscriber
    sent = 0
    errors = []
    for sub in subscribers:
        email = sub["email"]
        token = make_unsub_token(email)
        unsub_url = f"{SITE_URL}/unsubscribe?email={quote(email)}&token={token}"
        unsub_api_url = f"{SITE_URL}/api/unsubscribe?email={quote(email)}&token={token}"
        html = build_daily_html(top, why_it_matters, quick_hits, deadlines, date_label, unsub_url)

        try:
            result = send_email(email, subject, html, resend_key, unsub_url, unsub_api_url)
            sent += 1
            print(f"   ✅ Sent to {email} (id: {result.get('id', '?')})")
        except Exception as e:
            errors.append((email, str(e)))
            print(f"   ❌ Failed for {email}: {e}")

        # Rate limit between sends
        if len(subscribers) > 1:
            time.sleep(1)

    # Log results
    log_path = Path(__file__).parent / "newsletter-log.json"
    try:
        log = json.loads(log_path.read_text()) if log_path.exists() else []
    except:
        log = []

    # Mark articles as newslettered so they don't repeat in future sends
    if sent > 0:
        sent_ids = [top["id"]] if top else []
        sent_ids.extend(s["id"] for s in quick_hits)
        mark_newslettered(sent_ids)
        print(f"   📌 Marked {len(sent_ids)} articles as newslettered")

    log.append({
        "type": "daily",
        "sent_at": now.isoformat() + "Z",
        "subject": subject,
        "subscribers": len(subscribers),
        "sent": sent,
        "errors": len(errors),
        "top_story_slug": top["slug"] if top else None,
        "quick_hit_count": len(quick_hits),
        "deadline_count": len(deadlines),
    })
    log_path.write_text(json.dumps(log, indent=2))

    # Archive the newsletter HTML
    archive_dir = Path(__file__).parent / "newsletter-archive"
    archive_dir.mkdir(exist_ok=True)
    archive_path = archive_dir / f"daily-{now.strftime('%Y-%m-%d')}.html"
    archive_html = build_daily_html(top, why_it_matters, quick_hits, deadlines, date_label, "#")
    archive_path.write_text(archive_html)
    print(f"   Archived: {archive_path}")

    print(f"\n{'='*50}")
    print(f"📬 Daily briefing sent!")
    print(f"   Delivered: {sent}/{len(subscribers)}")
    if errors:
        print(f"   Errors: {len(errors)}")
        for email, err in errors:
            print(f"     - {email}: {err}")
    print(f"   Subject: {subject}")


if __name__ == "__main__":
    main()
