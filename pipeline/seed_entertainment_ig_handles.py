#!/usr/bin/env python3
"""Seed pipeline/entertainment-ig-handles.json — the maintained
entertainment Instagram handle list used by the IG embed lanes in
enrich-on-publish.py.

Sources merged (dedupe by handle, provenance kept per handle):
  1. celeb-whitelist.json — enabled celebrities with a handle
     (kind=person, source "celeb-whitelist").
  2. category-panels.json entertainment sources with an Instagram
     channel (kind=org for outlets, source "entertainment-panel").
     Taran Adarsh is a person (trade analyst), not an outlet.
  3. Supabase social_accounts — every enabled entertainment
     Instagram row (source "social-registry"; kind from notes='org').

Whitelist/panel handles missing from the registry are inserted into
social_accounts (persons with NULL notes, orgs with notes='org') so
refresh-embed-cache.py — which only fetches registry handles — covers
the whole maintained list. Disable with --no-registry-insert.

Run: python3 -u seed_entertainment_ig_handles.py [--apply]
Without --apply it only reports what it would write.
"""

import argparse, json, os, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import ent_ig_handles as eig

# Panel sources that are people, not outlets.
_PANEL_PEOPLE = {"Taran Adarsh"}


def _load_json(name):
    with open(os.path.join(_HERE, name)) as f:
        return json.load(f)


def gather():
    """Return {handle: entry} merged from the three seed sources."""
    entries = {}

    def add(handle, name, kind, source, provenance):
        handle = (handle or "").lower().lstrip("@")
        if not handle:
            return
        e = entries.setdefault(handle, {
            "handle": handle, "name": name or handle, "kind": kind,
            "sources": [], "provenance": provenance, "in_registry": False,
        })
        if name and (not e["name"] or e["name"] == handle):
            e["name"] = name
        if source not in e["sources"]:
            e["sources"].append(source)

    # 1. Celebrity whitelist
    wl = _load_json("celeb-whitelist.json")
    for c in wl.get("celebrities", []):
        if c.get("enabled") and c.get("handle"):
            add(c["handle"], c.get("name"), "person", "celeb-whitelist",
                "celeb-whitelist.json (Kiran-curated celebrity watchlist)")

    # 2. Entertainment source panel
    panels = _load_json("category-panels.json")
    for s in panels.get("entertainment", {}).get("sources", []):
        ig = (s.get("channels") or {}).get("instagram")
        if ig:
            kind = "person" if s["name"] in _PANEL_PEOPLE else "org"
            add(ig, s["name"], kind, "entertainment-panel",
                "category-panels.json entertainment source panel")

    # 3. Social registry (Supabase social_accounts, entertainment IG)
    import social_registry
    rows = social_registry._fetch_all_rows()
    n_reg = 0
    for r in rows:
        if r.get("platform") == "instagram" \
                and (r.get("category") or "") == "entertainment":
            n_reg += 1
            kind = "org" if social_registry._is_org_row(r) else "person"
            add(r["handle"], r.get("name"), kind, "social-registry",
                "social_accounts registry (entertainment, instagram)")
            entries[r["handle"].lower()]["in_registry"] = True
    return entries, n_reg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="Write the list file (and registry inserts)")
    ap.add_argument("--no-registry-insert", action="store_true",
                    help="Do not insert missing handles into social_accounts")
    args = ap.parse_args()

    entries, n_reg = gather()
    ordered = sorted(entries.values(),
                     key=lambda e: (e["kind"] != "org",
                                    (e["name"] or e["handle"]).lower()))
    missing = [e for e in ordered if not e["in_registry"]]
    print(f"Registry entertainment IG rows: {n_reg}")
    print(f"Maintained list total: {len(ordered)} handles "
          f"({sum(1 for e in ordered if e['kind'] == 'org')} orgs, "
          f"{sum(1 for e in ordered if e['kind'] == 'person')} persons)")
    from collections import Counter
    print("By source:", dict(Counter(s for e in ordered
                                     for s in e["sources"])))
    print(f"Not in registry ({len(missing)}): "
          + ", ".join("@" + e["handle"] for e in missing))

    if not args.apply:
        print("\n[dry run] Re-run with --apply to write "
              "entertainment-ig-handles.json")
        return

    data = {
        "description": (
            "Maintained entertainment Instagram handles for The "
            "Videshi's embed discovery (enrich-on-publish.py ent-list "
            "lane + subject-resolution growth). Seeded 2026-12-31 "
            "from celeb-whitelist.json, category-panels.json "
            "(entertainment panel) and the social_accounts registry; "
            "grows by curation — every subject handle the derivation "
            "lane verifies is appended with provenance. Edit by hand "
            "freely; keep one entry per handle."),
        "handles": ordered,
    }
    eig.save_ent_ig_list(data)
    print(f"\nWrote {eig.LIST_PATH} ({len(ordered)} handles)")

    if not args.no_registry_insert:
        for e in missing:
            ok = eig.insert_registry_row(
                e["handle"], e["name"], org=(e["kind"] == "org"),
                note=None)
            print(f"  registry insert @{e['handle']}: "
                  f"{'inserted' if ok else 'FAILED/absent'}")
            if ok:
                e["in_registry"] = True
        eig.save_ent_ig_list(data)


if __name__ == "__main__":
    main()
