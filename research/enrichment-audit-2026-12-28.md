# Enrichment Audit — 2026-12-28

Weekly audit per Kiran's standing directive (2026-10-11), extended 2026-10-17 to include site speed and the travel-gallery coverage check.

**Scope:** 65 unique articles on the LIVE homepage feed (generated 2026-12-28 11:31 UTC; 88 total slug entries across featured/editorial/just_in/sections/carousel) — down from 84 on 2026-12-21, a normal post-Christmas-week volume dip, not a production collapse (newest article published 2026-12-28 10:46 UTC, hours before the feed). All 65 found in `p2_articles`. Published 2026-12-03 to 2026-12-28. Zero articles with zero sources; zero with only one source — the ≥2-source gate holds for the eleventh straight week.

**Reportable items this week (details below):**
1. **Performance flag rule fired on 7 category payloads (>+25% WoW) — every one is article volume or per-article normalization, not bloat:** news +43.1% (21→29 articles, per-article 650→673 B, +3.5%), sports +63.1% (12→20, per-article −2.0%), markets-finance +46.2% (21→30, +2.3%), immigration +40.0% (17→21, per-article +13.4% — the largest genuine per-article rise, still well under the flag line on its own), travel +115.9% (7→17, per-article −11.1%), food +52.8% (6→10, per-article −8.4%), lifestyle-health +52.6% (2→3, per-article +1.7%). Entertainment +58.9% (30→26 articles) is the one non-volume case: per-article bytes 331→606 B, but last week's 331 B/article was anomalously low against every other category's 650–860 B range, and this week's 606 B is the *lowest* per-article figure of any category — normalization, not growth. Homepage feed total is +2.5% (64,118 → 65,716 B gz); per-unique-slug bytes rose 763 → 1,011 B only because the feed carries 19 fewer unique articles in near-identical total bytes. No payload over ~500 KB gzipped (largest: JS bundle 246,834 B). JS +0.9% (new hash), CSS +4.0% (new hash `index-BBjH3M8L.css`, 31,359 → 32,611 B). No regression traced to a code change; nothing auto-fixed.
2. **key_takeaways column regression — third straight week:** 3 of 65 articles (4.6%) had an EMPTY `key_takeaways` column despite takeaways present in the body (rate improving: 33.3% → 11.9% → 4.6%, but the producer defect is still live). All 3 backfilled from their own body takeaways div and DB-verified in this run (below). The writer-side fix is still owed.
3. **Card mis-typing persists, now on two default types:** 106 cards on 56 articles — `checklist` 65 (61%), `key_dates` 23, `price_compare` 11, `match_scorecard` 3, `how_to` 2, `critic_table` 1, `movie_review_ratings` 1. Sampled `checklist` cards are again stat lists wearing the type (`modi-mann-ki-baat-141-…`: "The Year in Economic Figures" — Nearly 8% growth, 4.5% agri growth, Rs 5 lakh crore exports; `citi-fed-rate-cuts-…`: order-growth percentages). `stat_grid` is zero for the **sixth straight week**. Of the 11 `price_compare` cards, the sampled majority are not price comparisons at all — Air India flight-schedule tables (×3) and the FY2026 H-1B approvals table; the only genuine fits are the two EB-5 current-vs-January-2027 investment tables. Same producer defect as Nov 16–Dec 21. Not auto-fixed per-article.
4. **Duplicate / near-duplicate stories on the feed (1 clean duplicate + 4 overlaps):** the OCI passport-update story appears **twice** with near-identical headlines — `oci-passport-update-fee-waiver-last-days-december-31-2026` and `oci-passport-update-late-fee-waiver-ends-december-31-2026`. Overlaps: the EB-5 pair (`eb5-federal-register-notice-minimum-125-million-january-2027` vs `eb5-minimum-january-1-new-uscis-form-editions-january-2027` — same $1.25M rise, second adds form editions); the Salman SVC63 pair (`salman-khan-svc63-teaser-birthday-title-glimpse` vs `salman-khan-monster-title-glimpse-may-27-2027-release` — same teaser, title reveal as follow-on); the Swiggy 2026 report pair (`india-106-million-biryanis-swiggy-2026-report` vs `india-ordered-swiggy-2026-biryani-diwali-sweets-report`); and the Air India Mumbai pair, where `air-india-mumbai-tel-aviv-five-weekly-april-2027` is a subset of `air-india-mumbai-hub-14-new-international-destinations-april-2027` (Tel Aviv is one of its card rows). The EB-5/SVC63 pairs read as story-chain beats; the OCI pair does not — it is the same beat written twice. Dedupe remains Kiran's call (open since Dec 17).
5. **2 UNBLOCKED no-hero articles — both sourcer-attempted in this run, both honest misses, nothing applied:** `modi-mann-ki-baat-141-economy-nearly-8-percent-2026` (0 candidates across fast+slow sources) and `queens-teacher-inappropriate-relationship-kumar-naraine-sci-report` (0 candidates; a teacher/teen misconduct story where staying imageless is also editorially safe). The headline entity-extraction garbage persists in a new form: the sourcer treated "Per Cent", "Nearly Per" and "Grew Nearly Per Cent" (from the Modi headline) and "With Teen", "Relationship With Teen" (from the Queens headline) as named persons and burned its person-profile lookups on them. Both articles remain unblocked, so the standing recommendation — mark `image_backfill_blocked = true` after a full sourcer miss, now four weeks old — still stands.
6. **`critic_table` appears for the first time** on `hbo-harry-potter-series-first-reviews-critics-divided` (with `checklist` + `key_dates`). Every prior week recorded `critic_table`'s absence as expected under the Nov 15 synthesized-voice standard (single voice, no critic names). No critic names appear in this article's prose, but the card type's arrival should be confirmed as intended before it spreads — flagged, not changed.
7. **No utility external-link breach** — all 15 immigration/travel articles on the feed link out (0 utility flags, same as last week).

No zero-source article, and the feed's one visual story (`microsoft-ai-agents-built-windows-11-photos-gallery`) HAS a hero — no visual-story-without-image case. No new dead travel-gallery key.

## Hero-image coverage — 29 no-hero, 27 deliberate blocks, 2 unblocked (both attempted)

**29 of 65 homepage articles (44.6%) have no hero, vs 42 of 84 (50.0%) on 2026-12-21. Homepage with-hero density 55.4%** — the rate improved because volume dipped while verified supply held steadier.

**27 carry `image_backfill_blocked = true`** (deliberate stay-imageless per the verified-or-nothing bar). **2 are unblocked** — both sourcer-attempted in this run (item 5), both returned 0 verified candidates. None force-filled.

**Captions:** among the 36 articles with a hero, **0 missing `image_caption` and 0 thin (≤2-word) captions** — clean for the sixth straight week.

**Visual stories:** 1 article on the feed is flagged `is_visual_story` (`microsoft-ai-agents-built-windows-11-photos-gallery`) and it has a hero image. Nothing to flag. (It has no data cards — counted in the no-card list below; for a visual story that is a lesser gap.)

**Sourcer environment note:** `cv2` was MISSING again at audit start (VM rebuild wiped pip packages, the known failure mode in AGENTS.md). Reinstalled `opencv-python-headless==4.10.0.84 --no-deps`; verified `cv2 4.10.0` with `CascadeClassifier` present before the sourcer runs above.

## Health snapshot

| Check | 2026-12-21 | 2026-12-28 |
|---|---|---|
| Articles audited | 84 | 65 |
| Zero sources | 0 | 0 |
| One source (< 2 gate) | 0 | 0 |
| Utility external-link flags | 0 | 0 |
| No hero image | 42 (50.0%; 36 blocked, 6 unblocked) | 29 (44.6%; 27 blocked, **2 unblocked, both attempted**) |
| Visual story with no image | 0 (0 visual stories) | 0 (1 visual story, has image) |
| Missing key_takeaways column | 10 → 0 after fix | **3 → 0 after fix** |
| Missing data cards | 12 (8 trailer briefs by design → 4 genuine) | 9 (2 trailer briefs by design → 7 genuine/other) |
| word_count NULL/0 or sub-400 stored | 1 NULL (fixed) + 8 trailer briefs | **0 NULL** + 2 trailer briefs by design |
| Articles with any embed/inline/YouTube element | 35 of 84 (41.7%) | 25 of 65 (38.5%) |

Other measured gaps:

- **Data cards (item 3):** 106 cards on 56 articles: `checklist` 65, `key_dates` 23, `price_compare` 11, `match_scorecard` 3, `how_to` 2, `critic_table` 1, `movie_review_ratings` 1. **Zero this week: stat_grid (6th straight week), comparison, timeline, highlights, recipe.** Clean fits: `match_scorecard` on the 3 sports results, the 2 EB-5 `price_compare` tables, `movie_review_ratings` on the Ganesh review. The 9 no-card articles: 2 trailer briefs by design (`alias-rukmini-nithiin-trailer-out`, `baawri-taapsee-pannu-trailer-out`), the 1 visual story (`microsoft-ai-agents-built-windows-11-photos-gallery`), 1 teaser (`salman-khan-svc63-teaser-birthday-title-glimpse` — its pair article `salman-khan-monster-…` presumably carries the cards), and 5 genuine (`ai-hackers-breach-50-chinese-payment-firms-caixin`, `aig-hospitals-hyderabad-atrial-fibrillation-anticoagulation-clinics` — second straight week no-card, `disney-first-studio-2026-cross-6-billion-global-box-office`, `my-delhi-500-meals-north-east-charities-christmas`, `us-visa-interview-waits-india-hyderabad-seven-months`). Not auto-added — never-pad reasoning as previous weeks.
- **Embed mix:** YouTube via `<youtube>` tag 6 (2 trailer briefs, the Ganesh review, `air-india-mumbai-hub-…`, `avengers-doomsday-…`, `ramayana-japan-release-…`). Inline `<img>` beyond the hero: 21 articles. X-bearing body 2, Instagram-bearing body 2 (`doja-cat-girljunk-mixtape-…`, `frank-ocean-surprise-new-song-instagram-…`). `social_embeds` column non-empty on 0.
- **Social-native stories:** none flagged — the two Instagram-headline stories both carry Instagram-bearing bodies.
- **Utility links:** 0 flags (item 7).
- **Word count:** no stored NULL/0. The 2 stored sub-400 counts are trailer briefs (81 and 85 stored, 107 and 105 measured) — by design.
- **Review bar (Nov 15 synthesized-voice standard):** two review-type articles. `ganesh-dust-to-stardust-review-roundup-critics` (722 words, carried over from last week, still on the feed) — verified compliant last week; unchanged. `hbo-harry-potter-series-first-reviews-critics-divided` (632 words) — no critic names in prose, but carries the feed's first `critic_table` card (item 6); the main checker's `review_thin_scenes:2` flag fires on it, though as a first-reviews roundup of a not-yet-aired series, scene-level detail is not expected — the card question is the real one.
- **Homepage composition:** categories — entertainment 13, immigration 9, nri-world 9, travel 6, news 6, sports 5, food 5, technology 4, markets-finance 4, lifestyle-health 4. All 10 categories present.

## Auto-fixes applied this run (all verified after patch)

1. **key_takeaways backfilled (3):** `alias-rukmini-nithiin-trailer-out` (3), `baawri-taapsee-pannu-trailer-out` (3), `who-is-mahzarin-banaji-secunderabad-harvard-implicit-bias-grawemeyer-award` (4) — column NULL/empty → the items already present in each body takeaways div. DB-verified non-empty after patch (3/3).
2. **Sourcer attempted (2, no image applied):** the 2 unblocked no-hero slugs in item 5 — both returned 0 verified candidates across fast and slow sources. No image was force-filled.
3. **Sourcer environment restored:** `cv2` reinstalled after the VM rebuild wiped it (see hero section).
4. **Not auto-fixed (named for pipeline fixes):** the writer's key_takeaways column omission (item 2 — third straight week, rate improving), the checklist/price_compare-as-default card typing and missing `stat_grid` (item 3), the unblocked-after-miss flag (item 5, recommendation now four weeks old), the headline entity-extraction garbage ("Per Cent", "With Teen" as persons), the duplicate feed slots (item 4 — Kiran's dedupe call already open since Dec 17), and confirmation that `critic_table` is intended under the synthesized-voice standard (item 6).

## Performance watch — >25% flags fired on 7 category payloads; all volume or normalization, per-article bytes flat-to-down

Measured live over the wire today (`curl`, `Accept-Encoding: gzip`, bytes downloaded):

| Payload | Dec 21 live | Dec 28 live | WoW |
|---|---|---|---|
| `data/homepage-feed.json` gz | 64,118 | 65,716 | +2.5% (unique slugs 84 → 65; per-slug 763 → 1,011 B on fewer articles) |
| `data/category/news.json` gz | 13,642 | 19,527 | **+43.1% ⚠️ flagged — 21 → 29 articles; per-article 650 → 673 B (+3.5%)** |
| `data/category/entertainment.json` gz | 9,921 | 15,761 | **+58.9% ⚠️ flagged — 30 → 26 articles; per-article 331 → 606 B (last week anomalously low; 606 is now the lowest of any category)** |
| `data/category/sports.json` gz | 8,319 | 13,572 | **+63.1% ⚠️ flagged — 12 → 20 articles; per-article 693 → 679 B (−2.0%)** |
| `data/category/markets-finance.json` gz | 13,960 | 20,414 | **+46.2% ⚠️ flagged — 21 → 30 articles; per-article 665 → 680 B (+2.3%)** |
| `data/category/immigration.json` gz | 12,043 | 16,856 | **+40.0% ⚠️ flagged — 17 → 21 articles; per-article 708 → 803 B (+13.4%)** |
| `data/category/travel.json` gz | 5,544 | 11,969 | **+115.9% ⚠️ flagged — 7 → 17 articles; per-article 792 → 704 B (−11.1%)** |
| `data/category/technology.json` gz | 18,551 | 13,173 | −29.0% (27 → 18 articles) |
| `data/category/food.json` gz | 5,157 | 7,878 | **+52.8% ⚠️ flagged — 6 → 10 articles; per-article 860 → 788 B (−8.4%)** |
| `data/category/lifestyle-health.json` gz | 1,623 | 2,477 | **+52.6% ⚠️ flagged — 2 → 3 articles; per-article 812 → 826 B (+1.7%)** |
| `data/category/nri-world.json` gz | 17,466 | 21,282 | +21.9% (23 → 27 articles; per-article 759 → 788 B, +3.8%) |
| Main JS gz | 244,581 (`index-Coy_pZgN.js`) | 246,834 (`index-BZGDJsIY.js`) | +0.9% — new hash |
| Main CSS gz | 31,359 (`index-NBv6aZlI.css`) | 32,611 (`index-BBjH3M8L.css`) | +4.0% — new hash |
| Homepage HTML | 6,563 raw | 6,563 raw | 0% |

**Verdict:** seven category payloads crossed the +25% growth flag line. Six are explained by article-count growth in those category files with per-article bytes flat or down. Entertainment is a per-article normalization from last week's anomalously small entries. Immigration's +13.4% per-article rise is the only genuine per-article growth and is below the flag threshold on its own. Nothing exceeds ~500 KB gzipped (largest is the JS bundle at 246,834 B). No un-minified or duplicated asset, no feed-format regression, nothing auto-fixed.

## Travel gallery coverage — no change: dead keys 0, uncovered 18 (all legacy)

Simulation of the page's exact first-match rule over all 50 guides and `travel-galleries.json`:

- **Dead keys (a): 0** — unchanged, no new dead key.
- **Uncovered experiences (b): 18 — identical legacy baseline, nothing new:** bahamas: Thunderball Grotto, Exumas · cabo: Snorkeling at Chileno Bay · dominican-republic: Indigenous Eyes Ecological Park · florida: all 7 (Walt Disney World, Orlando; Kennedy Space Center, Cape Canaveral; The Florida Keys & Key West; Everglades Airboat Tour; Miami Beach & South Beach; Clearwater Beach & Gulf Coast; BAPS Shri Swaminarayan Mandir, Bartow) · goa: Saturday Night Market, Arpora (left empty on purpose in the Oct 24 fill — no verified photo of the Arpora market exists on Commons) · new-york-city: all 7 (Jackson Heights Food Crawl, Queens; Statue of Liberty & Ellis Island; Central Park; The Metropolitan Museum of Art; Broadway Show; Brooklyn Bridge Walk & DUMBO; Top of the Rock or The Edge).
- **No `experiences` block at all (c): 2** — `florida`, `new-york-city` (neither has a gallery entry at all; unchanged legacy baseline).

**Week-over-week:** dead keys 0 → 0, uncovered 18 → 18 (same list). Every remaining item is the known legacy baseline. Exact guide wording for any future mechanical fix is in the checker output (`hidden_files/gallery_2026-12-28.json`). Nothing auto-fixed per instructions (key renames/reorders are ordering-sensitive).

## Scripts (reproducible)

- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_audit_live_28.py` — the article audit against the live feed snapshot (`hidden_files/live_feed_2026-12-28.json`; raw results: `hidden_files/audit_2026-12-28_raw.json`; extra visual/blocked/caption pass: `hidden_files/extra_2026-12-28.py` / `extra_2026-12-28.json`)
- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_fix_2026-12-28.py` — key_takeaways backfill (3), DB-verified
- `~/workspace/goals/article-content-quality-improvements/hidden_files/travel_gallery_check.py` — the gallery simulation (results: `hidden_files/gallery_2026-12-28.json`)
