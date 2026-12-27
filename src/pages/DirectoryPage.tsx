import { useEffect, useState, useCallback, useRef } from "react";
import { useSearchParams, Link } from "react-router-dom";
import RecommendBusinessModal from "@/components/RecommendBusinessModal";
import { Helmet } from "react-helmet-async";
import Masthead from "@/components/Masthead";
import HubStrip from "@/components/homepage/HubStrip";
import CategoryPills from "@/components/CategoryPills";
import SiteFooter from "@/components/SiteFooter";
import {
  DirectoryListing,
  ListingWithDistance,
  getDirectoryListings,
  sortListingsByDistance,
  DIRECTORY_CATEGORIES,
  CATEGORY_ICONS,
  CATEGORY_COLORS,
  SUBCATEGORIES_BY_CATEGORY,
  SUBCATEGORY_ICONS,
} from "@/lib/directory";
import { CITY_GROUPS } from "@/lib/events";
import { formatDistance } from "@/lib/geo";
import { useUserLocation } from "@/hooks/useUserLocation";
import {
  useHubLocation,
  getFreshGeolocationFix,
  getGrantedGeolocationFix,
  fetchIpGeoFix,
  setStoredHubLocation,
  resolvePlaceLabel,
  resolveEffectivePlaceName,
} from "@/hooks/useHubLocation";
import ZipCodeSearch, { type LocationResult } from "@/components/ZipCodeSearch";
import LocationSuggestionChip from "@/components/LocationSuggestionChip";

const DEFAULT_CITY = "Bay Area";
const PAGE_SIZE = 30;
/** Near-me radius for the Directory: listings within this distance
 *  count as "near <city>" in the summary; anything farther renders
 *  under an explicitly national divider, never inside the near
 *  count (2026-12-27, Kiran's report: the header claimed listings
 *  "near Raleigh, NC" while the list ran on to Fremont, CA). */
const NEARBY_THRESHOLD = 50;

/* ------------------------------------------------------------------ */
/* Category Badge                                                     */
/* ------------------------------------------------------------------ */
function CategoryBadge({ category }: { category: string }) {
  const icon = CATEGORY_ICONS[category] || "📌";
  const color = CATEGORY_COLORS[category] || "bg-slate-100 text-slate-700";
  return (
    <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${color}`}>
      {icon} {category}
    </span>
  );
}

/* ------------------------------------------------------------------ */
/* Star Rating                                                        */
/* ------------------------------------------------------------------ */
function StarRating({ rating, reviewCount }: { rating: number | null; reviewCount: number | null }) {
  if (!rating) return null;
  const fullStars = Math.floor(rating);
  const hasHalf = rating - fullStars >= 0.3;

  return (
    <div className="flex items-center gap-1.5">
      <div className="flex items-center gap-px">
        {[...Array(5)].map((_, i) => (
          <span
            key={i}
            className={`text-xs ${
              i < fullStars
                ? "text-amber-400"
                : i === fullStars && hasHalf
                ? "text-amber-400/60"
                : "text-muted-foreground/30"
            }`}
          >
            ★
          </span>
        ))}
      </div>
      <span className="text-sm font-medium text-amber-400">{rating}</span>
      {reviewCount != null && reviewCount > 0 && (
        <span className="text-xs text-muted-foreground">({reviewCount})</span>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Listing Card                                                       */
/* ------------------------------------------------------------------ */
function ListingCard({ listing, distance }: { listing: DirectoryListing; distance?: number }) {
  const location = [listing.city, listing.state].filter(Boolean).join(", ");
  const photos = listing.photos as string[] | null;
  const imageUrl = listing.image_url || (photos && photos.length > 0 ? photos[0] : null);
  const desc = listing.ai_description || listing.description;

  // tags/languages may come back as JSON strings from Supabase jsonb
  const parseSafe = (v: unknown): string[] => {
    if (Array.isArray(v)) return v;
    if (typeof v === "string") { try { const p = JSON.parse(v); return Array.isArray(p) ? p : []; } catch { return []; } }
    return [];
  };
  const tags = parseSafe(listing.tags);
  const languages = parseSafe(listing.languages);
  const nonEnglishLangs = languages.filter((l) => l !== "English");

  return (
    <Link to={`/directory/${listing.slug}`} className="block no-underline">
      <article className="group flex flex-row bg-card border border-border rounded-lg overflow-hidden hover:border-primary/40 transition-colors w-full">
        {/* Thumbnail — proportionally scaled, full image visible */}
        {imageUrl && (
          <div className="w-24 min-w-[6rem] sm:w-28 sm:min-w-[7rem] flex-shrink-0 flex items-center justify-center bg-muted/10 overflow-hidden">
            <img
              src={imageUrl}
              alt={listing.name}
              className="w-full h-auto object-contain max-h-44"
              loading="lazy"
              onError={(e) => {
                const container = (e.target as HTMLElement).parentElement;
                if (container) container.style.display = "none";
              }}
            />
          </div>
        )}

        {/* Content — fills available height, footer pushed to bottom */}
        <div className="flex-1 p-3 min-w-0 overflow-hidden flex flex-col">
          <div className="flex-1">
            {/* Header row: badges */}
            <div className="flex items-center gap-1.5 mb-1.5 flex-wrap">
              <CategoryBadge category={listing.category} />
              {listing.subcategory && listing.subcategory !== "General / Other" && (
                <span className="inline-block px-1.5 py-0.5 rounded text-[11px] font-medium bg-blue-600/20 text-blue-300">
                  {listing.subcategory}
                </span>
              )}
              {distance != null && distance < 9999 && (
                <span className="inline-block px-1.5 py-0.5 rounded text-[11px] font-medium bg-orange-600/20 text-orange-300">
                  📍 {formatDistance(distance)}
                </span>
              )}
              {listing.community && (
                <span className="inline-block px-1.5 py-0.5 rounded text-[11px] font-medium bg-purple-600/20 text-purple-300">
                  {listing.community}
                </span>
              )}
            </div>

            {/* Name */}
            <h3 className="font-serif text-base font-semibold text-foreground leading-snug mb-1 line-clamp-2 group-hover:text-primary transition-colors">
              {listing.name}
            </h3>

            {/* Rating + languages on one line */}
            <div className="flex items-center gap-2 mb-1.5">
              <StarRating rating={listing.rating} reviewCount={listing.review_count} />
              {nonEnglishLangs.length > 0 && (
                <span className="text-[11px] text-muted-foreground truncate">
                  🗣 {nonEnglishLangs.slice(0, 2).join(", ")}
                </span>
              )}
            </div>

            {/* Description */}
            {desc && (
              <p className="text-xs text-muted-foreground line-clamp-2 mb-1.5">
                {desc}
              </p>
            )}

            {/* Tags */}
            {tags.length > 0 && (
              <div className="flex flex-wrap gap-1 mb-2">
                {tags.slice(0, 3).map((tag) => (
                  <span key={tag} className="px-1.5 py-0.5 bg-muted/40 rounded text-[10px] text-muted-foreground">
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* Footer: location + phone — pinned to bottom */}
          <div className="flex items-center gap-3 text-xs text-muted-foreground pt-1.5 border-t border-border/50 mt-auto">
            {location && <span className="truncate">📍 {location}</span>}
            {listing.phone && (
              <a
                href={`tel:${listing.phone}`}
                onClick={(e) => e.stopPropagation()}
                className="text-primary hover:underline ml-auto flex-shrink-0"
              >
                📞 {listing.phone}
              </a>
            )}
          </div>
        </div>
      </article>
    </Link>
  );
}

/* ------------------------------------------------------------------ */
/* Category gradient map for icon cards                               */
/* ------------------------------------------------------------------ */
const CATEGORY_GRADIENTS: Record<string, string> = {
  "Doctors & Healthcare": "linear-gradient(135deg, #1d4ed8 0%, #1e3a8a 100%)",
  "Attorneys & Immigration": "linear-gradient(135deg, #7c3aed 0%, #4c1d95 100%)",
  "Real Estate": "linear-gradient(135deg, #059669 0%, #064e3b 100%)",
  "Tax & Accounting": "linear-gradient(135deg, #d97706 0%, #92400e 100%)",
  "Catering & Food": "linear-gradient(135deg, #ea580c 0%, #9a3412 100%)",
  "Yoga & Wellness": "linear-gradient(135deg, #0d9488 0%, #134e4a 100%)",
  "Beauty & Grooming": "linear-gradient(135deg, #db2777 0%, #831843 100%)",
  "Education & Tutoring": "linear-gradient(135deg, #4f46e5 0%, #312e81 100%)",
  "Religious Services": "linear-gradient(135deg, #7c3aed 0%, #581c87 100%)",
  "Home Services": "linear-gradient(135deg, #475569 0%, #1e293b 100%)",
  "Daycare & Childcare": "linear-gradient(135deg, #ca8a04 0%, #713f12 100%)",
};

/* ------------------------------------------------------------------ */
/* Category Icon Cards (replaces old tab bar)                         */
/* ------------------------------------------------------------------ */
function CategoryIconCards({
  selected,
  onSelect,
}: {
  selected: string | null;
  onSelect: (v: string | null) => void;
}) {
  return (
    <div className="overflow-x-auto scrollbar-none -mx-4 px-4">
      <div className="flex gap-2.5 pb-2 min-w-max">
        {/* All card */}
        <button
          onClick={() => onSelect(null)}
          className={`flex-shrink-0 relative rounded-xl overflow-hidden text-left transition-all hover:scale-[1.03] active:scale-[0.98] focus:outline-none ${
            selected === null
              ? "ring-2 ring-[#D4A843] ring-offset-2 ring-offset-background shadow-lg"
              : ""
          }`}
        >
          <div
            className="w-[100px] sm:w-[120px] aspect-[4/3] relative p-3 flex flex-col justify-end"
            style={{ background: "linear-gradient(135deg, #0B1D3A 0%, #A32D2F 100%)" }}
          >
            <span className="text-white text-sm sm:text-base font-bold font-serif leading-tight drop-shadow-lg">
              📋 All
            </span>
          </div>
        </button>

        {DIRECTORY_CATEGORIES.map((cat) => {
          const emoji = CATEGORY_ICONS[cat] || "📌";
          const gradient = CATEGORY_GRADIENTS[cat] || "linear-gradient(135deg, #374151 0%, #1f2937 100%)";
          const isActive = selected === cat;
          // Shorten label for card display
          const shortLabel = cat.replace(/ & /g, " & ").replace("Attorneys & Immigration", "Attorneys").replace("Doctors & Healthcare", "Doctors").replace("Education & Tutoring", "Education").replace("Daycare & Childcare", "Daycare").replace("Beauty & Grooming", "Beauty").replace("Yoga & Wellness", "Wellness").replace("Catering & Food", "Food").replace("Home Services", "Home Svcs").replace("Religious Services", "Religious").replace("Tax & Accounting", "Tax & CPA");
          return (
            <button
              key={cat}
              onClick={() => onSelect(isActive ? null : cat)}
              className={`flex-shrink-0 relative rounded-xl overflow-hidden text-left transition-all hover:scale-[1.03] active:scale-[0.98] focus:outline-none ${
                isActive
                  ? "ring-2 ring-[#D4A843] ring-offset-2 ring-offset-background shadow-lg"
                  : ""
              }`}
            >
              <div
                className="w-[100px] sm:w-[120px] aspect-[4/3] relative p-3 flex flex-col justify-end"
                style={{ background: gradient }}
              >
                <span className="text-2xl mb-1 drop-shadow-lg">{emoji}</span>
                <span className="text-white text-xs sm:text-sm font-bold font-serif leading-tight drop-shadow-lg">
                  {shortLabel}
                </span>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Subcategory Tab Bar (shown when Doctors & Healthcare selected)     */
/* ------------------------------------------------------------------ */
function SubcategoryTabBar({
  selected,
  onSelect,
  subcategories,
}: {
  selected: string | null;
  onSelect: (v: string | null) => void;
  subcategories: string[];
}) {
  return (
    <div className="overflow-x-auto scrollbar-none -mx-4 px-4 mt-1">
      <div className="flex items-center gap-1 pb-1 min-w-max">
        <button
          onClick={() => onSelect(null)}
          className={`relative whitespace-nowrap px-3 py-1.5 text-xs font-medium transition-colors rounded-full ${
            selected === null
              ? "bg-primary/15 text-foreground"
              : "text-muted-foreground hover:text-foreground/70 bg-muted/30"
          }`}
        >
          All
        </button>
        {subcategories.map((sub) => (
          <button
            key={sub}
            onClick={() => onSelect(sub)}
            className={`relative whitespace-nowrap px-3 py-1.5 text-xs font-medium transition-colors rounded-full ${
              selected === sub
                ? "bg-primary/15 text-foreground"
                : "text-muted-foreground hover:text-foreground/70 bg-muted/30"
            }`}
          >
            <span className="mr-1">{SUBCATEGORY_ICONS[sub] || "📋"}</span>
            {sub}
          </button>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Near Me List with distance grouping                                */
/* ------------------------------------------------------------------ */
function NearMeList({ listings }: { listings: ListingWithDistance[] }) {
  const nearby = listings.filter((l) => (l.distanceMiles ?? 9999) <= NEARBY_THRESHOLD);
  const farther = listings.filter((l) => (l.distanceMiles ?? 9999) > NEARBY_THRESHOLD);

  return (
    <>
      {nearby.length > 0 && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 w-full min-w-0">
          {nearby.map((listing) => (
            <ListingCard key={listing.id} listing={listing} distance={listing.distanceMiles} />
          ))}
        </div>
      )}
      {farther.length > 0 && (
        <>
          <div className="mt-6 mb-3 flex items-center gap-3">
            <div className="h-px flex-1 bg-border" />
            <span className="text-sm text-muted-foreground font-medium whitespace-nowrap">
              More listings across the US
            </span>
            <div className="h-px flex-1 bg-border" />
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 w-full min-w-0">
            {farther.map((listing) => (
              <ListingCard key={listing.id} listing={listing} distance={listing.distanceMiles} />
            ))}
          </div>
        </>
      )}
    </>
  );
}

/* ------------------------------------------------------------------ */
/* Directory Page                                                     */
/* ------------------------------------------------------------------ */
export default function DirectoryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [listings, setListings] = useState<(ListingWithDistance | DirectoryListing)[]>([]);
  const [loading, setLoading] = useState(true);
  const [hasMore, setHasMore] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);

  /* --- Recommend modal --- */
  const [recommendOpen, setRecommendOpen] = useState(false);

  /* --- Search state --- */
  const [searchInput, setSearchInput] = useState(searchParams.get("q") || "");
  const searchQuery = searchParams.get("q") || "";
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  /* --- Geolocation / zip code state --- */
  const [nearMeActive, setNearMeActive] = useState(false);
  /** Whether first-run auto-location has finished (landed near-me,
      seeded from the record, or exhausted every source). Until it
      settles — and no explicit city was chosen — the page shows a
      locating state instead of the default city's listings. */
  const [autoLocSettled, setAutoLocSettled] = useState(false);
  const [userCoords, setUserCoords] = useState<{ lat: number; lng: number } | null>(null);
  /** Resolved place when results are driven by an entered zip code
      (null in near-me mode) — same pattern as EventsPage, so summary
      headings can name the zip's city instead of a generic "near you". */
  const [zipPlace, setZipPlace] = useState<{ zip: string; city: string; state: string } | null>(null);
  /** The near-me center's city, resolved through the shared chain
      (resolveEffectivePlaceName) whenever near-me runs without a zip
      — the summary names it in ALL cases, so the reader always knows
      exactly which place the results are for (Kiran, 2026-10-18:
      Directory said "near you" while Events named a city). Null
      only until resolution lands, or when the coords resolve to no
      nameable place in any dataset. */
  const [nearMePlace, setNearMePlace] = useState<{ city: string; state: string } | null>(null);
  /* Mounted for its side effects (keeps the shared geo cache warm
     and syncs precise fixes into the canonical record); this page's
     own auto-location chain below calls fetchIpGeoFix directly
     instead of reading the hook's state. */
  useUserLocation();
  /* The canonical location record — the same one Your Hub and
     Events read (useHubLocation self-refreshes it when the device
     moves and live-syncs writes from any surface). Directory seeds
     near-me from it below. locationTouchedRef marks an explicit
     choice made on THIS page (pin / ZIP / city), which then wins
     over the record for the rest of the session. */
  const { location: hubLocation } = useHubLocation();
  const locationTouchedRef = useRef(false);
  /* The displayed place name IS the edit control (no visible
     "change" link): tapping it focuses the ZIP editor. */
  const zipInputRef = useRef<HTMLInputElement>(null);
  const focusZipEditor = useCallback(() => {
    const el = zipInputRef.current;
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.focus({ preventScroll: true });
  }, []);

  /* --- Sync filters with URL --- */
  const rawCity = searchParams.get("city");
  const cityFilter = nearMeActive ? null : (rawCity ?? DEFAULT_CITY);
  const categoryFilter = searchParams.get("category") || null;
  const subcategoryFilter = searchParams.get("subcategory") || null;

  const setCityFilter = useCallback((city: string | null) => {
    locationTouchedRef.current = true;
    setAutoLocSettled(true);
    setNearMeActive(false);
    setUserCoords(null);
    setZipPlace(null);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (city && city !== DEFAULT_CITY) {
        next.set("city", city);
      } else {
        next.delete("city");
      }
      next.delete("nearme");
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  /* --- Location handler (from ZipCodeSearch) --- */
  const handleLocation = useCallback((result: LocationResult | null) => {
    locationTouchedRef.current = true;
    setAutoLocSettled(true);
    if (!result) {
      setNearMeActive(false);
      setUserCoords(null);
      setZipPlace(null);
      setCityFilter(DEFAULT_CITY);
      return;
    }
    setUserCoords({ lat: result.lat, lng: result.lng });
    setNearMeActive(true);
    // Zip-driven results carry the resolved place; near-me (pin) clears
    // it so headings never keep a stale zip city after a mode switch.
    if (result.source === "zip" && result.city && result.state) {
      setZipPlace({ zip: result.zip || "", city: result.city, state: result.state });
    } else {
      setZipPlace(null);
    }
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete("city");
      next.set("nearme", "1");
      return next;
    }, { replace: true });
    /* Write the explicit choice back to the canonical record so
       Hub / Events / Directory stay in sync. A ZIP pick is a
       manual setting (never auto-overwritten); a pin fix is
       geolocation-sourced (refreshable when the device moves).
       Clearing near-me (result null) is page-local and leaves the
       record alone. */
    if (result.city) {
      setStoredHubLocation({
        city: result.city,
        state: result.state,
        lat: result.lat,
        lon: result.lng,
        label: `${result.city}, ${result.state}`,
        source: result.source === "zip" ? "manual" : "geolocation",
      });
    }
  }, [setCityFilter, setSearchParams]);

  const setCategoryFilter = useCallback((cat: string | null) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (cat) next.set("category", cat);
      else next.delete("category");
      next.delete("subcategory"); // clear subcategory when changing category
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  const setSubcategoryFilter = useCallback((sub: string | null) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      if (sub) next.set("subcategory", sub);
      else next.delete("subcategory");
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  /* --- Debounced search --- */
  const handleSearchChange = useCallback((value: string) => {
    setSearchInput(value);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        if (value.trim()) next.set("q", value.trim());
        else next.delete("q");
        return next;
      }, { replace: true });
    }, 300);
  }, [setSearchParams]);

  const clearSearch = useCallback(() => {
    setSearchInput("");
    if (debounceRef.current) clearTimeout(debounceRef.current);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete("q");
      return next;
    }, { replace: true });
  }, [setSearchParams]);

  /* --- Seed near-me from the canonical Hub record ---
     This page used to run its own geolocation latch and never
     reconciled with the rest of the site: its auto-detect
     accepted a cached position up to 5 minutes old
     (maximumAge 300000), which on iOS can be far staler — the
     reader was shown Fremont while sitting in Dublin, and only
     tapping the pin (a fresh fix) corrected it (Kiran's catch,
     2026-10-16). Now Directory seeds from the SAME record Your
     Hub uses — which self-refreshes when the device materially
     moves — and follows record updates live, until the reader
     makes an explicit choice on this page. An explicit ?city=
     link always wins. */
  const seededFromRecordRef = useRef<string | null>(null);
  useEffect(() => {
    if (rawCity || locationTouchedRef.current || !hubLocation) return;
    const key = `${hubLocation.lat},${hubLocation.lon}`;
    if (seededFromRecordRef.current === key) return;
    seededFromRecordRef.current = key;
    setUserCoords({ lat: hubLocation.lat, lng: hubLocation.lon });
    setNearMeActive(true);
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete("city");
      next.set("nearme", "1");
      return next;
    }, { replace: true });
  }, [hubLocation, rawCity, setSearchParams]);

  /* --- First-run auto-location: only when the site has NO canonical
     record yet and the reader hasn't chosen anything on this page.
     Resolution order (prompt LAST, mirroring Your Hub's land
     effect):
       1. an already-granted browser fix (never prompts),
       2. IP geo via fetchIpGeoFix (never prompts),
       3. a fresh browser fix (may prompt — first run only).
     Every terminal branch settles `autoLocSettled`, and until it
     settles the page shows a locating state instead of the
     DEFAULT_CITY listings (2026-12-27, Kiran: "when I visit
     directory, unless I toggle the location it doesn't show the
     nearby" — the old chain read the useUserLocation hook's
     ipLocation from the effect closure and stranded on Bay Area
     whenever that state hadn't landed; it also presented Bay Area
     as the reader's place while detection was still running).
     A precise fix is written to the canonical record so every
     surface agrees; the IP fallback stays transient and never
     creates the record. A stale cached position is never latched:
     the fresh-fix step keeps maximumAge 0 via
     getFreshGeolocationFix (the 2026-10-16 Fremont/Dublin bug). */
  const autoLocStartedRef = useRef(false);
  useEffect(() => {
    if (rawCity || locationTouchedRef.current) {
      setAutoLocSettled(true);
      return;
    }
    if (hubLocation || nearMeActive || userCoords) {
      setAutoLocSettled(true);
      return;
    }
    if (autoLocStartedRef.current) return;
    autoLocStartedRef.current = true;
    let cancelled = false;
    const activate = (lat: number, lng: number) => {
      if (cancelled || locationTouchedRef.current) return;
      setUserCoords({ lat, lng });
      setNearMeActive(true);
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        next.delete("city");
        next.set("nearme", "1");
        return next;
      }, { replace: true });
      setAutoLocSettled(true);
    };
    const writeRecord = async (lat: number, lon: number) => {
      const place = await resolvePlaceLabel(lat, lon, null).catch(() => null);
      if (place && !cancelled && !locationTouchedRef.current) {
        setStoredHubLocation({
          city: place.city || "",
          state: place.state || "",
          lat,
          lon,
          label: place.label,
          source: "geolocation",
        });
      }
    };
    void (async () => {
      const granted = await getGrantedGeolocationFix().catch(() => null);
      if (cancelled) return;
      if (granted) {
        activate(granted.lat, granted.lon);
        await writeRecord(granted.lat, granted.lon);
        return;
      }
      const ip = await Promise.race([
        fetchIpGeoFix(),
        new Promise<null>((res) => setTimeout(() => res(null), 5000)),
      ]).catch(() => null);
      if (cancelled) return;
      if (ip) {
        // IP geo is transient — near-me for this visit, no record.
        activate(ip.lat, ip.lon);
        return;
      }
      const fresh = await getFreshGeolocationFix().catch(() => null);
      if (cancelled) return;
      if (fresh) {
        activate(fresh.lat, fresh.lon);
        await writeRecord(fresh.lat, fresh.lon);
        return;
      }
      if (!cancelled) setAutoLocSettled(true);
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hubLocation, rawCity]);

  /* True while the landing view is still resolving the reader's
     location: no explicit city in the URL, near-me not yet active,
     auto-location not settled. The listings area shows a locating
     state (and the fetch waits) instead of presenting the default
     city as the reader's place. */
  const locating = !rawCity && !nearMeActive && !autoLocSettled;

  /* --- Name the near-me center ---
     Whenever near-me is active without a zip, resolve the effective
     coords to a city through the SAME chain that names the Hub
     record (resolveEffectivePlaceName: the record's own name when
     the coords are the record's, else resolvePlaceLabel). Identical
     coords therefore print the identical city here, on Events and
     on Your Hub. A generic resolution (coords outside every dataset
     we carry) leaves nearMePlace null and the summary falls back —
     the only case that may still say "near you". */
  useEffect(() => {
    if (!nearMeActive || !userCoords || zipPlace) {
      setNearMePlace(null);
      return;
    }
    let cancelled = false;
    void resolveEffectivePlaceName(userCoords.lat, userCoords.lng).then(
      (place) => {
        if (cancelled) return;
        setNearMePlace(
          place.city
            ? { city: place.city, state: place.state }
            : null,
        );
      },
    );
    return () => {
      cancelled = true;
    };
  }, [nearMeActive, userCoords, zipPlace]);

  /* --- Fetch listings --- */
  useEffect(() => {
    // While the landing location is still resolving, don't fetch the
    // default city's listings at all — they would flash (or worse,
    // stick) as if they were the reader's own area.
    if (locating) return;
    setLoading(true);
    setHasMore(true);

    if (nearMeActive && userCoords) {
      // Near Me mode: fetch all listings, sort by distance
      // Capture filter values at fetch time to avoid stale closures
      const cf = categoryFilter;
      const sf = subcategoryFilter;
      const sq = searchQuery;
      getDirectoryListings(cf, null, sq || null, 500, 0, sf).then((data) => {
        // Defensive: ensure displayed listings match the selected category
        // (guards against any stale-closure or cache mismatch)
        let filtered = data;
        if (cf) filtered = filtered.filter((l) => l.category === cf);
        if (sf) filtered = filtered.filter((l) => l.subcategory === sf);
        const sorted = sortListingsByDistance(filtered, userCoords.lat, userCoords.lng);
        setListings(sorted);
        setHasMore(false);
        setLoading(false);
      });
    } else {
      const cf = categoryFilter;
      const sf = subcategoryFilter;
      const sq = searchQuery;
      const ctf = cityFilter;
      getDirectoryListings(cf, ctf, sq || null, PAGE_SIZE, 0, sf).then((data) => {
        // Defensive: ensure displayed listings match the selected category
        let filtered = data;
        if (cf) filtered = filtered.filter((l) => l.category === cf);
        if (sf) filtered = filtered.filter((l) => l.subcategory === sf);
        setListings(filtered);
        setHasMore(filtered.length === PAGE_SIZE);
        setLoading(false);
      });
    }
  }, [cityFilter, categoryFilter, subcategoryFilter, nearMeActive, userCoords, searchQuery, locating]);

  const loadMore = async () => {
    if (loadingMore || !hasMore || nearMeActive) return;
    setLoadingMore(true);
    const cf = categoryFilter;
    const sf = subcategoryFilter;
    const next = await getDirectoryListings(cf, cityFilter, searchQuery || null, PAGE_SIZE, listings.length, sf);
    let filtered = next;
    if (cf) filtered = filtered.filter((l) => l.category === cf);
    if (sf) filtered = filtered.filter((l) => l.subcategory === sf);
    setListings((prev) => [...prev, ...filtered]);
    setHasMore(filtered.length === PAGE_SIZE);
    setLoadingMore(false);
  };

  /* --- Summary text ---
     The summary names the place the results are for in EVERY mode:
     zip-driven results name the zip's resolved city, near-me results
     name the near-me center's resolved city (nearMePlace, via the
     shared resolver — Kiran, 2026-10-18: no more bare "near you"
     while a city is known). That name is itself the edit control:
     tapping it focuses the ZIP editor above (no visible "change"
     link). "near you" survives only as the transient fallback while
     the name resolves, or when coords match no place in any
     dataset. */
  const summaryNode = (
    <>
      {searchQuery ? ` matching "${searchQuery}"` : ""}
      {nearMeActive ? (
        zipPlace ? (
          <>
            {" near "}
            <button
              type="button"
              onClick={focusZipEditor}
              aria-label="Change location"
              className="underline decoration-dotted underline-offset-2 hover:text-foreground transition-colors cursor-pointer"
            >
              {zipPlace.city}, {zipPlace.state}
            </button>
          </>
        ) : nearMePlace ? (
          <>
            {" near "}
            <button
              type="button"
              onClick={focusZipEditor}
              aria-label="Change location"
              className="underline decoration-dotted underline-offset-2 hover:text-foreground transition-colors cursor-pointer"
            >
              {nearMePlace.city}, {nearMePlace.state}
            </button>
          </>
        ) : (
          " near you"
        )
      ) : cityFilter ? (
        ` in ${cityFilter}`
      ) : (
        ""
      )}
      {categoryFilter ? ` · ${categoryFilter}` : ""}
      {subcategoryFilter ? ` · ${subcategoryFilter}` : ""}
    </>
  );

  /* In near-me mode the headline count is the NEARBY count only —
     the fetched list runs on nationwide (rendered under the
     "More listings across the US" divider), and counting it here
     claimed hundreds of far-away listings were "near" the reader
     (2026-12-27, Kiran's report). */
  const nearbyCount = nearMeActive
    ? (listings as ListingWithDistance[]).filter(
        (l) => (l.distanceMiles ?? 9999) <= NEARBY_THRESHOLD,
      ).length
    : listings.length;

  return (
    <div className="min-h-screen flex flex-col overflow-x-hidden">
      <Helmet>
        <title>Desi Business Directory — The Videshi</title>
        <meta
          name="description"
          content="Find trusted Indian and desi professionals — doctors, lawyers, accountants, real estate agents, and more across the US."
        />
        <link rel="canonical" href="https://www.thevideshi.com/directory" />
      </Helmet>

      <Masthead />
      <HubStrip />
      <CategoryPills />

      <style>{`
        .directory-main { max-width: 100vw; overflow-x: hidden; }
        .directory-main article { max-width: calc(100vw - 2.5rem); }
      `}</style>
      <main className="directory-main container flex-1 pt-8 md:pt-10 pb-16">
        {/* Header */}
        <div className="mb-6">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 mb-3">
            <h1 className="font-serif text-3xl md:text-5xl text-foreground">
              Directory
            </h1>
            <div className="flex items-center gap-2 self-start sm:self-auto">
              <button
                onClick={() => setRecommendOpen(true)}
                className="inline-flex items-center gap-2 px-4 py-2.5 border border-primary/40 text-primary text-sm font-medium rounded-lg hover:bg-primary/10 transition-colors whitespace-nowrap"
              >
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M14 10h4.764a2 2 0 011.789 2.894l-3.5 7A2 2 0 0115.263 21h-4.017c-.163 0-.326-.02-.485-.06L7 20m7-10V5a2 2 0 00-2-2h-.095c-.5 0-.905.405-.905.905 0 .714-.211 1.412-.608 2.006L7 11v9m7-10h-2M7 20H5a2 2 0 01-2-2v-6a2 2 0 012-2h2.5" />
                </svg>
                Recommend
              </button>
              <Link
                to="/directory/submit"
                className="inline-flex items-center gap-2 px-4 py-2.5 bg-primary text-primary-foreground text-sm font-medium rounded-lg hover:bg-primary/90 transition-colors whitespace-nowrap"
              >
                <span>+</span> Submit a Listing
              </Link>
            </div>
          </div>
          <p className="text-muted-foreground text-lg">
            Find trusted Indian &amp; desi professionals and businesses across the US
          </p>
        </div>

        {/* Search + Location controls */}
        <div className="flex flex-col sm:flex-row sm:items-center gap-3 mb-5">
          {/* Search bar */}
          <div className="relative flex-1 max-w-md">
            <div className="absolute inset-y-0 left-0 pl-3.5 flex items-center pointer-events-none">
              <svg className="w-4 h-4 text-muted-foreground" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M21 21l-5.197-5.197m0 0A7.5 7.5 0 105.196 5.196a7.5 7.5 0 0010.607 10.607z" />
              </svg>
            </div>
            <input
              type="text"
              value={searchInput}
              onChange={(e) => handleSearchChange(e.target.value)}
              placeholder="Search by name, specialty, city..."
              className="w-full pl-10 pr-10 py-2.5 rounded-lg border border-border bg-background text-foreground text-sm placeholder:text-muted-foreground/60 focus:outline-none focus:ring-2 focus:ring-primary/40 focus:border-primary/40 transition-colors"
            />
            {searchInput && (
              <button
                onClick={clearSearch}
                className="absolute inset-y-0 right-0 pr-3.5 flex items-center text-muted-foreground hover:text-foreground transition-colors"
                aria-label="Clear search"
              >
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            )}
          </div>

          {/* Location: Zip / Near Me + City dropdown */}
          <div className="flex items-center gap-3 flex-shrink-0">
            <ZipCodeSearch
              onLocation={handleLocation}
              active={nearMeActive}
              inputRef={zipInputRef}
            />

            <div className="relative flex-shrink-0">
              <select
                value={nearMeActive || locating ? "" : (cityFilter || "")}
                onChange={(e) => setCityFilter(e.target.value || null)}
                className={`px-4 py-2.5 pr-9 rounded-lg border text-sm font-medium appearance-none cursor-pointer focus:outline-none focus:ring-2 focus:ring-primary/40 transition-colors ${
                  nearMeActive || locating
                    ? "bg-muted/20 border-border/50 text-muted-foreground/50"
                    : "bg-background border-border text-foreground"
                }`}
                style={{
                  backgroundImage: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23888' stroke-width='2'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E\")",
                  backgroundRepeat: "no-repeat",
                  backgroundPosition: "right 12px center",
                }}
              >
                <option value="">All Cities</option>
                {CITY_GROUPS.map((g) => (
                  <option key={g.label} value={g.label}>
                    {g.label}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </div>

        {/* IP-tripwire suggestion — only renders when the stored
            location looks materially wrong */}
        <LocationSuggestionChip className="mb-5" />

        {/* Category icon cards */}
        <div className="mb-3">
          <CategoryIconCards selected={categoryFilter} onSelect={setCategoryFilter} />
        </div>

        {/* Subcategory tabs (shown for categories with subcategories) */}
        {categoryFilter && SUBCATEGORIES_BY_CATEGORY[categoryFilter] && (
          <div className="mb-4">
            <SubcategoryTabBar
              selected={subcategoryFilter}
              onSelect={setSubcategoryFilter}
              subcategories={SUBCATEGORIES_BY_CATEGORY[categoryFilter]}
            />
          </div>
        )}

        {/* Listings */}
        {locating ? (
          <div>
            <p className="text-sm text-muted-foreground mb-4">
              Finding businesses near you…
            </p>
            <div className="grid gap-4">
              {[...Array(6)].map((_, i) => (
                <div key={i} className="h-40 rounded-lg bg-muted/20 animate-pulse" />
              ))}
            </div>
          </div>
        ) : loading ? (
          <div className="grid gap-4">
            {[...Array(6)].map((_, i) => (
              <div key={i} className="h-40 rounded-lg bg-muted/20 animate-pulse" />
            ))}
          </div>
        ) : listings.length === 0 ? (
          <div className="text-center py-20">
            <p className="text-4xl mb-4">🏢</p>
            <p className="text-muted-foreground text-lg">
              No listings found{summaryNode}.
            </p>
            <p className="text-muted-foreground text-sm mt-2">
              Try a different city or category, or check back soon!
            </p>
          </div>
        ) : (
          <>
            <p className="text-sm text-muted-foreground mb-4">
              {nearMeActive ? nearbyCount : listings.length}
              {!nearMeActive && hasMore ? "+" : ""} listings{summaryNode}
            </p>

            {nearMeActive ? (
              <NearMeList listings={listings as ListingWithDistance[]} />
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 w-full min-w-0">
                {listings.map((listing) => (
                  <ListingCard key={listing.id} listing={listing} />
                ))}
              </div>
            )}

            {hasMore && !nearMeActive && (
              <div className="flex justify-center mt-8">
                <button
                  onClick={loadMore}
                  disabled={loadingMore}
                  className="px-6 py-3 rounded-lg bg-muted/40 text-foreground font-medium hover:bg-muted/60 transition-colors disabled:opacity-50"
                >
                  {loadingMore ? "Loading..." : "Load more listings"}
                </button>
              </div>
            )}
          </>
        )}
      </main>

      <SiteFooter />

      <RecommendBusinessModal open={recommendOpen} onClose={() => setRecommendOpen(false)} />
    </div>
  );
}
