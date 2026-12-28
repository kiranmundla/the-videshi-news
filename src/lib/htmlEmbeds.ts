/* ── Bare social-embed URL handling for article bodies ──────────────────
 *
 * Article bodies carry social embeds as a bare IG/X/Threads URL on its
 * own line; the renderer isolates those lines and swaps them for embed
 * components.
 *
 * 2026-12-25 defect (King LED-trucks article): the isolation step ran a
 * regex over the RAW HTML string, so it also matched a URL sitting inside
 * an anchor's href attribute. The match was ripped out of the tag and
 * isolated as an "embed", which (a) rendered the reel twice — once from
 * the stolen href, once from the genuine bare line — and (b) left the
 * anchor's remaining attributes (`" target="_blank" rel="noopener">…`)
 * behind as visible body text.
 *
 * The functions here are the guarded version:
 *  - isolateBareSocialUrls() only rewrites TEXT segments — never inside
 *    an HTML tag (so never inside an attribute) and never inside an
 *    <a>…</a> element.
 *  - createEmbedDeduper() gives each article render a seen-set so the
 *    same embed URL can never produce two embed blocks.
 */

const SOCIAL_URL_PATTERN =
  "https?:\\/\\/(?:(?:www\\.)?(?:twitter|x)\\.com\\/\\w+\\/status\\/\\d+|(?:www\\.)?instagram\\.com\\/(?:p|reel)\\/[\\w-]+|(?:www\\.)?threads\\.(?:com|net)\\/@[\\w.]+\\/post\\/[\\w-]+)\\/?";

/**
 * Anchored full-line test for a bare social-embed URL. ArticlePage's
 * HTML-body renderer uses this to leave a bare-URL chunk unwrapped (no
 * <p> around it) so the per-line detectSocialUrl pass can match it.
 * Exported so the renderer and the tests share ONE definition — the
 * renderer previously kept an inline copy of this pattern, and when
 * Threads support was added to detectSocialUrl the copy was missed,
 * so bare threads.com lines were <p>-wrapped and fell through to
 * plain text (2026-12-28, Pranav World Rapid article).
 */
export const BARE_SOCIAL_URL_RE = new RegExp(`^${SOCIAL_URL_PATTERN}$`);

const ISOLATE_RE = new RegExp(
  `(\\n?)(\\s*)(${SOCIAL_URL_PATTERN})\\s*(\\n?)`,
  "g"
);

/**
 * Surround bare social-embed URLs with blank lines so the paragraph
 * splitter treats them as standalone chunks — but ONLY when the URL is
 * plain body text. URLs inside HTML tags (attributes such as href/src)
 * and URLs inside an <a> element are left byte-for-byte untouched.
 */
export function isolateBareSocialUrls(html: string): string {
  // Split into tag segments (`<…>`) and text segments. Attribute values
  // live inside tag segments, so they can never match.
  const segments = html.split(/(<[^>]*>)/g);
  let anchorDepth = 0;
  return segments
    .map((segment) => {
      if (segment.startsWith("<")) {
        if (/^<a[\s>]/i.test(segment)) anchorDepth += 1;
        else if (/^<\/a\s*>/i.test(segment))
          anchorDepth = Math.max(0, anchorDepth - 1);
        return segment;
      }
      if (anchorDepth > 0) return segment;
      return segment.replace(ISOLATE_RE, "\n\n$3\n\n");
    })
    .join("");
}

/**
 * Canonical identity of an embed URL for de-duplication: platform +
 * post id, so trailing slashes / www / query strings can't sneak a
 * second copy of the same post past the guard. Returns null for
 * non-embed URLs.
 */
export function embedCanonicalKey(url: string): string | null {
  const ig = url.match(/instagram\.com\/(?:p|reel|tv)\/([A-Za-z0-9_-]+)/i);
  if (ig) return `instagram:${ig[1]}`;
  const x = url.match(/(?:twitter|x)\.com\/\w+\/status\/(\d+)/i);
  if (x) return `twitter:${x[1]}`;
  const th = url.match(/threads\.(?:com|net)\/@[\w.]+\/post\/([\w-]+)/i);
  if (th) return `threads:${th[1]}`;
  return null;
}

/**
 * Returns a predicate: first call for a given embed URL returns true
 * (render it), every later call for the same post returns false
 * (suppress the duplicate). Non-embed URLs always return true.
 */
export function createEmbedDeduper(): (url: string) => boolean {
  const seen = new Set<string>();
  return (url: string) => {
    const key = embedCanonicalKey(url);
    if (!key) return true;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  };
}
