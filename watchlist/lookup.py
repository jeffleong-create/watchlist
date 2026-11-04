"""Web lookups done by the Claude Code CLI (`claude -p`), using the person's own Claude account.
Optional: without the CLI, titles still work, just without automatic streaming/ratings/cast details."""
import json
import os
import re
import subprocess

from .config import GENRES

PROMPTS = os.path.join(os.path.dirname(__file__), "prompts")
TOOLS = "WebSearch,WebFetch,ToolSearch"


def _prompt(cfg, name, **extra):
    text = open(os.path.join(PROMPTS, name), encoding="utf-8").read()
    examples = list(dict.fromkeys(cfg["my_services"] + cfg.free)) or ["Netflix", "Prime Video"]
    values = {"REGION_NAME": cfg.region_name, "JW": cfg["region"], "SERVICE_EXAMPLES": ", ".join(examples),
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


def one(cfg, title, kind):
    """Details for a single newly added title."""
    data, _ = _run(cfg, _prompt(cfg, "enrich.txt", TITLE=title, TYPE=kind), timeout=600)
    return data


def weekly(cfg, titles):
    """Streaming check (plus any missing details) for a list of titles from sheet.unwatched()."""
    prompt = _prompt(cfg, "weekly.txt", TITLES=json.dumps(titles, ensure_ascii=False))
    return _run(cfg, prompt, timeout=3600, tools=TOOLS + ",Agent")
