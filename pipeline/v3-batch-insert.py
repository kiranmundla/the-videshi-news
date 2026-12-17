#!/usr/bin/env python3
"""V3 batch article inserter. Reads articles from /tmp/v3-articles.json, finds images, uploads, and inserts."""
import json, os, sys, subprocess, re, time, urllib.parse
from datetime import datetime, timezone

def load_env(*paths):
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.exists(p):
            with open(p) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

load_env("~/workspace/.env.supabase", "~/workspace/.env.pexels")

SB_URL = os.environ.get("SUPABASE_URL", "")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
PEXELS_KEY = os.environ.get("PEXELS_API_KEY", "")

def sb_post(endpoint, data):
    payload = json.dumps(data)
    cmd = ["curl", "-sS", "--max-time", "30", "-X", "POST",
           f"{SB_URL}/rest/v1/{endpoint}",
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}",
           "-H", "Content-Type: application/json",
           "-H", "Prefer: return=representation",
           "-d", payload]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    if r.returncode != 0:
        return None, f"curl error {r.returncode}"
    try:
        result = json.loads(r.stdout)
        if isinstance(result, list) and len(result) > 0:
            return result[0], None
        elif isinstance(result, dict) and "id" in result:
            return result, None
        else:
            return None, f"Unexpected response: {r.stdout[:200]}"
    except:
        return None, f"JSON parse error: {r.stdout[:200]}"

def sb_patch(endpoint, data):
    payload = json.dumps(data)
    cmd = ["curl", "-sS", "--max-time", "20", "-X", "PATCH",
           f"{SB_URL}/rest/v1/{endpoint}",
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}",
           "-H", "Content-Type: application/json",
           "-d", payload]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    return r.returncode == 0

def sb_get(endpoint):
    cmd = ["curl", "-sS", "--max-time", "20",
           f"{SB_URL}/rest/v1/{endpoint}",
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    if r.returncode == 0:
        try:
            return json.loads(r.stdout)
        except:
            pass
    return None

def search_person_image(name):
    encoded = urllib.parse.quote(name.lower())
    result = sb_get(f"person_images?person_name_lower=eq.{encoded}&order=use_count.asc,last_used_at.asc.nullsfirst&limit=1")
    if result and len(result) > 0:
        return result[0]
    return None

def search_wikipedia_image(term):
    encoded = urllib.parse.quote(term.replace(" ", "_"))
    cmd = ["curl", "-sS", "--max-time", "15",
           f"https://en.wikipedia.org/api/rest_v1/page/summary/{encoded}",
           "-H", "User-Agent: TheVideshi/1.0 (thevideshi.com)"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        try:
            data = json.loads(r.stdout)
            img = None
            if "originalimage" in data:
                img = data["originalimage"]
            elif "thumbnail" in data:
                img = data["thumbnail"]
            if img:
                # Minimum resolution guard (2026-10-31): the REST
                # summary carries the file's true width; a sub-800px
                # file (e.g. a 283px fair-use film poster) must never
                # be inserted as a hero. Mirrors image_sourcer's bar.
                _w = img.get("width") or 0
                if _w and _w < 800:
                    print(f"    ⊘ Wikipedia image for '{term}' too small "
                          f"({_w}px wide, minimum 800px)")
                    return None, None
                return img["source"], data.get("title", term)
        except:
            pass
    return None, None

def search_pexels(query):
    if not PEXELS_KEY:
        return None, None
    encoded = urllib.parse.quote(query)
    cmd = ["curl", "-sS", "--max-time", "15",
           f"https://api.pexels.com/v1/search?query={encoded}&per_page=3&orientation=landscape",
           "-H", f"Authorization: {PEXELS_KEY}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        try:
            data = json.loads(r.stdout)
            photos = data.get("photos", [])
            if photos:
                p = photos[0]
                url = p.get("src", {}).get("large2x") or p.get("src", {}).get("original")
                photographer = p.get("photographer", "Pexels")
                return url, photographer
        except:
            pass
    return None, None

def download_and_compress(url, slug):
    """Download image and compress to <= 200KB."""
    out_path = f"/tmp/{slug}.jpg"
    cmd = ["curl", "-sS", "--max-time", "30", "-L",
           "-A", "TheVideshi/1.0 (thevideshi.com)",
           "-o", out_path, url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    if r.returncode != 0:
        return None
    
    # Check file size
    try:
        size = os.path.getsize(out_path)
    except:
        return None
    
    if size == 0:
        return None
    
    # Compress if needed using Python PIL
    if size > 200000:
        try:
            from PIL import Image
            compressed = f"/tmp/{slug}_compressed.jpg"
            img = Image.open(out_path)
            if img.mode in ('RGBA', 'P'):
                img = img.convert('RGB')
            # Resize if very large
            max_dim = 1200
            if max(img.size) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.LANCZOS)
            quality = 70 if size > 500000 else 78
            img.save(compressed, "JPEG", quality=quality, optimize=True)
            if os.path.exists(compressed) and os.path.getsize(compressed) > 0:
                return compressed
        except Exception as e:
            print(f"  Compression error: {e}")
    
    return out_path

def upload_to_supabase(local_path, slug):
    """Upload image to Supabase storage."""
    storage_path = f"article-images/{slug}.jpg"
    url = f"{SB_URL}/storage/v1/object/article-images/{slug}.jpg"
    
    with open(local_path, "rb") as f:
        img_bytes = f.read()
    
    cmd = ["curl", "-sS", "--max-time", "30",
           "-X", "POST", url,
           "-H", f"apikey: {SB_KEY}",
           "-H", f"Authorization: Bearer {SB_KEY}",
           "-H", "Content-Type: image/jpeg",
           "-H", "x-upsert: true",
           "--data-binary", f"@{local_path}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    
    if r.returncode == 0:
        try:
            data = json.loads(r.stdout)
            if "Key" in data or "Id" in data:
                public_url = f"{SB_URL}/storage/v1/object/public/article-images/{slug}.jpg"
                return public_url
        except:
            pass
    
    # Fallback: try PUT
    cmd2 = ["curl", "-sS", "--max-time", "30",
            "-X", "PUT", url,
            "-H", f"apikey: {SB_KEY}",
            "-H", f"Authorization: Bearer {SB_KEY}",
            "-H", "Content-Type: image/jpeg",
            "--data-binary", f"@{local_path}"]
    r2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=35)
    if r2.returncode == 0:
        public_url = f"{SB_URL}/storage/v1/object/public/article-images/{slug}.jpg"
        return public_url
    
    return None

def count_words(html):
    text = re.sub(r'<[^>]+>', '', html)
    return len(text.split())

def process_article(article):
    slug = article["slug"]
    print(f"\n{'='*60}")
    print(f"Processing: {article['headline']}")
    print(f"  Category: {article['category']}")

    # ≥2-source publish gate (Kiran, approved 2026-10-14): refuse before
    # any image/network work. This is also trailer-watch.py's insert path
    # for trailer briefs. See pipeline/source_gate.py.
    import source_gate
    _gate_reason = source_gate.gate_failure(article.get("sources"))
    if _gate_reason is not None:
        print(f"  🚫 HELD by ≥2-source gate — NOT inserted: {_gate_reason}")
        return False

    # Pre-publish content gate (ROOT-CAUSE PROGRAM part 2, 2026-10-30)
    # — refuse before any image/network work, same as the source gate.
    # See pipeline/content_gate.py.
    import content_gate
    _content_failures = content_gate.check_article(article)
    if _content_failures:
        print(f"  🚫 HELD by content gate — NOT inserted:")
        for _f in _content_failures:
            print(f"     - {_f}")
        return False

    # In-body source-link guarantee (content audit, 2026-12-15; this
    # path added 2026-12-16): same rule as v3-insert-article.py — a
    # body with ZERO external links leaves the reader no path to the
    # article's own reporting. Trailer briefs shipped link-less
    # through this path (ENE Repeat, Yeto Ka Naay) because it never
    # called the linker. Only the article's own gate-valid metadata
    # sources are linked; nothing is invented. See
    # pipeline/body_source_links.py.
    import body_source_links
    _linkable = source_gate.valid_sources(article.get("sources"))
    _new_body, _links_changed, _link_report = \
        body_source_links.ensure_body_source_links(
            article.get("body", ""), _linkable)
    if _links_changed:
        article["body"] = _new_body
        print(f"  In-body source links added: "
              f"anchored={_link_report['anchored']} "
              f"footer={_link_report['footer']}")

    # Image sourcing
    image_url = None
    image_caption = article.get("image_caption", "")
    image_attribution = article.get("image_attribution", "")
    # Rung 0 provenance tracking (records only — see image_ledger.py):
    # which route produced the hero, and the pre-upload original URL.
    _prov_route = None
    _prov_original = None

    # Writer-supplied image (e.g. official YouTube thumbnail for trailer drops).
    # Still goes through download+upload below; sourcing steps are skipped.
    if article.get("image_url"):
        image_url = article["image_url"]
        _prov_original = image_url
        try:
            import image_ledger
            _prov_route = image_ledger.route_for_url(image_url)
        except Exception:
            _prov_route = "other"
        print(f"  Image: pre-set by writer ({image_url[:70]})")

    # Try person_images first
    for person in article.get("image_search_persons", []):
        pi = search_person_image(person)
        if pi:
            image_url = pi["image_url"]
            _prov_route = "person_profile"
            _prov_original = image_url
            image_attribution = pi.get("attribution", f"Photo of {person}")
            print(f"  Image: person_images hit for '{person}'")
            # Update use count
            sb_patch(f"person_images?id=eq.{pi['id']}", {
                "use_count": pi.get("use_count", 0) + 1,
                "last_used_at": datetime.now(timezone.utc).isoformat()
            })
            break
    
    # Try Wikipedia
    if not image_url:
        for term in article.get("image_search_wiki", []):
            wiki_url, wiki_title = search_wikipedia_image(term)
            if wiki_url:
                image_url = wiki_url
                _prov_route = "wikimedia"
                _prov_original = wiki_url
                image_attribution = f"Wikimedia Commons"
                print(f"  Image: Wikipedia hit for '{term}'")
                break
    
    # Try Pexels
    if not image_url:
        for query in article.get("image_search_pexels", []):
            pexels_url, photographer = search_pexels(query)
            if pexels_url:
                image_url = pexels_url
                _prov_route = "pexels"
                _prov_original = pexels_url
                image_attribution = f"Photo by {photographer} / Pexels"
                print(f"  Image: Pexels hit for '{query}'")
                break
    
    # Download, compress, upload
    if image_url:
        local = download_and_compress(image_url, slug)
        if local:
            uploaded = upload_to_supabase(local, slug)
            if uploaded:
                image_url = uploaded
                print(f"  Image uploaded: {uploaded}")
            else:
                print(f"  WARNING: Upload failed, using original URL")
        else:
            print(f"  WARNING: Download/compress failed")
    else:
        print(f"  WARNING: No image found")
        image_url = ""
    
    # Calculate word count
    wc = count_words(article["body"])
    
    # Rung 0 intent (image rebuild, 2026-10-30) — records only.
    # See image_ledger.py.
    try:
        import image_ledger
        _intent = image_ledger.intent_columns(article)
    except Exception:
        _intent = {}

    # Insert article
    now_iso = datetime.now(timezone.utc).isoformat()
    row = {
        "headline": article["headline"],
        "subheadline": article["subheadline"],
        "body": article["body"],
        "slug": slug,
        "category": article["category"],
        "vertical": article["category"],
        "kids_relevant": article.get("kids_relevant", False),
        "tags": article.get("tags", []),
        "sources": article.get("sources", []),
        "image_url": image_url,
        "image_caption": image_caption,
        "image_attribution": image_attribution,
        "image_entities": _intent.get("image_entities"),
        "image_must_show": _intent.get("image_must_show"),
        "image_search_query": _intent.get("image_search_query"),
        "word_count": wc,
        "diaspora_angle": article.get("diaspora_angle", ""),
        "topic_id": article.get("topic_id"),
        "status": "published",
        "published_at": now_iso,
        "article_type": "breaking"
    }
    
    result, error = sb_post("p2_articles", row)
    if error:
        print(f"  ERROR inserting: {error}")
        return False
    
    article_id = result.get("id")
    print(f"  Inserted: id={article_id}, {wc} words")

    # Rung 0 provenance for this path's own hero sourcing.
    if image_url:
        try:
            import image_ledger
            image_ledger.record_provenance(
                article_id=article_id, slug=slug, surface="hero",
                producer="v3-batch-insert",
                source_route=_prov_route or "other",
                image_url=image_url, original_file_url=_prov_original,
                attribution=image_attribution)
        except Exception:
            pass

    # Update topic status
    if article.get("topic_id"):
        sb_patch(f"p2_topics?id=eq.{article['topic_id']}", {
            "status": "published",
            "last_article_id": article_id
        })
        print(f"  Topic updated")
    
    return True

def load_kids_relevant_map():
    """Build topic_id -> kids_relevant from the selector's candidate files.

    Belt-and-braces: the writer should copy the flag into the article JSON
    (see V3-WRITER-INSTRUCTIONS.md 3e), but articles staged before that
    instruction existed lack it. Fall back to the candidate file so the
    /kids Latest Stories feed doesn't silently go stale again.
    """
    import os
    kids_map = {}
    for path in ("/tmp/v3-candidates.json",
                 os.path.expanduser("~/workspace/the-videshi-news/pipeline/.state/v3-candidates.json")):
        try:
            with open(path) as f:
                data = json.load(f)
            for c in data.get("candidates", []):
                tid = c.get("topic_id")
                if tid and tid not in kids_map:
                    kids_map[tid] = bool(c.get("kids_relevant", False))
        except Exception:
            continue
    return kids_map


KIDS_RELEVANT_BY_TOPIC = load_kids_relevant_map()


def main():
    with open("/tmp/v3-articles.json") as f:
        articles = json.load(f)

    # Backfill the kids_relevant flag from the selector's candidate file
    # for articles whose writer didn't copy it (pre-fix staging).
    for a in articles:
        if "kids_relevant" not in a and a.get("topic_id") in KIDS_RELEVANT_BY_TOPIC:
            a["kids_relevant"] = KIDS_RELEVANT_BY_TOPIC[a["topic_id"]]
            print(f"  kids_relevant backfilled from candidates: {a['kids_relevant']} (topic {a['topic_id']})")

    print(f"Processing {len(articles)} articles...")
    success = 0
    for a in articles:
        if process_article(a):
            success += 1
    
    print(f"\n{'='*60}")
    print(f"Done: {success}/{len(articles)} articles published")

if __name__ == "__main__":
    main()
