#!/usr/bin/env python3
"""Tests for the carousel mirror's state/dedup + caption-fit logic
(2026-12-27). Pure fixtures — no network, no posting.

Covers: pending-work selection (fresh slug pending on both
surfaces; posted surface drops out; unverified surface never
re-pends; no_build slug never pends; the --only allowlist), the
record/load roundtrip on a temp state file, caption fitting
(under-limit untouched; hashtags shed before sentences; the
"Full story:" link survives every trim; result never exceeds the
limit), and per-card alt texts.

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
    check("fresh: both surfaces pending",
          work["slug-a"] == ["threads", "facebook"])


def test_pending_partial():
    mirrored = {
        "slug-a": {"threads": {"status": "posted"}},
        "slug-b": {"threads": {"status": "unverified"},
                   "facebook": {"status": "posted"}},
        "slug-c": {"status": "no_build"},
    }
    work = dict(CM.pending_work(POSTED, mirrored))
    check("partial: threads-posted leaves facebook only",
          work.get("slug-a") == ["facebook"])
    check("partial: fully-done slug absent", "slug-b" not in work)
    check("partial: no_build slug absent", "slug-c" not in work)
    check("partial: untouched slug fully pending",
          work.get("slug-d") == ["threads", "facebook"])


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
    check("pending: posted_unverified leaves facebook only",
          work.get("slug-a") == ["facebook"])


def test_record_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "mirrored.json")
        CM.record_mirror("slug-a", "threads",
                         {"status": "posted", "permalink": "https://x"},
                         path=path)
        CM.record_mirror("slug-a", "facebook",
                         {"status": "unverified"}, path=path)
        CM.record_no_build("slug-b", path=path)
        state = CM.load_json(path, {})
        check("roundtrip: threads entry kept",
              state["slug-a"]["threads"]["status"] == "posted")
        check("roundtrip: facebook entry kept alongside",
              state["slug-a"]["facebook"]["status"] == "unverified")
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
    print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
    if FAILURES:
        print("FAILURES:", FAILURES)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
