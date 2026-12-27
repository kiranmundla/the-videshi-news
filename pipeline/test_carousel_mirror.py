#!/usr/bin/env python3
"""Tests for the carousel mirror's state/dedup + caption-fit logic
(2026-12-27). Pure fixtures — no network, no posting.

Covers: pending-work selection (fresh slug pending on all
surfaces; posted surface drops out; unverified surface never
re-pends; no_build slug never pends; the --only allowlist), the
record/load roundtrip on a temp state file, caption fitting
(under-limit untouched; hashtags shed before sentences; the
"Full story:" link survives every trim; result never exceeds the
limit), per-card alt texts, and the X surface (caption de-linking
— block pointer, mid-text URL, inline pointer, bare domains; the
4-image trim with order kept; publish outcomes posted /
unverified / pending; link-free metering; dedup).

Run: python3 -u test_carousel_mirror.py
"""
import importlib.util
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CM = _load("carousel_mirror", "carousel_mirror.py")

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


POSTED = {
    "slug-a": {"permalink": "https://www.instagram.com/p/A/"},
    "slug-b": {"permalink": "https://www.instagram.com/p/B/"},
    "slug-c": {"permalink": "https://www.instagram.com/p/C/"},
    "slug-d": {"permalink": "https://www.instagram.com/p/D/"},
}


def test_pending_fresh():
    work = dict(CM.pending_work(POSTED, {}))
    check("fresh: all slugs pending",
          set(work) == {"slug-a", "slug-b", "slug-c", "slug-d"})
    check("fresh: all surfaces pending",
          work["slug-a"] == ["threads", "facebook", "x"])


def test_pending_partial():
    mirrored = {
        "slug-a": {"threads": {"status": "posted"}},
        "slug-b": {"threads": {"status": "unverified"},
                   "facebook": {"status": "posted"},
                   "x": {"status": "posted"}},
        "slug-c": {"status": "no_build"},
    }
    work = dict(CM.pending_work(POSTED, mirrored))
    check("partial: threads-posted leaves facebook + x",
          work.get("slug-a") == ["facebook", "x"])
    check("partial: fully-done slug absent", "slug-b" not in work)
    check("partial: no_build slug absent", "slug-c" not in work)
    check("partial: untouched slug fully pending",
          work.get("slug-d") == ["threads", "facebook", "x"])


def test_pending_only_filter():
    work = dict(CM.pending_work(POSTED, {}, only={"slug-b", "slug-d"}))
    check("only: restricts to the allowlist",
          set(work) == {"slug-b", "slug-d"})
    work = CM.pending_work(POSTED, {}, only=set())
    check("only: empty allowlist pends nothing", work == [])


def test_surface_done():
    mirrored = {"s": {"threads": {"status": "posted"},
                      "facebook": {"status": "unverified"}}}
    check("done: posted counts", CM.surface_done(mirrored, "s",
                                                 "threads"))
    check("done: unverified counts (never retried blind)",
          CM.surface_done(mirrored, "s", "facebook"))
    check("done: unknown slug not done",
          not CM.surface_done(mirrored, "nope", "threads"))
    check("done: no_build counts for every surface",
          CM.surface_done({"s": {"status": "no_build"}}, "s",
                          "threads"))


def test_posted_unverified_done():
    # Threads publish returned a post_id but the read-back probe
    # could not confirm it (2026-12-27): recorded posted_unverified,
    # counts as done (never retried blind), never re-pends.
    mirrored = {"slug-a": {"threads": {"status": "posted_unverified",
                                       "post_id": "12345"}}}
    check("done: posted_unverified counts",
          CM.surface_done(mirrored, "slug-a", "threads"))
    work = dict(CM.pending_work(POSTED, mirrored))
    check("pending: posted_unverified leaves facebook + x",
          work.get("slug-a") == ["facebook", "x"])


def test_record_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "mirrored.json")
        CM.record_mirror("slug-a", "threads",
                         {"status": "posted", "permalink": "https://x"},
                         path=path)
        CM.record_mirror("slug-a", "facebook",
                         {"status": "unverified"}, path=path)
        CM.record_mirror(
            "slug-a", "x",
            {"status": "posted", "tweet_id": "424242",
             "permalink": "https://x.com/thevideshi/status/424242"},
            path=path)
        CM.record_no_build("slug-b", path=path)
        state = CM.load_json(path, {})
        check("roundtrip: threads entry kept",
              state["slug-a"]["threads"]["status"] == "posted")
        check("roundtrip: facebook entry kept alongside",
              state["slug-a"]["facebook"]["status"] == "unverified")
        check("roundtrip: x entry kept with tweet id + permalink",
              state["slug-a"]["x"]["tweet_id"] == "424242"
              and state["slug-a"]["x"]["permalink"]
              == "https://x.com/thevideshi/status/424242")
        check("roundtrip: no_build recorded",
              state["slug-b"]["status"] == "no_build")
        work = dict(CM.pending_work(POSTED, state))
        check("roundtrip: recorded slug no longer pending",
              "slug-a" not in work and "slug-b" not in work)
        with open(path) as f:
            json.load(f)  # file is valid JSON


LINK = "Full story: https://www.thevideshi.com/articles/slug-a"


def test_fit_under_limit():
    cap = "Short summary sentence.\n\n" + LINK + "\n\n#One #Two"
    out, shortened = CM.fit_caption(cap, 500)
    check("fit: under-limit caption untouched",
          out == cap and not shortened)


def test_fit_drops_hashtags_first():
    summary = "One summary sentence that carries the news."
    tags = " ".join(f"#Tag{i}" for i in range(20))
    cap = f"{summary}\n\n{LINK}\n\n{tags}"
    assert len(cap) > 200
    out, shortened = CM.fit_caption(cap, 200)
    check("fit: hashtags shed to fit", len(out) <= 200 and shortened)
    check("fit: link survives hashtag shed", LINK in out)
    check("fit: summary survives hashtag shed", summary in out)
    check("fit: some hashtags survive", "#" in out.split("\n\n")[-1])


def test_fit_drops_sentences_next():
    s1 = "First sentence stays because it leads the summary."
    s2 = "Second sentence adds a detail that can be shed if needed."
    s3 = "Third sentence adds even more detail that goes first."
    cap = f"{s1} {s2} {s3}\n\n{LINK}"
    out, shortened = CM.fit_caption(cap, len(s1) + len(LINK) + 10)
    check("fit: sentences shed to fit",
          len(out) <= len(s1) + len(LINK) + 10 and shortened)
    check("fit: lead sentence survives", s1 in out)
    check("fit: link survives sentence shed", LINK in out)


def test_fit_threads_rjd_shape():
    # The real 514-char RJD caption must fit Threads' 500 with the
    # link intact.
    cap = ("RJD Bihar president Mangani Lal Mandal said on December "
           "25 that Samajwadi Party chief Akhilesh Yadav has the "
           "experience to lead the country — a shift from Tejashwi "
           "Yadav being projected as the INDIA bloc face in Bihar. "
           "The remark came at a party event in Patna on Thursday, "
           "where Mandal also praised Yadav's record as Uttar "
           "Pradesh chief minister and said the bloc should rally "
           "behind the most experienced leader available.\n\n"
           "Full story: https://www.thevideshi.com/articles/"
           "rjd-backs-akhilesh-yadav-prime-minister-india-bloc\n\n"
           "#RJD #AkhileshYadav #IndiaBloc #Bihar #Politics")
    assert len(cap) > 500, len(cap)
    out, shortened = CM.fit_caption(cap, 500)
    check("fit: 514-char caption fits 500",
          len(out) <= 500 and shortened)
    check("fit: article link intact at 500",
          "thevideshi.com/articles/rjd-backs-akhilesh-yadav" in out)


def test_alt_texts():
    manifest = {
        "headline": "Big Headline Here",
        "cards": [
            {"file": "card1.jpg", "type": "cover",
             "headline": "Big Headline Here", "deck": "A deck."},
            {"file": "card2.jpg", "type": "photo",
             "text": "A takeaway sentence."},
            {"file": "card3.jpg", "type": "photo"},
        ],
    }
    alts = CM.alt_texts(manifest)
    check("alt: one per card", len(alts) == 3)
    check("alt: cover uses the headline", alts[0] == "Big Headline Here")
    check("alt: photo uses its text", alts[1] == "A takeaway sentence.")
    check("alt: textless card gets None", alts[2] is None)


def test_comments_probe():
    live = {"post_groups": [{"media_id": "18447384052199482",
                             "error": None, "total_count": 0,
                             "comments": []}]}
    dead = {"post_groups": [{"media_id": "99999999999999999",
                             "error": "Could not load Threads "
                                      "media entity",
                             "total_count": None, "comments": []}]}
    check("probe: live post confirms",
          CM.comments_probe_confirms(live, "18447384052199482"))
    check("probe: nonexistent post does not confirm",
          not CM.comments_probe_confirms(dead, "99999999999999999"))
    check("probe: id mismatch does not confirm",
          not CM.comments_probe_confirms(live, "123"))
    check("probe: empty/garbage payloads do not confirm",
          not CM.comments_probe_confirms({}, "1")
          and not CM.comments_probe_confirms(None, "1")
          and not CM.comments_probe_confirms({"post_groups": []}, "1"))


def test_delink_standard():
    cap = ("The 20-track project gathers material from three "
           "sessions, with one billed guest.\n\n"
           "Full story: https://www.thevideshi.com/articles/slug-a"
           "\n\n#DojaCat #Music")
    out = CM.delink_caption(cap)
    check("delink: no URL survives", "http" not in out
          and "thevideshi.com" not in out and "www." not in out)
    check("delink: 'Full story' pointer dropped whole",
          "Full story" not in out)
    check("delink: summary kept", "20-track project" in out)
    check("delink: hashtags kept", "#DojaCat #Music" in out)


def test_delink_midtext_url():
    cap = ("Sales rose last week, see https://example.com/report "
           "for the full breakdown, before easing off.\n\n"
           "Full story: https://www.thevideshi.com/articles/slug-a")
    out = CM.delink_caption(cap)
    check("delink: mid-text URL stripped", "example.com" not in out
          and "http" not in out)
    check("delink: sentence around the URL survives",
          "Sales rose last week" in out and "easing off." in out)
    check("delink: no double spaces left", "  " not in out)


def test_delink_inline_pointer_and_bare_domain():
    cap = ("A short summary. Full story: "
           "https://www.thevideshi.com/articles/slug-a today.\n\n"
           "More at www.example.org/page and thevideshi.com "
           "everywhere.")
    out = CM.delink_caption(cap)
    check("delink: inline pointer dropped",
          "Full story" not in out and "http" not in out)
    check("delink: bare www. token stripped",
          "www.example.org" not in out)
    check("delink: bare thevideshi.com token stripped",
          "thevideshi.com" not in out)


class FakeSpend:
    """x_spend stand-in: records add() calls, configurable guard."""

    def __init__(self, over=False):
        self.calls = []
        self._over = over

    def over_budget(self, headroom=0.0):
        return self._over

    def add(self, **kw):
        self.calls.append(kw)

    def status_line(self):
        return "X-SPEND fake"


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeHTTPError(Exception):
    """Mimics tweepy.errors.HTTPException (message + .response)."""

    def __init__(self, msg, status_code=None):
        super().__init__(msg)
        self.response = (FakeResponse(status_code)
                         if status_code else None)


SIX_CARDS = [f"card{i}.jpg" for i in range(1, 7)]


def test_x_publish_posted_trims_and_meters():
    seen = {}

    def uploader(path):
        return f"media-{path}"

    def poster(text, media_ids):
        seen["text"] = text
        seen["media_ids"] = list(media_ids)
        return "424242"

    spend = FakeSpend()
    outcome, detail = CM.x_publish(SIX_CARDS, "de-linked text",
                                   poster=poster, uploader=uploader,
                                   spend=spend)
    check("x: posted outcome with tweet id",
          outcome == "posted" and detail == "424242")
    check("x: set trimmed to 4, cover first, order kept",
          seen["media_ids"] == [f"media-card{i}.jpg"
                                for i in range(1, 5)])
    check("x: metered as ONE link-free write",
          spend.calls == [{"writes": 1}])


def test_x_publish_ambiguous_failure_unverified():
    def poster(text, media_ids):
        raise RuntimeError("connection reset by peer")

    spend = FakeSpend()
    outcome, _detail = CM.x_publish(
        SIX_CARDS, "t", poster=poster,
        uploader=lambda p: "m", spend=spend)
    check("x: ambiguous create_tweet failure is unverified",
          outcome == "unverified")
    check("x: unverified attempt is NOT metered", spend.calls == [])


def test_x_publish_upload_failure_pending():
    calls = {"poster": 0}

    def uploader(path):
        if path == "card2.jpg":
            raise RuntimeError("upload stalled")
        return "m"

    def poster(text, media_ids):
        calls["poster"] += 1
        return "1"

    spend = FakeSpend()
    outcome, _detail = CM.x_publish(
        SIX_CARDS, "t", poster=poster, uploader=uploader,
        spend=spend)
    check("x: upload failure is pending (nothing posted)",
          outcome == "pending")
    check("x: poster never called after upload failure",
          calls["poster"] == 0)
    check("x: pending attempt is NOT metered", spend.calls == [])


def test_x_publish_402_blocked():
    def poster(text, media_ids):
        raise FakeHTTPError("402 Payment Required: CreditsDepleted",
                            402)

    spend = FakeSpend()
    outcome, _detail = CM.x_publish(
        SIX_CARDS, "t", poster=poster,
        uploader=lambda p: "m", spend=spend)
    check("x: 402 reject is blocked (provably unposted)",
          outcome == "blocked")
    check("x: 402 attempt is NOT metered", spend.calls == [])


def test_x_publish_budget_guard_blocked():
    calls = {"uploader": 0}

    def uploader(path):
        calls["uploader"] += 1
        return "m"

    outcome, _detail = CM.x_publish(
        SIX_CARDS, "t", poster=lambda t, m: "1", uploader=uploader,
        spend=FakeSpend(over=True))
    check("x: budget guard blocks before any upload",
          outcome == "blocked" and calls["uploader"] == 0)


def test_x_upload_retry():
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("read timed out")
        return "media-ok"

    check("x: upload retry recovers a transient stall",
          CM._upload_with_retry(flaky, "card1.jpg") == "media-ok"
          and calls["n"] == 2)

    calls2 = {"n": 0}

    def dead(path):
        calls2["n"] += 1
        raise RuntimeError("read timed out")

    try:
        CM._upload_with_retry(dead, "card1.jpg")
        raised = False
    except RuntimeError:
        raised = True
    check("x: upload retry gives up after 2 attempts",
          raised and calls2["n"] == 2)


def test_x_dedup():
    mirrored = {"slug-a": {"x": {"status": "posted",
                                 "tweet_id": "424242"}}}
    check("x: posted counts as done",
          CM.surface_done(mirrored, "slug-a", "x"))
    work = dict(CM.pending_work(POSTED, mirrored))
    check("x: posted slug pends only threads + facebook",
          work.get("slug-a") == ["threads", "facebook"])
    mirrored_u = {"slug-a": {"x": {"status": "unverified"}}}
    check("x: unverified counts as done (never retried blind)",
          CM.surface_done(mirrored_u, "slug-a", "x"))


def main():
    test_comments_probe()
    test_pending_fresh()
    test_pending_partial()
    test_posted_unverified_done()
    test_pending_only_filter()
    test_surface_done()
    test_record_roundtrip()
    test_fit_under_limit()
    test_fit_drops_hashtags_first()
    test_fit_drops_sentences_next()
    test_fit_threads_rjd_shape()
    test_alt_texts()
    test_delink_standard()
    test_delink_midtext_url()
    test_delink_inline_pointer_and_bare_domain()
    test_x_publish_posted_trims_and_meters()
    test_x_publish_ambiguous_failure_unverified()
    test_x_publish_upload_failure_pending()
    test_x_publish_402_blocked()
    test_x_publish_budget_guard_blocked()
    test_x_upload_retry()
    test_x_dedup()
    print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
    if FAILURES:
        print("FAILURES:", FAILURES)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
