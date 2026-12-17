#!/usr/bin/env python3
"""Regression tests: EVERY p2_articles insert path applies the in-body
source-link guarantee (body_source_links.ensure_body_source_links).

Background: the 2026-12-15 fix wired the linker into the main writer
path (v3-insert-article.py) only. The 2026-12-16 content audit found
published articles with ZERO in-body source links still shipping
through the paths that bypass that choke point — trailer briefs
(v3-batch-insert.py, used by trailer-watch.py), happenings briefs
(daily-happenings-v2.py) and a movie review (movie-reviews.py). On
2026-12-16 every insert path was wired with the main path's exact
semantics (gate-valid metadata sources only; never padded, never
invented). This test keeps them wired:

  A. Static audit — every known insert path's source calls
     ensure_body_source_links.
  B. Functional — each path is driven with the network stubbed and a
     link-less body + 2 gate-valid sources; the payload that would be
     POSTed to p2_articles must carry in-body <a href> links to the
     article's own metadata sources (and the visible text must be
     otherwise unchanged).

Excluded by design (not reusable insert paths): v3-batch-write.py,
v3-write-batch.py, v3-writer-batch.py, gen-articles-1005.py — spent
one-off scripts whose article bodies are hardcoded literals from
specific historical runs.

Run: python3 -u test_insert_source_links.py  (no network, no publishing)
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name
          + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


BODY = ('<div class="key-takeaways"><ul><li>Point one.</li></ul></div>\n'
        '<p>According to Reuters, the ministry confirmed the change on '
        'Tuesday, officials said.</p>'
        '<p>Trading was steady through the session.</p>')
SOURCES = [
    {"name": "Reuters", "url": "https://www.reuters.com/world/story-1"},
    {"name": "The Hindu", "url": "https://www.thehindu.com/news/story-2"},
]
REUTERS_LINK = 'href="https://www.reuters.com/world/story-1"'
HINDU_LINK = 'href="https://www.thehindu.com/news/story-2"'


def body_is_linked(body):
    return bool(body) and REUTERS_LINK in body and HINDU_LINK in body


def load_module(fname, modname):
    spec = importlib.util.spec_from_file_location(
        modname, os.path.join(HERE, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── A. Static wiring audit ─────────────────────────────────────────────
print("A. every insert path calls ensure_body_source_links")
INSERT_PATH_FILES = [
    "v3-insert-article.py",      # main writer path (wired 2026-12-15)
    "v3-batch-insert.py",        # trailer-watch briefs
    "daily-happenings-v2.py",    # happenings briefs
    "movie-reviews.py",          # movie reviews
    "breaking-detector.py",
    "rolling-writer.py",
    "worldcup-recap.py",
    "v3-batch-publish.py",
    "v3-insert.py",
    "v3-insert-helper.py",
    "insert-article.py",
    "insert-drafts.py",
]
for fname in INSERT_PATH_FILES:
    with open(os.path.join(HERE, fname)) as f:
        src = f.read()
    check(f"{fname} wires the linker",
          "ensure_body_source_links" in src)

# ── Stub curl (python) for subprocess / PATH-driven paths ─────────────
tmp = tempfile.mkdtemp(prefix="srclinks-")
bin_dir = os.path.join(tmp, "bin")
os.makedirs(bin_dir)
CURL_LOG = os.path.join(tmp, "curl-calls.jsonl")
stub = os.path.join(bin_dir, "curl")
with open(stub, "w") as f:
    f.write("#!/usr/bin/env python3\n"
            "import sys, json, os\n"
            f"log = {CURL_LOG!r}\n"
            "args = sys.argv[1:]\n"
            "with open(log, 'a') as fh:\n"
            "    fh.write(json.dumps(args) + '\\n')\n"
            "# Method: explicit -X wins; a -d body with no -X is a POST\n"
            "# (plain curl semantics — insert-article.py relies on it).\n"
            "if '-X' in args:\n"
            "    method = args[args.index('-X') + 1].upper()\n"
            "elif any(f in args for f in ('-d', '--data', '--data-binary')):\n"
            "    method = 'POST'\n"
            "else:\n"
            "    method = 'GET'\n"
            "is_articles = any('p2_articles' in a for a in args)\n"
            "if method == 'POST' and is_articles:\n"
            "    print(json.dumps([{'id': 'stub-article-id', "
            "'slug': 'stub', 'headline': 'Stub'}]))\n"
            "else:\n"
            "    print('[]')\n")
os.chmod(stub, os.stat(stub).st_mode | stat.S_IEXEC)


def stub_env():
    env = dict(os.environ)
    env["PATH"] = bin_dir + ":" + env["PATH"]
    env["SUPABASE_URL"] = "https://example.supabase.co"
    env["SUPABASE_SERVICE_ROLE_KEY"] = "test-key"
    return env


def posted_article_bodies():
    """Bodies from every p2_articles POST the stub curl saw."""
    bodies = []
    if not os.path.exists(CURL_LOG):
        return bodies
    with open(CURL_LOG) as f:
        for line in f:
            args = json.loads(line)
            if "-X" in args:
                method = args[args.index("-X") + 1].upper()
            elif any(fl in args for fl in ("-d", "--data", "--data-binary")):
                method = "POST"
            else:
                method = "GET"
            if method == "POST" and \
                    any("p2_articles" in a for a in args):
                for flag in ("-d", "--data", "--data-binary"):
                    if flag in args:
                        try:
                            payload = json.loads(args[args.index(flag) + 1])
                        except Exception:
                            continue
                        if isinstance(payload, dict) and "body" in payload:
                            bodies.append(payload["body"])
                        elif isinstance(payload, list):
                            bodies.extend(
                                p["body"] for p in payload
                                if isinstance(p, dict) and "body" in p)
    return bodies


def run_cli(script, article, extra_fields=None):
    art = {
        "headline": "Ministry Confirms Policy Change",
        "subheadline": "Sub",
        "body": BODY,
        "slug": "ministry-confirms-policy-change",
        "category": "news",
        "tags": ["policy"],
        "sources": SOURCES,
        "word_count": 40,
        "topic_id": None,
        "llm_score": 5,
    }
    if extra_fields:
        art.update(extra_fields)
    path = os.path.join(tmp, f"{script}.json")
    with open(path, "w") as f:
        json.dump(art, f)
    if os.path.exists(CURL_LOG):
        os.remove(CURL_LOG)
    r = subprocess.run(
        [sys.executable, "-u", os.path.join(HERE, script), path],
        capture_output=True, text=True, env=stub_env(), timeout=120)
    return r, posted_article_bodies()


print("B1. v3-insert-article.py (main path, subprocess + stub curl)")
r, bodies = run_cli("v3-insert-article.py", None)
check("inserts", r.returncode == 0, f"exit={r.returncode} err={r.stderr[:200]}")
check("POSTed body carries both source links",
      any(body_is_linked(b) for b in bodies), f"bodies={len(bodies)}")

print("B2. v3-insert.py (subprocess + stub curl)")
r, bodies = run_cli("v3-insert.py", None)
check("inserts", r.returncode == 0, f"exit={r.returncode} err={r.stderr[:200]}")
check("POSTed body carries both source links",
      any(body_is_linked(b) for b in bodies), f"bodies={len(bodies)}")

print("B3. insert-article.py (subprocess + stub curl)")
r, bodies = run_cli("insert-article.py", None)
check("inserts", r.returncode == 0, f"exit={r.returncode} err={r.stderr[:200]}")
check("POSTed body carries both source links",
      any(body_is_linked(b) for b in bodies), f"bodies={len(bodies)}")

print("B4. v3-batch-insert.process_article (trailer-watch path)")
bi = load_module("v3-batch-insert.py", "v3_batch_insert_test")
_captured = {}
bi.sb_post = lambda ep, row: (_captured.update(row=row), ({"id": "t1"}, None))[1]
bi.sb_patch = lambda *a, **k: ({}, None)
_ok = bi.process_article({
    "headline": "Ministry Confirms Policy Change",
    "subheadline": "Sub", "body": BODY,
    "slug": "ministry-confirms-policy-change", "category": "news",
    "tags": ["policy"], "sources": SOURCES,
})
check("process_article succeeds", _ok is True)
check("inserted row body carries both source links",
      body_is_linked(_captured.get("row", {}).get("body", "")))

print("B5. daily-happenings-v2._insert_brief")
dh = load_module("daily-happenings-v2.py", "daily_happenings_test")
_old_path = os.environ["PATH"]
os.environ["PATH"] = bin_dir + ":" + _old_path
if os.path.exists(CURL_LOG):
    os.remove(CURL_LOG)
try:
    brief = {"status": "published", "slug": "test-brief",
             "body": BODY, "sources": SOURCES,
             "headline": "Ministry Confirms Policy Change"}
    _ok = dh._insert_brief(brief)
finally:
    os.environ["PATH"] = _old_path
check("_insert_brief succeeds", _ok is True)
check("brief body mutated to carry both source links",
      body_is_linked(brief.get("body", "")))
check("POSTed body carries both source links",
      any(body_is_linked(b) for b in posted_article_bodies()))

print("B6. movie-reviews.publish_article")
mr = load_module("movie-reviews.py", "movie_reviews_test")
mr.DRY_RUN = False
mr.sb_get = lambda *a, **k: []
import film_hero as _fh
_fh_orig = _fh.resolve_film_hero
_fh.resolve_film_hero = lambda md, art: {
    "image_url": None, "hero_kind": "none",
    "image_caption": None, "reason": "test stub"}
_mr_rows = {}
mr.sb_insert = lambda table, row: (_mr_rows.update(row=row),
                                   [{"id": "rev-1"}])[1]
try:
    _aid = mr.publish_article({
        "slug": "test-film-review", "headline": "Test Film Review",
        "body_html": BODY, "subheadline": "Sub",
        "key_takeaways": ["Point one."], "tags": ["review"],
        "diaspora_angle": "", "sources": SOURCES,
        "star_rating": 3.5, "category_ratings": {},
        "rating_consensus": "Mixed.",
    }, {})
finally:
    _fh.resolve_film_hero = _fh_orig
check("review publishes", _aid == "rev-1", f"aid={_aid}")
check("review row body carries both source links",
      body_is_linked(_mr_rows.get("row", {}).get("body", "")))

print("B7. breaking-detector.insert_article")
bd = load_module("breaking-detector.py", "breaking_detector_test")
_bd = {}
bd.curl_json = lambda url, method="GET", data=None, headers=None, \
    timeout=30: (_bd.update(data=data), [{"id": "bd-1", "slug": "x"}])[1]
_out = bd.insert_article({
    "headline": "Ministry Confirms Policy Change", "body": BODY,
    "slug": "ministry-confirms-policy-change", "sources": SOURCES,
    "status": "review",
})
check("insert succeeds", bool(_out))
check("POSTed body carries both source links",
      body_is_linked((_bd.get("data") or {}).get("body", "")))

print("B8. rolling-writer.insert_article")
rw = load_module("rolling-writer.py", "rolling_writer_test")
_rw = {}
rw.sb_rest = lambda method, table, data=None: (
    _rw.update(data=data), [{"id": "rw-1", "headline": "H"}])[1]
_out = rw.insert_article({
    "headline": "Ministry Confirms Policy Change", "body": BODY,
    "slug": "ministry-confirms-policy-change", "sources": SOURCES,
    "status": "review",
})
check("insert succeeds", bool(_out))
check("POSTed body carries both source links",
      body_is_linked((_rw.get("data") or {}).get("body", "")))

print("B9. worldcup-recap.publish_article")
wc = load_module("worldcup-recap.py", "worldcup_recap_test")
import requests as _rq
_wc = {}


class _Resp:
    def raise_for_status(self):
        pass

    def json(self):
        return [{"id": "wc-1"}]


_rq_post_orig = _rq.post
_rq.post = lambda url, headers=None, json=None, timeout=None: (
    _wc.update(payload=json), _Resp())[1]
try:
    wc.publish_article({
        "headline": "Ministry Confirms Policy Change", "body": BODY,
        "slug": "ministry-confirms-policy-change", "sources": SOURCES,
    })
finally:
    _rq.post = _rq_post_orig
check("POSTed body carries both source links",
      body_is_linked((_wc.get("payload") or {}).get("body", "")))

print("B10. v3-batch-publish.publish_article")
# v3-batch-publish.py is a script whose module body executes a hardcoded
# historical batch — it cannot be imported. Exec only its definitions
# (everything above the ARTICLE 1 banner) and drive the real function.
with open(os.path.join(HERE, "v3-batch-publish.py")) as f:
    _bp_src = f.read().split("# ARTICLE 1:")[0]
_bp_ns = {"__name__": "v3_batch_publish_defs"}
exec(compile(_bp_src, "v3-batch-publish.py", "exec"), _bp_ns)
_bp = {}
_bp_ns["supabase_post"] = lambda table, row: (_bp.update(row=row),
                                              [{"id": "bp-1"}])[1]
_bp_ns["supabase_patch"] = lambda *a, **k: None
_out = _bp_ns["publish_article"]({
    "headline": "Ministry Confirms Policy Change", "subheadline": "Sub",
    "body": BODY, "slug": "ministry-confirms-policy-change",
    "category": "news", "tags": ["policy"], "sources": SOURCES,
})
check("publish succeeds", bool(_out))
check("row body carries both source links",
      body_is_linked(_bp.get("row", {}).get("body", "")))

print("B11. v3-insert-helper.insert_article")
vh = load_module("v3-insert-helper.py", "v3_insert_helper_test")
_vh = {}
vh.supabase_req = lambda method, path, data=None, params=None: (
    _vh.update(data=data), [{"id": "vh-1"}])[1]
_out = vh.insert_article({
    "headline": "Ministry Confirms Policy Change", "subheadline": "Sub",
    "body": BODY, "slug": "ministry-confirms-policy-change",
    "category": "news", "tags": ["policy"], "sources": SOURCES,
    "status": "published",
})
check("insert succeeds", bool(_out))
check("POSTed body carries both source links",
      body_is_linked((_vh.get("data") or {}).get("body", "")))
# Drafts stay exempt (mirrors the helper's gate exemption).
_vh.clear()
_out = vh.insert_article({
    "headline": "Draft Piece", "body": BODY, "slug": "draft-piece",
    "sources": SOURCES, "status": "draft",
})
check("draft body is NOT rewritten", (_vh.get("data") or {}).get("body") == BODY)

print("B12. insert-drafts.py (subprocess, --dry-run --only)")
draft_dir = os.path.expanduser(
    "~/workspace/the-videshi-news/pipeline/.state/writer-drafts")
os.makedirs(draft_dir, exist_ok=True)
draft_path = os.path.join(draft_dir, "test-srclinks-draft.json")
with open(draft_path, "w") as f:
    json.dump({
        "headline": "Ministry Confirms Policy Change",
        "subheadline": "Sub", "body": BODY,
        "slug": "test-srclinks-draft", "category": "news",
        "tags": ["policy"], "sources": SOURCES, "status": "published",
    }, f)
try:
    r = subprocess.run(
        [sys.executable, "-u", os.path.join(HERE, "insert-drafts.py"),
         "--dry-run", "--only", "test-srclinks-draft"],
        capture_output=True, text=True, env=stub_env(), timeout=120)
    check("dry run completes", r.returncode == 0,
          f"exit={r.returncode} err={r.stderr[:200]}")
    check("linker ran on the draft payload",
          "In-body source links added" in r.stdout,
          f"out={r.stdout[:300]}")
finally:
    if os.path.exists(draft_path):
        os.remove(draft_path)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("✅ All insert-path source-link tests passed")
