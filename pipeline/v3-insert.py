#!/usr/bin/env python3
"""Insert a V3 article into p2_articles using curl for reliability."""
import json, os, sys, subprocess

BASE = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_SERVICE_ROLE_KEY']

def supabase_post_curl(table, data):
    body = json.dumps(data)
    result = subprocess.run([
        'curl', '-s', '-X', 'POST',
        f'{BASE}/rest/v1/{table}',
        '-H', f'apikey: {KEY}',
        '-H', f'Authorization: Bearer {KEY}',
        '-H', 'Content-Type: application/json',
        '-H', 'Prefer: return=representation',
        '-d', body
    ], capture_output=True, text=True)
    if result.returncode == 0 and result.stdout:
        return json.loads(result.stdout)
    print(f"curl error: {result.stderr}")
    return None

def supabase_patch_curl(path, data):
    body = json.dumps(data)
    result = subprocess.run([
        'curl', '-s', '-X', 'PATCH',
        f'{BASE}/rest/v1/{path}',
        '-H', f'apikey: {KEY}',
        '-H', f'Authorization: Bearer {KEY}',
        '-H', 'Content-Type: application/json',
        '-H', 'Prefer: return=representation',
        '-d', body
    ], capture_output=True, text=True)
    if result.returncode == 0 and result.stdout:
        return json.loads(result.stdout)
    return None

def main():
    if len(sys.argv) < 2:
        print("Usage: v3-insert.py <article.json>")
        sys.exit(1)
    
    with open(sys.argv[1]) as f:
        article = json.load(f)

    # ≥2-source publish gate (Kiran, approved 2026-10-14) — same rule as
    # v3-insert-article.py. See pipeline/source_gate.py.
    import source_gate
    _gate_reason = source_gate.gate_failure(article.get('sources'))
    if _gate_reason is not None:
        print(f"🚫 HELD by ≥2-source gate — NOT inserted: {article.get('headline')}")
        print(f"   {_gate_reason}")
        sys.exit(2)

    # Pre-publish content gate (ROOT-CAUSE PROGRAM part 2, 2026-10-30)
    # — same rule as v3-insert-article.py. See pipeline/content_gate.py.
    import content_gate
    _content_failures = content_gate.check_article(article)
    if _content_failures:
        print(f"🚫 HELD by content gate — NOT inserted: {article.get('headline')}")
        for _f in _content_failures:
            print(f"   - {_f}")
        sys.exit(2)

    # In-body source-link guarantee (content audit, 2026-12-15; this
    # path added 2026-12-16) — same rule as v3-insert-article.py.
    # Only the article's own gate-valid metadata sources are linked;
    # nothing is invented. See pipeline/body_source_links.py.
    import body_source_links
    _linkable = source_gate.valid_sources(article.get('sources', []))
    _new_body, _links_changed, _link_report = \
        body_source_links.ensure_body_source_links(
            article.get('body', ''), _linkable)
    if _links_changed:
        article['body'] = _new_body
        print(f"   In-body source links added: "
              f"anchored={_link_report['anchored']} "
              f"footer={_link_report['footer']}")

    # Rung 0 intent (image rebuild, 2026-10-30) — same rule as
    # v3-insert-article.py. Records only. See image_ledger.py.
    try:
        import image_ledger
        _intent = image_ledger.intent_columns(article)
    except Exception:
        _intent = {}

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()

    insert_data = {
        'headline': article['headline'],
        'subheadline': article['subheadline'],
        'body': article['body'],
        'slug': article['slug'],
        'category': article['category'],
        'vertical': article.get('vertical', article['category']),
        'tags': article.get('tags', []),
        'sources': article.get('sources', []),
        'image_url': article.get('image_url', ''),
        'image_caption': article.get('image_caption', ''),
        'image_attribution': article.get('image_attribution', ''),
        'image_entities': _intent.get('image_entities'),
        'image_must_show': _intent.get('image_must_show'),
        'image_search_query': _intent.get('image_search_query'),
        'word_count': article.get('word_count', 0),
        'diaspora_angle': article.get('diaspora_angle', ''),
        'topic_id': article.get('topic_id', ''),
        'published_at': now,
        'status': 'published',
        'article_type': article.get('article_type', 'breaking')
    }
    
    result = supabase_post_curl('p2_articles', insert_data)
    if result:
        aid = result[0]['id'] if isinstance(result, list) else result['id']
        print(f"OK Article inserted: {article['headline'][:70]}")
        print(f"   ID: {aid}")

        # Rung 0 provenance: a writer-supplied hero is a placement.
        if article.get('image_url'):
            try:
                import image_ledger
                image_ledger.record_provenance(
                    article_id=aid, slug=article.get('slug'),
                    surface="hero", producer="v3-insert",
                    source_route=image_ledger.route_for_url(
                        article['image_url']),
                    image_url=article['image_url'],
                    attribution=article.get('image_attribution'))
            except Exception:
                pass

        if article.get('topic_id'):
            supabase_patch_curl(
                f"p2_topics?id=eq.{article['topic_id']}",
                {'status': 'published', 'last_article_id': aid}
            )
            print(f"   Topic updated")
        return aid
    else:
        print(f"FAIL: {article['headline'][:70]}")
        return None

if __name__ == '__main__':
    main()
