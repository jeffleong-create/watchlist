"""Settings for one person's watchlist, stored in ~/.watchlist/config.json (override with WATCHLIST_HOME)."""
import json
import os
import shutil

HOME = os.path.expanduser(os.environ.get("WATCHLIST_HOME", "~/.watchlist"))
CONFIG_FILE = os.path.join(HOME, "config.json")

REGIONS = {
    "au": "Australia", "nz": "New Zealand", "uk": "United Kingdom", "ie": "Ireland",
    "us": "United States", "ca": "Canada",
}
# Free (ad-supported / public broadcaster) streaming per region. Anything else can be typed in during setup.
FREE_SERVICES = {
    "au": ["ABC iview", "SBS On Demand", "7plus", "9Now", "10 Play"],
    "nz": ["TVNZ+", "ThreeNow", "Māori+"],
    "uk": ["BBC iPlayer", "ITVX", "Channel 4", "My5"],
    "ie": ["RTÉ Player", "Virgin Media Player", "TG4 Player"],
    "us": ["Tubi", "Pluto TV", "The Roku Channel", "PBS"],
    "ca": ["CBC Gem", "Tubi", "Pluto TV"],
}
# Paid streaming per region, so lookups report every service a title is on, not just the ones you pay for
PAID_SERVICES = {
    "au": ["Netflix", "Stan", "Disney+", "Prime Video", "Binge", "Foxtel Now", "Paramount+", "Apple TV+", "HBO Max",
           "BritBox", "Hayu", "Shudder", "MUBI", "AMC+", "Crunchyroll"],
    "nz": ["Netflix", "Neon", "Disney+", "Prime Video", "Apple TV+", "Sky Go", "BritBox", "Hayu", "MUBI"],
    "uk": ["Netflix", "Disney+", "Prime Video", "Apple TV+", "NOW", "Paramount+", "BritBox", "Hayu", "MUBI", "Discovery+"],
    "ie": ["Netflix", "Disney+", "Prime Video", "Apple TV+", "NOW", "Paramount+", "MUBI"],
    "us": ["Netflix", "Hulu", "Disney+", "Prime Video", "Max", "Peacock", "Paramount+", "Apple TV+", "MUBI", "AMC+"],
    "ca": ["Netflix", "Crave", "Disney+", "Prime Video", "Apple TV+", "Paramount+", "MUBI"],
}
# Free ad-supported apps beyond the broadcasters above
FREE_EXTRA = {"au": ["Tubi", "Kanopy", "Beamafilm", "Pluto TV", "Plex"], "nz": ["Tubi", "Kanopy"], "uk": ["Tubi", "Pluto TV"],
              "ie": ["Tubi", "Pluto TV"], "us": ["Kanopy", "Hoopla", "Plex"], "ca": ["Kanopy", "Hoopla", "Plex"]}
GENRES = ["Action", "Adventure", "Animation", "Comedy", "Crime", "Drama", "Family", "Fantasy", "Historical", "Horror",
          "Musical", "Mystery", "Reality", "Rom-com", "Romance", "Sci-fi", "Sports", "Superhero", "Teen", "Thriller"]

DEFAULTS = {
    "title": "Watchlist",
    "spreadsheet": "~/Watchlist/watchlist.xlsx",
    "region": "au",
    "my_services": ["Netflix", "Prime Video", "Disney+"],
    "free_services": None,                      # None = the region's defaults above
    "people": {"me": "Me", "partner": "Partner", "both": "Both"},   # partner "" = solo list
    "port": 8765,
    "weekly_update": {"enabled": True, "weekday": 1, "hour": 9},    # weekday: 0=Sun … 6=Sat
    "claude_path": None,                        # None = auto-detect
    "python": None,                             # interpreter used by the background services
    "tile_order": [],                           # header tile order, set by dragging tiles on the page
    "card_order": [],                           # titles in your own order, set by dragging cards (Sort: My order)
    "publish": {},                              # Netlify site for the public read-only copy (see publish.py)
}


class Config(dict):
    @property
    def sheet(self): return os.path.expanduser(self["spreadsheet"])
    @property
    def region_name(self): return REGIONS.get(self["region"], self["region"].upper())
    @property
    def free(self):
        f = self.get("free_services")
        return list(FREE_SERVICES.get(self["region"], []) if f is None else f)
    @property
    def me(self): return self["people"].get("me") or "Me"
    @property
    def partner(self): return self["people"].get("partner") or ""
    @property
    def both(self): return self["people"].get("both") or "Both"
    @property
    def who_options(self): return [self.me] + ([self.partner, self.both] if self.partner else [])
    @property
    def streaming_header(self): return f"Streaming on ({self['region'].upper()})"

    # per-user data
    def path(self, *parts): return os.path.join(HOME, *parts)
    @property
    def posters_dir(self): return self.path("posters")
    @property
    def backups_dir(self): return self.path("backups")
    @property
    def runs_dir(self): return self.path("runs")
    @property
    def log_file(self): return self.path("watchlist.log")
    @property
    def lock_file(self): return self.path(".book.lock")

    @property
    def claude(self):
        """Path to the Claude Code CLI, or None. Lookups and weekly updates need it; everything else works without."""
        p = self.get("claude_path")
        if p and os.path.exists(os.path.expanduser(p)): return os.path.expanduser(p)
        for c in (shutil.which("claude"), os.path.expanduser("~/.local/bin/claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude"):
            if c and os.path.exists(c): return c
        return None


def load():
    data = {}
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f: data = json.load(f)
    cfg = Config({**DEFAULTS, **data})
    cfg["people"] = {**DEFAULTS["people"], **(data.get("people") or {})}
    cfg["weekly_update"] = {**DEFAULTS["weekly_update"], **(data.get("weekly_update") or {})}
    for d in (HOME, cfg.posters_dir, cfg.backups_dir, cfg.runs_dir): os.makedirs(d, exist_ok=True)
    return cfg


def save(cfg):
    os.makedirs(HOME, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump({k: cfg[k] for k in DEFAULTS if k in cfg}, f, indent=2, ensure_ascii=False)
