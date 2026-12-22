#!/usr/bin/env python3
"""Tests for the build-local-news.py fetch bounds (Phase 2 hardening #4).

The enricher's Step 4 kept stalling Dec 20–22 because the Google News
RSS phase could run past the caller's patience. Guarantees under test:
  - every outbound fetch is hard-bounded end to end (curl --max-time +
    subprocess timeout in _fetch_bytes) — a blackhole server that
    accepts and never answers cannot hang the script;
  - a fetch-level timeout degrades to [] (fetch_gnews_rss never raises);
  - the aggregate budgets bound the fetch loop to ~120s
    (GLOBAL_RSS_BUDGET_S <= 120);
  - main() with a slow/hanging RSS source still completes, writes its
    output, and returns cleanly (exit 0 = degraded, not failed), with
    un-fetched clusters carried over.

Run: python3 -u test_local_news_fetch_bounds.py
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from importlib.machinery import SourceFileLoader
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
mod = SourceFileLoader(
    "build_local_news_bounds", os.path.join(_HERE, "build-local-news.py")
).load_module()

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name +
          (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


print("── budget constants bound the fetch loop ──")
check("global RSS budget <= 120s", mod.GLOBAL_RSS_BUDGET_S <= 120,
      f"GLOBAL_RSS_BUDGET_S={mod.GLOBAL_RSS_BUDGET_S}")
check("per-cluster budget <= global budget",
      mod.CLUSTER_RSS_BUDGET_S <= mod.GLOBAL_RSS_BUDGET_S)
check("single fetch hard-capped", 0 < mod.FETCH_MAX_TIME_S <= 30,
      f"FETCH_MAX_TIME_S={mod.FETCH_MAX_TIME_S}")

print("── _fetch_bytes cannot hang on a blackhole server ──")
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(1)
port = srv.getsockname()[1]


def blackhole():
    try:
        conn, _ = srv.accept()
        time.sleep(30)  # accept, never answer
        conn.close()
    except Exception:
        pass


threading.Thread(target=blackhole, daemon=True).start()
t0 = time.monotonic()
try:
    mod._fetch_bytes(f"http://127.0.0.1:{port}/rss", max_time=2)
    raised = False
except Exception:
    raised = True
elapsed = time.monotonic() - t0
srv.close()
check("blackhole fetch raises instead of returning", raised)
check("blackhole fetch bounded (<10s for a 2s cap)", elapsed < 10,
      f"elapsed={elapsed:.1f}s")

print("── fetch_gnews_rss degrades to [] on timeout, never raises ──")
with mock.patch.object(
        mod, "_fetch_bytes",
        side_effect=subprocess.TimeoutExpired(cmd="curl", timeout=30)):
    t0 = time.monotonic()
    items = mod.fetch_gnews_rss("San Jose")
    elapsed = time.monotonic() - t0
check("timeout returns []", items == [], f"items={items}")
check("timeout path is immediate", elapsed < 5, f"elapsed={elapsed:.1f}s")

print("── main(): hanging RSS still completes, writes, exits clean ──")
fake_clusters = [
    {"id": "a", "label": "Alpha, AA", "aliases": ["Alpha"],
     "query_cities": ["Alpha"], "state": "CA", "anchor": "Alpha",
     "block": []},
    {"id": "b", "label": "Beta, BB", "aliases": ["Beta"],
     "query_cities": ["Beta"], "state": "CA", "anchor": "Beta",
     "block": []},
]
with tempfile.TemporaryDirectory() as td:
    out_path = os.path.join(td, "local-news.json")
    arts = os.path.join(td, "articles")
    os.mkdir(arts)

    def slow_fetch(*a, **k):
        time.sleep(5)  # every RSS fetch crawls
        return []

    with mock.patch.object(mod, "load_clusters", lambda: fake_clusters), \
            mock.patch.object(mod, "ARTICLES_DIR", arts), \
            mock.patch.object(mod, "OUT_PATH", out_path), \
            mock.patch.object(mod, "fetch_gnews_rss", slow_fetch), \
            mock.patch.object(mod, "GLOBAL_RSS_BUDGET_S", 3), \
            mock.patch.object(mod, "RSS_DELAY_S", 0):
        t0 = time.monotonic()
        rc = mod.main()
        elapsed = time.monotonic() - t0
    check("main returns cleanly (None -> exit 0)", rc is None, f"rc={rc}")
    check("main bounded despite slow fetches (<30s)", elapsed < 30,
          f"elapsed={elapsed:.1f}s")
    check("output file written on the degraded path",
          os.path.exists(out_path))

print(f"\n{'ALL PASS' if not FAILURES else f'{len(FAILURES)} FAILURES: {FAILURES}'}")
sys.exit(1 if FAILURES else 0)
