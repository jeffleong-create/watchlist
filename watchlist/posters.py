"""Find and cache a poster for each title. Free public APIs, no keys needed:
TV -> TVmaze (portrait posters), then Wikipedia; movies -> Wikipedia lead image; iTunes as a last resort.

Per-user files in ~/.watchlist/: posters/ (images), posters.json (cache),
posters_overrides.json ({"Title": "Exact Wikipedia article"} to fix a wrong match).
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://en.wikipedia.org/w/api.php"
UA = {"User-Agent": "Watchlist/1.0 (personal watchlist app)"}
_lock = threading.Lock()
_ITUNES_COUNTRY = {"uk": "gb"}


def _get(url):
    for attempt in range(6):                      # be polite: pace requests, back off when throttled
        time.sleep(1.0)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 5: raise
            time.sleep(int(e.headers.get("Retry-After") or 0) or 5 * (attempt + 1))


def _norm(x): return re.sub(r"[^a-z0-9]", "", str(x).lower())


def wikipedia(cfg, title, kind):
    overrides_file = cfg.path("posters_overrides.json")
    overrides = json.load(open(overrides_file, encoding="utf-8")) if os.path.exists(overrides_file) else {}
    params = dict(action="query", format="json", prop="pageimages|pageprops", piprop="thumbnail", pithumbsize=400,
                  pilicense="any", redirects=1)
    if title in overrides: params["titles"] = overrides[title]
    else: params.update(generator="search", gsrsearch=f"{title} {'film' if kind == 'Movie' else 'TV series'}", gsrlimit=1)
    pages = json.loads(_get(API + "?" + urllib.parse.urlencode(params))).get("query", {}).get("pages", {})
    for p in pages.values():
        if "missing" in p or "disambiguation" in p.get("pageprops", {}): return None, None
        return p["title"], p.get("thumbnail", {}).get("source")
    return None, None


def tvmaze(title):
    for r in json.loads(_get("https://api.tvmaze.com/search/shows?" + urllib.parse.urlencode({"q": title}))):
        show = r.get("show", {})
        if _norm(show.get("name", "")) == _norm(title) and (show.get("image") or {}).get("medium"):
            return f"TVmaze: {show['name']} ({(show.get('premiered') or '')[:4]})", show["image"]["medium"]
    return None, None


def itunes(cfg, title, kind):
    entity = "movie" if kind == "Movie" else "tvSeason"
    country = _ITUNES_COUNTRY.get(cfg["region"], cfg["region"])
    q = urllib.parse.urlencode({"term": title, "entity": entity, "country": country, "limit": 10})
    for r in json.loads(_get("https://itunes.apple.com/search?" + q)).get("results", []):
        name = r.get("trackName") if kind == "Movie" else r.get("artistName") or r.get("collectionName", "")
        if _norm(name) == _norm(title) or (kind != "Movie" and _norm(r.get("collectionName", "")).startswith(_norm(title))):
            if r.get("artworkUrl100"):
                return f"iTunes: {r.get('collectionName') or name}", re.sub(r"/\d+x\d+bb\.", "/400x400bb.", r["artworkUrl100"])
    return None, None


def load_cache(cfg):
    f = cfg.path("posters.json")
    return json.load(open(f, encoding="utf-8")) if os.path.exists(f) else {}


def resolve(cfg, title, kind, force=False):
    with _lock:
        cache = load_cache(cfg)
        if title in cache and not force: return cache[title]
    page, url = None, None
    if kind != "Movie":
        try: page, url = tvmaze(title)
        except Exception: pass
    for source in (lambda: wikipedia(cfg, title, kind), lambda: itunes(cfg, title, kind)):
        if url: break
        try: p2, url = source()
        except Exception: p2, url = None, None
        page = p2 or page
    entry = {"page": page, "file": None}
    if url:
        ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
        fname = (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "poster") + (ext if ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg")
        with open(os.path.join(cfg.posters_dir, fname), "wb") as f: f.write(_get(url))
        entry["file"] = fname
    with _lock:
        cache = load_cache(cfg)
        cache[title] = entry
        with open(cfg.path("posters.json"), "w", encoding="utf-8") as f: json.dump(cache, f, indent=1, ensure_ascii=False)
    return entry
