#!/usr/bin/env python3
"""Post recently published Videshi articles to X as long-form posts."""

import json, os, re, sys, time, tempfile, requests, tweepy, subprocess
import flag_quarantine  # noqa: E402  (flagged-article exclusion)
try:
    import x_spend
except Exception:
    x_spend=None
try:
    from x_errors import is_credits_depleted_error, EXIT_CREDITS_DEPLETED
except Exception:  # pragma: no cover - inline fallback if helper missing
    EXIT_CREDITS_DEPLETED = 4

    def is_credits_depleted_error(exc):
        for obj in (exc, getattr(exc, "response", None)):
            if getattr(obj, "status_code", None) == 402:
                return True
        text = str(exc).lower()
        return ("payment required" in text
                or ("credit" in text and "deplet" in text))
try:
    import x_pacing
except Exception:  # pragma: no cover - inline fallback if helper missing
    # Fallback preserves the pre-budget behaviour (no self-limit);
    # the wrapper's timeout then remains the only bound.
    class _NoBudget:
        @staticmethod
        def should_stop_for_budget(elapsed_s):
            return False

    x_pacing = _NoBudget()
try:
    import x_link_budget
except Exception:  # pragma: no cover - inline fallback if helper missing
    # Fallback preserves pre-throttle policy v3 (top pick always linked).
    class _NoThrottle:
        @staticmethod
        def link_allowed():
            return True

        @staticmethod
        def record_link_post():
            return 0

    x_link_budget = _NoThrottle()
from datetime import datetime, timezone

# Low-level X helpers (env loading, image download/compress/upload,
# the canonical de-linker) live in x_lib.py — shared with
# carousel_mirror.py's X surface so there is one implementation.
from x_lib import (  # noqa: E402
    load_env, download_image_curl, compress_for_upload,
    upload_image_file, delink)

# --- Config ---
SUPABASE_URL = 'https://lboecaekpynbpyijrbfz.supabase.co'

twitter_env = load_env('~/workspace/.env.twitter')
supa_env = load_env('~/workspace/.env.supabase')

CONSUMER_KEY = twitter_env['TWITTER_CONSUMER_KEY']
CONSUMER_SECRET = twitter_env['TWITTER_CONSUMER_SECRET']
ACCESS_TOKEN = twitter_env['TWITTER_ACCESS_TOKEN']
ACCESS_TOKEN_SECRET = twitter_env['TWITTER_ACCESS_TOKEN_SECRET']
SUPABASE_KEY = supa_env['SUPABASE_SERVICE_ROLE_KEY']

SUPA_HEADERS = {
    'apikey': SUPABASE_KEY,
    'Authorization': f'Bearer {SUPABASE_KEY}',
    'Content-Type': 'application/json'
}

CATEGORY_EMOJI = {
    'news': '🇮🇳',
    'immigration': '🛂',
    'nri-world': '🌏',
    'travel': '✈️',
    'lifestyle': '🧘',
    'markets': '📈',
    'technology': '💻',
    'sports': '🏏',
    'entertainment': '🎬',
    'food': '🍛',
}

# --- Fetch articles ---
resp = requests.get(
    f'{SUPABASE_URL}/rest/v1/p2_articles',
    params={
        'status': 'eq.published',
        'tweeted_at': 'is.null',
        'order': 'published_at.desc',
        'limit': '50',
        'select': 'id,slug,headline,subheadline,category,tags,image_url,body,key_takeaways'
    },
    headers=SUPA_HEADERS
)
resp.raise_for_status()
all_articles = resp.json()
print(f"Fetched {len(all_articles)} untweeted articles")

# Flag quarantine (2026-12-24): never amplify an article whose most
# recent review score is < 5. Same gate fb-autopost.py applies —
# skipped articles are not posted and not stamped tweeted_at, so the
# gate re-checks them on every run until a later review clears them.
kept = []
for r in all_articles:
    if flag_quarantine.is_flagged(slug=r.get("slug"),
                                  article_id=r.get("id")):
        print(f"  SKIP flagged score<5: {r.get('slug')}")
    else:
        kept.append(r)
all_articles = kept

# Post ALL articles (Kiran 2026-11-21): plain posts cost $0.015, so
# full coverage of the day's ~20-24 articles costs ~$10/mo. Only the
# run's top pick carries a link ($0.20) — a few important ones a day;
# the rest go out link-free to keep the cost low. THROTTLE through
# 2026-12-31: at most 1 link post/day (see x_link_budget.py). No image required:
# card-set/media attachment already falls back to a text-only post.
articles = all_articles
print(f"Selected {len(articles)} articles to post")

if not articles:
    print("No articles to post. Exiting.")
    sys.exit(0)

# --- Init tweepy ---
client = tweepy.Client(
    consumer_key=CONSUMER_KEY,
    consumer_secret=CONSUMER_SECRET,
    access_token=ACCESS_TOKEN,
    access_token_secret=ACCESS_TOKEN_SECRET
)
auth = tweepy.OAuth1UserHandler(CONSUMER_KEY, CONSUMER_SECRET, ACCESS_TOKEN, ACCESS_TOKEN_SECRET)
api_v1 = tweepy.API(auth, timeout=60)  # explicit: upload.twitter.com stalls through the proxy; 60s then fail fast

# --- Compose posts ---
def extract_key_content(body_md):
    """Extract clean text from markdown body for summarization."""
    if not body_md:
        return ""
    import re
    lines = []
    for line in body_md.split('\n'):
        l = line.strip()
        # Skip markdown headers, images, empty lines
        if l.startswith('#') or l.startswith('![') or l.startswith('---'):
            continue
        # Skip HTML tags and blocks (data cards, divs, etc.)
        if l.startswith('<') and ('div' in l.lower() or 'span' in l.lower() or 'ul' in l.lower() or 'li' in l.lower() or l.startswith('</')):
            continue
        # Skip bare embed lines: X/YouTube embeds are stored in the body
        # as a lone URL between paragraphs. Left in, the URL becomes
        # "summary" content — the post goes out carrying a stray embed
        # link and X bills it at the $0.20 with-URL rate (50 of October's
        # 135 posts, $10.00 — Kiran spotted it from his timeline).
        if re.fullmatch(r'https?://\S+', re.sub(r'<[^>]+>', '', l).strip()):
            continue
        # Strip any remaining inline HTML tags
        l = re.sub(r'<[^>]+>', '', l)
        # Strip bold/italic markers for cleaner reading
        l = l.replace('**', '').replace('*', '')
        l = l.strip()
        if l:
            lines.append(l)
    return '\n'.join(lines)

def compose_post(article, with_link=False):
    """Compose a clean, X-native post from article data.

    Format: hook line, headline, tight summary, closer. No dividers
    (they render as broken bars), no duplicated takeaways, no boilerplate.
    with_link=True (the run's top pick only) appends the article URL —
    the one deliberate $0.20 post per run; all other posts are link-free.
    """
    cat = article.get("category", "news")
    emoji = CATEGORY_EMOJI.get(cat, "🇮🇳")
    headline = article["headline"]
    slug = article["slug"]
    body_text = extract_key_content(article.get("body", ""))

    # Extract sentences from body for summary
    sentences = []
    for para in body_text.split("\n"):
        para = para.strip()
        if len(para) > 40:
            sentences.append(para)

    # Tight summary: 2-3 sentences, max ~200 words
    summary_paras = []
    word_count = 0
    for s in sentences:
        words = len(s.split())
        if word_count + words > 200:
            break
        summary_paras.append(s)
        word_count += words
        if word_count >= 80 and len(summary_paras) >= 2:
            break
    summary = " ".join(summary_paras[:3])

    post = f"""{emoji} {headline}

{summary}

📰 Read the full story on The Videshi"""

    # Trim if over X's limit
    if len(post) > 3900:
        summary = " ".join(summary_paras[:2])
        post = f"""{emoji} {headline}

{summary}

📰 Read the full story on The Videshi"""
    post = delink(post)
    if with_link:
        post += f"\n\nhttps://www.thevideshi.com/articles/{slug}"
    post += f"\n\n{hashtag_line(article)}"
    return post


CATEGORY_HASHTAGS = {
    "news": "#IndiaNews",
    "immigration": "#Immigration",
    "technology": "#TechNews",
    "entertainment": "#Bollywood",
    "sports": "#SportsNews",
    "markets-finance": "#Markets",
    "nri-world": "#IndianDiaspora",
    "food": "#IndianFood",
    "travel": "#Travel",
    "lifestyle-health": "#Lifestyle",
}


def _tagify(raw):
    words = re.sub(r"[^A-Za-z0-9 ]", " ", str(raw)).split()
    tag = "".join(w[:1].upper() + w[1:] for w in words)
    return f"#{tag}" if len(tag) >= 3 else None


def hashtag_line(article):
    """#TheVideshi + the category tag + up to 2 topic tags from the
    article's own tags. Max 4 tags total — discovery without spam
    (Kiran approved hashtags on article posts 2026-10-24)."""
    tags = ["#TheVideshi"]
    cat = CATEGORY_HASHTAGS.get(article.get("category") or "")
    if cat:
        tags.append(cat)
    for raw in (article.get("tags") or []):
        if len(tags) >= 4:
            break
        t = _tagify(raw)
        if t and t not in tags:
            tags.append(t)
    return " ".join(tags)


# --- Post loop ---
log_path = os.path.expanduser("~/workspace/the-videshi-news/pipeline/tweet-log.json")
tweet_log = json.load(open(log_path)) if os.path.exists(log_path) else {}

results = []

if x_spend and x_spend.over_budget():
    print(f"X-BUDGET ceiling reached ({x_spend.status_line()}); skipping autopost run.")
    sys.exit(0)

RUN_STARTED = time.monotonic()

for i, article in enumerate(articles):
    print(f"\n--- Article {i+1}/{len(articles)} ---")
    print(f"  Headline: {article['headline'][:80]}...")
    print(f"  Category: {article['category']}")

    # The run's top pick is the important story: it alone carries the
    # article link ($0.20); every other post stays link-free ($0.015).
    # TEMPORARY THROTTLE (Kiran 2026-12-27): through 2026-12-31 at most
    # ONE link post per day — x_link_budget.link_allowed() is False once
    # today's link is used, so later runs post everything plain. Lifts
    # automatically 2027-01-01; see x_link_budget.py (THROTTLE_UNTIL).
    with_link = (i == 0) and x_link_budget.link_allowed()
    if i == 0 and not with_link:
        print("  Link throttle: today's 1 link post already used — "
              "posting plain (throttle lifts 2027-01-01)")
    post_text = compose_post(article, with_link=with_link)
    print(f"  Post length: {len(post_text)} chars (link: {with_link})")

    # Carousel cards (Kiran 2026-12-28): attach the article's
    # NEW-style full-bleed carousel cards — the same
    # carousel_builder set Instagram gets — up to X's 4-image
    # cap. All-or-nothing — see x_carousel.py; a gate failure or
    # any failure leaves media_ids empty and the fallbacks below
    # run exactly as before. (Replaces the old navy social_card
    # set x_cards.py attached; x_cards itself is unchanged for
    # the social flush path.)
    media_ids = []
    try:
        import x_carousel
        media_ids = x_carousel.card_set_media_ids(
            api_v1, article, compress_for_upload, upload_image_file)
        if media_ids:
            print(f"  🃏 Carousel cards attached: {len(media_ids)} cards")
    except Exception as e:
        print(f"  Carousel cards failed ({e}), falling back")
        media_ids = []

    # Check for carousel images from prebuilt_reels (up to 4 image slides)
    carousel_ids = []
    try:
        carousel_resp = requests.get(
            f'{SUPABASE_URL}/rest/v1/prebuilt_reels',
            params={
                'article_id': f'eq.{article["id"]}',
                'carousel_images': 'not.is.null',
                'select': 'carousel_images',
                'limit': '1'
            },
            headers=SUPA_HEADERS, timeout=10
        )
        carousel_data = carousel_resp.json()
        if carousel_data and carousel_data[0].get('carousel_images'):
            all_slides = carousel_data[0]['carousel_images']
            # Filter to image files only (skip .mp4 animated cards), pick up to 4 data-rich slides
            image_slides = [u for u in all_slides if u.lower().endswith(('.jpg', '.jpeg', '.png', '.webp'))]
            # Skip first (hook) and last (CTA) — use the middle data-rich slides
            if len(image_slides) > 5:
                image_slides = image_slides[1:-1]  # skip hook + CTA
            chosen = image_slides[:4]
            if chosen:
                print(f"  📸 Found {len(all_slides)} carousel slides, posting {len(chosen)} images")
                for ci, curl in enumerate(chosen):
                    tmp_path = up_path = None
                    try:
                        tmp_path = download_image_curl(curl)
                        if not tmp_path:
                            print(f"    Slide {ci}: download failed, skipping")
                            continue
                        up_path = compress_for_upload(tmp_path)
                        media_id = upload_image_file(api_v1, up_path)
                        carousel_ids.append(media_id)
                        print(f"    Slide {ci}: media_id={media_id}")
                    except Exception as e:
                        print(f"    Slide {ci} failed: {e}")
                    finally:
                        for p in {tmp_path, up_path}:
                            if p:
                                try:
                                    os.unlink(p)
                                except Exception:
                                    pass
    except Exception as e:
        print(f"  Carousel check failed ({e}), falling back to hero image")
    if not media_ids and carousel_ids:
        media_ids = carousel_ids

    # Fall back to hero image if no carousel
    if not media_ids:
        image_url = article.get('image_url', '')
        if image_url:
            tmp_path = up_path = None
            try:
                tmp_path = download_image_curl(image_url)
                if not tmp_path:
                    print("  Image failed (download), posting without image")
                else:
                    up_path = compress_for_upload(tmp_path)
                    media_id = upload_image_file(api_v1, up_path)
                    media_ids.append(media_id)
                    print(f"  Hero image uploaded: media_id={media_id}")
            except Exception as e:
                print(f"  Image failed ({e}), posting without image")
            finally:
                for p in {tmp_path, up_path}:
                    if p:
                        try:
                            os.unlink(p)
                        except Exception:
                            pass

    # Post tweet
    try:
        kwargs = {'text': post_text}
        if media_ids:
            kwargs['media_ids'] = media_ids

        tweet_resp = client.create_tweet(**kwargs)
        tweet_id = str(tweet_resp.data['id'])
        if with_link:
            # Burn the day's one throttled link only on a post that
            # actually went out — a failed top pick keeps the budget.
            x_link_budget.record_link_post()
        if x_spend:
            # Book the spend X actually charges: a post carrying a URL
            # bills at the ContentCreateWithUrl rate ($0.20), not the
            # link-free rate ($0.015). This call previously booked every
            # post as link-free, which hid ~$9 of October's real $11.28
            # console total (verified against console.x.com 2026-10-24:
            # 85 PostCreate + 50 ContentCreateWithUrl = $11.28).
            if "http" in post_text:
                x_spend.add(writes_link=1)
            else:
                x_spend.add(writes=1)
        tweet_url = f"https://x.com/thevideshi/status/{tweet_id}"
        print(f"  ✅ Posted: {tweet_url}")

        # Update Supabase
        patch_resp = requests.patch(
            f"{SUPABASE_URL}/rest/v1/p2_articles?id=eq.{article['id']}",
            headers=SUPA_HEADERS,
            json={"tweeted_at": datetime.now(timezone.utc).isoformat()}
        )
        print(f"  Supabase update: {patch_resp.status_code}")

        # Log locally
        tweet_log[tweet_id] = {
            "article_id": article['id'],
            "slug": article['slug'],
            "posted_at": datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            "with_link": with_link
        }
        with open(log_path, 'w') as f:
            json.dump(tweet_log, f, indent=2)

        results.append({"slug": article['slug'], "tweet_url": tweet_url, "status": "ok"})

    except Exception as e:
        # Fail fast on HTTP 402 (credits depleted): when X credits are
        # gone EVERY subsequent post fails the same way, and retrying
        # through the whole list just burns the run's 30s waits until
        # the cron timeout kills it (EXIT 124). Abort the run cleanly
        # on the FIRST 402: no further attempts, no tweeted_at stamps
        # for unposted articles (stamping happens only in the success
        # path above), distinct exit code 4. Articles already posted
        # earlier in this run keep their stamps. Other errors (429,
        # network, per-post content) keep the old per-post behaviour.
        if is_credits_depleted_error(e):
            print(f"X_AUTOPOST_ABORT: credits depleted (402) — aborting "
                  f"run, nothing stamped for unposted articles ({e})")
            results.append({"slug": article['slug'], "error": str(e),
                            "status": "failed"})
            print(f"\n{'='*50}")
            print(f"SUMMARY: {sum(1 for r in results if r['status']=='ok')}"
                  f"/{len(articles)} posted before abort")
            sys.exit(EXIT_CREDITS_DEPLETED)
        print(f"  ❌ Failed: {e}")
        results.append({"slug": article['slug'], "error": str(e), "status": "failed"})

    # Wait 30s between posts (not after last) — but never START a
    # sleep the run cannot finish. The cron wrapper runs this
    # script under `timeout 1500`; a run whose posts + sleeps
    # overran it was killed MID-SLEEP (2026-12-07 run log:
    # "Waiting 30s..." -> EXIT 124), truncating the sleep and
    # stranding the rest of the queue with no summary. The run
    # keeps its own budget inside the wrapper's (x_pacing.py):
    # when the next post plus its pacing sleep no longer fits, it
    # stops cleanly BEFORE the sleep — every sleep that starts
    # runs its full 30s, and unposted articles stay untweeted
    # for the next run.
    if i < len(articles) - 1:
        elapsed = time.monotonic() - RUN_STARTED
        if x_pacing.should_stop_for_budget(elapsed):
            print(f"  ⏱ Run time budget reached ({elapsed:.0f}s "
                  f"elapsed) — {len(articles) - i - 1} article(s) "
                  f"left untweeted for the next run")
            break
        print("  Waiting 30s...")
        time.sleep(30)

# --- Summary ---
print(f"\n{'='*50}")
print(f"SUMMARY: {sum(1 for r in results if r['status']=='ok')}/{len(results)} posted successfully")
for r in results:
    if r['status'] == 'ok':
        print(f"  ✅ {r['slug'][:60]} → {r['tweet_url']}")
    else:
        print(f"  ❌ {r['slug'][:60]} → {r['error'][:80]}")
