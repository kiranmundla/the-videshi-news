import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useCallback,
} from "react";
import { createPortal } from "react-dom";

interface BriefCard {
  kind: "deadline" | "article" | "feed";
  kicker: string;
  title: string;
  brief: string;
  body_text?: string[];
  rows: [string, string][];
  url: string;
  days_left: number | null;
  category: string;
  image_url: string | null;
  image_urls?: string[];
  image_dims?: [number, number][];
}

interface BriefsFeed {
  generated_at: string;
  briefs: BriefCard[];
}

const CARD_PITCH = 274; // 262px card + 12px gap

function chipFor(card: BriefCard): { text: string; className: string } {
  if (card.kind === "deadline") {
    const days = card.days_left;
    const text =
      days === null
        ? "DEADLINE"
        : days <= 0
          ? "DEADLINE · TODAY"
          : days === 1
            ? "DEADLINE · 1 DAY LEFT"
            : `DEADLINE · ${days} DAYS LEFT`;
    return {
      text,
      className:
        days !== null && days <= 7 ? "db-chip db-chip-urgent" : "db-chip db-chip-deadline",
    };
  }
  if (card.kind === "feed") {
    return { text: card.kicker, className: "db-chip db-chip-article" };
  }
  return { text: card.kicker, className: "db-chip db-chip-article" };
}

function cardImages(card: BriefCard): {
  urls: string[];
  dims: [number, number][];
} {
  const urls =
    card.image_urls && card.image_urls.length > 0
      ? card.image_urls
      : card.image_url
        ? [card.image_url]
        : [];
  return { urls, dims: card.image_dims ?? [] };
}

const RATIO_MIN = 3 / 4; // portrait clamp
const RATIO_MAX = 16 / 9; // landscape clamp

/** Aspect for the card image frame, from the first frame's pixel
 *  dims, clamped to [3:4, 16:9]. A frame more extreme than the
 *  clamp is letterboxed (contain over navy) instead of cropped. */
function frameFit(dims?: [number, number]): {
  ratio: number;
  contain: boolean;
} {
  if (!dims || !dims[0] || !dims[1]) return { ratio: RATIO_MAX, contain: false };
  const r = dims[0] / dims[1];
  if (r > RATIO_MAX) return { ratio: RATIO_MAX, contain: true };
  if (r < RATIO_MIN) return { ratio: RATIO_MIN, contain: true };
  return { ratio: r, contain: false };
}

const CYCLE_MS = 3500;

/** Multi-image card visual: crossfades through all of the card's
 *  images (Feed carousel frames) every ~3.5s, with a "1 / 4" counter
 *  pill. All cycling state lives inside this component so the rail
 *  itself never re-renders. Pauses while off-screen
 *  (IntersectionObserver) and stays on the first frame when the
 *  reader prefers reduced motion. The frame keeps the first image's
 *  natural aspect ratio — no cropping. */
function CyclingImage({
  urls,
  dims,
  alt,
  eager,
}: {
  urls: string[];
  dims: [number, number][];
  alt: string;
  eager: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [idx, setIdx] = useState(0);
  const [inView, setInView] = useState(false);
  const [reduced, setReduced] = useState(false);
  const fit = frameFit(dims[0]);

  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(mq.matches);
    const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const obs = new IntersectionObserver(
      (entries) => setInView(entries[0]?.isIntersecting ?? false),
      { threshold: 0.25 },
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    if (!inView || reduced || urls.length < 2) return;
    const t = setInterval(
      () => setIdx((i) => (i + 1) % urls.length),
      CYCLE_MS,
    );
    return () => clearInterval(t);
  }, [inView, reduced, urls.length]);

  return (
    <div
      className="db-img-stack"
      ref={ref}
      style={{ aspectRatio: String(fit.ratio) }}
    >
      {urls.map((u, j) => (
        <img
          key={u}
          src={u}
          alt={j === 0 ? alt : ""}
          aria-hidden={j !== idx}
          className={`db-card-img db-img-frame${j === idx ? " db-img-on" : ""}${fit.contain ? " db-fit-contain" : ""}`}
          loading={eager ? "eager" : "lazy"}
          decoding="async"
          draggable={false}
        />
      ))}
      <span className="db-img-counter">
        {idx + 1} / {urls.length}
      </span>
    </div>
  );
}

/** The card's image area at the first frame's natural aspect. */
function CardVisual({ card, eager }: { card: BriefCard; eager: boolean }) {
  const { urls, dims } = cardImages(card);
  if (urls.length === 0) return null;
  if (urls.length > 1) {
    return (
      <CyclingImage urls={urls} dims={dims} alt={card.title} eager={eager} />
    );
  }
  const fit = frameFit(dims[0]);
  return (
    <div className="db-img-wrap" style={{ aspectRatio: String(fit.ratio) }}>
      <img
        src={urls[0]}
        alt={card.title}
        className={`db-card-img${fit.contain ? " db-fit-contain" : ""}`}
        loading={eager ? "eager" : "lazy"}
        decoding="async"
        draggable={false}
      />
    </div>
  );
}

function linkTextFor(card: BriefCard): string {
  if (card.kind === "feed") {
    return "Tap to expand →";
  }
  if (card.url.includes("thevideshi.com/articles/")) {
    return card.kind === "article" ? "Read the brief →" : "Read →";
  }
  return "The primary source →";
}

function CardBody({ card, eager }: { card: BriefCard; eager: boolean }) {
  const chip = chipFor(card);
  return (
    <>
      <CardVisual card={card} eager={eager} />
      <span className={chip.className}>{chip.text}</span>
      <h3 className="db-card-title">{card.title}</h3>
      {card.brief && <p className="db-card-brief">{card.brief}</p>}
      {card.rows.length > 0 && (
        <div className="db-rows">
          {card.rows.map((row, j) => (
            <div className="db-row" key={j}>
              <span className="db-row-label">{row[0]}</span>
              <span className="db-row-value">{row[1]}</span>
            </div>
          ))}
        </div>
      )}
      <span className="db-card-link">{linkTextFor(card)}</span>
    </>
  );
}

/** Manual image strip inside the expanded sheet: shared height,
 *  natural widths, the next image peeking in from the right edge,
 *  scroll-snap per image, counter pill. No auto-cycling here —
 *  tapping an image opens the lightbox. */
function SheetStrip({
  card,
  onImage,
}: {
  card: BriefCard;
  onImage: (idx: number) => void;
}) {
  const { urls, dims } = cardImages(card);
  const stripRef = useRef<HTMLDivElement>(null);
  const counterRef = useRef<HTMLSpanElement>(null);

  const handleScroll = useCallback(() => {
    const el = stripRef.current;
    if (!el) return;
    let idx = 0;
    for (let j = 0; j < el.children.length; j++) {
      const child = el.children[j] as HTMLElement;
      if (child.offsetLeft <= el.scrollLeft + 8) idx = j;
    }
    if (counterRef.current) {
      counterRef.current.textContent = `${idx + 1} / ${el.children.length}`;
    }
  }, []);

  if (urls.length === 0) return null;
  return (
    <div className="db-sheet-stripwrap">
      <div className="db-sheet-strip" ref={stripRef} onScroll={handleScroll}>
        {urls.map((u, j) => (
          <button
            key={u}
            type="button"
            className="db-sheet-imgbtn"
            onClick={() => onImage(j)}
            aria-label={`View image ${j + 1} of ${urls.length}`}
          >
            <img
              src={u}
              alt={j === 0 ? card.title : ""}
              width={dims[j]?.[0]}
              height={dims[j]?.[1]}
              loading="lazy"
              decoding="async"
              draggable={false}
            />
          </button>
        ))}
      </div>
      {urls.length > 1 && (
        <span className="db-sheet-counter" ref={counterRef}>
          1 / {urls.length}
        </span>
      )}
    </div>
  );
}

/** Expanded in-place view of one brief (Feed-style sheet). */
function BriefSheet({
  card,
  onClose,
  onImage,
}: {
  card: BriefCard;
  onClose: () => void;
  onImage: (idx: number) => void;
}) {
  const chip = chipFor(card);
  const external = !card.url.includes("thevideshi.com");
  const paragraphs =
    card.body_text && card.body_text.length > 0
      ? card.body_text
      : card.brief
        ? [card.brief]
        : [];
  return (
    <div className="db-sheet-backdrop" onClick={onClose}>
      <div
        className="db-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={card.title}
        onClick={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          className="db-sheet-close"
          onClick={onClose}
          aria-label="Close"
        >
          ✕
        </button>
        <span className={chip.className}>{chip.text}</span>
        <h3 className="db-sheet-title">{card.title}</h3>
        <SheetStrip card={card} onImage={onImage} />
        <div className="db-sheet-body">
          {paragraphs.map((p, j) => (
            <p key={j}>{p}</p>
          ))}
        </div>
        {card.rows.length > 0 && (
          <div className="db-rows">
            {card.rows.map((row, j) => (
              <div className="db-row" key={j}>
                <span className="db-row-label">{row[0]}</span>
                <span className="db-row-value">{row[1]}</span>
              </div>
            ))}
          </div>
        )}
        <a
          className="db-sheet-source"
          href={card.url}
          {...(external
            ? { target: "_blank", rel: "noopener noreferrer" }
            : {})}
        >
          Read at the source →
        </a>
      </div>
    </div>
  );
}

/** Fullscreen lightbox: a native horizontal filmstrip on a black
 *  backdrop. The strip follows the finger continuously with
 *  momentum and settles with a proximity snap (start-aligned,
 *  never mandatory + center — standing site rule); each frame
 *  shows its image whole (contain). The ‹ › arrows and the
 *  keyboard smooth-scroll to the adjacent frame instead of
 *  swapping state. The counter updates from the scroll position
 *  via a ref + direct DOM write (rAF-throttled), so scrolling
 *  never re-renders React. Tapping the black around an image, ✕,
 *  or Escape closes. Fluidity details (iOS): images carry their
 *  pixel dims + decoding="async" so no frame decodes synchronously
 *  on the scroll path, the img CSS suppresses iOS's native image
 *  drag/callout so touches stay with the strip, and the lightbox
 *  is portaled to <body> so no page ancestor can interfere with
 *  its fixed positioning or scroll layer. */
function Lightbox({
  urls,
  dims,
  initialIdx,
  alt,
  onClose,
}: {
  urls: string[];
  dims: [number, number][];
  initialIdx: number;
  alt: string;
  onClose: () => void;
}) {
  const stripRef = useRef<HTMLDivElement>(null);
  const counterRef = useRef<HTMLSpanElement>(null);
  const currentRef = useRef(initialIdx);
  const rafRef = useRef(0);

  // Open positioned on the tapped image, set instantly (before
  // paint, no animation).
  useLayoutEffect(() => {
    const el = stripRef.current;
    if (el) el.scrollLeft = initialIdx * el.clientWidth;
    currentRef.current = initialIdx;
  }, [initialIdx]);

  const handleScroll = useCallback(() => {
    if (rafRef.current) return;
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = 0;
      const el = stripRef.current;
      if (!el || el.clientWidth === 0) return;
      const idx = Math.min(
        urls.length - 1,
        Math.max(0, Math.round(el.scrollLeft / el.clientWidth)),
      );
      if (idx !== currentRef.current) {
        currentRef.current = idx;
        if (counterRef.current) {
          counterRef.current.textContent = `${idx + 1} / ${urls.length}`;
        }
      }
    });
  }, [urls.length]);

  useEffect(() => () => cancelAnimationFrame(rafRef.current), []);

  const scrollToIndex = useCallback(
    (idx: number) => {
      const el = stripRef.current;
      if (!el) return;
      const target = Math.min(urls.length - 1, Math.max(0, idx));
      el.scrollTo({ left: target * el.clientWidth, behavior: "smooth" });
    },
    [urls.length],
  );

  // Arrow keys smooth-scroll the filmstrip (Escape is handled by
  // the parent, which closes the lightbox before the sheet).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight") scrollToIndex(currentRef.current + 1);
      else if (e.key === "ArrowLeft") scrollToIndex(currentRef.current - 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [scrollToIndex]);

  return (
    <div className="db-lightbox">
      <div
        className="db-lightbox-strip"
        ref={stripRef}
        onScroll={handleScroll}
      >
        {urls.map((u, j) => (
          <div key={u} className="db-lightbox-frame" onClick={onClose}>
            <img
              src={u}
              alt={j === initialIdx ? alt : ""}
              className="db-lightbox-img"
              width={dims[j]?.[0]}
              height={dims[j]?.[1]}
              decoding="async"
              onClick={(e) => e.stopPropagation()}
              draggable={false}
            />
          </div>
        ))}
      </div>
      <button
        type="button"
        className="db-lightbox-close"
        onClick={onClose}
        aria-label="Close"
      >
        ✕
      </button>
      {urls.length > 1 && (
        <>
          <button
            type="button"
            className="db-lightbox-nav db-lightbox-prev"
            onClick={() => scrollToIndex(currentRef.current - 1)}
            aria-label="Previous image"
          >
            ‹
          </button>
          <button
            type="button"
            className="db-lightbox-nav db-lightbox-next"
            onClick={() => scrollToIndex(currentRef.current + 1)}
            aria-label="Next image"
          >
            ›
          </button>
          <span className="db-lightbox-counter" ref={counterRef}>
            {initialIdx + 1} / {urls.length}
          </span>
        </>
      )}
    </div>
  );
}

export default function DiasporaBriefs() {
  const [feed, setFeed] = useState<BriefsFeed | null>(null);
  const [openCard, setOpenCard] = useState<BriefCard | null>(null);
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const counterRef = useRef<HTMLSpanElement>(null);
  const countRef = useRef(0);
  countRef.current = feed?.briefs.length ?? 0;

  useEffect(() => {
    fetch("/data/diaspora-briefs.json")
      .then((r) => r.json())
      .then((data: BriefsFeed) => setFeed(data))
      .catch(() => {});
  }, []);

  // Lock body scroll while the sheet (or lightbox over it) is open.
  useEffect(() => {
    if (!openCard) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [openCard]);

  const closeAll = useCallback(() => {
    setLightboxIdx(null);
    setOpenCard(null);
  }, []);

  // Escape closes the lightbox first, then the sheet. (Arrow keys
  // are handled inside the lightbox, which smooth-scrolls its
  // filmstrip.)
  useEffect(() => {
    if (!openCard) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (lightboxIdx !== null) setLightboxIdx(null);
        else closeAll();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openCard, lightboxIdx, closeAll]);

  // Update the counter pill by writing to the DOM directly — a React
  // state update here would re-render the whole rail mid-gesture and
  // make the scroll stutter.
  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    const count = countRef.current;
    if (!el || count === 0) return;
    const idx = Math.min(count - 1, Math.max(0, Math.round(el.scrollLeft / CARD_PITCH)));
    if (counterRef.current) {
      counterRef.current.textContent = `${idx + 1} / ${count}`;
    }
  }, []);

  if (!feed || feed.briefs.length === 0) return null;

  const dateLine = new Intl.DateTimeFormat("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
    timeZone: "America/New_York",
  }).format(new Date(feed.generated_at));

  return (
    <section className="db-section">
      <div className="container">
        <div className="db-band">
          <div className="db-band-top">
            <span className="db-label">Diaspora Briefs</span>
            <span className="db-band-right">
              <span className="db-counter" ref={counterRef}>
                1 / {feed.briefs.length}
              </span>
              <span className="db-mark">V.</span>
            </span>
          </div>
          <p className="db-band-sub">
            {dateLine} · From the Muse Feed · The diaspora day, in brief
          </p>
        </div>
      </div>
      <div className="container">
        <div className="db-strip" ref={scrollRef} onScroll={handleScroll}>
          {feed.briefs.map((card, i) => {
            const external = !card.url.includes("thevideshi.com");
            const className = `db-card${card.kind === "deadline" ? " db-card-deadline" : ""}`;
            if (card.kind === "feed") {
              // Feed cards expand in place (sheet + lightbox); the
              // source link lives at the bottom of the sheet.
              return (
                <article
                  key={`${card.url}-${i}`}
                  className={className}
                  role="button"
                  tabIndex={0}
                  aria-haspopup="dialog"
                  onClick={() => {
                    setLightboxIdx(null);
                    setOpenCard(card);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setLightboxIdx(null);
                      setOpenCard(card);
                    }
                  }}
                >
                  <CardBody card={card} eager={i < 3} />
                </article>
              );
            }
            return (
              <a
                key={`${card.url}-${i}`}
                className={className}
                href={card.url}
                {...(external
                  ? { target: "_blank", rel: "noopener noreferrer" }
                  : {})}
              >
                <CardBody card={card} eager={i < 3} />
              </a>
            );
          })}
        </div>
      </div>
      {openCard && (
        <BriefSheet
          card={openCard}
          onClose={closeAll}
          onImage={(j) => setLightboxIdx(j)}
        />
      )}
      {openCard &&
        lightboxIdx !== null &&
        createPortal(
          <Lightbox
            urls={cardImages(openCard).urls}
            dims={cardImages(openCard).dims}
            initialIdx={lightboxIdx}
            alt={openCard.title}
            onClose={() => setLightboxIdx(null)}
          />,
          document.body,
        )}
    </section>
  );
}
