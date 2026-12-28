import { render } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";

// react-tweet pulls a CSS module vitest's node pipeline can't load;
// the Threads path under test never calls the runtime tweet hook.
vi.mock("react-tweet", () => ({
  useTweet: () => ({ data: undefined, isLoading: true, error: undefined }),
}));

import SocialEmbed, { detectSocialUrl } from "@/components/SocialEmbed";
import {
  isolateBareSocialUrls,
  createEmbedDeduper,
  BARE_SOCIAL_URL_RE,
} from "@/lib/htmlEmbeds";

/* Regression test for the 2026-12-28 Threads rendering gap.
 *
 * The ThreadsEmbed component and detectSocialUrl shipped in
 * SocialEmbed.tsx, but ArticlePage's HTML-body path never reached
 * them for a bare threads.com line: the isolation pattern and the
 * paragraph wrapper's leave-unwrapped pattern (both in htmlEmbeds /
 * ArticlePage) only knew IG/X, so the URL was <p>-wrapped, the
 * anchored detectSocialUrl regex couldn't match the wrapped line,
 * and the live page showed the raw URL as plain text.
 *
 * This test replays ArticlePage's HTML-path chunking step-for-step
 * using the shipped pieces, then renders the resulting embed chunk
 * through the real SocialEmbed component.
 */

const THREADS_URL = "https://www.threads.com/@fide_chess/post/DhgToAVvmqn";

// Faithful replay of the ArticlePage HTML-body pipeline (the branches
// a bare social URL can hit): isolate → paragraph wrap (bare URLs stay
// unwrapped) → per-line detectSocialUrl with the embed deduper.
function htmlPathChunks(body: string) {
  let processedHtml = isolateBareSocialUrls(body);
  const paraChunks = processedHtml.split(/\n\n+/);
  processedHtml = paraChunks
    .map((chunk: string) => {
      const trimmed = chunk.trim();
      if (!trimmed) return "";
      if (
        /^\s*<(?:div|h[1-6]|figure|blockquote|ul|ol|table|section|article|aside|nav|header|footer|iframe|style|p[\s>])/i.test(
          trimmed
        )
      ) {
        return trimmed;
      }
      if (BARE_SOCIAL_URL_RE.test(trimmed)) {
        return trimmed;
      }
      return `<p>${trimmed}</p>`;
    })
    .filter(Boolean)
    .join("\n\n");

  const chunks: Array<
    | { kind: "html"; html: string }
    | { kind: "embed"; platform: "instagram" | "twitter" | "threads"; url: string }
  > = [];
  let htmlBuf: string[] = [];
  const flushHtml = () => {
    if (htmlBuf.length) {
      chunks.push({ kind: "html", html: htmlBuf.join("\n") });
      htmlBuf = [];
    }
  };
  const isFirstEmbed = createEmbedDeduper();
  for (const line of processedHtml.split("\n")) {
    const embed = detectSocialUrl(line);
    if (embed && isFirstEmbed(embed.url)) {
      flushHtml();
      chunks.push({ kind: "embed", ...embed });
    } else if (embed) {
      continue;
    } else {
      htmlBuf.push(line);
    }
  }
  flushHtml();
  return chunks;
}

// Body shape of the live proof article
// (pranav-venkatesh-wins-world-rapid-championship-istanbul-2026):
// HTML body, bare Threads URL blank-line separated between paragraphs.
const PROOF_BODY = [
  `<div class="key-takeaways"><ul><li>Pranav Venkatesh won the 2026 FIDE World Rapid Championship.</li></ul></div>`,
  `<p>Four players began the last round tied on nine points, and they were paired against each other.</p>`,
  ``,
  THREADS_URL,
  ``,
  `<p>Pranav won his game first, converting a kingside initiative into a pawn and then the full point.</p>`,
].join("\n");

describe("ArticlePage HTML path — Threads embed", () => {
  it("turns the proof article's bare Threads line into one embed chunk", () => {
    const chunks = htmlPathChunks(PROOF_BODY);
    const embeds = chunks.filter((c) => c.kind === "embed");
    expect(embeds).toEqual([
      { kind: "embed", platform: "threads", url: THREADS_URL },
    ]);
    // The raw URL must not survive inside any HTML chunk (plain-text leak).
    for (const c of chunks) {
      if (c.kind === "html") expect(c.html).not.toContain("threads.com");
    }
  });

  it("canonicalizes a threads.net bare line to threads.com", () => {
    const body = PROOF_BODY.replace("threads.com", "threads.net");
    const embeds = htmlPathChunks(body).filter((c) => c.kind === "embed");
    expect(embeds).toEqual([
      { kind: "embed", platform: "threads", url: THREADS_URL },
    ]);
  });

  it("renders the embed chunk as a ThreadsEmbed blockquote", () => {
    const embed = htmlPathChunks(PROOF_BODY).find((c) => c.kind === "embed");
    expect(embed?.kind).toBe("embed");
    if (!embed || embed.kind !== "embed") return;
    const { container } = render(
      <SocialEmbed platform={embed.platform} url={embed.url} />
    );
    const bq = container.querySelector("blockquote.text-post-media");
    expect(bq).not.toBeNull();
    expect(bq?.getAttribute("data-text-post-permalink")).toBe(THREADS_URL);
  });
});
