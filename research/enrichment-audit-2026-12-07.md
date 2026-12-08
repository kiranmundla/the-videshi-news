# Enrichment Audit — 2026-12-07

Weekly audit per Kiran's standing directive (2026-10-11), extended 2026-10-17 to include site speed and the travel-gallery coverage check.

**Scope:** 75 unique articles on the homepage feed (down from 78 on 2026-11-30). Live feed generated 2026-12-07 15:43 UTC; the live slug set and the local feed file are identical (75/75). All 75 found in `p2_articles`. Zero articles with zero sources; zero with only one source — the ≥2-source gate holds for the eighth straight week. Homepage articles were published 2026-11-21 to 2026-12-07 (the Nov 21 review is a carry-over; the rest is the current production week).

**Reportable items this week (details below):**
1. **NEW utility external-link breach: `spicejet-no-scheduled-flights-thursday-cash-crunch` (travel, 707 words) has ZERO external links in its body** — no airline, DGCA, airport, or news link at all. It is the only utility-category breach this week (all 9 immigration articles carry external links, incl. `uscis.gov` and `justice.gov`). Not auto-fixed: the right destination (SpiceJet's official status page / DGCA) is an editorial choice, and body edits are producer-side. Named here for the writer/enricher fix.
2. **Two UNBLOCKED no-hero articles — sourcer attempted on both, honest misses:** `fbi-reward-25000-amit-patel-columbus-killing` (nri-world, 527 words) and `vamsi-mootha-joins-society-for-science-board` (nri-world, 599 words) carry `image_backfill_blocked = false` (last week: 0 unblocked). This run ran `image_sourcer.py --slug` (dry run) on both: 0 candidates, no verified image found — both stay imageless correctly under verified-or-nothing, but the writer left them unblocked, so the backfill will keep retrying them. The sourcer logs again show the known headline entity-extraction garbage pairs alongside the correct names ("Raises Reward", "Businessman Amit", "Science Fairs", "Governance Vamsi" — the correct "Amit Patel" / "Vamsi Mootha" were also tried and returned 0). Recommend the writer mark both `image_backfill_blocked = true` or the pipeline do so after a full sourcer miss.
3. **Data-card count recovered, `price_compare` misuse exploded: articles with zero data cards fell to 19 of 75 (25.3%), from 40 of 78 (51.3%) on Nov 30 — but `price_compare` is now 52 of 92 cards (56.5%), on 38 of 75 articles, vs 14 cards on 11 articles last week.** All 6 sampled `price_compare` cards are generic Item/Value or stat/route tables wearing the type (8th Pay Commission fitment scenarios ×2 on one article, Air India route table, Easy Connect network stats, MCU box-office table, advance-sales breakdown) — none is an actual price-vs-price comparison. The writer now emits cards again, but defaults nearly every table to `price_compare`; `stat_grid` remains at zero for the third straight week. Same producer defect as Nov 16/23/30, now at 3.7× the card volume. Not auto-fixed per-article.
4. **Performance flags are all volume-driven, no regression:** `markets-finance.json` +92.0% (42 articles vs 24; 673 B/article vs 614), `travel.json` +100.4% (9 vs 4; per-article down), `lifestyle-health.json` +71.5% (9 vs 5; per-article down), `news.json` +18.2%. JS bundle is a new hash at essentially identical size (244,554 vs 244,560 gz); CSS byte-identical. Nothing over ~500 KB gzipped, nothing auto-fixed.
5. **key_takeaways column gap nearly closed: only 1 of 75 articles had an empty column despite takeaways in the body** (`hanuman-sequel-ip-dispute-chaitanya-reddy-jai-hanuman-hanuman-2`, 4 items) — backfilled and DB-verified in this run (below). Down from 16 last week.
6. **Embed/inline richness slipped back: 19 of 75 articles (25.3%) carry any inline image, YouTube element, or social embed, down from 25 of 78 (32.1%).** YouTube via `<youtube>` tag fell 10 → 3. X embeds still effectively 0 (1 article links x.com; TwitterAPI.io remains depleted, top-up still Kiran's).

No zero-source article, no visual story without an image (the feed's 1 visual story has its hero), and no new dead travel-gallery key.

## Hero-image coverage — 33 no-hero, 31 deliberate blocks, 2 unblocked misses

**33 of 75 homepage articles (44.0%) have no hero, vs 31 of 78 (39.7%) on 2026-11-30. Homepage with-hero density 56.0%.**

**31 carry `image_backfill_blocked = true`** (deliberate stay-imageless per the verified-or-nothing bar). **2 are unblocked** — `fbi-reward-25000-amit-patel-columbus-killing` and `vamsi-mootha-joins-society-for-science-board` — both sourcer-attempted in this run with 0 candidates (item 2 above); neither was force-filled.

**Captions:** among the 42 articles with a hero, **0 missing `image_caption` and 0 one-word** — clean for the third straight week.

**Visual stories:** 1 article is flagged `is_visual_story` — `narayana-murthy-ai-job-creator-it-firms-lecture` — and it has a hero. Clean.

**Sourcer environment note:** `cv2` was MISSING again at audit start (VM rebuild wiped pip packages, the known failure mode in AGENTS.md). Reinstalled `opencv-python-headless==4.10.0.84 --no-deps` plus `openai supabase beautifulsoup4 feedparser`; verified `cv2 4.10.0` with `CascadeClassifier` present before the sourcer runs above.

## Health snapshot

| Check | 2026-11-30 | 2026-12-07 |
|---|---|---|
| Articles audited | 78 | 75 |
| Zero sources | 0 | 0 |
| One source (< 2 gate) | 0 | 0 |
| Utility external-link flags | 0 | **1 (SpiceJet, zero links)** |
| No hero image | 31 (39.7%; all 31 blocked) | 33 (44.0%; 31 blocked, **2 unblocked sourcer misses**) |
| Visual story with no image | 0 (1 visual story) | 0 (1 visual story, has hero) |
| Missing key_takeaways column | 16 → 0 after fix | **1 → 0 after fix** |
| Missing data cards | 40 (5 by design) | **19 (0 by design — no trailer briefs on feed)** |
| word_count NULL/0 or sub-400 stored | 0 NULL (5 trailer counts corrected) | 0 — no stored sub-400 at all |
| Articles with any embed/inline/YouTube element | 25 of 78 (32.1%) | **19 of 75 (25.3%)** |

Other measured gaps:

- **Data cards (items 3):** 92 cards on 56 articles: `price_compare` 52, `key_dates` 32, `checklist` 6, `match_scorecard` 1, `movie_review_ratings` 1. **Zero this week: stat_grid, comparison, timeline, highlights, recipe, how_to, critic_table** (critic_table's absence remains expected under the synthesized-voice standard; stat_grid has now been zero for three straight weeks while 52 generic tables were typed `price_compare` instead). The 19 genuine no-card articles: `baroda-andhra-syed-mushtaq-ali-trophy-final-preview`, `doha-forum-leaders-us-iran-war-exit-strategy-gaza-strikes`, `hanuman-sequel-ip-dispute-chaitanya-reddy-jai-hanuman-hanuman-2`, `ice-agent-shoots-man-san-antonio-texas-hospital`, `india-bid-2027-junior-2030-senior-hockey-world-cups`, `india-rejects-pakistan-balochistan-reko-diq-attack-claim`, `indigo-flight-damaged-srinagar-landing-runway-shut-five-hours`, `mamata-banerjee-ticket-rethink-delimitation-cross-voting-astrology`, `mt-desh-viraat-projectile-attack-fujairah-33-crew-safe`, `nita-ambani-bharatanatyam-nmacc-civilization-to-nation`, `nvidia-huang-did-not-recall-138-times-house-transcript-megaspeed`, `odisha-hooch-toll-25-confirmed-bjd-bandh-simulia`, `odisha-hooch-toll-official-33-media-37-simulia-prohibition`, `openai-anthropic-models-weaknesses-internet-encryption`, `ryan-nene-interlatent-y-combinator-winter-2027`, `sitharaman-gold-prices-fall-borrowers-time-reclaim-pledged-gold`, `supreme-court-third-country-deportations-arguments-december-9`, `thailand-yi-peng-lantern-festival-queues-fire-risk-flights`, `wef-future-of-jobs-ai-create-displace-2032`. Not auto-added — never-pad reasoning as previous weeks; the fix belongs in the writer/enricher, and the `price_compare` default needs the same pipeline fix.
- **Embed mix:** YouTube via `<youtube>` tag 3 (`aakasamlo-oka-tara-review-roundup-critics`, `avengers-doomsday-india-advance-sales-100-crore`, `ramayana-china-release-january-2027`). Inline `<img>` beyond the hero: 15 articles, 21 images (led by the two Gukesh–Sindarov game reports ×2 each). Instagram-bearing body 1 (`air-india-easy-connect-guwahati-14-destinations-delhi`, a link). X-bearing body 1 (`nvidia-huang-did-not-recall-138-times-house-transcript-megaspeed`, a link). `social_embeds` column non-empty on 0.
- **Social-native stories:** the audit script flagged 1 — `thailand-yi-peng-lantern-festival-queues-fire-risk-flights` — a false positive: the headline word "Viral" triggered the check; it is a festival news story with 2 inline images and 2 external links, not a social-native story missing its embed. No genuine case.
- **Utility links:** 1 flag (item 1). All 9 immigration articles carry external links (strongest: `india-us-trade-deal-h1b-visas-outside-framework` and `us-premium-processing-timeframe-rule-clears-white-house-review` link `uscis.gov`; `fbi-reward-25000-amit-patel-columbus-killing` links `fbi.gov`). 15 articles overall have zero body external links, but only the SpiceJet travel article falls under the utility rule.
- **Word count:** zero stored NULL/0 and zero stored sub-400 — clean for the second straight week, and this week with no trailer briefs on the feed there are no by-design exceptions.
- **Review bar (Nov 15 synthesized-voice standard):** the feed's one review is again the carry-over `aakasamlo-oka-tara-review-roundup-critics` (689 words, published 2026-11-21), re-verified compliant — zero outlet/critic names in prose, `movie_review_ratings` card present, YouTube embed present. No new review reached the homepage this week. (The audit script's review-slug matches on `baroda-andhra-…-final-preview` and `us-premium-processing-…-review` are slug false positives, not reviews.)
- **Homepage composition:** categories — news 14, markets-finance 13, nri-world 12, immigration 9, sports 7, travel 6, technology 6, entertainment 4, lifestyle-health 4. **Food has dropped off the homepage entirely (0, vs 4 last week)** and entertainment is thin at 4 — composition notes, not enrichment breaches.

## Auto-fixes applied this run (all verified after patch)

1. **key_takeaways backfilled (1):** `hanuman-sequel-ip-dispute-chaitanya-reddy-jai-hanuman-hanuman-2` — column NULL/empty → the 4 items already present in its body takeaways div. DB-verified non-empty after patch.
2. **Sourcer attempted (2, no change):** `fbi-reward-25000-amit-patel-columbus-killing` and `vamsi-mootha-joins-society-for-science-board` — full sourcer dry runs, 0 candidates each; both correctly remain imageless. No image was force-filled.
3. **Sourcer environment restored:** `cv2` reinstalled after the VM rebuild wiped it (see hero section).
4. **Not auto-fixed (named for pipeline fixes):** the SpiceJet zero-link body (item 1), the two unblocked imageless flags (item 2), and the `price_compare` default / data-card typing (item 3) — all producer-side defects; per-article edits would recur next run.

## Performance watch — 3 payloads over the +25% flag line, all volume-driven

Measured live over the wire today (`curl`, `Accept-Encoding: gzip`, bytes downloaded):

| Payload | Nov 30 live | Dec 7 live | WoW |
|---|---|---|---|
| `data/homepage-feed.json` gz | 60,849 | 67,582 | +11.1% (slugs 78 → 75) |
| `data/category/news.json` gz | 17,957 | 21,220 | +18.2% (32 articles vs 30) |
| `data/category/entertainment.json` gz | 17,416 | 9,768 | −43.9% (17 articles) |
| `data/category/sports.json` gz | 17,509 | 10,720 | −38.8% (18 articles) |
| `data/category/markets-finance.json` gz | 14,737 | 28,295 | **+92.0% ⚠️** (42 articles vs 24; 673 B/article vs 614) |
| `data/category/immigration.json` gz | 26,483 | 13,312 | −49.7% (19 articles vs 42) |
| `data/category/travel.json` gz | 3,214 | 6,439 | **+100.4% ⚠️** (9 articles vs 4; 715 B/article vs 804 — per-article down) |
| `data/category/technology.json` gz | 13,630 | 13,579 | −0.4% (20 articles) |
| `data/category/food.json` gz | 6,339 | 2,703 | −57.4% (4 articles) |
| `data/category/lifestyle-health.json` gz | 3,967 | 6,805 | **+71.5% ⚠️** (9 articles vs 5; 756 B/article vs 793 — per-article down) |
| `data/category/nri-world.json` gz | 11,951 | 14,747 | +23.4% (22 articles vs 19) |
| Main JS gz | 244,560 (`index-DWdQcfSU.js`) | 244,554 (`index-CtyLcfJm.js`) | −0.0% — new hash, same size |
| Main CSS gz | 31,359 (`index-NBv6aZlI.css`) | 31,359 (`index-NBv6aZlI.css`) | 0.0% — identical hash and size |
| Homepage HTML | 6,563 raw | 6,563 raw | 0% |

**Verdict:** all three flagged payloads grew because their category files carry more articles, not because articles got heavier — per-article gzipped bytes fell for travel and lifestyle-health and rose only modestly for markets-finance (+9.6%, within the larger card payloads those articles now carry). The homepage feed grew +11.1% on fewer slugs, consistent with the week's heavier data-card payloads (92 cards vs 49). No un-minified or duplicated asset, no feed-format regression, nothing over ~500 KB gzipped (largest is the JS bundle at 244,554), nothing auto-fixed.

## Travel gallery coverage — no change: dead keys 0, uncovered 18 (all legacy)

Simulation of the page's exact first-match rule over all 50 guides and `travel-galleries.json`:

- **Dead keys (a): 0** — unchanged, no new dead key.
- **Uncovered experiences (b): 18 — identical legacy baseline, nothing new:** bahamas: Thunderball Grotto, Exumas · cabo: Snorkeling at Chileno Bay · dominican-republic: Indigenous Eyes Ecological Park · florida: all 7 (Walt Disney World, Orlando; Kennedy Space Center, Cape Canaveral; The Florida Keys & Key West; Everglades Airboat Tour; Miami Beach & South Beach; Clearwater Beach & Gulf Coast; BAPS Shri Swaminarayan Mandir, Bartow) · goa: Saturday Night Market, Arpora (left empty on purpose in the Oct 24 fill — no verified photo of the Arpora market exists on Commons) · new-york-city: all 7 (Jackson Heights Food Crawl, Queens; Statue of Liberty & Ellis Island; Central Park; The Metropolitan Museum of Art; Broadway Show; Brooklyn Bridge Walk & DUMBO; Top of the Rock or The Edge).
- **No `experiences` block at all (c): 2** — `florida`, `new-york-city` (neither has a gallery entry at all; unchanged legacy baseline).

**Week-over-week:** dead keys 0 → 0, uncovered 18 → 18 (same list). Every remaining item is the known legacy baseline. Exact guide wording for any future mechanical fix is in the checker output (`hidden_files/gallery_2026-12-07.json`). Nothing auto-fixed per instructions (key renames/reorders are ordering-sensitive).

## Scripts (reproducible)

- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_audit.py` — the article audit (raw results: `hidden_files/audit_2026-12-07_raw.json`; extra visual/blocked/caption pass: `hidden_files/extra_2026-12-07.py` / `extra_2026-12-07.json`)
- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_fix_2026-12-07.py` — key_takeaways backfill (1), DB-verified
- `~/workspace/goals/article-content-quality-improvements/hidden_files/travel_gallery_check.py` — the gallery simulation (results: `hidden_files/gallery_2026-12-07.json`)
