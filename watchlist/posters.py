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


def wikipedia(cfg, title, kind, directors=()):
    overrides_file = cfg.path("posters_overrides.json")
    overrides = json.load(open(overrides_file, encoding="utf-8")) if os.path.exists(overrides_file) else {}
    params = dict(action="query", format="json", prop="pageimages|pageprops", piprop="thumbnail", pithumbsize=400,
                  pilicense="any", redirects=1)
    if title in overrides: params["titles"] = overrides[title]
    else: params.update(generator="search", gsrsearch=f"{title} {'film' if kind == 'Movie' else 'TV series'}", gsrlimit=5)
    pages = json.loads(_get(API + "?" + urllib.parse.urlencode(params))).get("query", {}).get("pages", {})
    # prefer the page actually named after the title ("Enemy (2013 film)") over a near miss ranked higher ("Enemy Mine")
    exact = lambda p: _norm(re.sub(r"\s*\(.*\)$", "", p["title"])) == _norm(title)
    ranked = sorted(pages.values(), key=lambda p: (not exact(p), p.get("index", 99)))
    if kind == "Movie" and directors and title not in overrides:          # several films share a name: check who made it
        cands = [p for p in ranked if exact(p) and "wikibase_item" in p.get("pageprops", {})]
        ents = _claims([p["pageprops"]["wikibase_item"] for p in cands]) if cands else {}
        ranked = [p for p in cands if _directed_by(ents.get(p["pageprops"]["wikibase_item"], {}).get("claims", {}), directors)]
    for p in ranked[:1]:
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


WD = "https://www.wikidata.org/w/api.php?"


def _claims(qids):
    return json.loads(_get(WD + urllib.parse.urlencode(dict(action="wbgetentities", ids="|".join(qids), props="claims",
                                                            format="json"))))["entities"]


def _directed_by(claims, directors):
    """True if the item's director (P57) is one of `directors` (matched on surname), or if there's nothing to check."""
    surnames = {_norm(d.split()[-1]) for d in directors if d.strip()}
    ids = [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get("P57", []) if "datavalue" in c["mainsnak"]]
    if not surnames or not ids: return True
    labels = json.loads(_get(WD + urllib.parse.urlencode(dict(action="wbgetentities", ids="|".join(ids[:5]), props="labels",
                                                              languages="en|mul", format="json"))))["entities"]
    names = " ".join(_norm(v.get("value", "")) for e in labels.values() for v in e.get("labels", {}).values())   # names are often only under "mul"
    return any(s in names for s in surnames)


_UNIT_MIN = {"Q7727": 1, "Q11574": 1 / 60, "Q25235": 60}        # Wikidata units: minute, second, hour


def _film_facts(title, directors):
    """A film's running time (P2047) and release year (P577) from Wikidata, via a Wikipedia search,
    only from the film whose director (P57) matches yours."""
    params = dict(action="query", format="json", prop="pageprops", redirects=1, generator="search",
                  gsrsearch=f"{title} film", gsrlimit=4)
    pages = sorted(json.loads(_get(API + "?" + urllib.parse.urlencode(params))).get("query", {}).get("pages", {}).values(),
                   key=lambda p: p.get("index", 99))
    qids = [p["pageprops"]["wikibase_item"] for p in pages
            if "wikibase_item" in p.get("pageprops", {}) and _norm(re.sub(r"\s*\(.*\)$", "", p["title"])) == _norm(title)]
    if not qids: return {}
    ents = _claims(qids)
    for q in qids:
        claims = ents.get(q, {}).get("claims", {})
        val = lambda prop: [c["mainsnak"]["datavalue"]["value"] for c in claims.get(prop, []) if "datavalue" in c["mainsnak"]]
        dur, dates = val("P2047"), val("P577")
        if not (dur or dates) or not _directed_by(claims, directors): continue    # same-name films: only yours
        out = {}
        if dur and (mult := _UNIT_MIN.get(dur[0].get("unit", "").rsplit("/", 1)[-1])): out["minutes"] = round(float(dur[0]["amount"]) * mult)
        years = [int(d["time"][1:5]) for d in dates if d.get("time", "")[1:5].isdigit()]
        if years: out["year"] = str(min(years))                          # first release, not later re-releases
        return out
    return {}


def _show_facts(title, cast=()):
    """A show's usual episode length and its years ("2019–2023", "2020–present") from TVmaze.
    When several shows share the name, the one with someone from your cast wins."""
    shows = [r.get("show", {}) for r in json.loads(_get("https://api.tvmaze.com/search/shows?" + urllib.parse.urlencode({"q": title})))]
    same = [s for s in shows if _norm(s.get("name", "")) == _norm(title)]
    if not same: return {}
    pick = same[0]
    if len(same) > 1 and cast:
        want = {_norm(c) for c in cast}
        for s in same:
            names = {_norm(c.get("person", {}).get("name", "")) for c in json.loads(_get(f"https://api.tvmaze.com/shows/{s['id']}/cast"))}
            if want & names: pick = s; break
    out = {}
    if pick.get("averageRuntime") or pick.get("runtime"): out["minutes"] = int(pick.get("averageRuntime") or pick.get("runtime"))
    start, end, status = (pick.get("premiered") or "")[:4], (pick.get("ended") or "")[:4], pick.get("status")
    if status == "Ended":       # TVmaze's end date counts specials (Breaking Bad "ended" 2019 with El Camino): use the last episode
        eps = json.loads(_get(f"https://api.tvmaze.com/shows/{pick['id']}/episodes"))     # regular episodes only
        end = next((e["airdate"][:4] for e in reversed(eps) if e.get("airdate")), end)
    if status == "In Development": out["year"] = f"Coming {start}" if start else None
    elif start and status in ("Running", "To Be Determined"): out["year"] = f"{start}–present"     # between seasons counts as running
    elif start: out["year"] = start if not end or end == start else f"{start}–{end}"
    return {k: v for k, v in out.items() if v}


def facts(cfg, title, kind, directors=(), cast=()):
    """{"minutes", "year"} for a title from free sources; either may be missing."""
    return _film_facts(title, directors) if kind == "Movie" else _show_facts(title, cast)


def runtime(cfg, title, kind, directors=()):
    """Minutes: a film's length, or a show's usual episode length. None if no confident match."""
    return facts(cfg, title, kind, directors).get("minutes")


def load_cache(cfg):
    f = cfg.path("posters.json")
    return json.load(open(f, encoding="utf-8")) if os.path.exists(f) else {}


def resolve(cfg, title, kind, force=False, directors=()):
    with _lock:
        cache = load_cache(cfg)
        if title in cache and not force: return cache[title]
    page, url = None, None
    if kind != "Movie":
        try: page, url = tvmaze(title)
        except Exception: pass
    for source in (lambda: wikipedia(cfg, title, kind, directors), lambda: itunes(cfg, title, kind)):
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
