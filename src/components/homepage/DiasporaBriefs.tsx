import { useEffect, useRef, useState, useCallback } from "react";

interface BriefCard {
  kind: "deadline" | "article" | "feed";
  kicker: string;
  title: string;
  brief: string;
  rows: [string, string][];
  url: string;
  days_left: number | null;
  category: string;
  image_url: string | null;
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

function linkTextFor(card: BriefCard): string {
  if (card.kind === "feed") {
    return "Read at the source →";
  }
  if (card.url.includes("thevideshi.com/articles/")) {
    return card.kind === "article" ? "Read the brief →" : "Read →";
  }
  return "The primary source →";
}

export default function DiasporaBriefs() {
  const [feed, setFeed] = useState<BriefsFeed | null>(null);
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
            const chip = chipFor(card);
            const external = !card.url.includes("thevideshi.com");
            return (
              <a
                key={`${card.url}-${i}`}
                className={`db-card${card.kind === "deadline" ? " db-card-deadline" : ""}`}
                href={card.url}
                {...(external
                  ? { target: "_blank", rel: "noopener noreferrer" }
                  : {})}
              >
                {card.image_url && (
                  <img
                    src={card.image_url}
                    alt={card.title}
                    className="db-card-img"
                    loading={i < 3 ? "eager" : "lazy"}
                    decoding="async"
                    draggable={false}
                  />
                )}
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
              </a>
            );
          })}
        </div>
      </div>
    </section>
  );
}
