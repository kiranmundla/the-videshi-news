import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Helmet } from "react-helmet-async";
import Masthead from "@/components/Masthead";
import HubStrip from "@/components/homepage/HubStrip";
import HubTrendingStrip from "@/components/HubTrendingStrip";
import SiteFooter from "@/components/SiteFooter";
import type { EventItem } from "@/lib/events";
import EventCard from "@/components/EventCard";
import {
  useHubLocation,
  haversineMiles,
  loadClusters,
  getCachedClusters,
  resolvePlaceLabel,
  type Cluster,
  type ClusterMember,
  type HubLocation,
} from "@/hooks/useHubLocation";
import { lookupZip } from "@/lib/geo";
import { useUserLocation, type UserLocation } from "@/hooks/useUserLocation";
import { DEADLINES, type Deadline } from "@/data/deadlines";
import { fetchKidsDeadlines } from "@/lib/kidsPrograms";
import {
  detectMetrosOrigin,
  fmtRange,
  loadFlightDeals,
  loadMetrosFlightDeals,
  metroFaresForOrigin,
  type MetroFare,
} from "@/lib/flightDeals";
import MetroFareRail from "@/components/MetroFareRail";
import LocationSuggestionChip from "@/components/LocationSuggestionChip";
import {
  loadTravelPlanner,
  nextHolidayWindow,
  type HolidayWindow,
} from "@/lib/travelPlanner";

/* ── Festival spotlight data (dates verified 2026-10-06) ── */
const FESTIVALS = [
  {
    name: "Sharad Navratri",
    range: "Oct 11–19, 2026",
    start: "2026-10-11",
    end: "2026-10-19",
    note: "Nine nights of the Goddess — garba & dandiya every night",
  },
  {
    name: "Dussehra · Vijayadashami",
    range: "Oct 20, 2026",
    start: "2026-10-20",
    end: "2026-10-20",
    note: "Victory of good over evil — Ravan Dahan melas",
  },
  {
    name: "Diwali",
    range: "Nov 6–10, 2026",
    start: "2026-11-06",
    end: "2026-11-10",
    note: "Dhanteras Nov 6 · Lakshmi Puja Sun Nov 8 · Bhai Dooj Nov 10",
  },
];

const US_STATES = new Set([
  "AL","AK","AZ","AR","CA","CO","CT","DE","DC","FL","GA","HI","ID","IL","IN","IA",
  "KS","KY","LA","ME","MD","MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ","NM",
  "NY","NC","ND","OH","OK","OR","PA","RI","SC","SD","TN","TX","UT","VT","VA","WA",
  "WV","WI","WY",
]);

const CATEGORY_LABELS: Record<string, string> = {
  Music: "Music",
  Dance: "Dance",
  Comedy: "Comedy",
  Food: "Food",
  Festival: "Festival",
  Cultural: "Cultural",
  Community: "Community",
  Entertainment: "Entertainment",
  Sports: "Sports",
};

/* ── Helpers ── */
function todayStr(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function toStr(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function fmtDate(dateStr: string): string {
  const d = new Date(dateStr + "T12:00:00");
  return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

function fmtLong(dateStr: string): string {
  const d = new Date(dateStr + "T12:00:00");
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

function daysUntil(dateStr: string): number {
  const a = new Date(todayStr() + "T12:00:00").getTime();
  const b = new Date(dateStr + "T12:00:00").getTime();
  return Math.round((b - a) / 86400000);
}

/** Friday–Sunday of the *upcoming* weekend (rest of it if already in it). */
function weekendRange(): [string, string] {
  const now = new Date();
  const day = now.getDay(); // 0=Sun … 5=Fri, 6=Sat
  const fri = new Date(now);
  if (day >= 1 && day <= 4) {
    // Mon–Thu: jump forward to the upcoming Friday
    fri.setDate(now.getDate() + (5 - day));
  } else {
    // Fri/Sat/Sun: Friday of the weekend we're in
    const daysSinceFri = (day + 7 - 5) % 7;
    fri.setDate(now.getDate() - daysSinceFri);
  }
  const sun = new Date(fri);
  sun.setDate(fri.getDate() + 2);
  return [toStr(fri), toStr(sun)];
}

function SectionHead({ title, sub }: { title: string; sub?: string }) {
  return (
    <div
      className="flex items-center justify-between mb-4 pb-2.5"
      style={{ borderBottom: "3px solid #D4A843" }}
    >
      <h2
        className="text-[13px] font-bold tracking-[2px] uppercase"
        style={{ color: "#0B1D3A" }}
      >
        {title}
      </h2>
      {sub && <span className="text-[11px] text-muted-foreground">{sub}</span>}
    </div>
  );
}

function distanceFor(e: EventItem, loc: HubLocation | null): number | null {
  if (!loc || e.latitude == null || e.longitude == null) return null;
  return haversineMiles(loc.lat, loc.lon, e.latitude, e.longitude);
}

/** "Near" means within 100 miles — the same cutoff the Events page's
 *  Near-Me mode applies (src/lib/events.ts sortEventsByDistance).
 *  2026-12-27 reader report: the Hub weekend rail had NO distance
 *  filter, so with zero Raleigh-area events one weekend it showed a
 *  Cleveland, OH event 419 mi away under "This Weekend Near
 *  Raleigh, NC". A "near <city>" rail must never backfill with
 *  far-away events — the honest empty state beats a false claim. */
const NEAR_MILES = 100;

function isNear(e: EventItem, loc: HubLocation | null): boolean {
  if (!loc) return true;
  const d = distanceFor(e, loc);
  return d !== null && d <= NEAR_MILES;
}

/* ── Plan a Trip ──
   The India Metros rail leads (Kiran, 2026-10-15): one card per major
   Indian metro with a real fare from the reader's own airport — daily
   core routes stamped with their own check date, weekly-grid routes
   stamped "checked weekly". Metros without a fare from their origin
   don't appear. When no origin resolves — or no fares exist yet —
   the block falls back to the next holiday window alone; a fare is
   never invented or borrowed from another city. */
function PlanTripBlock() {
  const [fares, setFares] = useState<MetroFare[]>([]);
  const [origin, setOrigin] = useState<string | null>(null);
  const [win, setWin] = useState<HolidayWindow | null>(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    Promise.all([loadFlightDeals(), loadMetrosFlightDeals(), loadTravelPlanner()])
      .then(([deals, metros, planner]) => {
        if (planner) setWin(nextHolidayWindow(planner, todayStr()));
        const o = detectMetrosOrigin(deals, metros);
        if (o) {
          setOrigin(o);
          setFares(metroFaresForOrigin(deals, metros, o));
        }
        setLoaded(true);
      })
      .catch(() => setLoaded(true));
  }, []);

  if (!loaded || (!fares.length && !win)) return null;

  const today = todayStr();
  const bookByNote = win
    ? win.book_by >= today
      ? `Book by ${fmtDate(win.book_by)} for best fares`
      : win.peak
        ? "Book-by date passed — fares climb from here"
        : null
    : null;

  return (
    <section className="mb-10">
      <SectionHead
        title="Plan a Trip"
        sub={origin ? `from ${origin}` : "holiday windows & fares"}
      />
      <div className="bg-card border border-border rounded-lg p-4 md:p-5">
        {fares.length ? (
          <>
            <div className="flex items-baseline gap-2 flex-wrap mb-2">
              <span className="text-[11px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full bg-green-100 text-green-800">
                Deals
              </span>
              <span className="text-[13px] font-semibold text-muted-foreground">
                {origin} → India · cheapest ~3-week fares by metro
              </span>
            </div>
            <MetroFareRail fares={fares} variant="hub" />
          </>
        ) : (
          win && (
            <>
              <div className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                Next holiday window
              </div>
              <div className="text-xl font-black mt-1" style={{ color: "#0B1D3A" }}>
                {win.emoji} {win.name} · {fmtRange(win.start, win.end)}
              </div>
            </>
          )
        )}
        {fares.length > 0 && win && (
          <p className="text-[12px] text-muted-foreground mt-3">
            🗓️ Next holiday window: <strong className="text-foreground/80">{win.name}</strong> ·{" "}
            {fmtRange(win.start, win.end)}
            {bookByNote ? ` · ${bookByNote}` : ""}
          </p>
        )}
        <Link
          to="/travel"
          className="inline-block mt-3 text-[13px] font-semibold hover:underline"
          style={{ color: "#A32D2F" }}
        >
          {fares.length ? "See all fares →" : "See fares →"}
        </Link>
      </div>
    </section>
  );
}

interface LocalNewsItem {
  kind: "article" | "rss";
  slug?: string;
  url?: string;
  domain?: string | null;
  source?: string;
  title: string;
  excerpt: string;
  published_at: string;
  hero_image_url: string;
  category: string;
}

interface FxData {
  rate: number;
  date: string;
  day_change: number;
  day_change_pct: number;
}

interface RemitProvider {
  provider: string;
  rate: number;
  fee_usd: number;
  recipient_gets_inr: number;
  promo?: boolean;
  promo_note?: string | null;
}

interface RemitData {
  as_of: string;
  providers: RemitProvider[];
  note?: string;
}

/** Resolve which cluster's news to show: exact label match, else the
    nearest cluster within 100 mi — distance measured to the closest of
    the cluster center and its member cities, so a reader in Frisco
    lands in the Frisco / Plano bucket, not Irving's. */
function resolveMetroNews(
  location: HubLocation | null,
  localNews: Record<string, LocalNewsItem[]>,
  clusters: Cluster[],
): { label: string; items: LocalNewsItem[] } | null {
  if (!location || Object.keys(localNews).length === 0) return null;
  if (localNews[location.label]?.length) {
    return { label: location.label, items: localNews[location.label] };
  }
  let best: { label: string; dist: number } | null = null;
  for (const cl of clusters) {
    if (!localNews[cl.label]?.length) continue;
    let d = haversineMiles(location.lat, location.lon, cl.center.lat, cl.center.lon);
    for (const mb of cl.members) {
      const dm = haversineMiles(location.lat, location.lon, mb.lat, mb.lon);
      if (dm < d) d = dm;
    }
    if (!best || d < best.dist) best = { label: cl.label, dist: d };
  }
  if (best && best.dist <= 100) {
    return { label: best.label, items: localNews[best.label] };
  }
  return null;
}

/** Human place for auto-detected coords (browser or IP) — the shared
 * resolver in useHubLocation (resolvePlaceLabel): nearest cluster
 * CENTER within 100 mi, else nearest cluster member city, else the
 * IP city/region, else a zip-database reverse lookup. The label
 * deliberately prefers center distance over the member-city distance
 * resolveMetroNews uses: pooled buckets (e.g. Dublin pools the whole
 * Tri-Valley incl. Newark) would otherwise steal the label from a
 * standalone cluster — a reader in north Fremont was labeled
 * "Dublin, CA" via member Newark even though Fremont is its own
 * cluster (Kiran, 2026-10-14). News pooling is unaffected:
 * resolveMetroNews still resolves by member distance. */

/* ── Location setup ── */
function LocationSetup({
  onDone,
  clusters,
}: {
  onDone: (loc: HubLocation) => void;
  clusters: Cluster[];
}) {
  const [geoError, setGeoError] = useState<string | null>(null);
  const [geoLoading, setGeoLoading] = useState(false);
  const [zip, setZip] = useState("");
  const [zipError, setZipError] = useState<string | null>(null);
  const [zipLoading, setZipLoading] = useState(false);
  const [cityQuery, setCityQuery] = useState("");

  /** Picker results: clusters whose label or any member city matches
   * the search text. Each row remembers the member the user matched, so
   * picking "Hicksville" stores Hicksville's own coordinates. */
  const pickerMatches = useMemo(() => {
    const q = cityQuery.trim().toLowerCase();
    const rows: { cluster: Cluster; member: ClusterMember | null }[] = [];
    for (const cl of clusters) {
      if (!q) {
        rows.push({ cluster: cl, member: null });
        continue;
      }
      const member =
        cl.members.find((mb) => mb.name.toLowerCase().includes(q)) ?? null;
      if (member || cl.label.toLowerCase().includes(q)) {
        rows.push({ cluster: cl, member });
      }
    }
    return q ? rows.slice(0, 16) : rows;
  }, [clusters, cityQuery]);

  const pickCluster = (cl: Cluster, member: ClusterMember | null) => {
    onDone({
      city: member?.name ?? cl.anchor,
      state: member?.state ?? cl.state,
      lat: member?.lat ?? cl.center.lat,
      lon: member?.lon ?? cl.center.lon,
      label: cl.label,
      // A deliberate pick — the sticky-record refresh never overrides it.
      source: "manual",
    });
  };

  const useMyLocation = () => {
    if (!navigator.geolocation) {
      setGeoError("Geolocation isn't available in this browser — enter your zip below.");
      return;
    }
    setGeoLoading(true);
    setGeoError(null);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        // Resolve the real city for the label — this button used to
        // store the generic "Current location", which then stuck
        // forever (stored records are never re-prompted).
        void resolvePlaceLabel(lat, lon, null).then((place) => {
          setGeoLoading(false);
          onDone({
            city: place.city,
            state: place.state,
            lat,
            lon,
            label: place.label,
            // A measured device fix — refreshable when the device moves.
            source: "geolocation",
          });
        });
      },
      () => {
        setGeoLoading(false);
        setGeoError("Location access was denied — enter your zip below instead.");
      },
      { enableHighAccuracy: false, timeout: 8000 },
    );
  };

  const submitZip = async () => {
    const clean = zip.trim();
    if (!/^\d{5}$/.test(clean)) {
      setZipError("Enter a 5-digit US zip code.");
      return;
    }
    setZipLoading(true);
    setZipError(null);
    try {
      // Local zip database first (src/lib/geo.ts → /data/zipcodes.json);
      // the location then resolves to the nearest cluster with news.
      const info = await lookupZip(clean).catch(() => null);
      if (info) {
        onDone({
          city: info.city,
          state: info.state,
          lat: info.lat,
          lon: info.lng,
          label: `${info.city}, ${info.state}`,
          // The reader typed this place deliberately — treat it like
          // a manual pick, never auto-refreshed away.
          source: "manual",
        });
        return;
      }
      const r = await fetch(`https://api.zippopotam.us/us/${clean}`);
      if (!r.ok) throw new Error("not found");
      const d = await r.json();
      const place = d.places?.[0];
      if (!place) throw new Error("not found");
      onDone({
        city: place["place name"],
        state: place["state abbreviation"],
        lat: parseFloat(place.latitude),
        lon: parseFloat(place.longitude),
        label: `${place["place name"]}, ${place["state abbreviation"]}`,
        source: "manual",
      });
    } catch {
      setZipError("Couldn't find that zip — check it and try again.");
    } finally {
      setZipLoading(false);
    }
  };

  return (
    <div className="bg-card border border-border rounded-lg p-4 md:p-5 mb-6">
      <h2 className="text-base font-bold" style={{ color: "#0B1D3A" }}>
        Where are you?
      </h2>
      <p className="text-[13px] text-muted-foreground mt-1 mb-4">
        Set your location once — Your Hub then ranks the weekend, festivals and
        everything else by what's near you. Stored only in this browser.
      </p>
      <button
        onClick={useMyLocation}
        disabled={geoLoading}
        className="w-full sm:w-auto px-5 py-2.5 rounded-full text-sm font-bold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
        style={{ backgroundColor: "#0B1D3A" }}
      >
        {geoLoading ? "Locating…" : "Use my location"}
      </button>
      {geoError && (
        <p className="text-[12px] mt-2" style={{ color: "#A32D2F" }}>
          {geoError}
        </p>
      )}
      <div className="flex items-center gap-3 my-4">
        <div className="flex-1 border-t border-border" />
        <span className="text-[11px] uppercase tracking-wider text-muted-foreground">or enter your zip</span>
        <div className="flex-1 border-t border-border" />
      </div>
      <div className="flex gap-2">
        <input
          value={zip}
          onChange={(e) => setZip(e.target.value.replace(/\D/g, "").slice(0, 5))}
          onKeyDown={(e) => {
            if (e.key === "Enter") submitZip();
          }}
          inputMode="numeric"
          placeholder="Zip code"
          aria-label="Zip code"
          className="flex-1 min-w-0 px-4 py-2.5 rounded-full border border-border text-sm bg-background focus:outline-none focus:ring-2 focus:ring-[#D4A843]"
        />
        <button
          onClick={submitZip}
          disabled={zipLoading}
          className="px-5 py-2.5 rounded-full text-sm font-bold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
          style={{ backgroundColor: "#0B1D3A" }}
        >
          {zipLoading ? "Finding…" : "Set"}
        </button>
      </div>
      {zipError && (
        <p className="text-[12px] mt-2" style={{ color: "#A32D2F" }}>
          {zipError}
        </p>
      )}
      <div className="flex items-center gap-3 my-4">
        <div className="flex-1 border-t border-border" />
        <span className="text-[11px] uppercase tracking-wider text-muted-foreground">or search your city</span>
        <div className="flex-1 border-t border-border" />
      </div>
      <input
        value={cityQuery}
        onChange={(e) => setCityQuery(e.target.value)}
        placeholder="Start typing your city — e.g. Hicksville, Carmel, Frisco…"
        aria-label="Search your city"
        className="w-full px-4 py-2.5 rounded-full border border-border text-sm bg-background focus:outline-none focus:ring-2 focus:ring-[#D4A843] mb-3"
      />
      {cityQuery.trim() ? (
        <div className="flex flex-col gap-1.5">
          {pickerMatches.length === 0 && (
            <p className="text-[13px] text-muted-foreground px-1">
              No match yet — try the nearest big suburb, or use your zip above.
            </p>
          )}
          {pickerMatches.map(({ cluster: cl, member }) => (
            <button
              key={cl.id + (member?.name ?? "")}
              onClick={() => pickCluster(cl, member)}
              className="px-3 py-2 rounded-lg border border-border text-[13px] font-medium text-left hover:border-[#0B1D3A]/50 hover:bg-muted/40 transition-colors"
            >
              {member ? (
                <>
                  {member.name}, {member.state}
                  <span className="text-muted-foreground font-normal">
                    {" "}— {cl.label} area
                  </span>
                </>
              ) : (
                cl.label
              )}
            </button>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2 max-h-64 overflow-y-auto pr-1">
          {pickerMatches.map(({ cluster: cl }) => (
            <button
              key={cl.id}
              onClick={() => pickCluster(cl, null)}
              className="px-3 py-2 rounded-lg border border-border text-[13px] font-medium text-left hover:border-[#0B1D3A]/50 hover:bg-muted/40 transition-colors"
            >
              {cl.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function YourHubPage() {
  const { location, setLocation, clearLocation, isSet } = useHubLocation();
  /* The header shows just the location name (Kiran's rule — no
     "change" affordance next to it); the name itself is the button
     and opens the LocationSetup picker below. Non-destructive:
     the stored record stays until a new pick lands. */
  const [editingLocation, setEditingLocation] = useState(false);
  const { location: ipLocation } = useUserLocation();
  const [events, setEvents] = useState<EventItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [catSel, setCatSel] = useState<string | null>(null);
  const [localNews, setLocalNews] = useState<Record<string, LocalNewsItem[]>>({});
  const [clusters, setClusters] = useState<Cluster[]>(() => getCachedClusters());

  useEffect(() => {
    loadClusters()
      .then(setClusters)
      .catch(() => {});
  }, []);
  const [kidsDeadlines, setKidsDeadlines] = useState<Deadline[]>([]);
  const [fx, setFx] = useState<FxData | null>(null);
  const [remit, setRemit] = useState<RemitData | null>(null);

  useEffect(() => {
    fetch("/data/local-news.json")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && d.metros) setLocalNews(d.metros);
      })
      .catch(() => {});
    fetch("/data/usdinr.json")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && typeof d.rate === "number") setFx(d);
      })
      .catch(() => {});
    fetch("/data/remittance-rates.json")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && Array.isArray(d.providers) && d.providers.length) setRemit(d);
      })
      .catch(() => {});
    // Competition / program registration deadlines from Learn — same source as /kids
    fetchKidsDeadlines(50)
      .then((ds) => {
        setKidsDeadlines(
          ds.map((d) => ({
            id: `kids-${d.id}`,
            title: d.title,
            date: d.deadline_date,
            category: "education" as const,
            blurb: d.description || d.deadline_type || "Registration deadline",
            sourceName: "Learn",
            sourceUrl: "/kids",
          })),
        );
      })
      .catch(() => {});
  }, []);

  /* Auto-detect location on page land, mirroring the events page:
     browser geolocation prompt first; on denial / unavailable /
     timeout, fall back to the IP location from useUserLocation;
     only if that also yields nothing does the manual LocationSetup
     panel below remain. Runs only when no location is stored — a
     returning user is never re-prompted — and a location the user
     picks manually while the prompt is pending is never overwritten. */
  const locationRef = useRef(location);
  useEffect(() => {
    locationRef.current = location;
  }, [location]);
  const ipRef = useRef(ipLocation);
  useEffect(() => {
    ipRef.current = ipLocation;
  }, [ipLocation]);

  const applyAutoLocation = useCallback(
    (
      lat: number,
      lon: number,
      ip: UserLocation | null,
      source: "geolocation" | "ip",
    ) => {
      if (locationRef.current) return;
      void resolvePlaceLabel(lat, lon, ip).then((place) => {
        if (locationRef.current) return;
        setLocation({
          city: place.city,
          state: place.state,
          lat,
          lon,
          label: place.label,
          // Auto-detected — the sticky-record refresh may follow the
          // device when it materially moves (manual picks never do).
          source,
        });
      });
    },
    [setLocation],
  );

  const geoPendingRef = useRef(false);
  useEffect(() => {
    if (isSet) return;
    if (!navigator.geolocation) {
      // No browser ask possible — the IP location is the only source.
      if (ipLocation) {
        applyAutoLocation(
          ipLocation.latitude,
          ipLocation.longitude,
          ipLocation,
          ipLocation.source === "browser" ? "geolocation" : "ip",
        );
      }
      return;
    }
    if (geoPendingRef.current) return;
    geoPendingRef.current = true;
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        geoPendingRef.current = false;
        applyAutoLocation(
          pos.coords.latitude,
          pos.coords.longitude,
          ipRef.current,
          "geolocation",
        );
      },
      () => {
        geoPendingRef.current = false;
        const ip = ipRef.current;
        if (ip) {
          applyAutoLocation(
            ip.latitude,
            ip.longitude,
            ip,
            ip.source === "browser" ? "geolocation" : "ip",
          );
        }
        /* no IP location either — LocationSetup panel is the fallback */
      },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 300000 },
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isSet, ipLocation]);

  useEffect(() => {
    fetch("/data/events.json")
      .then((r) => (r.ok ? r.json() : []))
      .then((all: EventItem[]) => {
        const today = todayStr();
        const filtered = all.filter((e) => {
          if (!e.date || e.date < today) return false;
          if (!e.ticket_url) return false;
          if (!US_STATES.has((e.state || "").toUpperCase())) return false;
          return true;
        });
        setEvents(filtered);
        setLoaded(true);
      })
      .catch(() => setLoaded(true));
  }, []);

  const today = todayStr();
  const [friStr, sunStr] = weekendRange();

  /* This weekend's events */
  const weekendEvents = useMemo(() => {
    let list = events.filter((e) => e.date >= friStr && e.date <= sunStr && e.date >= today);
    if (location) list = list.filter((e) => isNear(e, location));
    if (catSel) list = list.filter((e) => e.category === catSel);
    if (location) {
      // Soonest first (2026-12-20, reader report) — same ordering as the
      // Events page geo modes: date ascending primary; desi_tier, then
      // distance, only break same-day ties. (Was tier → distance → date,
      // which floated later diaspora events above today's.)
      list = [...list].sort((a, b) => {
        const dateComp = a.date.localeCompare(b.date);
        if (dateComp !== 0) return dateComp;
        const tierComp = (b.desi_tier ?? 0) - (a.desi_tier ?? 0);
        if (tierComp !== 0) return tierComp;
        const da = distanceFor(a, location) ?? Infinity;
        const db = distanceFor(b, location) ?? Infinity;
        return da - db;
      });
    } else {
      list = [...list].sort((a, b) => a.date.localeCompare(b.date));
    }
    return list;
  }, [events, friStr, sunStr, today, catSel, location]);

  const weekendCats = useMemo(() => {
    const counts = new Map<string, number>();
    for (const e of events.filter((e) => e.date >= friStr && e.date <= sunStr && e.date >= today && isNear(e, location))) {
      const c = e.category || "Other";
      if (CATEGORY_LABELS[c]) counts.set(c, (counts.get(c) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [events, friStr, sunStr, today, location]);

  /* Deadlines — static list + Learn competition deadlines, merged */
  const upcomingDeadlines = useMemo(
    () =>
      [...DEADLINES, ...kidsDeadlines]
        .filter((d) => d.date >= today)
        .sort((a, b) => a.date.localeCompare(b.date)),
    [today, kidsDeadlines],
  );

  /* Festival spotlight: current, else next */
  const spotlight =
    FESTIVALS.find((f) => f.start <= today && f.end >= today) ??
    FESTIVALS.find((f) => f.start > today);

  const metroNews = useMemo(
    () => resolveMetroNews(location, localNews, clusters),
    [location, localNews, clusters],
  );

  const weekendLabel = `${fmtDate(friStr).replace(", 2026", "")} – ${fmtDate(sunStr)}`;

  return (
    <>
      <Helmet>
        <title>Your Hub — The Videshi</title>
        <meta
          name="description"
          content="Your personalized diaspora dashboard: this weekend near you, deadlines that matter, the morning brief, money moves, and festival season — all ranked by your location."
        />
        <link rel="canonical" href="https://www.thevideshi.com/your-hub" />
      </Helmet>

      <Masthead />
      <HubStrip />

      <style>{`
        .scrollbar-hide { -ms-overflow-style: none; scrollbar-width: none; }
        .scrollbar-hide::-webkit-scrollbar { display: none; }
      `}</style>

      <main className="container flex-1 pt-8 md:pt-10 pb-16">
        <div className="mb-6 flex items-start justify-between gap-3">
          <div>
            <h1 className="font-serif font-black tracking-tight text-foreground leading-none text-[1.75rem] md:text-[2.5rem]">
              Your Hub
            </h1>
            <p className="text-muted-foreground text-sm mt-2">
              Your weekend, your deadlines, your money, your festivals — personalized for you.
            </p>
          </div>
          {isSet && location && (
            <button
              type="button"
              onClick={() => setEditingLocation(true)}
              aria-label="Change location"
              className="flex-shrink-0 mt-1 px-3 py-1.5 rounded-full border border-border text-[12px] font-semibold text-muted-foreground whitespace-nowrap hover:border-foreground/40 hover:text-foreground transition-colors cursor-pointer"
            >
              {location.label}
            </button>
          )}
        </div>

        {/* IP-tripwire suggestion — only renders when the stored
            location looks materially wrong */}
        {isSet && <LocationSuggestionChip className="mb-6" />}

        {(!isSet || editingLocation) && (
          <LocationSetup
            onDone={(loc) => {
              setLocation(loc);
              setEditingLocation(false);
            }}
            clusters={clusters}
          />
        )}

        {/* ── This Weekend ── */}
        <section className="mb-10">
          <SectionHead
            title={location ? `This Weekend Near ${location.label}` : "This Weekend Near You"}
            sub={weekendLabel}
          />
          {!isSet && (
            <p className="text-[12px] text-muted-foreground mb-3">
              Set your location above to rank these by distance.
            </p>
          )}
          {!loaded ? (
            <p className="text-sm text-muted-foreground">Loading the weekend…</p>
          ) : weekendEvents.length === 0 ? (
            <div className="bg-card border border-border rounded-lg p-5 text-center">
              <p className="text-sm text-muted-foreground">
                Nothing with tickets found for this weekend{location ? ` near ${location.label}` : ""} yet.
              </p>
              <Link
                to="/events"
                className="inline-block mt-2 text-[13px] font-semibold hover:underline"
                style={{ color: "#A32D2F" }}
              >
                Browse all events →
              </Link>
            </div>
          ) : (
            <>
              {weekendCats.length > 1 && (
                <div className="flex gap-2 mb-4 overflow-x-auto scrollbar-hide" aria-label="Filter by category">
                  <button
                    onClick={() => setCatSel(null)}
                    className={`px-3 py-1 rounded-full text-[13px] font-semibold border whitespace-nowrap ${
                      catSel === null
                        ? "bg-[#0B1D3A] text-white border-[#0B1D3A]"
                        : "text-muted-foreground border-border"
                    }`}
                  >
                    All
                  </button>
                  {weekendCats.map(([c, n]) => (
                    <button
                      key={c}
                      onClick={() => setCatSel(catSel === c ? null : c)}
                      className={`px-3 py-1 rounded-full text-[13px] font-semibold border whitespace-nowrap ${
                        catSel === c
                          ? "bg-[#0B1D3A] text-white border-[#0B1D3A]"
                          : "text-muted-foreground border-border"
                      }`}
                    >
                      {CATEGORY_LABELS[c]} · {n}
                    </button>
                  ))}
                </div>
              )}
              <div
                className="flex gap-3 overflow-x-auto pb-2 -mx-4 px-4 md:mx-0 md:px-0"
                style={{ scrollbarWidth: "none", WebkitOverflowScrolling: "touch" }}
              >
                {weekendEvents.slice(0, 8).map((e) => (
                  <div key={e.id} className="flex-shrink-0 w-[300px]">
                    <EventCard
                      event={e}
                      distance={distanceFor(e, location) ?? undefined}
                    />
                  </div>
                ))}
              </div>
              {weekendEvents.length > 8 && (
                <Link
                  to="/events"
                  className="inline-block mt-3 text-[13px] font-semibold hover:underline"
                  style={{ color: "#A32D2F" }}
                >
                  See all {weekendEvents.length} weekend events →
                </Link>
              )}
            </>
          )}
        </section>

        {/* ── Plan a Trip ── */}
        <PlanTripBlock />

        {/* ── Trending Destinations (teaser of the /travel rail; its
               summary row is the always-rendered Hub → /travel link) ── */}
        <HubTrendingStrip />

        {/* ── Deadlines ── */}
        <section className="mb-10">
          <SectionHead title="Deadlines That Matter" sub={`${upcomingDeadlines.length} upcoming`} />
          {upcomingDeadlines.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No upcoming deadlines on the radar. Check back soon.
            </p>
          ) : (
            <div
              className="flex gap-3 overflow-x-auto pb-2 -mx-4 px-4 md:mx-0 md:px-0"
              style={{ scrollbarWidth: "none", WebkitOverflowScrolling: "touch" }}
            >
              {upcomingDeadlines.map((d) => {
                const du = daysUntil(d.date);
                const urgent = du <= 7;
                const badge = du === 0 ? "TODAY" : du === 1 ? "TOMORROW" : `in ${du} days`;
                return (
                  <div
                    key={d.id}
                    className="flex-shrink-0 w-[240px] bg-card border border-border rounded-lg p-3.5 flex flex-col"
                  >
                    <div className="flex items-center justify-between mb-2">
                      <div
                        className="text-[11px] font-bold uppercase tracking-wide"
                        style={{ color: urgent ? "#A32D2F" : "#64748b" }}
                      >
                        {fmtDate(d.date)}
                      </div>
                      <span
                        className={`text-[10px] font-bold px-2 py-0.5 rounded-full whitespace-nowrap ${
                          urgent ? "text-white" : "bg-muted text-muted-foreground"
                        }`}
                        style={urgent ? { backgroundColor: "#A32D2F" } : undefined}
                      >
                        {badge}
                      </span>
                    </div>
                    <h3 className="text-[14px] font-semibold leading-snug mb-1.5">{d.title}</h3>
                    <p className="text-[12px] text-muted-foreground leading-relaxed flex-1">
                      {d.blurb}
                    </p>
                    <a
                      href={d.sourceUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-[12px] underline hover:text-foreground mt-2 self-start"
                    >
                      {d.sourceName} →
                    </a>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* ── Festival Spotlight ── */}
        {spotlight && (
          <section className="mb-10">
            <SectionHead title="Festival Spotlight" />
            <div className="bg-card border border-border rounded-lg p-4 md:p-5 mb-4">
              <div className="flex items-center justify-between mb-2">
                <span className="text-[11px] font-bold tracking-[1.5px] uppercase text-muted-foreground">
                  {spotlight.range}
                </span>
                {(() => {
                  const isNow = spotlight.start <= today && spotlight.end >= today;
                  const du = daysUntil(spotlight.start);
                  return isNow ? (
                    <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-green-600 text-white">
                      Happening now
                    </span>
                  ) : (
                    <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-[#D4A843] text-[#0B1D3A]">
                      {du === 1 ? "Tomorrow" : `In ${du} days`}
                    </span>
                  );
                })()}
              </div>
              <h3 className="text-xl font-bold" style={{ color: "#0B1D3A" }}>
                {spotlight.name}
              </h3>
              <p className="text-[13px] text-muted-foreground mt-1">{spotlight.note}</p>
              <Link
                to="/festivals"
                className="inline-block mt-3 text-[13px] font-semibold hover:underline"
                style={{ color: "#A32D2F" }}
              >
                Open the Festivals hub →
              </Link>
            </div>
          </section>
        )}

        {/* ── Money Moves ── */}
        {fx && remit && (
          <section className="mb-8">
            <SectionHead title="Money Moves" sub="USD → INR" />
            {/* Compact treatment (Kiran, 2026-12-22): the stacked
                card ate too much vertical space on the hub. Denser
                rows, smaller rate header, tighter padding — same
                providers, rates, fees and "they get" amounts. */}
            <div className="bg-card border border-border rounded-lg px-3.5 py-3 md:px-4 md:py-3.5">
              <div className="flex items-center justify-between mb-2">
                <div className="flex items-baseline gap-2">
                  <span className="text-[1.5rem] font-black leading-none" style={{ color: "#0B1D3A" }}>
                    ₹{fx.rate.toFixed(2)}
                  </span>
                  <span
                    className={`text-[12px] font-bold px-2 py-0.5 rounded-full ${
                      fx.day_change >= 0 ? "bg-green-100 text-green-800" : "bg-red-100 text-red-800"
                    }`}
                  >
                    {fx.day_change >= 0 ? "▲" : "▼"} {Math.abs(fx.day_change_pct).toFixed(2)}%
                  </span>
                </div>
                <span className="text-[11px] text-muted-foreground">
                  Mid-market · {fmtDate(fx.date)}
                </span>
              </div>
              <div className="divide-y divide-border border-y border-border">
                {(() => {
                  const best = Math.max(...remit.providers.map((p) => p.recipient_gets_inr));
                  return remit.providers.slice(0, 4).map((p) => {
                    const isBest = p.recipient_gets_inr === best;
                    return (
                      <div key={p.provider} className="flex items-center justify-between py-1.5 gap-2">
                        <div className="min-w-0">
                          <span className="text-[13px] font-semibold">{p.provider}</span>
                          {isBest && (
                            <span
                              className="ml-2 text-[10px] font-bold px-1.5 py-0.5 rounded-full text-white align-middle"
                              style={{ backgroundColor: "#0B1D3A" }}
                            >
                              BEST
                            </span>
                          )}
                          {p.promo && p.promo_note && (
                            <p className="text-[10px] text-muted-foreground truncate">{p.promo_note}</p>
                          )}
                        </div>
                        <div className="text-right flex-shrink-0">
                          <div className="text-[13px] font-bold">₹{p.recipient_gets_inr.toLocaleString("en-IN", { maximumFractionDigits: 0 })}</div>
                          <div className="text-[10px] text-muted-foreground">
                            ₹{p.rate.toFixed(2)}/$ · {p.fee_usd === 0 ? "no fee" : `$${p.fee_usd} fee`}
                          </div>
                        </div>
                      </div>
                    );
                  });
                })()}
              </div>
              <p className="text-[11px] text-muted-foreground mt-2">
                For $1,000 sent · {remit.as_of ? `rates as of ${fmtDate(remit.as_of)}` : ""} · promos may apply to new customers only
              </p>
              <Link
                to="/markets-finance"
                className="inline-block mt-1.5 text-[13px] font-semibold hover:underline"
                style={{ color: "#A32D2F" }}
              >
                More in Markets →
              </Link>
            </div>
          </section>
        )}

        {/* ── Local News ── */}
        {metroNews && (
          <section className="mb-10">
            <SectionHead
              title="Local News"
              sub={metroNews.label}
            />
            <div className="bg-card border border-border rounded-lg divide-y divide-border overflow-hidden">
              {metroNews.items.map((n) => {
                const isRss = n.kind === "rss";
                const row = (
                  <>
                    {!isRss && n.hero_image_url && (
                      <img
                        src={n.hero_image_url}
                        alt=""
                        loading="lazy"
                        className="w-20 h-20 object-cover rounded-md flex-shrink-0"
                      />
                    )}
                    <div className="min-w-0">
                      <h3 className="text-[14px] font-semibold leading-snug">
                        {n.title}
                      </h3>
                      <p className="text-[12px] text-muted-foreground mt-1">
                        {isRss ? (
                          <>{n.source} →</>
                        ) : (
                          <>
                            {n.published_at ? fmtDate(n.published_at.slice(0, 10)) : ""}
                            {n.category ? ` · ${n.category}` : ""}
                          </>
                        )}
                      </p>
                    </div>
                  </>
                );
                const cls =
                  "flex gap-3.5 p-3.5 no-underline hover:bg-muted/30 transition-colors";
                return isRss ? (
                  <a
                    key={n.url}
                    href={n.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={cls}
                  >
                    {row}
                  </a>
                ) : (
                  <Link key={n.slug} to={`/articles/${n.slug}`} className={cls}>
                    {row}
                  </Link>
                );
              })}
            </div>
          </section>
        )}

        <p className="text-[11px] text-muted-foreground">
          Deadlines are for general information only — confirm details with official
          sources or a professional before acting.{" "}
          <Link to="/events" className="underline hover:text-foreground">
            Browse all events →
          </Link>
        </p>

        {isSet && location && (
          <p className="mt-6 text-center">
            <button
              onClick={() => {
                clearLocation();
                window.scrollTo({ top: 0, behavior: "smooth" });
              }}
              className="text-[12px] text-muted-foreground underline-offset-2 hover:underline hover:text-foreground"
            >
              Change location
            </button>
          </p>
        )}
      </main>

      <SiteFooter />
    </>
  );
}
