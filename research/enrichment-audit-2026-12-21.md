# Enrichment Audit — 2026-12-21

Weekly audit per Kiran's standing directive (2026-10-11), extended 2026-10-17 to include site speed and the travel-gallery coverage check.

**Scope:** 84 unique articles on the LIVE homepage feed (generated 2026-12-21 15:28 UTC) — **up from 33 on 2026-12-14**. Production has recovered (OpenAI topped up Dec 15): the feed again spans recent days instead of a full stale week, and all 10 categories are back on the homepage, food included. All 84 found in `p2_articles`. Published 2026-12-03 to 2026-12-21 (bulk Dec 18–21). Zero articles with zero sources; zero with only one source — the ≥2-source gate holds for the tenth straight week.

**Reportable items this week (details below):**
1. **Performance flag — homepage feed +159.8% gzipped week over week (24,685 → 64,118 B), but it is volume, not bloat:** slugs 33 → 84, per-article bytes 748 → 763 (+2.0%). Same story for entertainment +44.5% (18 → 30 articles, per-article bytes down) and food 83 → 5,157 B (the category file was EMPTY last week; 6 articles now). No payload over ~500 KB, JS essentially unchanged (+27 B, new hash), CSS byte-identical. No regression traced to a code change; nothing auto-fixed. Flagged here because the >25% rule fired, with the cause named.
2. **The generic data-card default has moved from `price_compare` to `checklist`:** 90 of 121 cards (74%) are `checklist`, and the sampled ones are stat tables wearing the type — `asian-stocks-edge-higher-us-inflation-test-fed` carries two "checklists" that are really index moves (+1.5% Nikkei, +1.0% Kospi) and PCE expectations; `ai-narrows-india-it-entry-level-hiring-fresher-jobs-fall` carries two stat lists (fresher hiring 6 lakh → 1.2 lakh). `stat_grid` is zero for the fifth straight week. The week's only `price_compare` (1) is also a mis-type: the List A runs table on `kohli-passes-viv-richards-17000-list-a-runs` (Player / Innings / Runs — a stats table, not a price comparison). Same producer defect as Nov 16–Dec 14, new default type. Not auto-fixed per-article.
3. **key_takeaways column regression persists: 10 of 84 articles (11.9%) had an EMPTY `key_takeaways` column despite takeaways present in the body** — down in rate from 11 of 33 (33.3%) last week, same defect. All 10 backfilled from their own body takeaways div and DB-verified in this run (below). Producer fix still owed — this is the second straight week of double-digit backfills.
4. **6 UNBLOCKED no-hero articles (vs 1 last week) — all sourcer-attempted in this run; 5 honest misses, 1 unverified candidate NOT applied:** `after-11-years-us-engineer-packs-life-four-suitcases-h1b`, `india-young-women-neet-plfs-2025-42-percent` (full search, 0 candidates); `prem-chand-jain-arrived-7-dollars-gopio-lifetime-achievement` (named person, no verified photo — correct stay-imageless); `rbi-minutes-forceful-hike-inflation-expectations` (sourcer found one og:image candidate from thehindu.com captioned only "Inflation" — a generic file, not verified as depicting this story, so it was NOT applied under verified-or-nothing). The headline entity-extraction garbage persists: the sourcer treated "Climate Change Made" (`climate-change-super-el-nino-…`) and "An Estimated" (`estimated-13000-14000-indian-tech-professionals-…`) as named persons and skipped search on that basis. All 6 remain unblocked, so the backfill will keep retrying them; the standing recommendation (mark `image_backfill_blocked = true` after a full sourcer miss) is now three weeks old.
5. **Duplicate stories are taking homepage slots (5 pairs/triples, 6 surplus slots):** `yeto-ka-naay` appears THREE times (`yeto-ka-naay-teaser-out`, `a-glimpse-into-the-world-of-yeto-ka-naay-teaser-out`, `a-new-story-begins-yeto-ka-naay-sarang-sanjeev-sathaye-teaser-out`); `o-m` twice (`o-m-trailer-out-…`, `o-m-dhanush-mammootty-sai-pallavi-sreeleela-trailer-out`); the H1B-return story twice (`estimated-13000-14000-…` and `nearly-14000-indian-tech-professionals-returned-us-2026-h1b`); the visa-integrity story twice (`us-visa-integrity-units-recheck-approved-immigrant-visas` and `visa-integrity-units-europe-second-review-approved-immigrant-visas`); the Chinakuri mine story twice with conflicting counts (`bengal-chinakuri-mine-blast-35-bodies-…` vs `chinakuri-mine-36-bodies-recovered-…`). The Yeto Ka Naay / O.M duplicates are the pair already put to Kiran on Dec 17 (unpublish + dedupe-by-film vs leave) — still open, and the feed now shows the cost.
6. **No utility external-link breach** — all 17 immigration/travel articles on the feed link out (uscis.gov, travel.state.gov, federalregister.gov, airindia.com, pib.gov.in, govinfo.gov among them).
7. **Note, not new:** `asian-stocks-edge-higher-us-inflation-test-fed` — the article flagged 3/10 on Dec 20 for fabricating Anthropic share moves — is on this homepage feed and still live; its pull/correct decision is already Kiran's (recorded Dec 21). This audit does not re-decide it, but its two mis-typed "checklist" cards are counted in item 2.

No zero-source article, no visual story on the feed (so no visual-story-without-image case), and no new dead travel-gallery key.

## Hero-image coverage — 42 no-hero, 36 deliberate blocks, 6 unblocked (all attempted)

**42 of 84 homepage articles (50.0%) have no hero, vs 14 of 33 (42.4%) on 2026-12-14. Homepage with-hero density 50.0%.** The rate worsened because volume recovered faster than verified image supply — the Dec 20 measurement stands: verified supply, not effort, is the constraint.

**36 carry `image_backfill_blocked = true`** (deliberate stay-imageless per the verified-or-nothing bar). **6 are unblocked** — all sourcer-attempted in this run (item 4): 5 honest misses, 1 unverified candidate not applied. None force-filled.

**Captions:** among the 42 articles with a hero, **0 missing `image_caption` and 0 thin (≤2-word) captions** — clean for the fifth straight week.

**Visual stories:** 0 articles on the feed are flagged `is_visual_story`. Nothing to flag.

**Sourcer environment note:** `cv2` was MISSING again at audit start (VM rebuild wiped pip packages, the known failure mode in AGENTS.md). Reinstalled `opencv-python-headless==4.10.0.84 --no-deps`; verified `cv2 4.10.0` with `CascadeClassifier` present before the sourcer runs above.

## Health snapshot

| Check | 2026-12-14 | 2026-12-21 |
|---|---|---|
| Articles audited | 33 | 84 |
| Zero sources | 0 | 0 |
| One source (< 2 gate) | 0 | 0 |
| Utility external-link flags | 0 | 0 |
| No hero image | 14 (42.4%; 13 blocked, 1 unblocked) | 42 (50.0%; 36 blocked, **6 unblocked, all attempted**) |
| Visual story with no image | 0 (0 visual stories) | 0 (0 visual stories) |
| Missing key_takeaways column | 11 → 0 after fix | **10 → 0 after fix** |
| Missing data cards | 11 (3 trailer briefs by design → 8 genuine) | 12 (8 trailer briefs by design → 4 genuine) |
| word_count NULL/0 or sub-400 stored | 1 NULL (fixed) + 3 trailer briefs | **1 NULL (review, fixed → 722)** + 8 trailer briefs by design |
| Articles with any embed/inline/YouTube element | 12 of 33 (36.4%) | 35 of 84 (41.7%) |

Other measured gaps:

- **Data cards (item 2):** 121 cards on 72 articles: `checklist` 90, `key_dates` 25, `match_scorecard` 3, `how_to` 1, `movie_review_ratings` 1, `price_compare` 1. **Zero this week: stat_grid (5th straight week), comparison, timeline, highlights, recipe, critic_table** (critic_table's absence remains expected under the synthesized-voice standard). New-component adoption where it fits remains thin: `match_scorecard` on the 3 sports results is the one clean fit; `how_to` appears once (`apple-self-service-repair-genuine-parts-india-servify`). The 12 no-card articles: 8 trailer/teaser briefs by design (`a-glimpse-into-the-world-of-yeto-ka-naay-teaser-out`, `a-new-story-begins-yeto-ka-naay-…`, `adhure-hum-adhure-tum-…`, `ene-repeat-tharun-bhascker-trailer-out`, `o-m-dhanush-…-trailer-out`, `o-m-trailer-out-…`, `udta-teer-…-trailer-out`, `yeto-ka-naay-teaser-out`) and 4 genuine (`aig-hospitals-hyderabad-atrial-fibrillation-anticoagulation-clinics`, `delhi-police-fir-sonia-gandhi-1980-electoral-roll`, `neel-nanda-quits-google-deepmind-ai-chernobyl-warning`, `supreme-court-upholds-sambhal-mosque-survey-order`). Not auto-added — never-pad reasoning as previous weeks.
- **Embed mix:** YouTube via `<youtube>` tag 12 (the 8 trailer briefs, the review, `air-india-first-a350-1000-…`, `apple-self-service-repair-…`, `avengers-doomsday-…`). Inline `<img>` beyond the hero: 30 articles. X-bearing body 11, Instagram-bearing body 1 (`air-india-first-a350-1000-taj-mahal-commemorative-flight`). `social_embeds` column non-empty on 0.
- **Social-native stories:** none flagged — every headline matching the social keywords is a trailer brief or carries its embed. No genuine case.
- **Utility links:** 0 flags (item 6).
- **Word count:** 1 stored NULL — `ganesh-dust-to-stardust-review-roundup-critics` — fixed to its measured 722 in this run. The 8 stored sub-400 counts are trailer/teaser briefs (79–124 stored, ~110–156 measured) — by design.
- **Review bar (Nov 15 synthesized-voice standard):** the feed's one review is `ganesh-dust-to-stardust-review-roundup-critics` (722 words, published Dec 20) — verified compliant: the outlet names found by the checker (Times of India, Filmfare, Hindustan Times) appear ONLY in the body's Sources footer, not in prose; `movie_review_ratings` card present (3.0★), YouTube embed present. Its only defect was the NULL `word_count`, fixed above.
- **Homepage composition:** categories — entertainment 12, nri-world 12, immigration 11, technology 11, news 9, markets-finance 8, sports 6, travel 6, food 5, lifestyle-health 4. All 10 categories present again (food and lifestyle-health were 0 last week).

## Auto-fixes applied this run (all verified after patch)

1. **key_takeaways backfilled (10):** `a-glimpse-into-the-world-of-yeto-ka-naay-teaser-out` (3), `a-new-story-begins-yeto-ka-naay-sarang-sanjeev-sathaye-teaser-out` (3), `adhure-hum-adhure-tum-imran-khan-bhumi-satish-pednekkar-gurfateh-pirza` (3), `delhi-police-fir-sonia-gandhi-1980-electoral-roll` (4), `ene-repeat-tharun-bhascker-trailer-out` (3), `o-m-dhanush-mammootty-sai-pallavi-sreeleela-trailer-out` (3), `o-m-trailer-out-dhanush-mammootty-sai-pallavi-sreeleela` (3), `udta-teer-ayushmann-khurrana-sara-ali-khan-trailer-out` (3), `who-is-anil-chakravarthy-varanasi-mit-adobe-ceo-narayen-successor` (4), `yeto-ka-naay-teaser-out` (3) — column NULL/empty → the items already present in each body takeaways div. DB-verified non-empty after patch (10/10).
2. **word_count fixed (1):** `ganesh-dust-to-stardust-review-roundup-critics` — NULL → 722 (measured from body). DB-verified.
3. **Sourcer attempted (6, no image applied):** the 6 unblocked no-hero slugs in item 4 — 5 returned 0 verified candidates; `rbi-minutes-…` returned one generic og:image candidate (caption "Inflation") that was not verified for this story and was not applied. No image was force-filled.
4. **Sourcer environment restored:** `cv2` reinstalled after the VM rebuild wiped it (see hero section).
5. **Not auto-fixed (named for pipeline fixes):** the writer's key_takeaways column omission (item 3 — second straight week), the checklist-as-default card typing / missing `stat_grid` (item 2), the unblocked-after-miss flag (item 4, recommendation now three weeks old), the headline entity-extraction garbage pairs ("Climate Change Made", "An Estimated"), and the duplicate-story feed slots (item 5 — Kiran's dedupe call already open since Dec 17).

## Performance watch — >25% flags fired on 3 payloads; all three are volume/recovery, per-article bytes flat

Measured live over the wire today (`curl`, `Accept-Encoding: gzip`, bytes downloaded):

| Payload | Dec 14 live | Dec 21 live | WoW |
|---|---|---|---|
| `data/homepage-feed.json` gz | 24,685 | 64,118 | **+159.8% ⚠️ flagged — slugs 33 → 84; 748 → 763 B/article (+2.0%)** |
| `data/category/news.json` gz | 25,729 | 13,642 | −47.0% (21 articles) |
| `data/category/entertainment.json` gz | 6,865 | 9,921 | **+44.5% ⚠️ flagged — 18 → 30 articles; per-article bytes down** |
| `data/category/sports.json` gz | 11,117 | 8,319 | −25.2% (12 articles) |
| `data/category/markets-finance.json` gz | 35,089 | 13,960 | −60.2% (21 articles) |
| `data/category/immigration.json` gz | 14,475 | 12,043 | −16.8% (17 articles) |
| `data/category/travel.json` gz | 5,343 | 5,544 | +3.8% (7 articles) |
| `data/category/technology.json` gz | 16,770 | 18,551 | +10.6% (27 articles) |
| `data/category/food.json` gz | 83 | 5,157 | **+6,113% ⚠️ flagged — was EMPTY (0 articles), now 6: recovery, not bloat** |
| `data/category/lifestyle-health.json` gz | 3,399 | 1,623 | −52.3% (2 articles) |
| `data/category/nri-world.json` gz | 16,923 | 17,466 | +3.2% (23 articles) |
| Main JS gz | 244,554 (`index-CtyLcfJm.js`) | 244,581 (`index-Coy_pZgN.js`) | +0.01% — new hash, +27 B |
| Main CSS gz | 31,359 (`index-NBv6aZlI.css`) | 31,359 (`index-NBv6aZlI.css`) | 0.0% — identical hash and size |
| Homepage HTML | 6,563 raw | 6,563 raw | 0% |

**Verdict:** three payloads crossed the +25% growth flag line and all three are explained by article volume returning after last week's production collapse — per-article bytes are flat (homepage) or down (entertainment). Nothing exceeds ~500 KB gzipped (largest is the JS bundle at 244,581). No un-minified or duplicated asset, no feed-format regression, nothing auto-fixed. The Dec 14 baseline was a collapsed-production week, so next week's comparison returns to a like-for-like footing.

## Travel gallery coverage — no change: dead keys 0, uncovered 18 (all legacy)

Simulation of the page's exact first-match rule over all 50 guides and `travel-galleries.json`:

- **Dead keys (a): 0** — unchanged, no new dead key.
- **Uncovered experiences (b): 18 — identical legacy baseline, nothing new:** bahamas: Thunderball Grotto, Exumas · cabo: Snorkeling at Chileno Bay · dominican-republic: Indigenous Eyes Ecological Park · florida: all 7 (Walt Disney World, Orlando; Kennedy Space Center, Cape Canaveral; The Florida Keys & Key West; Everglades Airboat Tour; Miami Beach & South Beach; Clearwater Beach & Gulf Coast; BAPS Shri Swaminarayan Mandir, Bartow) · goa: Saturday Night Market, Arpora (left empty on purpose in the Oct 24 fill — no verified photo of the Arpora market exists on Commons) · new-york-city: all 7 (Jackson Heights Food Crawl, Queens; Statue of Liberty & Ellis Island; Central Park; The Metropolitan Museum of Art; Broadway Show; Brooklyn Bridge Walk & DUMBO; Top of the Rock or The Edge).
- **No `experiences` block at all (c): 2** — `florida`, `new-york-city` (neither has a gallery entry at all; unchanged legacy baseline).

**Week-over-week:** dead keys 0 → 0, uncovered 18 → 18 (same list). Every remaining item is the known legacy baseline. Exact guide wording for any future mechanical fix is in the checker output (`hidden_files/gallery_2026-12-21.json`). Nothing auto-fixed per instructions (key renames/reorders are ordering-sensitive).

## Scripts (reproducible)

- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_audit_live.py` — the article audit against the live feed snapshot (`hidden_files/live_feed_2026-12-21.json`; raw results: `hidden_files/audit_2026-12-21_raw.json`; extra visual/blocked/caption pass: `hidden_files/extra_2026-12-21.py` / `extra_2026-12-21.json`)
- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_fix_2026-12-21.py` — key_takeaways backfill (10) + word_count fix (1), DB-verified
- `~/workspace/goals/article-content-quality-improvements/hidden_files/travel_gallery_check.py` — the gallery simulation (results: `hidden_files/gallery_2026-12-21.json`)
