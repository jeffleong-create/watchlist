"""Web lookups done by the Claude Code CLI (`claude -p`), using the person's own Claude account.
Optional: without the CLI, titles still work, just without automatic streaming/ratings/cast details."""
import json
import os
import re
import subprocess

from .config import FREE_EXTRA, FREE_SERVICES, GENRES, PAID_SERVICES

PROMPTS = os.path.join(os.path.dirname(__file__), "prompts")
TOOLS = "WebSearch,WebFetch,ToolSearch"


def _prompt(cfg, name, **extra):
    text = open(os.path.join(PROMPTS, name), encoding="utf-8").read()
    region = cfg["region"]
    fta = FREE_SERVICES.get(region, []) or cfg.free
    examples = list(dict.fromkeys(cfg["my_services"] + PAID_SERVICES.get(region, []) + cfg.free + fta
                                  + FREE_EXTRA.get(region, []))) or ["Netflix", "Prime Video"]
    values = {"REGION_NAME": cfg.region_name, "JW": region, "SERVICE_EXAMPLES": ", ".join(examples),
              "FREE_TO_AIR": ", ".join(fta) or "the free-to-air broadcasters' own apps",
              "GENRES": ", ".join(GENRES), **extra}
    for k, v in values.items(): text = text.replace("{" + k + "}", str(v))
    return text


def _run(cfg, prompt, timeout, tools=TOOLS):
    if not cfg.claude: raise RuntimeError("Claude Code isn't installed, so automatic lookups are off")
    out = subprocess.run([cfg.claude, "-p", prompt, "--allowedTools", tools, "--output-format", "text"],
                         capture_output=True, text=True, timeout=timeout)
    m = re.search(r"<<<JSON(.*?)JSON>>>", out.stdout, re.S)
    if not m: raise RuntimeError("the lookup didn't return results" + (f": {out.stderr.strip()[:200]}" if out.stderr.strip() else ""))
    return json.loads(m.group(1)), out.stdout


def similar(cfg, titles):
    """{title: [{"title", "type", "year"}]} of 5 titles each that fans of it would also enjoy (from the model's knowledge)."""
    listing = "\n".join(f'- {t["title"]} ({t["type"]}{", " + t["year"] if t.get("year") else ""})' for t in titles)
    data, _ = _run(cfg, _prompt(cfg, "similar.txt", TITLES=listing), timeout=900)
    return data


def one(cfg, title, kind):
    """Details for a single newly added title."""
    data, _ = _run(cfg, _prompt(cfg, "enrich.txt", TITLE=title, TYPE=kind), timeout=600)
    return data


def suggest(cfg, taste, exclude, waiting, n=5):
    """New recommendations from the person's taste, and which waiting suggestions no longer fit.
    Returns (list of title dicts, list of waiting titles to drop)."""
    fmt = lambda xs: "\n".join(f"- {t}" for t in xs) or "- (nothing yet)"
    prompt = _prompt(cfg, "suggest.txt", N=n, LIKED=fmt(taste["loved"]), WANTED=fmt(taste["wanted"]),
                     DISLIKED=fmt(taste["disliked"]), PASSED=fmt(taste["passed"]), COMMENTS=fmt(taste.get("comments", [])), FORMULA=fmt(taste.get("formula", [])),
                     LIKE_GENRES=taste["profile"]["likes_genres"], DISLIKE_GENRES=taste["profile"]["dislikes_genres"],
                     LIKE_PEOPLE=taste["profile"]["likes_people"], DISLIKE_PEOPLE=taste["profile"]["dislikes_people"],
                     WAITING=fmt(waiting),
                     EXCLUDE="; ".join(exclude), MY_SERVICES=", ".join(cfg["my_services"]) or "any service",
                     FREE_SERVICES=", ".join(cfg.free) or "none")
    data, _ = _run(cfg, prompt, timeout=1800, tools=TOOLS + ",Agent")
    if isinstance(data, list): return data, []
    return data.get("titles", []), [str(t) for t in data.get("drop", [])]


def weekly(cfg, titles):
    """Streaming check (plus any missing details) for a list of titles from sheet.unwatched()."""
    prompt = _prompt(cfg, "weekly.txt", TITLES=json.dumps(titles, ensure_ascii=False))
    return _run(cfg, prompt, timeout=3600, tools=TOOLS + ",Agent")
