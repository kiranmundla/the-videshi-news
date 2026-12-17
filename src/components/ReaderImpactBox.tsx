/**
 * ReaderImpactBox — "What this means for you" box on the article page.
 *
 * Renders the article's diaspora_angle (the writer's mandatory
 * reader-impact sentence, stored on every article) as a designed card
 * in the same visual family as the other article-page boxes
 * (KeyDatesBox etc.): navy header bar, gold accent, card surface.
 * The field previously rendered nowhere on ArticlePage for HTML
 * bodies (enrichment audit 2026-12-16, §4).
 *
 * Renders nothing when the angle is missing or boilerplate-short:
 * sampled 2026-12-16, substantive angles run 112+ chars (median 158)
 * while the one repeated boilerplate line ("US theatrical release
 * tracking for diaspora audiences.") is 54 — hence the 80-char floor.
 */

const NAVY = "#0B1D3A";
const GOLD = "#D4A843";

export const MIN_IMPACT_CHARS = 80;

export default function ReaderImpactBox({ text }: { text?: string | null }) {
  const t = (text || "").trim();
  if (t.length < MIN_IMPACT_CHARS) return null;

  return (
    <div
      data-testid="reader-impact-box"
      style={{
        margin: "28px 0",
        borderRadius: 14,
        overflow: "hidden",
        border: `1px solid hsl(var(--rule))`,
        background: "hsl(var(--card))",
      }}
    >
      {/* Header bar */}
      <div
        style={{
          background: NAVY,
          color: "#fff",
          padding: "10px 18px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
        }}
      >
        <span
          style={{
            fontSize: 12,
            fontWeight: 700,
            letterSpacing: "0.08em",
            textTransform: "uppercase",
          }}
        >
          What this means for you
        </span>
        <span
          aria-hidden
          style={{
            display: "inline-block",
            width: 26,
            height: 3,
            borderRadius: 2,
            background: GOLD,
          }}
        />
      </div>

      {/* Body */}
      <div style={{ padding: "14px 18px 16px" }}>
        <p
          style={{
            margin: 0,
            fontSize: 15.5,
            lineHeight: 1.65,
            color: "hsl(var(--foreground) / 0.88)",
          }}
        >
          {t}
        </p>
      </div>
    </div>
  );
}
