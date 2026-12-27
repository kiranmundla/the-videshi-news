#!/usr/bin/env python3
"""Shared X (Twitter) helpers for The Videshi pipeline.

Single home for the low-level X code paths that used to live as
top-level defs inside x-autopost.py (a script, so nothing could
import them): env loading, image download/compression/upload, the
canonical de-linker, and tweepy client construction. x-autopost.py
imports them from here; carousel_mirror.py uses the same paths for
its X surface — one implementation, no parallel client.
"""
import os
import re
import subprocess
import tempfile


def load_env(path):
    env = {}
    with open(os.path.expanduser(path)) as f:
        for line in f:
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                key, val = line.split('=', 1)
                key = key.replace('export ', '').strip()
                env[key] = val.strip()
    return env


def download_image_curl(url):
    """Download an image via curl subprocess (proxy-friendly, Wikimedia-safe UA).

    requests-based fetches 429 on Wikimedia and time out elsewhere; curl with
    an explicit UA + hard timeouts is reliable from this box (verified 2026-10-08).
    Returns local temp path, or None on failure.
    """
    low = url.lower()
    suffix = '.png' if '.png' in low else ('.webp' if '.webp' in low else '.jpg')
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_path = tmp.name
    tmp.close()
    try:
        r = subprocess.run(
            ['curl', '-sSL', '-A', 'TheVideshi/1.0 (thevideshi.com)',
             '--max-time', '30', '--connect-timeout', '10',
             '-f', '--retry', '2', '--retry-delay', '2',
             '-o', tmp_path, url],
            capture_output=True, timeout=60)
        if r.returncode == 0 and os.path.getsize(tmp_path) > 1024:
            return tmp_path
        print(f"    curl download failed (rc={r.returncode}, "
              f"{r.stderr.decode()[:120]})")
    except Exception as e:
        print(f"    curl download exception: {e}")
    try:
        os.unlink(tmp_path)
    except Exception:
        pass
    return None


def compress_for_upload(src_path):
    """Downscale + JPEG-compress so the X upload finishes before the proxy
    stalls it (2026-10-08: 60s read/write timeouts on upload.twitter.com).
    Returns the compressed path (src if compression fails)."""
    try:
        from PIL import Image
        im = Image.open(src_path).convert('RGB')
        w, h = im.size
        if max(w, h) > 1200:
            scale = 1200 / max(w, h)
            im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        out = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
        out_path = out.name
        out.close()
        im.save(out_path, 'JPEG', quality=82, optimize=True)
        print(f"    compressed {os.path.getsize(src_path)//1024}KB -> "
              f"{os.path.getsize(out_path)//1024}KB")
        return out_path
    except Exception as e:
        print(f"    compression failed ({e}), uploading original")
        return src_path


def upload_image_file(api_v1, local_path):
    """Upload one local image to X, returning its media_id."""
    return api_v1.media_upload(filename=local_path).media_id


def delink(text):
    """Strip every URL from a post. X bills any post containing a URL at
    the ContentCreateWithUrl rate ($0.20 vs $0.015 link-free), and the
    summary is extracted from article body text, which can carry source
    URLs into the post — 50 of October's 135 posts leaked a link this
    way ($10.00 of the $11.28 console total, verified 2026-10-24).
    Kiran's policy: link-free by default — the only URL a post may carry
    is the article link compose_post appends deliberately for the run's
    top pick, after delink has run."""
    text = re.sub(r'https?://\S+', '', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def make_clients(env_path='~/workspace/.env.twitter'):
    """Build the (tweepy v2 client, v1.1 API) pair from the pipeline's
    Twitter env file — the same construction x-autopost.py uses
    (60s API timeout: upload.twitter.com stalls through the proxy)."""
    import tweepy
    env = load_env(env_path)
    consumer_key = env['TWITTER_CONSUMER_KEY']
    consumer_secret = env['TWITTER_CONSUMER_SECRET']
    access_token = env['TWITTER_ACCESS_TOKEN']
    access_token_secret = env['TWITTER_ACCESS_TOKEN_SECRET']
    client = tweepy.Client(
        consumer_key=consumer_key,
        consumer_secret=consumer_secret,
        access_token=access_token,
        access_token_secret=access_token_secret
    )
    auth = tweepy.OAuth1UserHandler(consumer_key, consumer_secret,
                                    access_token, access_token_secret)
    api_v1 = tweepy.API(auth, timeout=60)
    return client, api_v1
