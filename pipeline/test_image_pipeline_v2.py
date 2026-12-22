#!/usr/bin/env python3
"""Tests for the Phase 2 shadow image pipeline:
visual_search_record, image_source_routes, image_rights gating,
fotocorp_provider budget ceiling + disabled state, and scorer
REUSE (the Phase 1 image_event_match rubric via the new record —
no second scorer exists).

Plain asserts in the style of test_image_event_match.py.
Run: python3 -u test_image_pipeline_v2.py
"""
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAILURES = []
N = [0]


def check(name, got, want):
    N[0] += 1
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    if not ok:
        FAILURES.append(name)


def check_raises(name, fn):
    N[0] += 1
    try:
        fn()
    except Exception as e:
        print(f"  PASS {name}: raised {type(e).__name__}")
        return
    print(f"  FAIL {name}: no exception raised")
    FAILURES.append(name)


def load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(
        mod_name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


vsr = load("visual_search_record", "visual_search_record.py")
routes = load("image_source_routes", "image_source_routes.py")
rights = load("image_rights", "image_rights.py")
foto = load("fotocorp_provider", "fotocorp_provider.py")
iem = load("image_event_match", "image_event_match.py")

TMP = tempfile.mkdtemp(prefix="imgv2-test-")
os.environ["IMAGE_RIGHTS_PATH"] = os.path.join(TMP, "rights.jsonl")
os.environ["FOTOCORP_STATE_PATH"] = os.path.join(TMP, "foto.json")
os.environ.pop("FOTOCORP_ENABLED", None)

# ── visual search record: date discipline ────────────────────────
art = {
    "id": "test-1", "slug": "gill-kohli-test",
    "headline": "Gill and Kohli Star as India Beat Sri Lanka in Ahmedabad",
    "category": "sports",
    "body": ("<p>India beat Sri Lanka by 5 wickets on December 20, "
             "2026 at the Narendra Modi Stadium in Ahmedabad. "
             "Shubman Gill scored 112 and Virat Kohli 88.</p>"),
    "published_at": "2026-12-22T10:00:00Z",
    "sources": [{"name": "BCCI", "url": "https://www.bcci.tv/news"}],
    "image_entities": [],
}
rec = vsr.build_record(art)
check("record event_date is the match date, not publish date",
      rec["event_date"]["start"], "2026-12-20")
check("record publication_date kept separate",
      rec["publication_date"], "2026-12-22")
check("record people include Gill",
      any("Gill" in p for p in rec["people"]), True)
check("record teams from match identifier",
      rec["teams"], ["India", "Sri Lanka"])
check("record source_urls carried", rec["source_urls"],
      ["https://www.bcci.tv/news"])
check("record official_domains include bcci.tv route",
      "bcci.tv" in rec["official_domains"], True)
check("record not sensitive", rec["sensitive_content"], False)

sad = dict(art, headline="Three Killed in Highway Crash Near Pune",
           body="<p>Three people were killed in a crash on "
                "December 21, 2026.</p>")
check("sensitive story flagged",
      vsr.build_record(sad)["sensitive_content"], True)

# ── scorer reuse: Phase 1 rubric via the new record ──────────────
er = rec["_event_record"]
good = {"img_url": "https://www.bcci.tv/img/gill.jpg",
        "source_name": "official_discovery",
        "title": "Shubman Gill celebrates his century, India vs "
                 "Sri Lanka, Ahmedabad, December 20, 2026",
        "capture_date": "2026-12-20"}
res_good = iem.classify_candidate(er, good, art)
check("correct event photo is not unsuitable",
      res_good["visual_class"] != "unsuitable", True)
check("correct event photo scores >= 60", res_good["score"] >= 60, True)
wrong = {"img_url": "https://example.com/x.jpg",
         "source_name": "source_og",
         "title": "Pakistan vs Australia, Melbourne, 2019",
         "capture_date": "2019-03-01"}
res_wrong = iem.classify_candidate(er, wrong, art)
check("wrong match/date photo is unsuitable (hard conflict)",
      res_wrong["visual_class"], "unsuitable")

# ── routes: registry cross-checks ────────────────────────────────
check("BCCI is discovery-only (no assumed republication)",
      routes.rights_for_domain("https://www.bcci.tv/gallery"), "discovery_only")
check("USCIS is rehost_ok (federal PD)",
      routes.rights_for_domain("https://www.uscis.gov/news"), "rehost_ok")
check("Canada PM is unknown (registry trap, never assumed open)",
      routes.rights_for_domain("https://pm.gc.ca/en/news"), "unknown")
check("YouTube is embed-only",
      routes.rights_for_domain("https://www.youtube.com/watch?v=x"), "embed_only")
check("X is embed-only",
      routes.rights_for_domain("https://x.com/a/status/1"), "embed_only")
check("unknown domain defaults unknown",
      routes.rights_for_domain("https://random-blog.example/img"), "unknown")
check("immigration routes include travel.state.gov",
      "travel.state.gov" in routes.domains_for_category("immigration"), True)

# ── rights gating (spec §9) ──────────────────────────────────────
r_unknown = rights.record_rights(provider="test",
                                 original_asset_url="https://x.example/a.jpg")
check("default rights status is unknown",
      r_unknown["rights_status"], "unknown")
check("unknown rights are never publishable",
      rights.is_publishable(r_unknown, "article"), False)

r_pd = rights.record_rights(
    provider="dvids", original_asset_url="https://dvidshub.net/b.jpg",
    rights_status="verified_public_domain", article_allowed=True,
    archive_allowed=True)
check("PD without human review is not publishable",
      rights.is_publishable(r_pd, "article"), False)
r_pd2 = rights.record_rights(
    provider="dvids", original_asset_url="https://dvidshub.net/b.jpg",
    rights_status="verified_public_domain", article_allowed=True,
    reviewed_by="editor")
check("PD + placement + reviewer is publishable",
      rights.is_publishable(r_pd2, "article"), True)
check("PD without the placement flag is not publishable",
      rights.is_publishable(r_pd2, "newsletter"), False)
r_exp = rights.record_rights(
    provider="wire", original_asset_url="https://w.example/c.jpg",
    rights_status="licensed", article_allowed=True,
    expiration_date="2020-01-01", reviewed_by="editor")
check("expired licence is not publishable",
      rights.is_publishable(r_exp, "article"), False)
r_embed = rights.record_rights(
    provider="x", original_asset_url="https://x.com/p.jpg",
    rights_status="official_embed_only")
check("embed-only never clears a file placement",
      rights.is_publishable(r_embed, "article"), False)
check("embed-only clears the embed placement",
      rights.is_publishable(r_embed, "embed"), True)

# ── fotocorp: disabled + budget ceiling (§6, §13) ────────────────
check("fotocorp disabled by default", foto.is_enabled(), False)
check_raises("placements refused while disabled",
             lambda: foto.record_placement("FC-1", "some-slug"))
st = foto.budget_status()
check("default committed spend is zero", st["committed_inr"], 0)
check("ceiling is INR 5000", st["ceiling_inr"], 5000.00)
foto.record_commitment(5000, "monthly subscription (hypothetical)",
                       month="2099-01")
st = foto.budget_status("2099-01")
check("commitment at ceiling leaves zero remaining",
      st["remaining_inr"], 0)
check_raises("any further commitment over ceiling rejected",
             lambda: foto.record_commitment(1, "extra", month="2099-01"))
check_raises("unknown final price rejected",
             lambda: foto.record_commitment(None, "mystery",
                                            final_price_known=False,
                                            month="2099-02"))
check_raises("non-tax-inclusive price rejected",
             lambda: foto.record_commitment(100, "pre-tax quote",
                                            includes_taxes=False,
                                            month="2099-02"))
check_raises("usage over ceiling rejected",
             lambda: foto.record_usage(5001, "invoice", month="2099-03"))
ok_use = foto.record_usage(4999, "invoice within ceiling",
                           month="2099-03")
check("usage within ceiling recorded", ok_use["spent_inr"], 4999)
rec_asset = foto.record_asset_reference(
    "FC-TEST-1", photographer="A. Photographer",
    license_evidence="editor-recorded reference")
check("asset reference bookkeeping works while disabled",
      rec_asset["asset_ref"], "FC-TEST-1")

# ── shadow runner rights derivation ──────────────────────────────
shadow = load("image_pipeline_v2_shadow", "image_pipeline_v2_shadow.py")
check("YouTube thumbnail host is embed-only, never a file",
      shadow.derive_rights({"img_url": "https://i.ytimg.com/vi/abc/maxresdefault.jpg"}),
      "official_embed_only")
check("PIB candidate is pending_review (no explicit licence text)",
      shadow.derive_rights({"img_url": "https://www.pib.gov.in/photo.jpg"}),
      "pending_review")
check("DVIDS candidate is verified_public_domain",
      shadow.derive_rights({"img_url": "https://www.dvidshub.net/image/x.jpg"}),
      "verified_public_domain")
check("random blog candidate stays unknown",
      shadow.derive_rights({"img_url": "https://blog.example/x.jpg"}),
      "unknown")

print(f"\n{N[0]} checks, {len(FAILURES)} failures")
if FAILURES:
    print("FAILED:", FAILURES)
    sys.exit(1)
print("ALL PASS")
