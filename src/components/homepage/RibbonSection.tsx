import { Link } from "react-router-dom";
import { Article, formatShortDate } from "@/lib/articles";
import HeroImage, { isValidImage } from "@/components/HeroImage";
import ScrollWrap from "./ScrollWrap";
import { categoryLabel } from "../../lib/categoryLabels";

interface Props {
  title: string;
  borderColor: string;
  categorySlug: string;
  articles: Article[];
  aspectRatio?: "portrait" | "landscape";
  cardCount?: number | null;
}

function timeAgo(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const h = Math.floor(diff / 3600000);
  if (h < 1) return "Just now";
  if (h < 24) return `${h}h ago`;
  return formatShortDate(iso);
}

export default function RibbonSection({
  title,
  borderColor,
  categorySlug,
  articles,
  aspectRatio = "landscape",
  cardCount,
}: Props) {
  if (articles.length === 0) return null;
  const items = cardCount ? articles.slice(0, cardCount) : articles;
  const isPortrait = aspectRatio === "portrait";

  return (
    <section className="mb-14">
      <div className="container">
        {/* Section header */}
        <div
          className="flex items-center justify-between mb-5 pb-2.5"
          style={{ borderBottom: `3px solid ${borderColor}` }}
        >
          <h2
            className="text-[13px] font-bold tracking-[2px] uppercase"
            style={{ color: "#0B1D3A" }}
          >
            {title}
          </h2>
          <Link
            to={`/?cat=${categorySlug}`}
            className="text-[13px] font-semibold text-muted-foreground hover:text-foreground transition-colors"
          >
            See all →
          </Link>
        </div>

        {/* ── Mobile: horizontal scroll with arrows ── */}
        <div className="md:hidden">
          <ScrollWrap className="v2-ribbon-scroll">
            {items.map((a) => {
              const img = isValidImage(a.hero_image_url);
              return (
                <Link
                  key={a.id}
                  to={`/articles/${a.slug}`}
                  className={`group flex-shrink-0 ${isPortrait ? 'v2-ribbon-portrait' : 'v2-ribbon-landscape'} ${
                    img ? "block" : "flex flex-col h-full rounded-lg p-4"
                  }`}
                  style={
                    img
                      ? undefined
                      : { background: "rgba(11,29,58,0.05)", borderTop: `3px solid ${borderColor}` }
                  }
                >
                  {img && (
                    <div
                      className="w-full bg-neutral-100 overflow-hidden rounded-lg mb-2.5"
                      style={{ aspectRatio: isPortrait ? "3/4" : "16/10" }}
                    >
                      <HeroImage zoomable={false}
                        src={a.hero_image_url}
                        alt={a.title}
                        loading="lazy"
                        focalX={a.focal_x}
                        focalY={a.focal_y}
                        className="w-full h-full object-cover group-hover:scale-[1.02] transition-transform duration-300"
                      />
                    </div>
                  )}
                  <p
                    className="text-[10px] font-bold tracking-[1.2px] uppercase mb-1"
                    style={{ color: borderColor }}
                  >
                    {categoryLabel(a.category)}
                  </p>
                  <h4 className={`font-serif text-[14px] font-bold leading-snug group-hover:text-primary transition-colors ${img ? "line-clamp-2" : "line-clamp-3"}`}>
                    {a.title}
                  </h4>
                  {!img && a.excerpt && (
                    <p className="text-[13px] text-muted-foreground leading-relaxed mt-1.5 line-clamp-3">
                      {a.excerpt}
                    </p>
                  )}
                  <p className={`text-xs text-muted-foreground ${img ? "mt-1" : "mt-auto pt-2"}`}>
                    {timeAgo(a.published_at)}
                  </p>
                </Link>
              );
            })}
          </ScrollWrap>
        </div>

        {/* ── Desktop: 4-column grid ── */}
        <div className="hidden md:grid grid-cols-4 gap-5">
          {items.slice(0, 8).map((a) => {
            const img = isValidImage(a.hero_image_url);
            return (
              <Link
                key={a.id}
                to={`/articles/${a.slug}`}
                className={`group ${
                  img ? "block" : "flex flex-col h-full rounded-lg p-4"
                }`}
                style={
                  img
                    ? undefined
                    : { background: "rgba(11,29,58,0.05)", borderTop: `3px solid ${borderColor}` }
                }
              >
                {img && (
                  <div
                    className="w-full bg-neutral-100 overflow-hidden rounded-lg mb-2.5"
                    style={{ aspectRatio: isPortrait ? "3/4" : "16/10" }}
                  >
                    <HeroImage zoomable={false}
                      src={a.hero_image_url}
                      alt={a.title}
                      loading="lazy"
                      focalX={a.focal_x}
                      focalY={a.focal_y}
                      className="w-full h-full object-cover group-hover:scale-[1.02] transition-transform duration-300"
                    />
                  </div>
                )}
                <p
                  className="text-[10px] font-bold tracking-[1.2px] uppercase mb-1"
                  style={{ color: borderColor }}
                >
                  {categoryLabel(a.category)}
                </p>
                <h4 className={`font-serif text-[14px] font-bold leading-snug group-hover:text-primary transition-colors ${img ? "line-clamp-2" : "line-clamp-3"}`}>
                  {a.title}
                </h4>
                {!img && a.excerpt && (
                  <p className="text-[13px] text-muted-foreground leading-relaxed mt-1.5 line-clamp-3">
                    {a.excerpt}
                  </p>
                )}
                <p className={`text-xs text-muted-foreground ${img ? "mt-1" : "mt-auto pt-2"}`}>
                  {timeAgo(a.published_at)}
                </p>
              </Link>
            );
          })}
        </div>
      </div>
    </section>
  );
}
