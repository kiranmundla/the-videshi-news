import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Helmet } from "react-helmet-async";
import Masthead from "@/components/Masthead";
import MarketTicker from "@/components/MarketTicker";
import SiteFooter from "@/components/SiteFooter";
import DiasporaPhotoStrip from "@/components/DiasporaPhotoStrip";
import MuseFeedSection from "@/components/MuseFeedSection";

import HappeningToday from "@/components/homepage/HappeningToday";
import HeroSection from "@/components/homepage/HeroSection";
import ImmigrationStrip from "@/components/homepage/ImmigrationStrip";
import NewsletterCTA from "@/components/homepage/NewsletterCTA";
import LeadListSection from "@/components/homepage/LeadListSection";
import RibbonSection from "@/components/homepage/RibbonSection";
import VoicesSection from "@/components/homepage/VoicesSection";
import EventsStrip from "@/components/homepage/EventsStrip";
import { useUserLocation } from "@/hooks/useUserLocation";
import InstagramPhotoScroll from "@/components/homepage/InstagramPhotoScroll";
import WhosXSpotlight, { getSpotlightIds } from "@/components/homepage/WhosXSpotlight";
import DailyWisdomCard from "@/components/homepage/DailyWisdomCard";
import OnThisDay from "@/components/homepage/OnThisDay";
import DailyQuiz from "@/components/homepage/DailyQuiz";
import ThePulse from "@/components/homepage/ThePulse";
import FridayLaughs from "@/components/homepage/FridayLaughs";
import ExploreHub from "@/components/homepage/ExploreHub";
import DevelopingStories from "@/components/homepage/DevelopingStories";
import DiasporaBriefs from "@/components/homepage/DiasporaBriefs";
import InterviewSpotlight from "@/components/homepage/InterviewSpotlight";
import JustInStrip from "@/components/homepage/JustInStrip";
import HubStrip from "@/components/homepage/HubStrip";
import YourHubBanner from "@/components/homepage/YourHubBanner";
import MoviesRail from "@/components/homepage/MoviesRail";
import RemittanceTracker from "@/components/RemittanceTracker";
import LazyMount from "@/components/LazyMount";
import StreamingPicks from "@/components/StreamingPicks";
import UpcomingTechEvents from "@/components/homepage/UpcomingTechEvents";
import AILeaderboard from "@/components/AILeaderboard";
import KeyUpdatesSection from "@/components/KeyUpdatesSection";
import ArticleCard from "@/components/ArticleCard";
import CategorySubTopics, { hasSubTopics } from "@/components/homepage/CategorySubTopics";
import SponsoredBanner from "@/components/SponsoredBanner";

/* The homepage Travel tab renders the ENTIRE travel section in
   place (Kiran, 2026-10-16) — the same TravelPageContent block the
   /travel route renders. Lazy: the homepage only pays for it when
   a reader actually opens the Travel tab. */
const TravelPageContent = lazy(() =>
  import("@/pages/TravelPage").then((m) => ({ default: m.TravelPageContent })),
);
import "@/components/homepage/homepage-v2.css";

import {
  Article,
  getArticlesByCategory,
  getCategoryArchive,
  getFeaturedArticle,
  getTopStories,
} from "@/lib/articles";

// ── Types ──
type EventItem = {
  id: string;
  title: string;
  date: string;
  time?: string;
  venue_name?: string;
  city?: string;
  state?: string;
  category?: string;
};

// ── Cache ──
const CACHE_KEY = "videshi_home_v2_cache";
const CACHE_TTL = 5 * 60 * 1000; // 5 minutes

type HomeCache = {
  ts: number;
  featured: Article | null;
  sections: Record<string, Article[]>;
  events: EventItem[];
  justIn?: Article[];
};

function loadCache(): HomeCache | null {
  try {
    const raw = sessionStorage.getItem(CACHE_KEY);
    if (!raw) return null;
    const cached = JSON.parse(raw) as HomeCache;
    if (Date.now() - cached.ts > CACHE_TTL) return null;
    return cached;
  } catch {
    return null;
  }
}

function saveCache(data: HomeCache) {
  try {
    sessionStorage.setItem(CACHE_KEY, JSON.stringify(data));
  } catch {}
}





/* ── Category Nav (above Featured section on homepage) ── */
const HOME_CATEGORIES = [
  { slug: "", label: "Home", path: "/" },
  { slug: "news", label: "India", path: "/news" },
  { slug: "nri-world", label: "World", path: "/nri-world" },
  { slug: "immigration", label: "Immigration", path: "/immigration" },
  { slug: "technology", label: "Technology", path: "/technology" },
  { slug: "sports", label: "Sports", path: "/sports" },
  { slug: "markets-finance", label: "Markets", path: "/markets-finance" },
  { slug: "entertainment", label: "Entertainment", path: "/entertainment" },
  { slug: "lifestyle-health", label: "Lifestyle", path: "/lifestyle-health" },
  { slug: "travel", label: "Travel", path: "/travel" },
  { slug: "food", label: "Food", path: "/food" },
  /* Cars tab PARKED 2026-10-16 (Kiran): the tab filtered articles
     by a "cars" category the writers never produce, so it always
     showed "No articles yet." The /cars pages (guides, compare,
     lease deals) stay live for direct visits — only this homepage
     tab is hidden. Restore = re-add the entry below.
  { slug: "cars", label: "Cars", path: "/cars" },
  */
];

function HomeCategoryNav({ selected, onSelect }: { selected: string; onSelect: (slug: string) => void }) {
  return (
    <div className="v2-home-cat-nav">
      <div className="v2-home-cat-nav-inner">
        {HOME_CATEGORIES.map((cat) => (
          <button
            key={cat.slug}
            onClick={() => onSelect(cat.slug)}
            className={`v2-home-cat-pill${cat.slug === selected ? " active" : ""}`}
          >
            {cat.label}
          </button>
        ))}
      </div>
    </div>
  );
}

/* ── Movie Reviews rail (review-tagged entertainment articles) ── */
/* ── Live Events Strip (rendered after hub icons on homepage) ── */
const LIVE_EVENTS = [
  { slug: "world-cup", label: "FIFA World Cup", path: "/world-cup", icon: "⚽" },
];

function LiveStrip() {
  if (LIVE_EVENTS.length === 0) return null;
  return (
    <div className="v2-home-live-strip">
      <span className="v2-home-live-dot-wrap">
        <span className="v2-home-live-ping" />
        <span className="v2-home-live-dot" />
      </span>
      <span className="v2-home-live-label">Live</span>
      {LIVE_EVENTS.map((e) => (
        <Link key={e.slug} to={e.path} className="v2-home-live-link">
          <span className="v2-home-live-icon">{e.icon}</span>
          <span className="v2-home-live-text">{e.label}</span>
        </Link>
      ))}
    </div>
  );
}

// ── Component ──
export default function IndexV2() {
  const { location: userLocation } = useUserLocation();
  const initialCache = useRef(loadCache()).current;
  const [featured, setFeatured] = useState<Article | null>(initialCache?.featured ?? null);
  const [sections, setSections] = useState<Record<string, Article[]>>(initialCache?.sections ?? {});
  const [events, setEvents] = useState<EventItem[]>(initialCache?.events ?? []);
  const [justIn, setJustIn] = useState<Article[]>(initialCache?.justIn ?? []);
  const [loading, setLoading] = useState(!initialCache);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(
    initialCache ? new Date(initialCache.ts) : null
  );
  const [selectedCategory, setSelectedCategory] = useState("");
  const [categoryArticles, setCategoryArticles] = useState<Article[]>([]);
  const [catLoading, setCatLoading] = useState(false);
  const [lifestyleExtra, setLifestyleExtra] = useState<Article[]>([]);
  const lifestyleFetchRef = useRef(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const catNavRef = useRef<HTMLDivElement>(null);

  // Read ?cat= from URL on mount / URL change
  useEffect(() => {
    const catParam = searchParams.get("cat");
    if (catParam) {
      setSelectedCategory(catParam);
      // Clear the query param so URL stays clean
      setSearchParams({}, { replace: true });
      // Scroll to category nav area
      setTimeout(() => {
        catNavRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 100);
    }
  }, [searchParams, setSearchParams]);

  // Reset category when logo is clicked (even if already on /)
  useEffect(() => {
    const reset = () => setSelectedCategory("");
    window.addEventListener("videshi-go-home", reset);
    return () => window.removeEventListener("videshi-go-home", reset);
  }, []);

  useEffect(() => {
    if (initialCache) return;

    const applyData = (
      f: Article | null,
      sp: Record<string, Article[]>,
      ev: EventItem[],
      ts: Date,
      ji?: Article[]
    ) => {
      setFeatured(f);
      setSections(sp);
      setEvents(ev);
      if (ji) setJustIn(ji);
      setLastUpdated(ts);
      setLoading(false);
      saveCache({ ts: Date.now(), featured: f, sections: sp, events: ev, justIn: ji ?? [] });
    };

    // Try static JSON first (CDN fast path)
    const fetchStaticJSON = async () => {
      try {
        const [feedResp, eventsResp] = await Promise.all([
          fetch(`/data/homepage-feed.json?v=${Date.now()}`),
          fetch(`/data/events-homepage.json?v=${Date.now()}`),
        ]);

        if (!feedResp.ok) throw new Error("Feed unavailable");

        const feedData = await feedResp.json();
        // If feed is older than 30 minutes, treat as stale and fallback to Supabase
        const feedAge = Date.now() - new Date(feedData.generated_at).getTime();
        if (feedAge > 30 * 60 * 1000) throw new Error("Feed stale");
        const eventsData = eventsResp.ok ? await eventsResp.json() : [];

        const sp: Record<string, Article[]> = {};
        for (const [k, v] of Object.entries(feedData.sections || {})) {
          sp[k] = v as Article[];
        }

        applyData(
          feedData.featured ?? null,
          sp,
          Array.isArray(eventsData) ? eventsData : [],
          new Date(feedData.generated_at),
          (feedData.just_in ?? []) as Article[]
        );
      } catch {
        // Fallback to Supabase
        fetchFromSupabase();
      }
    };

    const fetchFromSupabase = async () => {
      const timeout = setTimeout(() => setLoading(false), 8000);
      try {
        const [
          f,
          newsPool,
          nriPool,
          techPool,
          entPool,
          marketsPool,
          sportsPool,
          immPool,
          lifestylePool,
          foodPool,
          travelPool,
        ] = await Promise.all([
          getFeaturedArticle().catch(() => null),
          getArticlesByCategory("news", 20).catch(() => []),
          getArticlesByCategory("nri-world", 12).catch(() => []),
          getArticlesByCategory("technology", 12).catch(() => []),
          getArticlesByCategory("entertainment", 12).catch(() => []),
          getArticlesByCategory("markets-finance", 12).catch(() => []),
          getArticlesByCategory("sports", 12).catch(() => []),
          getArticlesByCategory("immigration", 12).catch(() => []),
          getArticlesByCategory("lifestyle-health", 12).catch(() => []),
          getArticlesByCategory("food", 8).catch(() => []),
          getArticlesByCategory("travel", 8).catch(() => []),
        ]);

        clearTimeout(timeout);

        const sp: Record<string, Article[]> = {
          news: newsPool,
          "nri-world": nriPool,
          technology: techPool,
          entertainment: entPool,
          "markets-finance": marketsPool,
          sports: sportsPool,
          immigration: immPool,
          "lifestyle-health": lifestylePool,
          food: foodPool,
          travel: travelPool,
        };

        // Fetch events
        let ev: EventItem[] = [];
        try {
          const evResp = await fetch("/data/events-homepage.json");
          if (evResp.ok) ev = await evResp.json();
        } catch {}

        // Build just_in from all pools (purely chronological, most recent 20 candidates)
        const allPool = [
          ...newsPool, ...nriPool, ...techPool, ...entPool,
          ...marketsPool, ...sportsPool, ...immPool,
          ...lifestylePool, ...foodPool, ...travelPool,
        ]
          .filter((a) => a.hero_image_url)
          .sort((a, b) => {
            const aTime = new Date(a.event_at || a.published_at).getTime();
            const bTime = new Date(b.event_at || b.published_at).getTime();
            return bTime - aTime;
          })
          .slice(0, 20);

        applyData(f, sp, ev, new Date(), allPool);
      } catch {
        clearTimeout(timeout);
        setLoading(false);
      }
    };

    fetchStaticJSON();
  }, []);

  // ── Lifestyle & Health supplement (Kiran, 2026-12-22) ──
  // The prebuilt homepage feed carries only a handful of recent
  // lifestyle articles (the category publishes slowly), so the
  // section rendered just 1 lead + 1 list row while peer sections
  // show 6–10. When the feed pool is below the peer standard
  // (lead + 6 list = 7), top it up from the category archive —
  // the same newest-first source the category page uses — capped
  // at 30 days old, the widest window any homepage rail uses.
  useEffect(() => {
    if (loading || lifestyleFetchRef.current) return;
    if (Object.keys(sections).length === 0) return;
    lifestyleFetchRef.current = true;
    const pool = sections["lifestyle-health"] ?? [];
    if (pool.length >= 7) return;
    getCategoryArchive("lifestyle-health", 16)
      .then((archive) => {
        const cutoff = Date.now() - 30 * 24 * 60 * 60 * 1000;
        const existingIds = new Set(
          Object.values(sections).flat().map((a) => a.id)
        );
        const extras = archive.filter(
          (a) =>
            !existingIds.has(a.id) &&
            new Date(a.published_at).getTime() >= cutoff
        );
        if (extras.length > 0) setLifestyleExtra(extras);
      })
      .catch(() => {});
  }, [loading, sections]);

  // ── Fetch articles when a category is selected ──
  useEffect(() => {
    if (!selectedCategory) {
      setCategoryArticles([]);
      return;
    }
    setCatLoading(true);
    // Try static JSON first, fallback to Supabase
    const fetchLimit = hasSubTopics(selectedCategory) ? 60 : 30;
    let cancelled = false;

    // Tab supplement (Kiran, 2026-12-22): the static category JSON
    // for slow categories can carry far fewer articles than peer
    // tabs show — lifestyle-health shipped with just 2, so the
    // Lifestyle tab rendered 2 cards while India/World showed 20+.
    // When the primary pool is under the peer floor (7), top it up
    // from the category archive (same newest-first source the
    // category page uses), deduped, ≤30 days old, up to 7 total.
    // Categories with a full pool are untouched.
    const TAB_MIN_COUNT = 7;
    const applyArticles = async (articles: Article[]) => {
      let merged = articles;
      // (travel's tab renders TravelPageContent, not this list —
      // don't spend an archive fetch on articles nobody will see.)
      if (merged.length < TAB_MIN_COUNT && selectedCategory !== "travel") {
        try {
          const archive = await getCategoryArchive(selectedCategory, 16);
          const cutoff = Date.now() - 30 * 24 * 60 * 60 * 1000;
          const seen = new Set(merged.map((a) => a.id));
          const extras = archive.filter(
            (a) =>
              !seen.has(a.id) &&
              new Date(a.published_at).getTime() >= cutoff
          );
          if (extras.length > 0) {
            merged = [...merged, ...extras].slice(0, TAB_MIN_COUNT);
          }
        } catch {
          /* keep the primary pool as-is */
        }
      }
      if (cancelled) return;
      setCategoryArticles(merged);
      setCatLoading(false);
    };

    fetch(`/data/category/${selectedCategory}.json`)
      .then((r) => {
        if (!r.ok) throw new Error("not found");
        return r.json();
      })
      .then((data) => {
        void applyArticles(data.articles ?? []);
      })
      .catch(() => {
        // Fallback to Supabase for categories without static JSON (e.g. immigration)
        getArticlesByCategory(selectedCategory, fetchLimit)
          .then((articles) => {
            void applyArticles(articles);
          })
          .catch(() => {
            if (!cancelled) setCatLoading(false);
          });
      });
    return () => {
      cancelled = true;
    };
  }, [selectedCategory]);

  // ── Scroll position save/restore ── (handled by useScrollRestore in App.tsx)

  // ── Derive layout data ──
  const layout = useMemo(() => {
    const shownIds = new Set<string>();

    // Exclude Who's Who spotlight articles from all pools
    for (const sid of getSpotlightIds()) shownIds.add(sid);

    // Featured
    if (featured) shownIds.add(featured.id);

    // All pools
    const allArticles = Object.values(sections).flat();

    // Trending: top 6 by recency across all sections
    const trending = [...allArticles]
      .filter((a) => !shownIds.has(a.id))
      .sort((a, b) => new Date(b.published_at).getTime() - new Date(a.published_at).getTime())
      .slice(0, 6);

    // Hero side: top article from each major category (excluding featured's category)
    const HERO_CATS: { slug: string }[] = [
      { slug: "immigration" },
      { slug: "news" },
      { slug: "nri-world" },
      { slug: "technology" },
      { slug: "entertainment" },
      { slug: "markets-finance" },
      { slug: "sports" },
    ];
    const heroSide: Article[] = [];
    const featuredCat = featured?.category ?? "";
    for (const { slug } of HERO_CATS) {
      if (slug === featuredCat) continue;
      const pool = sections[slug] ?? [];
      const pick = pool.find((a) => !shownIds.has(a.id));
      if (pick) heroSide.push(pick);
    }
    heroSide.forEach((a) => shownIds.add(a.id));

    // Immigration
    const immigration = (sections.immigration ?? []).filter((a) => !shownIds.has(a.id));

    // Technology
    const technology = (sections.technology ?? []).filter((a) => !shownIds.has(a.id));

    // Entertainment
    const entertainment = (sections.entertainment ?? []).filter((a) => !shownIds.has(a.id));

    // India News
    const news = (sections.news ?? []).filter((a) => !shownIds.has(a.id));

    // Markets & Finance
    const markets = (sections["markets-finance"] ?? []).filter((a) => !shownIds.has(a.id));

    // Interviews: extract from all sections BEFORE building category pools
    const allSectionArticles = [
      ...(sections["nri-world"] ?? []),
      ...(sections.news ?? []),
      ...(sections.immigration ?? []),
      ...(sections["markets-finance"] ?? []),
      ...(sections.sports ?? []),
      ...(sections.technology ?? []),
      ...(sections.entertainment ?? []),
      ...(sections["lifestyle-health"] ?? []),
      ...(sections.food ?? []),
      ...(sections.travel ?? []),
    ];
    const interviews = allSectionArticles.filter((a: any) => a.article_type === "interview");
    const interviewIds = new Set(interviews.map((a) => a.id));

    // NRI World (exclude interviews — they get their own section)
    const nriWorld = (sections["nri-world"] ?? []).filter((a) => !shownIds.has(a.id) && !interviewIds.has(a.id));

    // Sports
    const sports = (sections.sports ?? []).filter((a) => !shownIds.has(a.id));

    // Lifestyle & Health — feed pool first (newest), then any
    // archive supplement fetched above, deduped against everything
    // already placed on the page.
    const lifestylePool = sections["lifestyle-health"] ?? [];
    const lifestylePoolIds = new Set(lifestylePool.map((a) => a.id));
    const lifestyle = [
      ...lifestylePool.filter((a) => !shownIds.has(a.id)),
      ...lifestyleExtra.filter(
        (a) => !shownIds.has(a.id) && !lifestylePoolIds.has(a.id)
      ),
    ];

    // Food
    const food = (sections.food ?? []).filter((a) => !shownIds.has(a.id));

    // Travel
    const travel = (sections.travel ?? []).filter((a) => !shownIds.has(a.id));

    // Voices teaser: pick an immigration or NRI article with good excerpt
    const voicesTeaser =
      immigration.find((a) => a.excerpt && a.excerpt.length > 80) ??
      nriWorld.find((a) => a.excerpt && a.excerpt.length > 80) ??
      null;

    return {
      trending,
      heroSide,
      immigration,
      technology,
      entertainment,
      news,
      markets,
      nriWorld,
      sports,
      lifestyle,
      food,
      travel,
      voicesTeaser,
      interviews,
    };
  }, [featured, sections, lifestyleExtra]);

  if (loading) {
    return (
      <div className="min-h-screen">
        <Masthead />
        <main className="container py-20 text-center text-muted-foreground">
          Loading…
        </main>
      </div>
    );
  }

  return (
    <div className="min-h-screen flex flex-col">
      <Helmet>
        <title>The Videshi — News for the global Indian diaspora</title>
        <meta
          name="description"
          content="Editorial reporting and analysis for the global Indian diaspora — immigration, technology, entertainment, markets, NRI world, and sports."
        />
        <meta property="og:title" content="The Videshi" />
        <meta property="og:description" content="News for the global Indian diaspora" />
        {featured && <meta property="og:image" content={featured.hero_image_url} />}
        <link rel="canonical" href="https://www.thevideshi.com/" />
        <script type="application/ld+json">
          {JSON.stringify({
            "@context": "https://schema.org",
            "@graph": [
              {
                "@type": "NewsMediaOrganization",
                "@id": "https://www.thevideshi.com/#organization",
                name: "The Videshi",
                url: "https://www.thevideshi.com",
                logo: {
                  "@type": "ImageObject",
                  url: "https://www.thevideshi.com/logo.jpg",
                },
                sameAs: [
                  "https://www.instagram.com/thevideshi",
                  "https://x.com/thevideshi",
                ],
                description:
                  "Editorial reporting and analysis for the global Indian diaspora — immigration, technology, entertainment, markets, NRI world, and sports.",
              },
              {
                "@type": "WebSite",
                "@id": "https://www.thevideshi.com/#website",
                url: "https://www.thevideshi.com",
                name: "The Videshi",
                publisher: {
                  "@id": "https://www.thevideshi.com/#organization",
                },
                potentialAction: {
                  "@type": "SearchAction",
                  target: {
                    "@type": "EntryPoint",
                    urlTemplate:
                      "https://www.thevideshi.com/search?q={search_term_string}",
                  },
                  "query-input": "required name=search_term_string",
                },
              },
            ],
          })}
        </script>
      </Helmet>

      {/* 1. Masthead (includes category pills + community nav row) */}
      <Masthead />

      {/* 2. Hub Icons */}
      <HubStrip />

      {/* 3. Your Hub — personalized banner, distinct from the icon strip */}
      <YourHubBanner />

      {/* 4. Market Ticker */}
      <div className="container">
        <MarketTicker />
      </div>

      {/* 5. Happening Today */}
      <HappeningToday />

      <main className="flex-1 v2-main-sections">
        {/* Category Nav */}
        <div ref={catNavRef}>
          <HomeCategoryNav selected={selectedCategory} onSelect={setSelectedCategory} />
        </div>

        {selectedCategory ? (
          selectedCategory === "travel" ? (
            /* ── Travel tab = the ENTIRE travel section in place
               (Kiran, 2026-10-16): destinations scroll, travel
               news, the full guide index, visa quick reference and
               the agent CTA — identical to /travel, no separate
               article-grid view for this tab. ── */
            <Suspense fallback={<div className="container py-12 text-center text-muted-foreground">Loading…</div>}>
              <TravelPageContent />
            </Suspense>
          ) : (
          /* ── Category-filtered view ── */
          <>
            <KeyUpdatesSection category={selectedCategory} />
            {selectedCategory === "technology" && <AILeaderboard />}
            {selectedCategory === "technology" && <UpcomingTechEvents />}
            {catLoading ? (
              <div className="container py-12 text-center text-muted-foreground">Loading…</div>
            ) : categoryArticles.length === 0 ? (
              <div className="container py-12 text-center text-muted-foreground">No articles yet.</div>
            ) : hasSubTopics(selectedCategory) ? (
              /* Sub-topic grouped view */
              <CategorySubTopics category={selectedCategory} articles={categoryArticles} />
            ) : (
              /* Flat grid for categories without sub-topics */
              <section className="container" style={{ padding: "24px 16px" }}>
                <div style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
                  gap: "20px",
                }}>
                  {categoryArticles.map((a) => (
                    <ArticleCard key={a.id} article={a} variant="card" />
                  ))}
                </div>
              </section>
            )}
          </>
          )
        ) : (
          /* ── Full homepage view ── */
          <>
        <HeroSection lead={featured} side={layout.heroSide} />
        <DevelopingStories />

        {/* Just In — purely chronological, newest articles across all categories */}
        <JustInStrip
          articles={justIn.filter((a) => a.id !== featured?.id && !layout.heroSide.some((h) => h.id === a.id))}
          excludeIds={[featured?.id, ...layout.heroSide.map((h) => h.id)].filter(Boolean) as string[]}
        />

        {/* Exclusive Interview — editorial spotlight */}
        <InterviewSpotlight articles={layout.interviews} />

        {/* Events Near You — surfaced early for platform visibility */}
        <EventsStrip
          events={events}
          userLat={userLocation?.latitude}
          userLng={userLocation?.longitude}
          userCity={userLocation?.city}
        />

        {/* Diaspora Briefs (replaced Visual Stories, 2026-12-27;
            moved above Daily Wisdom at Kiran's request, 2026-12-27) */}
<LazyMount>
        <DiasporaBriefs />
        </LazyMount>

        {/* Daily Wisdom — picture-framed spiritual quote */}
<LazyMount>
        <DailyWisdomCard />
        </LazyMount>

        {/* On This Day — daily diaspora history card */}
<LazyMount>
        <OnThisDay />
        </LazyMount>

        {/* Daily 7 Quiz */}
<LazyMount>
        <DailyQuiz />
        </LazyMount>

        {/* The Pulse — community poll */}
<LazyMount>
        <ThePulse />
        </LazyMount>

        {/* Who's X — weekly spotlight */}
<LazyMount>
        <WhosXSpotlight />
        </LazyMount>

        {/* 7. Immigration Strip */}
<LazyMount>
        <ImmigrationStrip articles={layout.immigration} />
        </LazyMount>

        {/* 8. Newsletter CTA */}
<LazyMount>
        <NewsletterCTA />
        </LazyMount>

        {/* 9. (VoicesTeaser removed — VoicesSection below covers Voices) */}

        {/* 10. Technology (lead + list + conferences) */}
<LazyMount>
        <LeadListSection
          title="Technology"
          borderColor="#4527A0"
          categorySlug="technology"
          articles={layout.technology}
          listCount={9}
        />
        <UpcomingTechEvents />
        </LazyMount>

        {/* 11. Entertainment (lead + list — same style as Technology, 2026-10-14) */}
<LazyMount>
        <SponsoredBanner />
        <LeadListSection
          title="Entertainment"
          borderColor="#AD1457"
          categorySlug="entertainment"
          articles={layout.entertainment}
          listCount={5}
        />
        <MoviesRail />
        <StreamingPicks />
        <FridayLaughs />
        </LazyMount>

        {/* 12. India News (lead + list — same style as Technology, 2026-10-14) */}
<LazyMount>
        <LeadListSection
          title="India News"
          borderColor="#0B1D3A"
          categorySlug="news"
          articles={layout.news}
          listCount={7}
        />
        </LazyMount>

        {/* 13. World News (lead + list — same style as Technology, 2026-10-14) */}
<LazyMount>
        <LeadListSection
          title="World News"
          borderColor="#1565C0"
          categorySlug="nri-world"
          articles={layout.nriWorld}
          listCount={7}
        />
        </LazyMount>

        {/* 14. Markets & Finance (lead + list) */}
<LazyMount>
        <LeadListSection
          title="Markets & Finance"
          borderColor="#E65100"
          categorySlug="markets-finance"
          articles={layout.markets}
          listCount={6}
        />
        <RemittanceTracker />
        </LazyMount>

        {/* 15. Sports (horizontal ribbon — landscape) */}
<LazyMount>
        <RibbonSection
          title="Sports"
          borderColor="#2E7D32"
          categorySlug="sports"
          articles={layout.sports}
          aspectRatio="landscape"
        />
        </LazyMount>

        {/* 16. Travel (horizontal ribbon — landscape) */}
        {layout.travel.length > 0 && (
<LazyMount>
          <RibbonSection
            title="Travel"
            borderColor="#00695C"
            categorySlug="travel"
            articles={layout.travel}
            aspectRatio="landscape"
          />
        </LazyMount>
        )}

        {/* 16b. Explore hub — destinations, visa guides, trackers (under Travel) */}
<LazyMount>
        <ExploreHub />
        </LazyMount>

        {/* 17. Lifestyle & Health (lead + list) */}
        {layout.lifestyle.length > 0 && (
<LazyMount>
          <LeadListSection
            title="Lifestyle & Health"
            borderColor="#6A1B9A"
            categorySlug="lifestyle-health"
            articles={layout.lifestyle}
            listCount={6}
          />
        </LazyMount>
        )}

        {/* 18. Food (lead + list — vertical, same style as Lifestyle & Health, 2026-10-17) */}
        {layout.food.length > 0 && (
<LazyMount>
          <LeadListSection
            title="Food"
            borderColor="#BF360C"
            categorySlug="food"
            articles={layout.food}
            listCount={6}
          />
        </LazyMount>
        )}

        {/* 19. Voices (full section) */}
<LazyMount>
        <VoicesSection />
        </LazyMount>

        {/* 17b. From the Muse Feed (proof of concept, 2026-12-23) */}
<LazyMount>
        <MuseFeedSection />
        </LazyMount>

        {/* 18. Snapshots */}
<LazyMount>
        <DiasporaPhotoStrip />
        </LazyMount>
          </>
        )}
      </main>

      {/* 19. Footer */}
      <SiteFooter lastUpdated={lastUpdated} />
    </div>
  );
}
