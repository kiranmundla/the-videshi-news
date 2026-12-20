#!/usr/bin/env python3
"""commons_metadata.py — Commons file metadata enrichment
(Image Pipeline Phase 1.5, workstream B).

One job: given a Commons file title ("File:Example.jpg") or an
upload.wikimedia.org URL, fetch the file's imageinfo (with
extmetadata) from the Commons API and return the metadata the
event matcher actually needs:

    {title, description, capture_date, artist, upload_date}

HARD RULE: capture_date comes ONLY from extmetadata
DateTimeOriginal (when the photo was taken). The imageinfo
`timestamp` is the UPLOAD date — it is returned separately as
upload_date and is NEVER written into capture_date. A file
uploaded in 2025 may depict / have been taken years earlier;
conflating the two was a Phase 1 backtest failure mode.

Fail-silent by doctrine: metadata enrichment must never break
sourcing, so every error path returns {} (or a partial dict).

Caching: a module-level dict keyed by the canonical file key
(entity_resolve.file_key, falling back to
image_ledger.file_key_for), plus a best-effort disk cache at
pipeline/.state/commons-metadata-cache.json (loaded lazily,
saved on new fetches, corruption tolerated). Set
$COMMONS_METADATA_CACHE_PATH to override the disk cache path
(tests use this).

Network via curl subprocess only (urllib/requests fail through
this box's proxy — AGENTS.md), UA "TheVideshi/1.0",
--max-time 10.
"""
import datetime
import html as _html
import json
import os
import re
import subprocess
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
UA = "TheVideshi/1.0"

_MEM_CACHE = {}
_DISK_CACHE = None  # None = not loaded yet; dict once loaded


def _cache_path():
    env = os.environ.get("COMMONS_METADATA_CACHE_PATH")
    if env:
        return env
    return os.path.join(HERE, ".state", "commons-metadata-cache.json")


def file_key_for(text):
    """Canonical file key: entity_resolve.file_key preferred,
    image_ledger.file_key_for as fallback, local replica last."""
    for mod_name in ("entity_resolve", "image_ledger"):
        try:
            import importlib
            mod = importlib.import_module(mod_name)
            fn = getattr(mod, "file_key", None) or getattr(
                mod, "file_key_for", None)
            if fn:
                key = fn(text)
                if key:
                    return key
        except Exception:
            continue
    if not text:
        return None
    t = urllib.parse.unquote(str(text))
    t = t.split("?")[0].split("#")[0].strip()
    if "/" in t:
        t = t.rsplit("/", 1)[-1]
    t = re.sub(r"^\d+px-", "", t)
    t = re.sub(r"^file:", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t.replace("_", " ")).strip().lower()
    return t if "." in t else None


def strip_html(text):
    """extmetadata values are HTML fragments; return plain text."""
    t = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def parse_capture_date(value):
    """DateTimeOriginal → 'YYYY-MM-DD' (ISO date string) or None.

    Accepts '2020-05-15 10:30:00', '2020-05-15T10:30:00Z' and the
    EXIF colon form '2020:05:15 10:30:00'. NEVER falls back to
    any other timestamp — absent/unparseable means None."""
    if not value:
        return None
    s = strip_html(value) if "<" in str(value) else str(value)
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s) or re.search(
        r"(\d{4}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)),
                             int(m.group(3))).isoformat()
    except ValueError:
        return None


def parse_extmetadata(em):
    """{description, capture_date, artist} from one imageinfo
    extmetadata dict. capture_date is DateTimeOriginal ONLY."""
    em = em or {}
    def _val(name):
        return strip_html((em.get(name) or {}).get("value", ""))
    return {
        "description": _val("ImageDescription") or None,
        "capture_date": parse_capture_date(
            (em.get("DateTimeOriginal") or {}).get("value")),
        "artist": _val("Artist") or None,
    }


def metadata_from_imageinfo(data, fallback_title=None):
    """Parse a Commons API imageinfo response (iiprop must
    include extmetadata) into the metadata dict. {} when the
    response carries no usable page/imageinfo."""
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    for page in pages.values():
        ii = (page.get("imageinfo") or [{}])[0]
        if not ii:
            continue
        out = {
            "title": page.get("title") or fallback_title,
            # imageinfo timestamp = UPLOAD date. Kept separate,
            # clearly named — never a capture date.
            "upload_date": ii.get("timestamp"),
        }
        out.update(parse_extmetadata(ii.get("extmetadata")))
        return out
    return {}


def _title_for_ref(ref):
    """A 'File:...' API title from a file title or a URL."""
    t = str(ref or "").strip()
    if not t:
        return None
    if t.lower().startswith(("http://", "https://")):
        path = urllib.parse.urlparse(t).path
        base = urllib.parse.unquote(path.rsplit("/", 1)[-1])
        base = re.sub(r"^\d+px-", "", base)  # thumb rendition
        t = base
    t = re.sub(r"^file:", "", t, flags=re.IGNORECASE).strip()
    if not t:
        return None
    return "File:" + t.replace(" ", "_")


def _curl_json(url):
    """Single network seam (monkeypatchable in tests)."""
    try:
        out = subprocess.run(
            ["curl", "-sS", "--max-time", "10", "-A", UA, url],
            capture_output=True, text=True, timeout=15)
        return json.loads(out.stdout)
    except Exception:
        return None


def _load_disk_cache():
    global _DISK_CACHE
    if _DISK_CACHE is not None:
        return _DISK_CACHE
    _DISK_CACHE = {}
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _DISK_CACHE = data
    except Exception:
        _DISK_CACHE = {}
    return _DISK_CACHE


def _save_disk_cache():
    try:
        path = _cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(_DISK_CACHE, f, ensure_ascii=False)
    except Exception:
        pass


def commons_file_metadata(file_ref_or_url, use_cache=True):
    """Metadata for one Commons file: {title, description,
    capture_date, artist, upload_date}. capture_date is None
    when DateTimeOriginal is absent. {} on any failure."""
    try:
        title = _title_for_ref(file_ref_or_url)
        if not title:
            return {}
        key = file_key_for(file_ref_or_url) or file_key_for(title)
        if use_cache and key:
            if key in _MEM_CACHE:
                return dict(_MEM_CACHE[key])
            disk = _load_disk_cache()
            if key in disk and isinstance(disk[key], dict):
                _MEM_CACHE[key] = disk[key]
                return dict(disk[key])
        params = urllib.parse.urlencode({
            "action": "query",
            "format": "json",
            "prop": "imageinfo",
            # url|size|extmetadata per spec, plus timestamp: the
            # API only returns the upload timestamp when asked,
            # and upload_date is part of this helper's contract.
            "iiprop": "url|size|timestamp|extmetadata",
            "titles": title,
        })
        data = _curl_json(f"{COMMONS_API}?{params}")
        meta = metadata_from_imageinfo(data, fallback_title=title)
        if not meta:
            return {}
        if use_cache and key:
            _MEM_CACHE[key] = meta
            disk = _load_disk_cache()
            if disk.get(key) != meta:
                disk[key] = meta
                _save_disk_cache()
        return dict(meta)
    except Exception:
        return {}
