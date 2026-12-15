# Enrichment Audit — 2026-12-14

Weekly audit per Kiran's standing directive (2026-10-11), extended 2026-10-17 to include site speed and the travel-gallery coverage check.

**Scope:** 33 unique articles on the LIVE homepage feed (generated 2026-12-14 11:00 UTC) — **down from 75 on 2026-12-07**. The local feed file (generated 16:13 UTC, after this audit's live fetch) carries 29 slugs; the 4 live-only slugs (`banks-raise-repo-linked-lending-rates-50-bps-rbi-hike-emi`, `chhattisgarh-organic-chamomile-first-export-germany-910-kg`, `telangana-unveils-13-policies-51-industrial-parks-global-summit`, `vinod-kambli-hospitalised-thane-responding-well-treatment`) had already rotated out locally. This audit covers the live 33 readers see. All 33 found in `p2_articles`. Published 2026-12-07 to 2026-12-13. Zero articles with zero sources; zero with only one source — the ≥2-source gate holds for the ninth straight week.

**Reportable items this week (details below):**
1. **Homepage volume halved: 33 articles vs 75 last week, and the food category file is now EMPTY** (`data/category/food.json` = 83 bytes gzipped, `articles: []`, live and local identical). Lifestyle-health is also off the homepage (0). This is the known production collapse (OpenAI credits exhausted Dec 7, Gemini depleted Dec 8 — no scoring LLM) reaching the feed: the homepage now carries a full week of articles (Dec 7–13) instead of ~2 days. Not a new blocker, but a material worsening of the known one; the unblock remains Kiran's OpenAI top-up.
2. **key_takeaways column regression: 11 of 33 articles (33.3%) had an EMPTY `key_takeaways` column despite takeaways present in the body** — up from 1 of 75 last week. All 11 backfilled from their own body takeaways div and DB-verified in this run (below). The writer has stopped populating the column again; the backfill is an instance fix, the producer fix is still owed.
3. **One UNBLOCKED no-hero article — sourcer attempted, honest miss:** `da-hike-68-percent-january-2027-8th-pay-commission` (news, 564 words) carries `image_backfill_blocked = false`. This run ran `image_sourcer.py --slug` on it: 0 candidates, no verified image — it stays imageless correctly under verified-or-nothing, but unblocked, so the backfill will keep retrying it. The sourcer log again shows the known headline entity-extraction garbage pairs ("More Possible", "With More", "January With") alongside no correct name to try (a DA/pay-commission story has no person to look up). Recommend the writer mark it `image_backfill_blocked = true` or the pipeline do so after a full sourcer miss — same recommendation as Dec 7, still open.
4. **`price_compare` misuse persists at lower volume: 19 of 40 cards (47.5%), down from 52 of 92 (56.5%).** All 6 sampled cards are again generic Item/Value tables wearing the type (drone-incident metrics, RBI repo-rate details, EMI estimate, chamomile export details) — the DA card on `da-hike-68-percent-january-2027-8th-pay-commission` is the one legitimate comparison-shaped use (pay level × DA scenario). `stat_grid` is zero for the fourth straight week. `how_to` appeared for the first time in weeks (2 cards). Same producer defect as Nov 16–Dec 7; not auto-fixed per-article.
5. **No utility external-link breach this week** — the Dec 7 SpiceJet zero-link case did not repeat. The feed's only travel article (`india-free-30-day-e-visa-all-asean-countries`) links `indianvisaonline.gov.in`; both immigration articles link out (`govinfo.gov`, `brookings.edu`).
6. **Performance: no growth regression — every flag is shrinkage.** Homepage feed −63.5% gzipped (fewer articles), food −96.9% (empty), lifestyle-health −50.1%. Largest growth is markets-finance +24.0%, just under the +25% line and volume-driven (53 articles vs 42; per-article bytes down). JS and CSS are byte-identical to last week (same hashes). Nothing over ~500 KB gzipped, nothing auto-fixed.

No zero-source article, no visual story on the feed at all this week (so no visual-story-without-image case), and no new dead travel-gallery key.

## Hero-image coverage — 14 no-hero, 13 deliberate blocks, 1 unblocked miss

**14 of 33 homepage articles (42.4%) have no hero, vs 33 of 75 (44.0%) on 2026-12-07. Homepage with-hero density 57.6%.**

**13 carry `image_backfill_blocked = true`** (deliberate stay-imageless per the verified-or-nothing bar). **1 is unblocked** — `da-hike-68-percent-january-2027-8th-pay-commission` — sourcer-attempted in this run with 0 candidates (item 3 above); not force-filled.

**Captions:** among the 19 articles with a hero, **0 missing `image_caption`**; 1 thin two-word caption — `broadcom-earnings-beat-ai-semiconductor-revenue-surges` ("Broadcom headquarters"). Otherwise clean for the fourth straight week.

**Visual stories:** 0 articles on the feed are flagged `is_visual_story` (last week: 1). Nothing to flag.

**Sourcer environment note:** `cv2` was MISSING again at audit start (VM rebuild wiped pip packages, the known failure mode in AGENTS.md). Reinstalled `opencv-python-headless==4.10.0.84 --no-deps`; verified `cv2 4.10.0` with `CascadeClassifier` present before the sourcer run above.

## Health snapshot

| Check | 2026-12-07 | 2026-12-14 |
|---|---|---|
| Articles audited | 75 | 33 |
| Zero sources | 0 | 0 |
| One source (< 2 gate) | 0 | 0 |
| Utility external-link flags | 1 (SpiceJet) | 0 |
| No hero image | 33 (44.0%; 31 blocked, 2 unblocked) | 14 (42.4%; 13 blocked, **1 unblocked sourcer miss**) |
| Visual story with no image | 0 (1 visual story) | 0 (0 visual stories on feed) |
| Missing key_takeaways column | 1 → 0 after fix | **11 → 0 after fix** |
| Missing data cards | 19 (0 by design) | 11 (3 trailer briefs by design → 8 genuine) |
| word_count NULL/0 or sub-400 stored | 0 | **1 NULL (review, fixed → 765)** + 3 trailer briefs by design |
| Articles with any embed/inline/YouTube element | 19 of 75 (25.3%) | 12 of 33 (36.4%) |

Other measured gaps:

- **Data cards (item 4):** 40 cards on 22 articles: `price_compare` 19, `key_dates` 15, `checklist` 3, `how_to` 2, `movie_review_ratings` 1. **Zero this week: stat_grid (4th straight week), comparison, timeline, highlights, recipe, match_scorecard, critic_table** (critic_table's absence remains expected under the synthesized-voice standard). The 11 no-card articles: `adobe-earnings-beat-record-revenue-arr-growth-misses-target`, `broadcom-earnings-beat-ai-semiconductor-revenue-surges`, `costco-earnings-beat-estimates-revenue-q1-fiscal-2027`, `emily-in-paris-the-final-season-trailer-out` (trailer brief), `india-orders-seized-scotch-released-ceta-customs`, `jaan-hai-tu-meri-vedang-teaser-out` (trailer brief), `nvidia-shareholder-sues-board-jensen-huang-reinstatement`, `oil-falls-fourth-session-surplus-hormuz-shipping-risk`, `rbi-warns-instant-loans-borrowers-cannot-repay-swaminathan`, `supreme-court-family-pension-compassionate-appointment-jamwal`, `vought-rising-trailer-out` (trailer brief). Three of the four earnings reports (Adobe, Broadcom, Costco) carry no card at all while other articles' generic tables are typed `price_compare` — the typing defect cuts both ways. Not auto-added — never-pad reasoning as previous weeks.
- **Embed mix:** YouTube via `<youtube>` tag 5 (`emily-in-paris-the-final-season-trailer-out`, `jaan-hai-tu-meri-vedang-teaser-out`, `vought-rising-trailer-out`, `mayan-chapter-1-review-roundup-critics`, `nvidia-shareholder-sues-board-jensen-huang-reinstatement`) — up from 3. Inline `<img>` beyond the hero: 11 articles, 22 images (led by the three trailer briefs and the Nvidia report). X-bearing body 1 (`fortis-acquire-gleneagles-india-ihh-infusion`, a link). Instagram-bearing body 0. `social_embeds` column non-empty on 0.
- **Social-native stories:** none flagged — every headline matching the social keywords is a trailer brief or the review, and all carry their YouTube embed. No genuine case.
- **Utility links:** 0 flags (item 5). 9 articles overall have zero body external links (`bangladesh-says-nine-suspected-indian-drones-entered-airspace`, `da-hike-68-percent-january-2027-8th-pay-commission`, `gukesh-beats-sindarov-game-11-world-championship-2026`, `mayan-chapter-1-review-roundup-critics`, `smit-machchhar-ndtv-indian-of-the-year-2026`, `supreme-court-family-pension-compassionate-appointment-jamwal`, plus the 3 trailer briefs) — none falls under the utility rule.
- **Word count:** 1 stored NULL — `mayan-chapter-1-review-roundup-critics` — fixed to its measured 765 in this run. The 3 stored sub-400 counts are trailer briefs (`emily-in-paris…` 86, `jaan-hai-tu-meri…` 80, `vought-rising…` 87; ~104–106 measured) — by design.
- **Review bar (Nov 15 synthesized-voice standard):** the feed's one review is `mayan-chapter-1-review-roundup-critics` (765 words, published 2026-12-13) — verified compliant: zero outlet/critic names in prose, `movie_review_ratings` card present, YouTube embed present. Its only defect was the NULL `word_count`, fixed above.
- **Homepage composition:** categories — markets-finance 12, news 7, entertainment 4, technology 3, sports 2, immigration 2, nri-world 2, travel 1. **Food and lifestyle-health have both dropped off the homepage entirely (0 each)** — a direct symptom of item 1, not an enrichment breach.

## Auto-fixes applied this run (all verified after patch)

1. **key_takeaways backfilled (11):** `adobe-earnings-beat-record-revenue-arr-growth-misses-target` (4), `broadcom-earnings-beat-ai-semiconductor-revenue-surges` (4), `costco-earnings-beat-estimates-revenue-q1-fiscal-2027` (4), `da-hike-68-percent-january-2027-8th-pay-commission` (4), `emily-in-paris-the-final-season-trailer-out` (3), `h1b-fraud-crackdown-bill-250000-fine-10-year-ban` (4), `jaan-hai-tu-meri-vedang-teaser-out` (3), `mutual-fund-real-return-inflation-rbi-fy27-cpi-53` (4), `supreme-court-family-pension-compassionate-appointment-jamwal` (4), `vought-rising-trailer-out` (3), `who-is-manish-sharma-mumbai-accenture-americas-ceo-returns` (4) — column NULL/empty → the items already present in each body takeaways div. DB-verified non-empty after patch (11/11).
2. **word_count fixed (1):** `mayan-chapter-1-review-roundup-critics` — NULL → 765 (measured from body). DB-verified.
3. **Sourcer attempted (1, no change):** `da-hike-68-percent-january-2027-8th-pay-commission` — full sourcer run, 0 candidates; correctly remains imageless. No image was force-filled.
4. **Sourcer environment restored:** `cv2` reinstalled after the VM rebuild wiped it (see hero section).
5. **Not auto-fixed (named for pipeline fixes):** the writer's key_takeaways column omission (item 2 — 11 instances fixed here, producer fix still owed), the unblocked imageless flag (item 3), and the `price_compare` default / data-card typing (item 4) — all producer-side defects; per-article edits would recur next run.

## Performance watch — no growth regression; all movement is production-volume shrinkage

Measured live over the wire today (`curl`, `Accept-Encoding: gzip`, bytes downloaded):

| Payload | Dec 7 live | Dec 14 live | WoW |
|---|---|---|---|
| `data/homepage-feed.json` gz | 67,582 | 24,685 | −63.5% (slugs 75 → 33) |
| `data/category/news.json` gz | 21,220 | 25,729 | +21.2% (39 articles vs 32; 660 B/article vs 663 — flat) |
| `data/category/entertainment.json` gz | 9,768 | 6,865 | −29.7% (18 articles) |
| `data/category/sports.json` gz | 10,720 | 11,117 | +3.7% (19 articles) |
| `data/category/markets-finance.json` gz | 28,295 | 35,089 | +24.0% (53 articles vs 42; 662 B/article vs 674 — per-article down) |
| `data/category/immigration.json` gz | 13,312 | 14,475 | +8.7% (21 articles) |
| `data/category/travel.json` gz | 6,439 | 5,343 | −17.0% (7 articles vs 9) |
| `data/category/technology.json` gz | 13,579 | 16,770 | +23.5% (24 articles vs 20) |
| `data/category/food.json` gz | 2,703 | 83 | −96.9% ⚠️ (0 articles — category file EMPTY) |
| `data/category/lifestyle-health.json` gz | 6,805 | 3,399 | −50.1% (4 articles vs 9) |
| `data/category/nri-world.json` gz | 14,747 | 16,923 | +14.8% (25 articles vs 22) |
| Main JS gz | 244,554 (`index-CtyLcfJm.js`) | 244,554 (`index-CtyLcfJm.js`) | 0.0% — identical hash and size |
| Main CSS gz | 31,359 (`index-NBv6aZlI.css`) | 31,359 (`index-NBv6aZlI.css`) | 0.0% — identical hash and size |
| Homepage HTML | 6,563 raw | 6,563 raw | 0% |

**Verdict:** no payload crossed the +25% growth flag line, and nothing exceeds ~500 KB gzipped (largest is the JS bundle at 244,554). The two largest growers (markets-finance, technology) grew on article count with per-article bytes flat-to-down. The week's real story is the opposite of bloat: the homepage feed shrank −63.5% and the food category file is empty because production has collapsed (item 1). No un-minified or duplicated asset, no feed-format regression, nothing auto-fixed.

## Travel gallery coverage — no change: dead keys 0, uncovered 18 (all legacy)

Simulation of the page's exact first-match rule over all 50 guides and `travel-galleries.json`:

- **Dead keys (a): 0** — unchanged, no new dead key.
- **Uncovered experiences (b): 18 — identical legacy baseline, nothing new:** bahamas: Thunderball Grotto, Exumas · cabo: Snorkeling at Chileno Bay · dominican-republic: Indigenous Eyes Ecological Park · florida: all 7 (Walt Disney World, Orlando; Kennedy Space Center, Cape Canaveral; The Florida Keys & Key West; Everglades Airboat Tour; Miami Beach & South Beach; Clearwater Beach & Gulf Coast; BAPS Shri Swaminarayan Mandir, Bartow) · goa: Saturday Night Market, Arpora (left empty on purpose in the Oct 24 fill — no verified photo of the Arpora market exists on Commons) · new-york-city: all 7 (Jackson Heights Food Crawl, Queens; Statue of Liberty & Ellis Island; Central Park; The Metropolitan Museum of Art; Broadway Show; Brooklyn Bridge Walk & DUMBO; Top of the Rock or The Edge).
- **No `experiences` block at all (c): 2** — `florida`, `new-york-city` (neither has a gallery entry at all; unchanged legacy baseline).

**Week-over-week:** dead keys 0 → 0, uncovered 18 → 18 (same list). Every remaining item is the known legacy baseline. Exact guide wording for any future mechanical fix is in the checker output (`hidden_files/gallery_2026-12-14.json`). Nothing auto-fixed per instructions (key renames/reorders are ordering-sensitive).

## Scripts (reproducible)

- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_audit_live.py` — the article audit against the live feed snapshot (`hidden_files/live_feed_2026-12-14.json`; raw results: `hidden_files/audit_2026-12-14_raw.json`; extra visual/blocked/caption pass: `hidden_files/extra_2026-12-14.py` / `extra_2026-12-14.json`)
- `~/workspace/goals/article-content-quality-improvements/hidden_files/enrichment_fix_2026-12-14.py` — key_takeaways backfill (11) + word_count fix (1), DB-verified
- `~/workspace/goals/article-content-quality-improvements/hidden_files/travel_gallery_check.py` — the gallery simulation (results: `hidden_files/gallery_2026-12-14.json`)
