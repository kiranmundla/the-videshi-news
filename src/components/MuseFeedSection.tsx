import { useState, useEffect, useRef } from "react";

type FeedStat = { label: string; value: string };
type FeedItem = {
  id: string;
  kicker: string;
  title: string;
  category: string;
  body: string;
  image: string;
  source_label: string;
  source_url: string;
  stats: FeedStat[];
  date: string;
};

/**
 * "From the Muse Feed" — reader-facing items piped from the editor's Muse
 * Feed (proof of concept, 2026-12-23). Data: public/data/muse-feed.json.
 * Rail rules per house style: snap proximity + start-align, counter pill and
 * arrows as the scroll signal, NO edge-fade gradient overlays.
 */
export default function MuseFeedSection() {
  const [items, setItems] = useState<FeedItem[]>([]);
  const [index, setIndex] = useState(0);
  const railRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch("/data/muse-feed.json")
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && Array.isArray(d.items)) setItems(d.items);
      })
      .catch(() => {});
  }, []);

  if (items.length === 0) return null;

  const scrollTo = (i: number) => {
    const rail = railRef.current;
    if (!rail) return;
    const clamped = Math.max(0, Math.min(items.length - 1, i));
    const card = rail.children[clamped] as HTMLElement | undefined;
    if (card) rail.scrollTo({ left: card.offsetLeft - rail.offsetLeft, behavior: "smooth" });
    setIndex(clamped);
  };

  const onScroll = () => {
    const rail = railRef.current;
    if (!rail) return;
    const w = (rail.children[0] as HTMLElement | undefined)?.offsetWidth || 1;
    setIndex(Math.max(0, Math.min(items.length - 1, Math.round(rail.scrollLeft / (w + 16)))));
  };

  return (
    <section aria-label="From the Muse Feed" style={{ margin: "28px 0" }}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div>
          <div style={{ color: "#D4A843", fontSize: 11, fontWeight: 700, letterSpacing: 2, textTransform: "uppercase" }}>
            From the Muse Feed
          </div>
          <h2 style={{ color: "#0B1D3A", fontSize: 22, fontWeight: 800, margin: "2px 0 0" }}>
            Diaspora briefs, picked fresh
          </h2>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span
            style={{
              background: "#0B1D3A",
              color: "#fff",
              borderRadius: 999,
              padding: "3px 10px",
              fontSize: 12,
              fontWeight: 600,
            }}
          >
            {index + 1} / {items.length}
          </span>
          <button
            onClick={() => scrollTo(index - 1)}
            aria-label="Previous"
            style={{ border: "1px solid #0B1D3A", background: "#fff", color: "#0B1D3A", borderRadius: 999, width: 30, height: 30, cursor: "pointer", lineHeight: 1 }}
          >
            ←
          </button>
          <button
            onClick={() => scrollTo(index + 1)}
            aria-label="Next"
            style={{ border: "1px solid #0B1D3A", background: "#fff", color: "#0B1D3A", borderRadius: 999, width: 30, height: 30, cursor: "pointer", lineHeight: 1 }}
          >
            →
          </button>
        </div>
      </div>

      <div
        ref={railRef}
        onScroll={onScroll}
        style={{
          display: "flex",
          gap: 16,
          overflowX: "auto",
          scrollSnapType: "x proximity",
          padding: "14px 2px 6px",
          scrollbarWidth: "none",
        }}
      >
        {items.map((item) => (
          <article
            key={item.id}
            style={{
              flex: "0 0 min(320px, 82vw)",
              scrollSnapAlign: "start",
              background: "#fff",
              border: "1px solid #e3e7ee",
              borderTop: "3px solid #D4A843",
              borderRadius: 10,
              overflow: "hidden",
              display: "flex",
              flexDirection: "column",
            }}
          >
            <img
              src={item.image}
              alt={item.title}
              loading="lazy"
              style={{ width: "100%", height: 160, objectFit: "cover", display: "block" }}
            />
            <div style={{ padding: "12px 14px 14px", display: "flex", flexDirection: "column", gap: 6, flex: 1 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ color: "#A32D2F", fontSize: 11, fontWeight: 700, letterSpacing: 1, textTransform: "uppercase" }}>
                  {item.category}
                </span>
                <span style={{ color: "#8a93a5", fontSize: 11 }}>{item.date}</span>
              </div>
              <div style={{ color: "#5b6472", fontSize: 12, fontStyle: "italic" }}>{item.kicker}</div>
              <h3 style={{ color: "#0B1D3A", fontSize: 16, fontWeight: 700, lineHeight: 1.3, margin: 0 }}>{item.title}</h3>
              <p style={{ color: "#333c4a", fontSize: 13.5, lineHeight: 1.5, margin: 0 }}>{item.body}</p>
              {item.stats.length > 0 && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 2 }}>
                  {item.stats.map((s) => (
                    <span
                      key={s.label}
                      style={{ background: "#f2f4f8", borderRadius: 6, padding: "4px 8px", fontSize: 12, color: "#0B1D3A" }}
                    >
                      <strong>{s.label}:</strong> {s.value}
                    </span>
                  ))}
                </div>
              )}
              <a
                href={item.source_url}
                target="_blank"
                rel="noopener noreferrer"
                style={{ marginTop: "auto", paddingTop: 8, color: "#0B1D3A", fontSize: 12.5, fontWeight: 600, textDecoration: "none" }}
              >
                Source: {item.source_label} ↗
              </a>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
