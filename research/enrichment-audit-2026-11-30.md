# Enrichment Audit — 2026-11-30

Weekly audit per Kiran's standing directive (2026-10-11), extended 2026-10-17 to include site speed and the travel-gallery coverage check.

**Scope:** 78 unique articles on the homepage feed (up from 68 on 2026-11-23). Live feed generated 2026-11-30 15:20 UTC; the live slug set and the local feed file are identical (78/78). All 78 found in `p2_articles`. Zero articles with zero sources; zero with only one source — the ≥2-source gate holds for the seventh straight week. Homepage articles were published 2026-11-21 to 2026-11-30 (the Nov 21 review is a carry-over; the rest is the current week's production, including the OpenAI-outage window).

**Reportable items this week (details below):**
1. **Data cards still collapsed — 40 of 78 articles (51.3%) have zero data cards, vs 32 of 68 (47.1%) on 2026-11-23.** 5 of the 40 are trailer briefs (by design — Film information card is body HTML); 35 are genuine. The card vocabulary is still only 5 types: `key_dates` 28, `price_compare` 14, `checklist` 4, `match_scorecard` 2, `movie_review_ratings` 1 (49 cards total). `checklist` returned (0 → 4), but `stat_grid`, `comparison`, `timeline`, `highlights`, `recipe`, `how_to` are at **zero for the second straight week**. The Nov 20–23 collapse was not a one-week blip; it is the writer/enricher's current steady state. Pipeline investigation still needed — not auto-fixed per-article.
2. **`price_compare` misuse persists but softened: 11 articles carry 14 `price_compare` cards (last week 27 articles / 46 cards).** Of 6 sampled: 2 are genuine price comparisons (Hetero lenacapavir $28,000 vs $40; Starlink $60 → $200), 4 are generic tables wearing the type (Bangladesh lead times, festive EV registrations, Q2 GDP forecasts, IndiGo/Akasa Saudi-route status). Same defect as Nov 16/23 — Item/Value tables should be `stat_grid`; `price_compare` reserved for actual prices — but the volume of misuse fell sharply with the overall card collapse.
3. **Performance flag: `immigration.json` +50.2% week over week — volume-driven, not a regression.** It carries 42 articles vs 26 last week; per-article gzipped bytes are 631 vs 678 (flat/down). JS/CSS bundles are byte-identical to 2026-11-23 (same hashes), homepage feed +2.9%, every other category shrank. Nothing auto-fixed.
4. **Embed/inline richness recovered: 25 of 78 articles (32.1%) carry any inline image, YouTube element, or social embed, up from 17.6% (12/68).** Inline `<img>` beyond the hero: 19 articles (was 5). YouTube via `<youtube>` tag: 10. X embeds still effectively 0 in body (2 articles link x.com/twitter.com; TwitterAPI.io remains depleted, top-up still Kiran's).
5. **key_takeaways column gap widened before this run's fix: 16 of 78 articles (20.5%) had an empty `key_takeaways` column despite takeaways present in the body** (11 regular articles with 4 items each, 5 trailer briefs with 2–3). All 16 backfilled and DB-verified in this run (below). The writer still does not populate the column reliably — eighth week a homepage fix of this family was needed (word_count variant in prior weeks; this week word_count had zero NULLs, a first).

No zero-source article, no visual story without an image (the feed's 1 visual story has its hero), no utility external-link breach, and no new dead travel-gallery key.

## Hero-image coverage — 31 no-hero, all deliberate blocks

**31 of 78 homepage articles (39.7%) have no hero, vs 29 of 68 (42.6%) on 2026-11-23. Homepage with-hero density 60.3%.**

**All 31 carry `image_backfill_blocked = true`** (deliberate stay-imageless per the verified-or-nothing bar). Zero unblocked imageless articles, so no sourcer run this week.

The 31 blocked: `34-former-officials-experts-30-day-consultation-delimitation-bills`, `aclu-lawsuit-grand-jury-subpoenas-unmask-ice-critics-investigation-18`, `air-india-ceo-gebremariam-free-hand-management-rejig`, `asia-shares-rally-ai-rebound-nvidia-fed-week`, `bangladesh-pakistan-five-year-trade-mou-essentials`, `cabinet-clears-delimitation-bill-50-percent-seat-rise-freeze-2051`, `defence-stocks-rally-motilal-oswal-bel-solar-hal`, `election-commission-fixes-website-flaw-voter-data-reuters`, `fake-mbbs-degree-racket-sog-safdarjung-denial`, `global-brands-shift-orders-bangladesh-india-unrest`, `ice-agent-drags-man-california-grocery-store-video-lamont`, `india-electric-car-sales-festive-2026-fada-tata-leads`, `india-q2-gdp-forecasts-monday-release-farm-drag`, `indian-food-brands-go-global-amul-parle-wow-momo`, `iran-used-starlink-attacks-us-forces-washington-post-report`, `jurel-88-new-zealand-lead-243-christchurch-test`, `kochvac-tb-vaccine-iit-bhubaneswar-human-trials-2027`, `modi-naraz-fufa-delimitation-debate`, `om-operation-mole-100-crore-dhanush-mammootty`, `orbital-ai-data-centers-physics-wall-turyshev-jpl-analysis`, `pakistan-space-capability-china-help-cds-subramani`, `pawar-party-skips-india-meeting-alliance-rift-delimitation`, `pooran-last-ball-six-super-over-mi-emirates-desert-vipers-ilt20`, `rahul-gandhi-stalin-delimitation-bill-850-seats-opposition-split`, `rbi-restores-90-percent-daily-crr-floor-december-1`, `sensex-falls-989-points-it-profit-taking-oil-rupee`, `six-ipos-open-india-primary-market-december-calendar`, `trump-tsmc-arizona-groundbreaking-december-4-huang`, `two-more-tankers-hit-mines-hormuz-iran-says`, `uber-driver-mohamed-yusuf-dies-minnesota-charges-upgraded`, `yeh-prem-mol-liya-box-office-day-1-barjatya-second-biggest-opener`.

**Captions:** among the 47 articles with a hero, **0 missing `image_caption` and 0 one-word** — clean for the second straight week in writer-produced captions.

**Visual stories:** 1 article is flagged `is_visual_story` — `google-mirror-dimension-synthetic-web-chrome-ai-agents` — and it has a hero plus 2 inline images. Clean.

**Sourcer environment note:** `cv2` was MISSING at audit start (VM rebuild wiped pip packages, the known failure mode in AGENTS.md). Reinstalled `opencv-python-headless==4.10.0.84 --no-deps` plus `openai supabase beautifulsoup4 feedparser`; verified `cv2 4.10.0` with `CascadeClassifier` present. Without this, every sourcer run would have silently fallen back to center crop.

## Health snapshot

| Check | 2026-11-23 | 2026-11-30 |
|---|---|---|
| Articles audited | 68 | 78 |
| Zero sources | 0 | 0 |
| One source (< 2 gate) | 0 | 0 |
| Utility external-link flags | 0 | 0 |
| No hero image | 29 → 28 after fix (41.2%; 28 of 29 blocked) | 31 (39.7%; all 31 blocked by design, 0 unblocked) |
| Visual story with no image | 0 (0 visual stories) | 0 (1 visual story, has hero) |
| Missing key_takeaways column | 1 → 0 after fix | **16 → 0 after fix** |
| Missing data cards | 32 (1 by design) | **40 (5 by design)** |
| word_count NULL/0 | 1 → 0 after fix | 0 (5 trailer counts corrected) |
| Articles with any embed/inline/YouTube element | 12 of 68 (17.6%) | **25 of 78 (32.1%)** |

Other measured gaps:

- **Data-card collapse (item 1) — the 35 genuine no-card articles:** `air-india-ceo-gebremariam-free-hand-management-rejig`, `asia-shares-rally-ai-rebound-nvidia-fed-week`, `bangladesh-pakistan-five-year-trade-mou-essentials`, `bilaspur-old-age-home-wedding-kanhaiya-lal-sabina`, `canada-supreme-court-upholds-quebec-bill-21-religious-symbols-ban`, `deepmind-kavukcuoglu-self-improvement-gemini-ft-interview`, `defence-stocks-rally-motilal-oswal-bel-solar-hal`, `election-commission-fixes-website-flaw-voter-data-reuters`, `fssai-bisleri-one-batch-go-270-clarification-response`, `godfrey-phillips-shares-jump-lalit-modi-reconciles-bina-modi`, `google-mirror-dimension-synthetic-web-chrome-ai-agents`, `hyderabad-india-second-data-centre-hub-knight-frank`, `ice-agent-drags-man-california-grocery-store-video-lamont`, `india-rice-prices-surge-despite-record-stocks`, `indian-diet-daily-walks-early-type-2-diabetes-remission-study`, `indian-food-brands-go-global-amul-parle-wow-momo`, `jurel-88-new-zealand-lead-243-christchurch-test`, `kl-rahul-2000-test-runs-sena-second-indian-opener-gavaskar`, `measles-baiga-children-madhya-pradesh-vaccination-gap`, `naidu-south-share-lok-sabha-seat-rise-delimitation`, `nasscom-ai-reshape-not-replace-india-it-services-bpm-report`, `nvidia-chips-chinese-owned-us-firms-cbs-investigation`, `om-operation-mole-100-crore-dhanush-mammootty`, `pakistan-space-capability-china-help-cds-subramani`, `pawar-party-skips-india-meeting-alliance-rift-delimitation`, `rahul-gandhi-stalin-delimitation-bill-850-seats-opposition-split`, `ramayana-day-20-972-crore-net-1000-crore-club`, `ramayana-producer-namit-malhotra-no-ott-deal-450-crore`, `rbi-restores-90-percent-daily-crr-floor-december-1`, `sensex-falls-989-points-it-profit-taking-oil-rupee`, `supreme-court-ar-15-bans-second-amendment-arguments`, `supreme-court-hear-trump-asylum-ban-mullin-raices`, `tanvi-sharma-unnati-hooda-all-indian-syed-modi-semi-final`, `trump-big-modi-fan-praises-india-economy-g20`, `us-measles-cases-6039-cdc-nine-deaths-2026`. Plus 5 trailer briefs by design (`chaalchitro-the-ekchala-murders-trailer-out-tota-anirban-c-chanchal-c`, `chhoto-byomkesh-2-teaser-out-priyanka-s`, `gatto-official-trailer-out-in-cinemas-march-5-2027`, `mangolik-trailer-out-soumitrisha-gourab-c`, `remain-movie-trailer-out`). Not auto-added — never-pad reasoning as previous weeks; the fix belongs in the writer/enricher.
- **price_compare (item 2):** 11 articles, 14 cards: `global-brands-shift-orders-bangladesh-india-unrest`, `hetero-generic-lenacapavir-hiv-prevention-africa-shipments` (genuine), `india-electric-car-sales-festive-2026-fada-tata-leads`, `india-q2-gdp-forecasts-monday-release-farm-drag`, `indigo-resumes-jeddah-madinah-akasa-saudi-suspension-january-2027`, `iran-used-starlink-attacks-us-forces-washington-post-report` (genuine price), `norse-atlantic-bankruptcy-norwegian-subsidiary-787-leases-terminated`, `orbital-ai-data-centers-physics-wall-turyshev-jpl-analysis` (×2), `sebi-separate-exchange-pre-ipo-shares-consultation-paper-pandey`, `trump-backs-iraq-anti-smuggling-campaign-kurdish-crossings`, `yeh-prem-mol-liya-box-office-day-1-barjatya-second-biggest-opener` (×3).
- **Embed mix:** X-bearing body articles 2 (`godfrey-phillips-shares-jump-lalit-modi-reconciles-bina-modi`, `kl-rahul-2000-test-runs-sena-second-indian-opener-gavaskar` — links, not verified embeds). Instagram-bearing 0. `social_embeds` column non-empty on 0. YouTube via `<youtube>` tag 10 (`aakasamlo-oka-tara-review-roundup-critics`, the 5 trailer briefs, `inji-vellam-aachi-aachi-first-single-ar-rahman`, `rahul-gandhi-stalin-delimitation-bill-850-seats-opposition-split`, `ramayana-producer-namit-malhotra-no-ott-deal-450-crore`, `sp-group-tata-sons-buyback-capital-reduction`). Inline `<img>` beyond the hero: 19 articles, 24 images (led by `who-is-anjali-sud-detroit-flint-tubi-vimeo-siriusxm-ceo` ×3).
- **Social-native stories:** the audit script flagged **none** — no homepage headline matching instagram/viral/reel/youtube/tiktok/twitter lacks an embed. Clean.
- **Utility links:** zero flags. All 4 immigration and 3 travel homepage articles carry external links. Strongest: `ice-agent-drags-man-california-grocery-store-video-lamont` links `ice.gov`; `aclu-lawsuit-grand-jury-subpoenas-unmask-ice-critics-investigation-18` links `aclu.org`. Soft notes only: the 3 travel articles link news/trade outlets, no airline or official booking page; `supreme-court-hear-trump-asylum-ban-mullin-raices` links two news outlets and no court/federal page — not breaches of the zero-link rule.
- **Word count:** zero stored NULL/0 — first clean week on that check. The only stored sub-400 counts are the 5 trailer briefs (stored 62–77, measured 77–91; corrected in this run). No genuine sub-400 non-brief article.
- **Review bar (Nov 15 synthesized-voice standard):** the feed's one review is the carry-over `aakasamlo-oka-tara-review-roundup-critics` (689 words, published 2026-11-21), re-verified compliant — zero outlet/critic names in prose, `movie_review_ratings` card present, YouTube embed present. No new review reached the homepage this week (consistent with the OpenAI outage blocking review synthesis, e.g. Yeh Prem Mol Liya). The audit script's `review_thin_scenes` flag on the ACLU immigration article is a false positive (not a review).
- **Homepage composition:** categories — news 13, entertainment 13, markets-finance 12, technology 9, nri-world 9, sports 6, lifestyle-health 5, immigration 4, food 4, travel 3. Lifestyle-health is back on the feed (5 articles, vs 0 last week).

**Data-card adoption (78 articles, 49 cards):** key_dates 28, price_compare 14, checklist 4, match_scorecard 2, movie_review_ratings 1. **Zero this week: stat_grid, comparison, timeline, highlights, recipe, how_to, critic_table** (critic_table's absence remains expected under the synthesized-voice standard; stat_grid/comparison/timeline/highlights were all in use on 2026-11-16 and have now been zero for two straight weeks).

## Auto-fixes applied this run (all verified after patch)

1. **key_takeaways backfilled (16):** column NULL/empty → the items already present in each article's body takeaways div (4 items × 11 regular articles; 2–3 × 5 trailer briefs). All 16 DB-verified with non-empty columns after patch. Slugs listed in item 5 of the summary above; full list in the fix script.
2. **word_count corrected (5 trailer briefs):** `chaalchitro…` 65 → 87, `chhoto-byomkesh-2…` 62 → 84, `gatto…` 66 → 77, `mangolik…` 64 → 91, `remain-movie-trailer-out` 77 → 88 (pipeline convention: strip tags, unescape, split; all DB-verified).
3. **Sourcer environment restored:** `cv2` reinstalled after the VM rebuild wiped it (see hero section). No sourcer run was needed — zero unblocked imageless articles.
4. **Not auto-fixed (named for pipeline fixes):** the data-card collapse + `price_compare` default (items 1–2) and the writer's empty `key_takeaways` column (item 5) — producer-side defects; per-article card edits would recur next run.

## Performance watch — 1 payload over the +25% flag line, volume-driven

Measured live over the wire today (`curl`, `Accept-Encoding: gzip`, bytes downloaded):

| Payload | Nov 23 live | Nov 30 live | WoW |
|---|---|---|---|
| `data/homepage-feed.json` gz | 59,111 | 60,849 | +2.9% (slugs 68 → 78) |
| `data/category/news.json` gz | 17,476 | 17,957 | +2.8% (30 articles) |
| `data/category/entertainment.json` gz | 31,050 | 17,416 | −43.9% (31 articles) |
| `data/category/sports.json` gz | 30,587 | 17,509 | −42.8% (29 articles) |
| `data/category/markets-finance.json` gz | 34,964 | 14,737 | −57.8% (24 articles) |
| `data/category/immigration.json` gz | 17,630 | 26,483 | **+50.2% ⚠️** (42 articles vs 26; 631 B/article vs 678) |
| `data/category/travel.json` gz | 8,523 | 3,214 | −62.3% (4 articles) |
| `data/category/technology.json` gz | 15,061 | 13,630 | −9.5% (23 articles) |
| `data/category/food.json` gz | 17,297 | 6,339 | −63.4% (10 articles) |
| `data/category/lifestyle-health.json` gz | 14,579 | 3,967 | −72.8% (5 articles) |
| `data/category/nri-world.json` gz | 20,758 | 11,951 | −42.4% (19 articles) |
| Main JS gz | 244,560 (`index-DWdQcfSU.js`) | 244,560 (`index-DWdQcfSU.js`) | 0.0% — identical hash and size |
| Main CSS gz | 31,359 (`index-NBv6aZlI.css`) | 31,359 (`index-NBv6aZlI.css`) | 0.0% — identical hash and size |
| Homepage HTML | 6,563 raw | 6,563 raw | 0% |

**Verdict:** the one flagged payload (`immigration.json`) grew because its category file carries 42 articles vs 26 last week, not because articles got heavier — per-article gzipped bytes fell slightly (631 vs 678). The JS/CSS bundles are literally the same build as Nov 23 (and Nov 16). No un-minified or duplicated asset, no feed-format regression, nothing over ~500 KB gzipped (largest is the JS bundle at 244,560), nothing auto-fixed.

## Travel gallery coverage — no change: dead keys 0, uncovered 18 (all legacy)

Simulation of the page's exact first-match rule over all 50 guides and `travel-galleries.json`:

- **Dead keys (a): 0** — unchanged, no new dead key.
- **Uncovered experiences (b): 18 — identical legacy baseline, nothing new:** bahamas: Thunderball Grotto, Exumas · cabo: Snorkeling at Chileno Bay · dominican-republic: Indigenous Eyes Ecological Park · florida: all 7 (Walt Disney World, Orlando; Kennedy Space Center, Cape Canaveral; The Florida Keys & Key West; Everglades Airboat Tour; Miami Beach & South Beach; Clearwater Beach & Gulf Coast; BAPS Shri Swaminarayan Mandir, Bartow) · goa: Saturday Night Market, Arpora (left empty on purpose in the Oct 24 fill — no verified photo of the Arpora market exists on Commons) · new-york-city: all 7 (Jackson Heights Food Crawl, Queens; Statue of Liberty & Ellis Island; Central Park; The Metropolitan Museum of Art; Broadway Show; Brooklyn Bridge Walk & DUMBO; Top of the Rock or The Edge).
- **No `experiences` block at all (c): 2** — `florida`, `new-york-city` (neither has a gallery entry at all; unchanged legacy baseline).

**Week-over-week:** dead keys 0 → 0, uncovered 18 → 18 (same list). Every remaining item is the known legacy baseline. Exact guide wording for any future mechanical fix is in the checker output (`hidden_files/gallery_2026-11-30.json`). Nothing auto-fixed per instructions (key renames/reorders are ordering-sensitive).

## Scripts (reproducible)

- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_audit.py` — the article audit (raw results: `hidden_files/audit_2026-11-30_raw.json`; extra visual/blocked/caption pass: `hidden_files/extra_2026-11-30.py` / `extra_2026-11-30.json`)
- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_fix_2026-11-30.py` — key_takeaways backfills (16) + trailer word_count corrections (5), all DB-verified
- `~/workspace/goals/article-content-quality-improvements/hidden_files/travel_gallery_check.py` — the gallery simulation (results: `hidden_files/gallery_2026-11-30.json`)
