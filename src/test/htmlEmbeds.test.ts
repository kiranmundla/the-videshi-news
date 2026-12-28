import { describe, it, expect } from "vitest";
import {
  isolateBareSocialUrls,
  embedCanonicalKey,
  createEmbedDeduper,
  BARE_SOCIAL_URL_RE,
} from "@/lib/htmlEmbeds";

/* Regression test for the 2026-12-25 King LED-trucks defect:
 * a body that carries an embed URL BOTH anchor-wrapped in prose AND as a
 * bare line rendered the embed twice and leaked the anchor's attributes
 * (`" target="_blank" rel="noopener">…`) as visible text, because the
 * renderer's isolation regex matched the URL inside the href attribute.
 *
 * These tests run the shipped pipeline pieces (isolation + per-line
 * detection + dedupe) over that body shape and assert the fixed outcome.
 */

const REEL = "https://www.instagram.com/reel/DhS0i_NBt4m/";
const ANCHOR =
  `<a href="${REEL}" target="_blank" rel="noopener">` +
  `its own footage of the trucks on Instagram</a>`;

// Faithful excerpt of the stored body of
// king-led-trucks-four-us-cities-prathyangira (Dec 25, 2026).
const DEFECT_BODY = [
  `<p>Prathyangira Cinemas, the company distributing <em>King</em> in the ` +
    `United States and Canada, posted ${ANCHOR}, under the on-screen line ` +
    `&ldquo;SRK Takes Over the Streets of the USA.&rdquo;</p>`,
  REEL,
  `<p>The reel shows the trucks on city streets by day and by night.</p>`,
].join("\n");

// The renderer's own shipped pattern (ArticlePage imports the same
// BARE_SOCIAL_URL_RE) — previously this test kept a hand copy, which is
// how the Threads gap shipped unnoticed: the copy and the renderer
// could drift apart.
const BARE_URL_LINE = BARE_SOCIAL_URL_RE;

/** Simulate the ArticlePage HTML-path chunking: isolate, split into
 *  paragraph chunks, then pick out bare-URL lines as embeds (deduped). */
function renderEmbedUrls(html: string): string[] {
  const processed = isolateBareSocialUrls(html);
  const isFirst = createEmbedDeduper();
  const embeds: string[] = [];
  for (const chunk of processed.split(/\n\n+/)) {
    for (const line of chunk.split("\n")) {
      const t = line.trim();
      if (BARE_URL_LINE.test(t) && isFirst(t)) embeds.push(t);
    }
  }
  return embeds;
}

describe("isolateBareSocialUrls — anchor-wrapped embed URL", () => {
  it("leaves the anchor element byte-for-byte intact", () => {
    const out = isolateBareSocialUrls(DEFECT_BODY);
    expect(out).toContain(ANCHOR);
  });

  it("never leaks anchor attributes as a text chunk", () => {
    const out = isolateBareSocialUrls(DEFECT_BODY);
    const chunks = out.split(/\n\n+/).map((c) => c.trim());
    for (const chunk of chunks) {
      expect(chunk.startsWith('" target=')).toBe(false);
      expect(chunk.startsWith("' target=")).toBe(false);
    }
    // The prose paragraph survives whole: link + sentence + closing tag.
    const para = chunks.find((c) => c.includes("posted"));
    expect(para).toBeDefined();
    expect(para).toContain(ANCHOR);
    expect(para).toContain("Streets of the USA.&rdquo;</p>");
  });

  it("renders the reel exactly once for the defect body shape", () => {
    expect(renderEmbedUrls(DEFECT_BODY)).toEqual([REEL]);
  });

  it("still isolates a genuine bare URL line (existing behaviour)", () => {
    const body = `<p>Intro.</p>\n${REEL}\n<p>More.</p>`;
    const out = isolateBareSocialUrls(body);
    expect(out.split(/\n\n+/).map((c) => c.trim())).toContain(REEL);
    expect(renderEmbedUrls(body)).toEqual([REEL]);
  });

  it("does not touch an X status URL inside an anchor href either", () => {
    const tweet = "https://x.com/PrathyangiraUS/status/2003123456789012345";
    const body =
      `<p>Announced <a href="${tweet}" target="_blank" rel="noopener">on X</a> today.</p>\n` +
      `${tweet}\n<p>Next.</p>`;
    const out = isolateBareSocialUrls(body);
    expect(out).toContain(
      `<a href="${tweet}" target="_blank" rel="noopener">on X</a>`
    );
    expect(renderEmbedUrls(body)).toEqual([tweet]);
  });

  it("does not isolate a URL used as anchor text", () => {
    const body = `<p>See <a href="${REEL}">${REEL}</a> for the footage.</p>`;
    const out = isolateBareSocialUrls(body);
    expect(out).toBe(body);
    expect(renderEmbedUrls(body)).toEqual([]);
  });
});

describe("createEmbedDeduper", () => {
  it("suppresses a second bare line for the same reel", () => {
    const body = `${REEL}\n<p>Text.</p>\n${REEL}`;
    expect(renderEmbedUrls(body)).toEqual([REEL]);
  });

  it("treats trailing-slash and www variants as the same post", () => {
    const isFirst = createEmbedDeduper();
    expect(isFirst("https://www.instagram.com/reel/DhS0i_NBt4m/")).toBe(true);
    expect(isFirst("https://instagram.com/reel/DhS0i_NBt4m")).toBe(false);
  });

  it("keeps distinct posts distinct", () => {
    const isFirst = createEmbedDeduper();
    expect(isFirst(REEL)).toBe(true);
    expect(isFirst("https://www.instagram.com/reel/AbC123xYz9/")).toBe(true);
  });
});

describe("embedCanonicalKey", () => {
  it("extracts platform + post id", () => {
    expect(embedCanonicalKey(REEL)).toBe("instagram:DhS0i_NBt4m");
    expect(
      embedCanonicalKey("https://x.com/foo/status/2003123456789012345")
    ).toBe("twitter:2003123456789012345");
  });

  it("returns null for non-embed URLs", () => {
    expect(embedCanonicalKey("https://example.com/some/page")).toBeNull();
  });
});

/* Regression tests for the 2026-12-28 Threads gap: detectSocialUrl and
 * the ThreadsEmbed component shipped, but the HTML-body pipeline pieces
 * in this module (isolation pattern + the renderer's leave-unwrapped
 * pattern + the dedupe key) only knew IG/X, so a bare threads.com line
 * in an HTML body was <p>-wrapped and rendered as plain text. */
const THREADS_POST = "https://www.threads.com/@fide_chess/post/DhgToAVvmqn";
const THREADS_POST_NET = "https://www.threads.net/@fide_chess/post/DhgToAVvmqn";

describe("Threads URLs in the HTML-body pipeline", () => {
  it("matches a bare threads.com line with the renderer's pattern", () => {
    expect(BARE_SOCIAL_URL_RE.test(THREADS_POST)).toBe(true);
    expect(BARE_SOCIAL_URL_RE.test(THREADS_POST_NET)).toBe(true);
    // The <p>-wrapped form must NOT match — that mismatch is exactly
    // what used to leak the URL as plain text.
    expect(BARE_SOCIAL_URL_RE.test(`<p>${THREADS_POST}</p>`)).toBe(false);
  });

  it("renders the proof-article body shape as exactly one embed", () => {
    // Shape of pranav-venkatesh-wins-world-rapid-championship-istanbul-2026:
    // HTML body, bare Threads URL on its own line between paragraphs.
    const body = [
      `<p>Four players began the last round tied on nine points.</p>`,
      ``,
      THREADS_POST,
      ``,
      `<p>Pranav won his game first, converting a kingside initiative.</p>`,
    ].join("\n");
    expect(renderEmbedUrls(body)).toEqual([THREADS_POST]);
  });

  it("isolates a bare Threads line that is not blank-line separated", () => {
    const body = `<p>Intro.</p>\n${THREADS_POST}\n<p>More.</p>`;
    const out = isolateBareSocialUrls(body);
    expect(out.split(/\n\n+/).map((c) => c.trim())).toContain(THREADS_POST);
    expect(renderEmbedUrls(body)).toEqual([THREADS_POST]);
  });

  it("does not touch a Threads URL inside an anchor href or anchor text", () => {
    const body =
      `<p>Posted <a href="${THREADS_POST}" target="_blank" rel="noopener">on Threads</a> today.</p>`;
    expect(isolateBareSocialUrls(body)).toBe(body);
    expect(renderEmbedUrls(body)).toEqual([]);
    const asText = `<p>See <a href="${THREADS_POST}">${THREADS_POST}</a> for the post.</p>`;
    expect(isolateBareSocialUrls(asText)).toBe(asText);
    expect(renderEmbedUrls(asText)).toEqual([]);
  });

  it("dedupes the same Threads post across .com/.net and repeats", () => {
    expect(embedCanonicalKey(THREADS_POST)).toBe("threads:DhgToAVvmqn");
    expect(embedCanonicalKey(THREADS_POST_NET)).toBe("threads:DhgToAVvmqn");
    const isFirst = createEmbedDeduper();
    expect(isFirst(THREADS_POST)).toBe(true);
    expect(isFirst(THREADS_POST_NET)).toBe(false);
    expect(isFirst(THREADS_POST)).toBe(false);
    const body = `${THREADS_POST}\n<p>Text.</p>\n${THREADS_POST}`;
    expect(renderEmbedUrls(body)).toEqual([THREADS_POST]);
  });
});
