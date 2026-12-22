#!/usr/bin/env python3
"""Tests for flag_quarantine.py and the reel-distribution dedupe
helpers in reel-distribute-social.py (Phase 2 hardening, 2026-12-22).

flag_quarantine: refresh() builds .state/flagged-articles.json from
synthetic review reports — flag on most-recent score < 5, clear on a
later score >= 5, manual clear file, slug + article-id lookup, CLI
exit codes.

reel dedupe: (channel, kind, slug) — plus reel_id — must count as
already staged when the entry is in the live queue, in the
hand-parked FB file, or recorded as distributed in
reel-distribution.json. Pure-function level; no network.

Run: python3 -u -m unittest test_flag_quarantine -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("SUPABASE_URL", "https://example.invalid")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.modules.setdefault("reel_publish", mock.MagicMock())

import flag_quarantine as fq  # noqa: E402


def _load(mod_name, filename):
    path = os.path.join(_HERE, filename)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


rds = _load("reel_distribute_social", "reel-distribute-social.py")


def report_item(slug, score, article_id=None):
    return {"id": article_id or f"id-{slug}", "slug": slug,
            "headline": slug, "llm_review": {"quality_score": score}}


class FlagQuarantineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = self._tmp.name
        self.reports = os.path.join(root, "reports")
        self.state_dir = os.path.join(root, ".state")
        os.makedirs(self.reports)
        os.makedirs(self.state_dir)
        self._saved = (fq.REPORTS_DIR, fq.STATE_DIR, fq.STATE_FILE,
                       fq.MANUAL_CLEAR_FILE)
        fq.REPORTS_DIR = self.reports
        fq.STATE_DIR = self.state_dir
        fq.STATE_FILE = os.path.join(self.state_dir,
                                     "flagged-articles.json")
        fq.MANUAL_CLEAR_FILE = os.path.join(
            self.state_dir, "flagged-articles-manual-clear.json")

    def tearDown(self):
        (fq.REPORTS_DIR, fq.STATE_DIR, fq.STATE_FILE,
         fq.MANUAL_CLEAR_FILE) = self._saved
        self._tmp.cleanup()

    def write_report(self, stamp, items):
        path = os.path.join(self.reports, f"review-{stamp}.json")
        with open(path, "w") as f:
            json.dump(items, f)
        return path

    def test_flag_below_five(self):
        self.write_report("20261201-0100",
                          [report_item("bad-one", 4, "uuid-1"),
                           report_item("good-one", 7, "uuid-2")])
        state = fq.refresh()
        self.assertIn("bad-one", state)
        self.assertNotIn("good-one", state)
        entry = state["bad-one"]
        self.assertEqual(entry["score"], 4)
        self.assertEqual(entry["flagged_at"], "2026-12-01")
        self.assertEqual(entry["report_file"], "review-20261201-0100.json")
        self.assertEqual(entry["article_id"], "uuid-1")
        self.assertFalse(entry["cleared"])
        self.assertTrue(fq.is_flagged(slug="bad-one"))
        self.assertFalse(fq.is_flagged(slug="good-one"))
        self.assertEqual(fq.flagged_slugs(), {"bad-one"})

    def test_later_passing_score_clears(self):
        self.write_report("20261201-0100", [report_item("fixed", 3)])
        self.write_report("20261202-0100", [report_item("fixed", 6)])
        state = fq.refresh()
        self.assertNotIn("fixed", state)
        self.assertFalse(fq.is_flagged(slug="fixed"))

    def test_later_low_score_reflags(self):
        self.write_report("20261201-0100", [report_item("relapse", 8)])
        self.write_report("20261202-0100", [report_item("relapse", 4)])
        self.assertTrue(fq.is_flagged(slug="relapse"))

    def test_manual_clear(self):
        self.write_report("20261201-0100", [report_item("pardoned", 2)])
        with open(fq.MANUAL_CLEAR_FILE, "w") as f:
            json.dump(["pardoned"], f)
        state = fq.refresh()
        self.assertNotIn("pardoned", state)
        self.assertFalse(fq.is_flagged(slug="pardoned"))

    def test_lookup_by_article_id(self):
        self.write_report("20261201-0100",
                          [report_item("by-id", 4, "uuid-xyz")])
        fq.refresh()
        self.assertTrue(fq.is_flagged(article_id="uuid-xyz"))
        self.assertFalse(fq.is_flagged(article_id="uuid-other"))
        self.assertFalse(fq.is_flagged())

    def test_string_llm_review_and_dict_report(self):
        # llm_review stored as a string repr; report as a dict.
        item = {"id": "uuid-s", "slug": "stringy",
                "llm_review": "{'quality_score': 3, 'suggestions': []}"}
        path = os.path.join(self.reports, "review-20261203-0100.json")
        with open(path, "w") as f:
            json.dump({"articles": [item]}, f)
        fq.refresh()
        self.assertTrue(fq.is_flagged(slug="stringy"))

    def test_corrupt_report_skipped(self):
        path = os.path.join(self.reports, "review-20261201-0100.json")
        with open(path, "w") as f:
            f.write("not json at all")
        self.write_report("20261202-0100", [report_item("survivor", 4)])
        state = fq.refresh()
        self.assertIn("survivor", state)

    def test_state_file_written_and_idempotent(self):
        self.write_report("20261201-0100", [report_item("once", 4)])
        first = fq.refresh()
        second = fq.refresh()
        self.assertEqual(first, second)
        with open(fq.STATE_FILE) as f:
            self.assertEqual(json.load(f), first)

    def test_lazy_refresh_picks_up_newer_report(self):
        self.write_report("20261201-0100", [report_item("early", 9)])
        fq.refresh()
        self.assertFalse(fq.is_flagged(slug="early"))
        self.write_report("20261205-0100", [report_item("early", 4)])
        # No explicit refresh: is_flagged must notice the newer report.
        self.assertTrue(fq.is_flagged(slug="early"))

    def test_cli_check_exit_codes(self):
        self.write_report("20261201-0100", [report_item("bad-one", 4)])
        fq.refresh()
        self.assertEqual(fq.main(["check", "bad-one"]), 3)
        self.assertEqual(fq.main(["check", "never-reviewed"]), 0)

    def test_filter_unflagged_logs_skips(self):
        self.write_report("20261201-0100", [report_item("bad-one", 4)])
        fq.refresh()
        rows = [{"slug": "bad-one", "id": "id-bad-one"},
                {"slug": "fine-one", "id": "id-fine"}]
        logs = []
        kept = fq.filter_unflagged(rows, log=logs.append,
                                   context="newsletter")
        self.assertEqual([r["slug"] for r in kept], ["fine-one"])
        self.assertEqual(len(logs), 1)
        self.assertIn("flagged score<5", logs[0])
        self.assertIn("bad-one", logs[0])


class ReelDedupeTest(unittest.TestCase):
    def test_staged_entry_keys_cover_slug_and_reel_id(self):
        keys = rds.staged_entry_keys([
            {"channel": "facebook", "kind": "reel_draft",
             "slug": "some-slug", "reel_id": "vid1"},
            {"channel": "threads", "kind": "article_post",
             "slug": "other-slug"},
        ])
        self.assertIn(("facebook", "reel_draft", "some-slug"), keys)
        self.assertIn(("facebook", "reel_draft", "vid1"), keys)
        self.assertIn(("threads", "article_post", "other-slug"), keys)

    def test_parked_entry_blocks_restage(self):
        parked = [{"channel": "facebook", "kind": "reel_draft",
                   "slug": "parked-slug", "reel_id": "vidP"}]
        seen = rds.staged_entry_keys(parked)
        self.assertTrue(rds.already_staged(
            seen, "facebook", "reel_draft", slug="parked-slug"))
        self.assertTrue(rds.already_staged(
            seen, "facebook", "reel_draft", reel_id="vidP"))
        # Different kind/channel/slug is NOT blocked.
        self.assertFalse(rds.already_staged(
            seen, "facebook", "article_post", slug="parked-slug"))
        self.assertFalse(rds.already_staged(
            seen, "threads", "reel_draft", slug="parked-slug"))
        self.assertFalse(rds.already_staged(
            seen, "facebook", "reel_draft", slug="fresh-slug"))

    def test_distributed_state_blocks_restage(self):
        state = {
            "vidFB": {"fb_draft_id": "123"},
            "vidIG": {"ig_done": True, "ig_result": "x"},
            "vidTH": {"threads_post_id": "t-1"},
            "vidNone": {},
        }
        keys = rds.distributed_entry_keys(state)
        self.assertIn(("facebook", "reel_draft", "vidFB"), keys)
        self.assertIn(("instagram", "reel_post", "vidIG"), keys)
        self.assertIn(("threads", "reel_post", "vidTH"), keys)
        self.assertNotIn(("facebook", "reel_draft", "vidNone"), keys)
        self.assertTrue(rds.already_staged(
            keys, "facebook", "reel_draft", reel_id="vidFB"))

    def test_load_parked_entries(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "parked.json")
            with open(path, "w") as f:
                json.dump({"entries": [{"channel": "facebook",
                                        "kind": "reel_draft",
                                        "slug": "s1"}]}, f)
            entries = rds.load_parked_entries(path)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["slug"], "s1")
            self.assertEqual(rds.load_parked_entries(
                os.path.join(root, "missing.json")), [])


if __name__ == "__main__":
    unittest.main()
