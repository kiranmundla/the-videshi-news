#!/usr/bin/env python3
"""
test_picture_pass_dec16_regressions.py — regression battery for
the 2026-12-17 picture-pass producer fix (enrichment audit
2026-12-16, items a–e). The reviewer stripped NINE wrong inlines
on 2026-12-16 alone; every one of them entered through a hole
the identity route left open:

  (b) depicts candidates carried NO subject-presentation test
      for companies/orgs, and the place arm counted a trailing
      location adjunct as subjecthood — the Equatex Zurich
      office placed as 'Infosys', the Avukana Buddha statue
      placed in two Sri Lanka articles.
  (d) the registry entry for 'Wayne County' was auto-resolved
      to MICHIGAN from an Ohio article and then sourced a
      Detroit courtroom photo and a Georgia lynching-coverage
      photo into the Ohio measles story.
  (c) reviewer removals were never written back — stripped
      files were re-placed by later runs (the Dec 2–4
      Diwan-i-Khas loop; Equatex and Avukana were each placed,
      stripped and placed again).
  (a) build_caption appended a body sentence on a SINGLE
      depicted-subject token — the Nov 28 splice corpus (a G7
      photo captioned with a Biarritz sentence via 'summit';
      an Iraq article's beach photo captioned via 'beach'; a
      chip-plant photo captioned with an Nvidia sentence; a
      Bengaluru photo captioned with a Hyderabad sentence).

The Dec 16 cases replay with the REAL Commons evidence
(title / description / categories / dimensions / license as
fetched from the file pages on 2026-12-16). The Nov 28 cases
replay as build_caption fixtures: the originals entered via
open-search-era routes that no longer exist, so the battery
pins the caption MECHANISM that spliced them — a
single-token match whose sentence introduces another resolved
place/entity must no longer be appended.

Every wrong file must now be REJECTED and every verified
keeper from the same articles must still be ACCEPTED. All
network is stubbed; the search seams raise. Run:
  python3 test_picture_pass_dec16_regressions.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import article_picture_pass as P
import entity_resolve as ER
import image_ledger as IL

FAILS = []


def check(name, cond, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def check_eq(name, got, want):
    check(name, got == want, f"got {got!r}, want {want!r}")


def commons_page(title, w, h, license_short="CC BY-SA 4.0",
                 desc="", cats="", artist="A Photographer",
                 mime="image/jpeg", size=None, url=None):
    info = {
            "url": url or
                   "https://upload.wikimedia.org/wikipedia/commons/"
                   + title.replace("File:", "").replace(" ", "_"),
            "width": w, "height": h, "mime": mime,
            "descriptionurl": "https://commons.wikimedia.org/wiki/"
                              + title.replace(" ", "_"),
            "extmetadata": {
                "LicenseShortName": {"value": license_short},
                "UsageTerms": {"value": license_short},
                "ImageDescription": {"value": desc},
                "Categories": {"value": cats},
                "Artist": {"value": artist},
            },
    }
    if size is not None:
        info["size"] = size
    return {"title": title, "imageinfo": [info]}


def identity_net(resolutions=None, depicts_by_qid=None,
                 pages_by_title=None, items_by_qid=None,
                 cache=None):
    calls = {"search": [], "resolve": [], "file_info": []}

    def _boom_search(q, limit=10):
        calls["search"].append(q)
        raise AssertionError(
            "open Commons search consulted by the inline route")

    def _boom_brave(q, n=8):
        calls["search"].append(q)
        raise AssertionError(
            "Brave discovery consulted by the inline route")

    def resolve(name, context=""):
        calls["resolve"].append(name)
        return (resolutions or {}).get(name)

    def file_info(title):
        calls["file_info"].append(title)
        return (pages_by_title or {}).get(title)

    net = {
        "commons_search": _boom_search,
        "brave_links": _boom_brave,
        "fetch_text": lambda url, timeout=15: "",
        "commons_file_info": file_info,
        "verify_url": lambda url: {"ok": True, "width": 2400},
        "person_cache": lambda name: (cache or {}).get(name),
        "download_verify": lambda url, dest: [2400, 1500],
        "resolve_entity": resolve,
        "depicts": lambda qid, limit=10:
            (depicts_by_qid or {}).get(qid, []),
        "wikidata_item": lambda qid: (items_by_qid or {}).get(qid),
    }
    return net, calls


def run_inlines(article, ents, net, want=3):
    rec = {"ledger": [], "notes": []}
    picks = P._source_inlines(article, ents, "", net, want, set(),
                              rec, lambda *a: None)
    return picks, rec


def resolution(name, qid, type_="other", method="registry",
               p18=None, blocked=(), aliases=(),
               confidence="high", notes=""):
    return {"name": name, "aliases": list(aliases), "qid": qid,
            "p18_file": p18, "type": type_, "method": method,
            "confidence": confidence,
            "blocked_files": list(blocked), "notes": notes}


def ent(name, kind="org/place", sourceable=True,
        source="headline"):
    return {"name": name, "kind": kind, "source": source,
            "sourceable": sourceable}


# ══ (b) Dec 16 case 1: Infosys / Equatex (org depicts arm) ══════
print("Dec 16 — Infosys: Equatex Zurich office (org depicts)")
EQUATEX = ("File:Equatex, Vulkanstrasse 106 Zurich "
           "(Ank Kumar).jpg")
EQUATEX_PAGE = commons_page(
    EQUATEX, 4032, 3024,
    desc="Equatex Vulkanstrasse 106 Zurich (Ank Kumar)",
    cats="Taken with LG K10|Exteriors of Equatex|Vulkanstrasse "
         "(Zürich)|Office buildings in Zurich|Infosys Zurich|"
         "Office buildings in Switzerland",
    artist="Ank Kumar")
INFY_P18 = "File:Infosys (4911287704).jpg"
INFY_P18_PAGE = commons_page(
    INFY_P18, 3264, 1840, desc="Infosys",
    cats="Infosys|Infosys Bangalore pyramid")
INFY_ART = {
    "headline": "Infosys Imposes Six-Hour Office Attendance "
                "Rule From January 2027",
    "body": "<p>Infosys has told employees the new attendance "
            "rule takes effect in January.</p>",
    "category": "technology",
    "slug": "infosys-six-hour-office-attendance-rule-january-2027"}
net, _ = identity_net(
    resolutions={"Infosys": resolution(
        "Infosys", "Q26989", type_="company", p18=INFY_P18)},
    depicts_by_qid={"Q26989": [{"title": EQUATEX}]},
    pages_by_title={EQUATEX: EQUATEX_PAGE, INFY_P18: INFY_P18_PAGE})
picks, rec = run_inlines(
    INFY_ART, [ent("Infosys", source="image_entities")], net)
check("the Equatex Zurich office is NOT placed as an Infosys "
      "inline (depicts subject-presentation test, org arm)",
      not any("Equatex" in p["title"] for p in picks),
      str([p["title"] for p in picks]))
check("keeper: Infosys's own P18 still sources",
      any(p["title"] == INFY_P18 for p in picks),
      str([p["title"] for p in picks]))
check("the Equatex rejection is ledgered as a "
      "subject-presentation failure",
      any("Equatex" in (r.get("candidate") or "")
          and "subject-presentation" in r.get("reason", "")
          for r in rec["ledger"]))

# ══ (b) Dec 16 case 2: IPL auction — Sri Lanka depicts ══════════
print("Dec 16 — IPL auction: Sri Lanka depicts (place adjunct)")
AVUKANA = "File:Buda de Avukana - 02.jpg"
AVUKANA_PAGE = commons_page(
    AVUKANA, 3456, 5184,
    desc="Avukana Buddha statue, Sri Lanka.",
    cats="Avukana Buddha Statue|Buddha statues in Sri Lanka|"
         "Buddha statues with other elements",
    artist="Shazni Hirzallah")
CPA = "File:CPA IMG 2740 (15410178475).jpg"
CPA_PAGE = commons_page(
    CPA, 5184, 3456, license_short="CC BY 2.0",
    desc="IMG_2740 / Sri Lankan military and intelligence "
         "personnel film and photograph witnesses giving before "
         "the Presidential Commission of Inquiry into Serious "
         "Violations of Human Rights, in Poonakary, Sri Lanka "
         "on 29 September 2014.",
    cats="People of Kilinochchi District|Sri Lanka Army|"
         "Military of Sri Lanka",
    artist="Casebook")
SL_RES = resolution("Sri Lanka", "Q854", type_="place")
SL_ITEM = {"description": "island country in South Asia",
           "located_in": [], "country": "Sri Lanka"}
IPL_ART = {
    "headline": "IPL 2027 Auction: Pathirana Fetches Record "
                "Rs 28 Crore",
    "body": "<p>Sri Lanka pacer Matheesha Pathirana became "
            "the story of the auction on Tuesday.</p>",
    "category": "sports", "slug": "ipl-2027-auction-pathirana"}
net, _ = identity_net(
    resolutions={"Sri Lanka": SL_RES},
    depicts_by_qid={"Q854": [{"title": AVUKANA},
                             {"title": CPA}]},
    pages_by_title={AVUKANA: AVUKANA_PAGE, CPA: CPA_PAGE},
    items_by_qid={"Q854": SL_ITEM})
picks, rec = run_inlines(
    IPL_ART, [ent("Sri Lanka", source="body")], net)
check_eq("neither Sri Lanka depicts file is placed in the "
         "IPL auction article (trailing adjunct is not "
         "subjecthood)", picks, [])

# ══ (b) Dec 16 case 3: Rohit ODI — Avukana again + keeper ═══════
print("Dec 16 — Rohit ODI: Avukana rejected, Sharma keeper kept")
SHARMA = "File:2015 CWC I v UAE 02-28 Sharma (01) (cropped).JPG"
SHARMA_PAGE = commons_page(
    SHARMA, 1258, 993,
    desc="Rohit Sharma batting for India against United Arab "
         "Emirates during their 2015 Cricket World Cup match "
         "at the WACA Ground in Perth, Australia, during the "
         "2015 Cricket World Cup.",
    cats="2015 Cricket World Cup Match 21|Rohit Sharma in "
         "cricket field|Cricket at the 2015 Cricket World Cup",
    artist="NAPARAZZI")
ROHIT_ART = {
    "headline": "Rohit Sharma's 179 Powers India to 96-Run "
                "Win Over Sri Lanka in Second ODI",
    "body": "<p>Rohit Sharma hit 179 as India beat Sri Lanka "
            "by 96 runs in the second ODI.</p>",
    "category": "sports",
    "slug": "rohit-sharma-179-india-beat-sri-lanka-96-runs-second-od"}
net, _ = identity_net(
    resolutions={
        "Rohit Sharma": resolution("Rohit Sharma", "Q-TEST-ROHIT",
                                   type_="person"),
        "Sri Lanka": SL_RES},
    depicts_by_qid={"Q-TEST-ROHIT": [{"title": SHARMA}],
                    "Q854": [{"title": AVUKANA}]},
    pages_by_title={SHARMA: SHARMA_PAGE, AVUKANA: AVUKANA_PAGE},
    items_by_qid={"Q854": SL_ITEM})
picks, rec = run_inlines(
    ROHIT_ART,
    [ent("Rohit Sharma", kind="person"),
     ent("Sri Lanka", source="headline")], net)
check("the Avukana statue is NOT placed in the Rohit ODI "
      "article", not any("Avukana" in p["title"] for p in picks),
      str([p["title"] for p in picks]))
check("keeper: the verified Rohit Sharma depicts file still "
      "sources", any(p["title"] == SHARMA for p in picks),
      str([p["title"] for p in picks]))

# ══ (b)+(d) Dec 16 case 4: Ohio — Wayne County ══════════════════
print("Dec 16 — Ohio measles: Wayne County (registry poisoning)")
LILY = ("File:Lily Chin is comforted by relatives after a court "
        "hearing in Detroit, April 30, 1983.jpg")
LILY_PAGE = commons_page(
    LILY, 1388, 2092, license_short="Public domain",
    desc="Lily Chin is comforted by relatives after the court "
         "hearing of Ronald Ebens and Michael Nitz. Ebens and "
         "Nitz were on trial for the killing of her son, Vincent "
         "Chin. Vincent Chin was beaten to death by the two men "
         "in Highland Park, Michigan. She is pictured in the "
         "courtroom of Wayne County Circuit Court Judge Charles "
         "Kaufman, April 30, 1983.",
    cats="Vincent Chin|Lily Chin|People of Wayne County, "
         "Michigan|Murder of Vincent Chin|1983 in Michigan")
BYRD = ("File:News coverage of the Lynching of William Byrd in "
        "Brentwood, Wayne County, GA, 1922.jpg")
BYRD_PAGE = commons_page(
    BYRD, 1600, 1035, license_short="Public domain",
    desc="News coverage of the Lynching of William Byrd",
    cats="Wayne County, Georgia|Lynchings in Georgia "
         "(U.S. state)|Brentwood, Georgia|1922 newspapers")
WOOSTER = "File:Wayne County Courthouse Wooster 052017.jpg"
WOOSTER_PAGE = commons_page(
    WOOSTER, 4032, 3024,
    desc="Wayne County Courthouse in Wooster, Ohio.",
    cats="Wayne County Courthouse (Wooster, Ohio)|National "
         "Register of Historic Places in Wayne County, Ohio")
OHIO_ART = {
    "id": "ohio-measles-art",
    "headline": "Ohio Reports First Measles Death in Decades "
                "as US Cases Pass 7,800",
    "body": "<p>An unvaccinated 17-year-old in Wayne County, "
            "Ohio, has died of measles complications, the Ohio "
            "Department of Health announced.</p><p>It is the "
            "18th measles-associated death reported by US state "
            "health departments this year.</p>",
    "category": "news",
    "slug": "ohio-first-measles-death-decades-us-cases-7828"}
OHIO_ITEM = {"description": "county in Ohio, United States",
             "located_in": ["Ohio"], "country": "United States"}
OHIO_PAGES = {LILY: LILY_PAGE, BYRD: BYRD_PAGE,
              WOOSTER: WOOSTER_PAGE}
OHIO_DEPICTS = {"Q403184": [{"title": LILY}, {"title": BYRD}]}
# Variant A: the corrected registry resolution (both stripped
# files in blocked_files, as removal feedback recorded them).
net, _ = identity_net(
    resolutions={"Wayne County": resolution(
        "Wayne County", "Q403184", type_="place", p18=WOOSTER,
        blocked=[ER.file_key(LILY), ER.file_key(BYRD)],
        aliases=["Wayne County", "Wayne County, Ohio",
                 "Wayne County, OH"])},
    depicts_by_qid=OHIO_DEPICTS, pages_by_title=OHIO_PAGES,
    items_by_qid={"Q403184": OHIO_ITEM})
picks, rec = run_inlines(
    OHIO_ART, [ent("Wayne County", source="body")], net)
check("with the corrected registry entry, neither wrong "
      "Wayne County file is placed",
      [p["title"] for p in picks] == [WOOSTER],
      str([p["title"] for p in picks]))
# Variant B: no blocklist — the gates alone must still refuse
# both (subject-presentation for the Detroit courtroom photo,
# whose own first sentence never names the county; locality
# for the Georgia file, whose categories place it in Georgia).
net, _ = identity_net(
    resolutions={"Wayne County": resolution(
        "Wayne County", "Q403184", type_="place", p18=WOOSTER,
        aliases=["Wayne County", "Wayne County, Ohio",
                 "Wayne County, OH"])},
    depicts_by_qid=OHIO_DEPICTS, pages_by_title=OHIO_PAGES,
    items_by_qid={"Q403184": OHIO_ITEM})
picks, rec = run_inlines(
    OHIO_ART, [ent("Wayne County", source="body")], net)
check("even with an empty blocklist, the gates alone refuse "
      "both wrong files and keep the Wooster courthouse P18",
      [p["title"] for p in picks] == [WOOSTER],
      str([p["title"] for p in picks]))

# ══ (b) Dec 16 case 5: Google FTC watercolor ════════════════════
print("Dec 16 — Google FTC: Dutch farm-wagon watercolor")
BOEREN = ("File:Boerenwagen, van achteren gezien, "
          "RP-T-1952-254.jpg")
BOEREN_PAGE = commons_page(
    BOEREN, 4576, 4526, license_short="CC0",
    desc="Identificatie Titel(s): Boerenwagen, van achteren "
         "gezien Objecttype: tekening aquarel materiaal papier",
    cats="Watercolor paintings in the Rijksmuseum Amsterdam|"
         "Drawings by Simon Andreas Krausz",
    artist="Simon Andreas Krausz")
GOOGLE_ART = {
    "headline": "Google Agrees to $1 Billion FTC Settlement "
                "Over Gemini Use in Schools",
    "body": "<p>Google will pay $1 billion to settle FTC "
            "claims over Gemini in classrooms.</p>",
    "category": "technology",
    "slug": "google-1-billion-ftc-settlement-gemini-children-schools"}
net, _ = identity_net(
    resolutions={"Google": resolution("Google", "Q95",
                                      type_="company")},
    depicts_by_qid={"Q95": [{"title": BOEREN}]},
    pages_by_title={BOEREN: BOEREN_PAGE})
picks, rec = run_inlines(
    GOOGLE_ART, [ent("Google", source="image_entities")], net)
check_eq("the Rijksmuseum watercolor is NOT placed as a "
         "Google inline (no subject presentation anywhere in "
         "its evidence)", picks, [])


# ══ (d) resolver hygiene: Wayne County disambiguation ═══════════
print("resolver — Wayne County context disambiguation")
OHIO_CTX = ("Ohio Reports First Measles Death in Decades as "
            "US Cases Pass 7,800. An unvaccinated 17-year-old "
            "in Wayne County, Ohio, has died of measles "
            "complications, announced by the Ohio Department "
            "of Health on Sunday.")
DETROIT_CTX = ("Detroit officials in Wayne County announced a "
               "new transit plan for Michigan riders on Monday.")
r = ER.resolve("Wayne County", OHIO_CTX)
check("bare 'Wayne County' in an Ohio context resolves to "
      "the OHIO county (Q403184), not Michigan",
      r and r["qid"] == "Q403184",
      str(r and (r["qid"], r["method"])))
check("the Ohio resolution carries both stripped files in "
      "blocked_files",
      r and ER.file_key(LILY) in
      {ER.file_key(b) for b in r["blocked_files"]}
      and ER.file_key(BYRD) in
      {ER.file_key(b) for b in r["blocked_files"]},
      str(r and r["blocked_files"]))
r = ER.resolve("Wayne County", DETROIT_CTX)
check("bare 'Wayne County' in a Detroit/Michigan context "
      "resolves to Q195664",
      r and r["qid"] == "Q195664",
      str(r and (r["qid"], r["method"])))
r = ER.resolve("Wayne County, Michigan", DETROIT_CTX)
check("explicit 'Wayne County, Michigan' resolves to Q195664",
      r and r["qid"] == "Q195664")
r = ER.resolve("Wayne County, Georgia",
               "The Jesup, Georgia council met on Tuesday.")
check("explicit 'Wayne County, Georgia' resolves to Q491762",
      r and r["qid"] == "Q491762")
check("state-contradiction detector fires on a Michigan "
      "description against an Ohio context",
      bool(ER._state_contradiction(
          "county in Michigan, United States", OHIO_CTX)))
check("state-contradiction detector stays silent when the "
      "description's state matches the context",
      not ER._state_contradiction(
          "county in Ohio, United States", OHIO_CTX))
check("state-contradiction detector stays silent for "
      "non-administrative descriptions",
      not ER._state_contradiction(
          "American technology company", OHIO_CTX))

# Live adjudication annotation: a sitelink-primacy winner whose
# own description contradicts the context's state is downgraded
# to low confidence + 'ambiguous' (identity sourcing fails
# closed on exactly that combination).
_orig_api = ER._wikidata_api


def _fake_wikidata_api(params):
    if params.get("action") == "wbsearchentities":
        return {"search": [{"id": "Q195664",
                            "label": "Wayne County"}]}
    if params.get("action") == "wbgetentities":
        return {"entities": {"Q195664": {
            "labels": {"en": {"value": "Wayne County"}},
            "descriptions": {"en": {
                "value": "county in Michigan, United States"}},
            "aliases": {"en": []},
            "sitelinks": {f"site{i}": {} for i in range(40)},
            "claims": {}}}}
    return {}


ER._wikidata_api = _fake_wikidata_api
try:
    live = ER._resolve_live("Wayne County", OHIO_CTX)
    check("live winner contradicting the context's state is "
          "annotated low-confidence + ambiguous",
          live and live["confidence"] == "low"
          and "ambiguous" in live["notes"],
          str(live and (live["confidence"], live["notes"][:60])))
    live = ER._resolve_live("Wayne County", DETROIT_CTX)
    check("live winner agreeing with the context keeps its "
          "confidence and carries no ambiguity note",
          live and live["confidence"] != "low"
          and not live["notes"],
          str(live and (live["confidence"], live["notes"][:60])))
finally:
    ER._wikidata_api = _orig_api

# Cache-back veto: the contradiction winner is never written
# into the registry (the original poisoning vector), while a
# state-aligned winner still caches.
_tmp = tempfile.mkdtemp(prefix="dec16-reg-")
_tmp_reg = str(Path(_tmp) / "entity_registry.json")
shutil.copy(ER.REGISTRY_PATH, _tmp_reg)
_orig_reg_path, _orig_cache = ER.REGISTRY_PATH, ER._registry_cache
ER.REGISTRY_PATH = _tmp_reg
ER._registry_cache = None
try:
    _before = len(ER.load_registry()["entities"])
    poison = {"name": "Wayne County",
              "aliases": ["Wayne County"], "qid": "Q195664",
              "p18_file": None, "p18_quality": None,
              "type": "other", "method": "wikidata-sitelinks",
              "confidence": "medium", "sitelinks": 40,
              "description": "county in Michigan, United States"}
    check("cache-back refuses the state-contradicting winner",
          ER._cache_back("Wayne County", poison, OHIO_CTX)
          is False)
    check_eq("the registry is unchanged after the veto",
             len(ER.load_registry()["entities"]), _before)
    travis = {"name": "Testshire County",
              "aliases": ["Testshire County"], "qid": "Q-TEST-TX",
              "p18_file": None, "p18_quality": None,
              "type": "other", "method": "wikidata-sitelinks",
              "confidence": "medium", "sitelinks": 30,
              "description": "county in Texas, United States"}
    check("cache-back still accepts a state-aligned winner",
          ER._cache_back("Testshire County", travis,
                         "Austin, Texas officials met Tuesday.")
          is True)
    check("cache-back refuses the same winner against a "
          "contradicting context",
          ER._cache_back("Testshire County", travis, OHIO_CTX)
          is False)
finally:
    ER.REGISTRY_PATH = _orig_reg_path
    ER._registry_cache = _orig_cache

# ══ (c) removal feedback ════════════════════════════════════════
print("removal feedback — registry write-back + per-article set")
_tmp2 = tempfile.mkdtemp(prefix="dec16-fb-")
_tmp_reg2 = str(Path(_tmp2) / "entity_registry.json")
shutil.copy(ER.REGISTRY_PATH, _tmp_reg2)
_orig_reg_path, _orig_cache = ER.REGISTRY_PATH, ER._registry_cache
_orig_ledger_env = os.environ.get("IMAGE_LEDGER_PATH")
ER.REGISTRY_PATH = _tmp_reg2
ER._registry_cache = None
os.environ["IMAGE_LEDGER_PATH"] = str(
    Path(_tmp2) / "image-provenance.jsonl")
try:
    EQUATEX_URL = EQUATEX_PAGE["imageinfo"][0]["url"]
    IL.record_provenance(
        article_id="art-x", slug="infosys-x", surface="inline",
        action="placed", producer="article_picture_pass",
        source_route="wikimedia-commons", image_url=EQUATEX_URL,
        entity="Infosys", reason="placed in test")
    IL.record_removal(
        article_id="art-x", slug="infosys-x", surface="inline",
        removed_url=EQUATEX_URL, producer="reviewer",
        reason="wrong image: an Equatex office, not Infosys")
    reg = json.load(open(_tmp_reg2))
    infy = next(e for e in reg["entities"]
                if e.get("name") == "Infosys")
    check("a reviewer removal writes the file's canonical key "
          "into the entity's registry blocked_files (entity "
          "inferred from the article's placement record)",
          ER.file_key(EQUATEX) in
          {ER.file_key(b) for b in infy.get("blocked_files", [])},
          str(infy.get("blocked_files")))
    # Explicit-entity path, no placement record needed.
    IL.record_removal(
        article_id="art-y", slug="google-y", surface="inline",
        removed_url=BOEREN_PAGE["imageinfo"][0]["url"],
        producer="reviewer", entity="Google",
        reason="wrong image: Dutch watercolor")
    reg = json.load(open(_tmp_reg2))
    goog = next(e for e in reg["entities"]
                if e.get("name") == "Google")
    check("an explicit-entity removal also writes back",
          ER.file_key(BOEREN) in
          {ER.file_key(b) for b in goog.get("blocked_files", [])},
          str(goog.get("blocked_files")))
    # Per-article excluded set: a file removed from THIS
    # article is refused on re-offer even when the resolution
    # itself carries no blocklist entry for it.
    IL.record_removal(
        article_id="art-x", slug="infosys-x", surface="inline",
        removed_url=INFY_P18_PAGE["imageinfo"][0]["url"],
        producer="reviewer", entity="Infosys",
        reason="removed in test")
    net, _ = identity_net(
        resolutions={"Infosys": resolution(
            "Infosys", "Q26989", type_="company", p18=INFY_P18)},
        pages_by_title={INFY_P18: INFY_P18_PAGE})
    art_x = dict(INFY_ART)
    art_x.update({"id": "art-x", "slug": "infosys-x"})
    picks, rec = run_inlines(
        art_x, [ent("Infosys", source="image_entities")], net)
    check_eq("a file removed from this article is never "
             "re-placed in it (per-article excluded set)",
             picks, [])
    check("the refusal is ledgered as removal feedback",
          any("removal feedback" in r.get("reason", "")
              for r in rec["ledger"]))
finally:
    ER.REGISTRY_PATH = _orig_reg_path
    ER._registry_cache = _orig_cache
    if _orig_ledger_env is None:
        os.environ.pop("IMAGE_LEDGER_PATH", None)
    else:
        os.environ["IMAGE_LEDGER_PATH"] = _orig_ledger_env

# ══ (a) Nov 28 caption-splice corpus ════════════════════════════
print("Nov 28 corpus — caption splices (single-token matches)")


def caption(entity, cand, article):
    return P.build_caption(entity, cand, article)


# 1. G7 photo + Biarritz sentence (lone token: 'summit').
cap = caption(
    "Donald Trump",
    {"subject": "Donald Trump at the G7 summit in France",
     "title": "File:Trump at G7 summit.jpg"},
    {"headline": "Trump Arrives in France for G7 Summit With "
                 "Trade on the Agenda",
     "body": "<p>President Donald Trump arrived in France on "
             "Saturday for the G7 summit.</p><p>The summit "
             "drew leaders to Biarritz, where Biarritz hotels "
             "filled with delegations and Biarritz beaches "
             "were closed to the public.</p>",
     "category": "nri-world", "slug": "trump-g7"})
check("G7 photo: the Biarritz sentence is NOT spliced in via "
      "the lone token 'summit'", "Biarritz" not in cap, cap)
# 2. Iraq article's beach photo + Biarritz sentence ('beach').
cap = caption(
    "Iraq",
    {"subject": "Sandy beach with umbrellas",
     "title": "File:Beach umbrellas.jpg"},
    {"headline": "Iraq Heatwave Pushes Temperatures Past 50 "
                 "Degrees",
     "body": "<p>Temperatures soared across Iraq on "
             "Sunday.</p><p>Families crowded the beach at "
             "Biarritz on Sunday, where Biarritz lifeguards "
             "kept watch over Biarritz swimmers.</p>",
     "category": "nri-world", "slug": "iraq-heatwave"})
check("beach photo: the Biarritz sentence is NOT spliced in "
      "via the lone token 'beach'", "Biarritz" not in cap, cap)
# 3. Chip-plant photo + Nvidia sentence ('plant').
cap = caption(
    "Southeast Asia",
    {"subject": "Semiconductor fabrication plant",
     "title": "File:Semiconductor fabrication plant.jpg"},
    {"headline": "Southeast Asia Chip Plants Race to Meet AI "
                 "Demand",
     "body": "<p>New fabrication plants are rising across "
             "Southeast Asia.</p><p>The plant will supply "
             "advanced chips to Nvidia, and Nvidia orders "
             "already fill its first year of production.</p>",
     "category": "technology", "slug": "sea-chip-plants"})
check("chip-plant photo: the Nvidia sentence is NOT spliced "
      "in via the lone token 'plant'", "Nvidia" not in cap, cap)
# 4. Bengaluru photo + Hyderabad sentence ('bengaluru').
cap = caption(
    "Bengaluru",
    {"subject": "Bengaluru street traffic at rush hour",
     "title": "File:Bengaluru street traffic.jpg"},
    {"headline": "Bengaluru Metro's Second Phase Opens to "
                 "Riders",
     "body": "<p>The new metro phase opened in Bengaluru on "
             "Monday.</p><p>Planners say the corridor will "
             "one day link Bengaluru with Hyderabad, and "
             "Hyderabad officials attended the launch "
             "briefing.</p>",
     "category": "news", "slug": "bengaluru-metro"})
check("Bengaluru photo: the Hyderabad sentence is NOT "
      "spliced in via the lone token 'bengaluru'",
      "Hyderabad" not in cap, cap)
# Control 1: a multi-token subject match still appends, even
# though the sentence is rich with other names.
cap = caption(
    "Kedarnath Temple",
    {"subject": "Kedarnath Temple in Uttarakhand",
     "title": "File:Kedarnath Temple.jpg"},
    {"headline": "Kedarnath Temple Reopens for the Pilgrim "
                 "Season",
     "body": "<p>The temple reopened on Friday.</p><p>The "
             "Kedarnath Temple draws lakhs of pilgrims to "
             "Uttarakhand each year.</p>",
     "category": "news", "slug": "kedarnath-reopens"})
check("control: a multi-token subject match still appends "
      "its context sentence",
      "draws lakhs of pilgrims" in cap, cap)
# Control 2: a single-token match in a sentence introducing
# nothing else still appends.
cap = caption(
    "Apple Store",
    {"subject": "Apple Store glass facade",
     "title": "File:Apple Store facade.jpg"},
    {"headline": "Apple Store on Fifth Avenue Reopens After "
                 "Refurbishment",
     "body": "<p>The flagship Apple Store reopened on "
             "Monday.</p><p>The store welcomed long queues "
             "of shoppers on its first morning back.</p>",
     "category": "technology", "slug": "apple-store-reopens"})
check("control: a clean single-token match still appends "
      "its context sentence",
      "long queues of shoppers" in cap, cap)

print()
if FAILS:
    print(f"FAILED: {len(FAILS)} check(s): {FAILS}")
    sys.exit(1)
print("ALL CHECKS PASSED")
