"""Filmographies for directors and actors, from Wikidata (free, no key): every film and TV series they directed,
created, starred in or voiced. Cached in ~/.watchlist/people.json for a month, since Wikidata throttles heavy use."""
import datetime
import json
import os
import re
import threading
import urllib.parse

from .posters import _get, _norm

WD = "https://www.wikidata.org/w/api.php?"
SPARQL = "https://query.wikidata.org/sparql?"
KEEP_DAYS = 30
_lock = threading.Lock()

# occupations that make a person a film/TV match: actor, film/TV actor, director, film director, screenwriter,
# TV director, voice actor, comedian, TV presenter, showrunner
SCREEN_JOBS = {"Q33999", "Q10800557", "Q10798782", "Q3455803", "Q2526255", "Q28389", "Q2059704", "Q2405480",
               "Q245068", "Q947873", "Q3282637"}

QUERY = """SELECT ?work ?workLabel ?kind (MIN(?d) AS ?date) (GROUP_CONCAT(DISTINCT ?role) AS ?roles) WHERE {
  { ?work wdt:P57 wd:%(q)s. BIND("director" AS ?role) } UNION { ?work wdt:P161 wd:%(q)s. BIND("cast" AS ?role) }
  UNION { ?work wdt:P170 wd:%(q)s. BIND("creator" AS ?role) } UNION { ?work wdt:P725 wd:%(q)s. BIND("voice" AS ?role) }
  ?work wdt:P31 ?c.
  VALUES (?c ?kind) { (wd:Q11424 "Movie") (wd:Q29168811 "Movie") (wd:Q202866 "Movie") (wd:Q93204 "Movie")
    (wd:Q506240 "Movie") (wd:Q5398426 "TV") (wd:Q1259759 "TV") (wd:Q581714 "TV") (wd:Q117467246 "TV") (wd:Q15416 "TV") }
  OPTIONAL { ?work wdt:P577 ?d1 } OPTIONAL { ?work wdt:P580 ?d2 } BIND(COALESCE(?d1, ?d2) AS ?d)
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". }
} GROUP BY ?work ?workLabel ?kind"""


def _json(url): return json.loads(_get(url))


def _candidates(name):
    """People on Wikidata with this name who work in film/TV, most notable first."""
    hits = _json(WD + urllib.parse.urlencode(dict(action="wbsearchentities", search=name, language="en", type="item",
                                                  limit=7, format="json"))).get("search", [])
    if not hits: return []
    ents = _json(WD + urllib.parse.urlencode(dict(action="wbgetentities", ids="|".join(h["id"] for h in hits),
                                                  props="claims|sitelinks", format="json")))["entities"]
    val = lambda c: c["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
    out = []
    for h in hits:
        c = ents.get(h["id"], {}).get("claims", {})
        if any(val(x) == "Q5" for x in c.get("P31", [])) and {val(x) for x in c.get("P106", [])} & SCREEN_JOBS:
            out.append((h["id"], len(ents[h["id"]].get("sitelinks", {}))))
    return [q for q, _ in sorted(out, key=lambda x: -x[1])]


def _credits(qid):
    rows = _json(SPARQL + urllib.parse.urlencode({"query": QUERY % {"q": qid}, "format": "json"}))["results"]["bindings"]
    out = []
    for r in rows:
        title = r["workLabel"]["value"]
        if re.fullmatch(r"Q\d+", title): continue                       # no English name on Wikidata
        out.append({"title": title, "type": r["kind"]["value"], "year": int(r["date"]["value"][:4]) if r.get("date") else None,
                    "roles": sorted(set(r["roles"]["value"].split()))})
    out.sort(key=lambda c: -(c["year"] or 0))
    return out


def filmography(cfg, name, known_titles=()):
    """{"name", "credits": [{"title", "type", "year", "roles"}]} for a person, newest first.
    known_titles (titles of theirs already on your list) picks the right person when several share the name."""
    key = name.strip().lower()
    path = cfg.path("people.json")
    with _lock:
        cache = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    hit = cache.get(key)
    if hit and datetime.datetime.now() - datetime.datetime.fromisoformat(hit["at"]) < datetime.timedelta(days=KEEP_DAYS):
        return hit
    known = {_norm(t) for t in known_titles}
    best = None
    for q in _candidates(name)[:3]:
        credits = _credits(q)
        if not known or known & {_norm(c["title"]) for c in credits}: best = (q, credits); break
        best = best or (q, credits)                                       # nobody matched: the most notable one
    entry = {"name": name, "qid": best[0] if best else None, "credits": best[1] if best else [],
             "at": datetime.datetime.now().isoformat(timespec="minutes")}
    with _lock:
        cache = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        cache[key] = entry
        with open(path, "w", encoding="utf-8") as f: json.dump(cache, f, ensure_ascii=False)
    return entry
