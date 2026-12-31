#!/usr/bin/env python3
"""Maintained entertainment Instagram handle list for The Videshi.

The list lives at pipeline/entertainment-ig-handles.json — alongside
the pipeline's other curated source lists (celeb-whitelist.json,
category-panels.json) — and is the searchable universe for the
entertainment IG embed lane in enrich-on-publish.py:

  - seeded from the entertainment source panel
    (category-panels.json), the celebrity whitelist
    (celeb-whitelist.json) and the entertainment rows of the
    social_accounts registry;
  - grown by curation: every subject handle the derivation lane
    resolves AND verifies (multi-signal identity check, see
    enrich-on-publish.py) is appended here with its provenance, and
    mirrored into the social_accounts registry so the registry/cache
    lanes resolve it directly next time.

The JSON file is the inspectable audit trail (who, from which source,
verified how, when). The registry mirror is the operational cache.

Also owns the subject-resolution audit log
(pipeline/.state/ig-subject-resolutions.jsonl, path overridable via
VIDESHI_IG_RESOLUTION_LOG) so every resolution outcome — verified or
rejected — is auditable after the fact.

Env: ~/workspace/.env.supabase (SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
"""

import json, os, subprocess
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
LIST_PATH = os.path.join(_HERE, "entertainment-ig-handles.json")


def _load_env(path):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip())


_load_env(os.path.expanduser("~/workspace/.env.supabase"))


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── The maintained list ──────────────────────────────────────────────

def load_ent_ig_list(path=None):
    """Return the parsed list file, or an empty skeleton when absent."""
    path = path or LIST_PATH
    try:
        with open(path) as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("handles"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"description": "", "updated": None, "handles": []}


def load_ent_ig_handles(path=None):
    """Return the list entries: [{handle, name, kind, sources, ...}]."""
    return load_ent_ig_list(path)["handles"]


def ent_ig_handle_set(path=None):
    return {(e.get("handle") or "").lower().lstrip("@")
            for e in load_ent_ig_handles(path) if e.get("handle")}


def save_ent_ig_list(data, path=None):
    """Atomic write (tmp + rename) — a killed run must not truncate
    the maintained list."""
    path = path or LIST_PATH
    data = dict(data)
    data["updated"] = _now_iso()
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    return data


def add_verified_handle(handle, name, verified_via, kind="person",
                        path=None):
    """Append a newly resolved + verified subject handle with its
    provenance. Returns True when the entry was added, False when the
    handle was already listed (its sources are merged instead)."""
    handle = (handle or "").lower().lstrip("@")
    if not handle:
        return False
    data = load_ent_ig_list(path)
    for e in data["handles"]:
        if (e.get("handle") or "").lower() == handle:
            srcs = e.setdefault("sources", [])
            if "derived-verified" not in srcs:
                srcs.append("derived-verified")
            save_ent_ig_list(data, path)
            return False
    data["handles"].append({
        "handle": handle,
        "name": name or handle,
        "kind": kind,
        "sources": ["derived-verified"],
        "provenance": verified_via,
        "added_at": _now_iso(),
        "in_registry": False,
    })
    save_ent_ig_list(data, path)
    return True


# ── Registry mirror (social_accounts) ────────────────────────────────

def _sb_headers():
    return ["-H", f"apikey: {os.environ.get('SUPABASE_SERVICE_ROLE_KEY','')}",
            "-H", f"Authorization: Bearer {os.environ.get('SUPABASE_SERVICE_ROLE_KEY','')}"]


def registry_row_exists(handle, platform="instagram"):
    """True when social_accounts already carries this handle+platform."""
    sb_url = os.environ.get("SUPABASE_URL", "")
    if not sb_url:
        return False
    handle = (handle or "").lower().lstrip("@")
    url = (f"{sb_url}/rest/v1/social_accounts?select=handle"
           f"&platform=eq.{platform}&handle=eq.{handle}&limit=1")
    try:
        r = subprocess.run(["curl", "-sS", "--max-time", "15", url]
                           + _sb_headers(),
                           capture_output=True, text=True, timeout=20)
        rows = json.loads(r.stdout)
        return isinstance(rows, list) and len(rows) > 0
    except Exception:
        return False


def insert_registry_row(handle, name, org=False, note=None,
                        category="entertainment", platform="instagram"):
    """Insert a social_accounts row when absent. Returns True when a
    row was inserted, False when it already existed or on failure
    (failures print — a missing mirror must not be silent, but it must
    never break enrichment)."""
    handle = (handle or "").lower().lstrip("@")
    if not handle or registry_row_exists(handle, platform):
        return False
    sb_url = os.environ.get("SUPABASE_URL", "")
    if not sb_url:
        print(f"     ⚠ ent_ig: SUPABASE_URL unset — cannot mirror @{handle}")
        return False
    row = {
        "handle": handle,
        "platform": platform,
        "name": name or handle,
        "category": category,
        "enabled": True,
        # Person rows carry NULL notes; organizations carry 'org'
        # (social_registry._is_org_row keys off exactly that value).
        "notes": "org" if org else note,
    }
    try:
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "15", "-X", "POST",
             f"{sb_url}/rest/v1/social_accounts"] + _sb_headers()
            + ["-H", "Content-Type: application/json",
               "-H", "Prefer: return=minimal",
               "-d", json.dumps(row)],
            capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and not r.stdout.strip():
            return True
        print(f"     ⚠ ent_ig: registry insert for @{handle} "
              f"unconfirmed: {(r.stdout or r.stderr)[:160]}")
        return registry_row_exists(handle, platform)
    except Exception as e:
        print(f"     ⚠ ent_ig: registry insert for @{handle} failed: {e}")
        return False


# ── Resolution audit log ─────────────────────────────────────────────

def resolution_log_path():
    return os.environ.get(
        "VIDESHI_IG_RESOLUTION_LOG",
        os.path.join(_HERE, ".state", "ig-subject-resolutions.jsonl"))


def record_resolution(row):
    """Append one outcome row to the resolution audit log.
    Best-effort: never raises, never changes a decision."""
    try:
        row = {"ts": _now_iso(), **row}
        path = resolution_log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass
