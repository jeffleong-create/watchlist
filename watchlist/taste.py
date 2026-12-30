"""Your taste as a formula, used to rank suggestions, drop poor fits and brief the suggestion lookup.

Each title you've reviewed gets a taste score:
    (stars - 3)                    5★ = +2, 3★ = 0, 1★ = -2
  + 1 for 👍, -1.5 for 👎
  - 2 if you marked it not interested
  + 0.5 per positive comment, -0.5 per negative one (at most ±1 from comments)
  + 0.3 if you chose it (watchlist / watching / watched) but haven't given a verdict yet
Those scores build up how much you like each genre and each person (actor / director / creator).
A title's match blends its genres (main genre counts double), its people and its IMDb/Letterboxd quality,
turned into a 0-100% figure.
"""
import math
import re

POSITIVE = {"love", "loved", "loving", "great", "amazing", "brilliant", "entertaining", "fun", "funny", "excellent",
            "fantastic", "gripping", "beautiful", "favourite", "favorite", "enjoyed", "enjoying", "awesome", "masterpiece",
            "hilarious", "good", "wonderful", "indulging", "perfect", "stunning", "superb", "incredible", "addictive",
            "charming", "clever", "moving", "tense", "thrilling", "best", "recommend", "classic", "cosy", "cozy"}
NEGATIVE = {"boring", "bad", "awful", "terrible", "hated", "hate", "dull", "meh", "overrated", "disappointing",
            "disappointed", "confusing", "cringe", "annoying", "worst", "weak", "predictable", "slow", "dragged",
            "draggy", "tedious", "silly", "forgettable", "mediocre", "pointless", "gross", "stupid", "waste"}
NEGATORS = {"not", "never", "no", "isnt", "wasnt", "didnt", "dont", "hardly", "nothing"}


def tone(text):
    """+1 positive, -1 negative, 0 neutral, from simple word lists with "not great"-style negation."""
    words = re.findall(r"[a-z']+", str(text).lower().replace("n't", " not"))
    words = [w.replace("'", "") for w in words]
    score = 0
    for i, w in enumerate(words):
        v = 1 if w in POSITIVE else -1 if w in NEGATIVE else 0
        if v and any(x in NEGATORS for x in words[max(0, i - 2):i]): v = -v
        score += v
    return (score > 0) - (score < 0)


def weight(i):
    """(taste score, parts) for one title, per the formula above."""
    parts = {}
    if i.get("rating") is not None: parts["stars"] = i["rating"] - 3
    if i.get("liked") == "up": parts["👍"] = 1
    elif i.get("liked") == "down": parts["👎"] = -1.5
    if i.get("notInterested"): parts["not interested"] = -2
    if i.get("comments"):
        c = sum(0.5 * tone(x.get("text", "")) for x in i["comments"])
        if c: parts["comments"] = max(-1, min(1, c))
    if not parts and (i.get("onWatchlist") or i.get("watching") or i.get("watched")): parts["chose it"] = 0.3
    return round(sum(parts.values()), 2), parts


def profile(items):
    """{"genres": {genre: score}, "people": {name: score}, "titles": [(item, score, parts)]} from everything reviewed."""
    g, gn, p, titles = {}, {}, {}, []
    for i in items:
        w, parts = weight(i)
        if not w: continue
        titles.append((i, w, parts))
        for k, x in enumerate(i.get("genres") or []):
            share = 1 if k == 0 else 0.6                             # main genre says most about a title
            g[x] = g.get(x, 0) + w * share; gn[x] = gn.get(x, 0) + share
        for x in (i.get("creators") or []) + (i.get("cast") or []):
            p[x] = p.get(x, 0) + w
    genres = {x: round(v / math.sqrt(gn[x]), 2) for x, v in g.items()}  # many middling titles don't drown out strong ones
    return {"genres": genres, "people": {x: round(v, 2) for x, v in p.items()}, "titles": titles}


def _num(x):
    try: return float(x)
    except (TypeError, ValueError): return None


def match(i, prof):
    """(0-100 match, reasons) for a title you haven't reviewed, against your taste profile.
    Genre and people scores are scaled against your strongest ones, so the % doesn't creep up as you review more."""
    gs = i.get("genres") or []
    gmax = max([abs(v) for v in prof["genres"].values()] or [1]) or 1
    pmax = max([abs(v) for v in prof["people"].values()] or [1]) or 1
    gscore = sum(prof["genres"].get(x, 0) * (2 if k == 0 else 1) for k, x in enumerate(gs)) / max(1, len(gs) + (1 if gs else 0))
    shared = [(x, prof["people"][x]) for x in (i.get("creators") or []) + (i.get("cast") or []) if prof["people"].get(x)]
    g = 3 * gscore / gmax                                            # about -3 … +3
    p = max(-2, min(2, 2 * sum(v for _, v in shared) / pmax)) * (1 if g > 0 else 0.3)   # a shared actor alone isn't your thing
    lb, imdb = _num(i.get("letterboxd")), _num(i.get("imdb"))
    q = (lb - 3.5) * 2 if lb is not None else (imdb - 7) if imdb is not None else 0
    score = g + p + 0.5 * max(-2, min(2, q)) - 1                     # -1: an average title sits a little under 50%
    pct = round(100 / (1 + math.exp(-score)))
    reasons = []
    for x in gs:
        v = prof["genres"].get(x)
        if v and abs(v) >= 0.5: reasons.append(f"{x} {'+' if v > 0 else ''}{v:.1f}")
    reasons += [f"{x} {'+' if v > 0 else ''}{v:.1f}" for x, v in sorted(shared, key=lambda t: -abs(t[1]))[:2]]
    if q: reasons.append(f"IMDb/Letterboxd {'+' if q > 0 else ''}{q:.1f}")
    return pct, reasons


def annotate(items):
    """Add "match" (0-100) and "matchWhy" to every title you haven't watched, started or passed on."""
    prof = profile(items)
    for i in items:
        if i.get("watched") or i.get("watching") or i.get("notInterested"): continue
        i["match"], i["matchWhy"] = match(i, prof)
    return prof


def summary(prof, n=8):
    """Top and bottom genres / people as text lines for the suggestion prompt."""
    fmt = lambda d, rev: ", ".join(f"{k} ({'+' if v > 0 else ''}{v:.1f})" for k, v in sorted(d.items(), key=lambda t: -t[1] if rev else t[1])[:n]
                                   if (v > 0 if rev else v < 0))
    return {"likes_genres": fmt(prof["genres"], True) or "(not enough yet)",
            "dislikes_genres": fmt(prof["genres"], False) or "(none yet)",
            "likes_people": fmt(prof["people"], True) or "(not enough yet)",
            "dislikes_people": fmt(prof["people"], False) or "(none yet)"}
